"""Complete task-assistant turn orchestration over named host checkpoints.

Business decisions own the full input-to-result chain. HTTP, SDK invocation and
DTO rendering answer finite checkpoints; durable owners keep their transactions.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from functools import partial
from uuid import UUID
from pydantic import ValidationError
from app.assistant.execution_binding import execution_locator_id
from app.assistant.failures import AssistantUnavailable
from app.assistant.adopted_source_delivery import adopted_source_delivery_action, continue_adopted_source
from app.assistant.local_edit import (MEDIA_EDIT_REFUSED, LocalEdit, invalid_edit, is_media_edit_refusal,
                                      resolve_local_edit, validate_source_timing)
from app.assistant.inputs import latest_consumed_input
from app.assistant.model_context import final_output_continuation
from app.assistant.section_revision_evidence import has_referenced_shot
from app.creation.editing.edit_scope import clip_tail_blocker
from app.assistant.turn_control import AssistantStopped
from app.assistant.task_turn_scope_use_case import TaskTurnSelection
from app.assistant.projection import _safe_business_failure, _safe_compaction_event, public_assistant_text
from app.assistant.trace import runtime_receipt_fields
from app.creation.media_result_use_case import MediaResultRejected
from app.creation.task_authorization import TaskAuthorizationDenied
from app.assistant.turn_admission_use_case import (
    TurnRejected, ReadWorkspace, ReadConversationOwner, CleanText, ResolveTurnScope, ReadTaskClipMaterial,
    ProfileSnapshot, KnowledgeSnapshot, AccessTask, RegisterControl, ReadTimelineForTask,
    ReadMaterialSnapshot, ValidateReference,
)


_TOOLS_WITHOUT_EDIT_PROPOSALS = {
    'read_selected_reference', 'read_current_task', 'read_task_object',
    'read_creation_skill', 'record_input_understanding',
}

# Direct product reads whose handlers cannot submit or resume work. Tool names
# outside this list (including codemode) require separate evidence.
_REPLY_ONLY_READ_TOOLS = {
    'read_current_task', 'read_task_object', 'read_selected_reference',
    'read_creation_skill', 'read_task_edit_capabilities', 'read_execution_capabilities',
    'read_narration_segments', 'read_script_sections', 'find_knowledge',
}


def settled_without_tools(trace):
    """Positive evidence of a completed Pi exchange, independent of the assistant's prose."""
    if not trace or not all(isinstance(event, dict) and event.get('step') == step
                            for step, event in enumerate(trace, 1)):
        return False
    kinds = [event.get('type') for event in trace]
    return (kinds[:2] == ['agent_start', 'turn_start']
            and kinds[2:-3] in ([], ['model_start', 'model_end'])
            and kinds[-3:] == ['turn_end', 'agent_end', 'agent_settled']
            and all(event.get('status') in {None, 'running', 'completed'} for event in trace))


def settled_after_read_tools(events, trace, *, referenced_shot):
    """Verify complete Pi rounds containing only known reads and optional classification."""
    if not isinstance(trace, list) or not trace or any(
        not isinstance(event, dict) or event.get('step') != step or event.get('failure_class')
        for step, event in enumerate(trace, 1)
    ):
        return False
    phases = [(event.get('type'), event.get('status')) for event in trace]
    if (phases[0] != ('agent_start', 'running')
            or phases[-3:] != [('turn_end', None), ('agent_end', None), ('agent_settled', None)]):
        return False

    understanding = next((event for event in events
                          if event.get('type') == 'assistant_input_understanding'
                          and 'input_id' in event and event['input_id'] is None), None)
    classified_question = (understanding or {}).get('kind') in ('query', 'clarification')
    classification_seen = False
    seen_calls = set()
    round_start, final_round_end = 1, len(trace) - 3
    for round_end in range(1, final_round_end + 1):
        if phases[round_end][0] != 'turn_end':
            continue
        if (round_start >= round_end or phases[round_start] != ('turn_start', None)
                or phases[round_end][1] is not None):
            return False
        tool_start = round_start + 1
        if phases[tool_start:tool_start + 2] == [('model_start', 'running'), ('model_end', 'completed')]:
            tool_start += 2
        tool_events = trace[tool_start:round_end]
        # Pi follows tool rounds with an answer round without tool calls.
        if bool(tool_events) != (round_end < final_round_end):
            return False
        pending = {}
        for event in tool_events:
            name, call_id = event.get('tool_name'), event.get('tool_call_id')
            if not isinstance(call_id, str) or not call_id or not isinstance(name, str):
                return False
            kind, status = event.get('type'), event.get('status')
            if kind == 'tool_start' and status is None and call_id not in seen_calls:
                if name == 'record_input_understanding':
                    if not classified_question or classification_seen:
                        return False
                    classification_seen = True
                elif name not in _REPLY_ONLY_READ_TOOLS:
                    return False
                seen_calls.add(call_id)
                pending[call_id] = event
                continue
            start = pending.get(call_id)
            if (start is None or start['tool_name'] != name
                    or (event.get('parent_event_id') is not None
                        and event['parent_event_id'] != start.get('event_id'))):
                return False
            if kind == 'tool_end' and status == 'succeeded':
                del pending[call_id]
            elif kind != 'tool_progress' or status is not None:
                return False
        if pending:
            return False
        round_start = round_end + 1
    return bool(seen_calls) and (classification_seen or (not referenced_shot and understanding is None))


def reference_input_kind(events):
    return next((event.get('kind') for event in events if event.get('type') == 'assistant_input_understanding'), None)


def reference_candidate_outcome(events, trace_events, *, rejected_preview=False):
    """Distinguish a failed candidate attempt from a settled run with no proposal."""
    if latest_consumed_input(events) or any(event.get('status') == 'unknown' for event in trace_events):
        return None
    input_kind = reference_input_kind(events)
    if input_kind not in {None, 'candidate'}:
        return None
    proposal_capable = [event for event in trace_events
                        if event.get('type') in {'tool_start', 'tool_progress', 'tool_end', 'nested_tool'}
                        and event.get('tool_name') not in _TOOLS_WITHOUT_EDIT_PROPOSALS]
    if proposal_capable:
        # A negative response for one proposal cannot rule out an earlier
        # proposal or a different operation whose receipt did not return.
        if not rejected_preview or any(event.get('tool_name') != 'preview_referenced_text_overlay'
                                       for event in proposal_capable):
            return None
        call_ids = {event.get('tool_call_id') for event in proposal_capable}
        if None not in call_ids and len(call_ids) == 1 and any(
                event.get('type') == 'tool_end' and event.get('status') == 'failed' for event in proposal_capable):
            return 'no_candidate' if input_kind == 'candidate' else 'no_registered_candidate'
        return None
    if not any(event.get('type') == 'agent_settled' for event in trace_events):
        return None
    return 'no_candidate' if input_kind == 'candidate' else 'no_registered_candidate'


@dataclass(frozen=True)
class ProfileReference:
    kind: str
    profile_id: str
    version: str


@dataclass(frozen=True)
class KnowledgeReference:
    knowledge_item_id: str
    version: str
    locator: str | None


@dataclass(frozen=True)
class TaskTurnCommand:
    task_id: str
    conversation_id: UUID
    message: str
    client_request_id: UUID
    expected_draft_version: int
    expected_reference_version: int | None
    expected_timeline_version_id: str | None
    expected_timeline_sequence: int | None
    selected_profile_reference: ProfileReference | None
    selected_knowledge_reference: KnowledgeReference | None
    context_stage: str
    selected_object_refs: list[str]
    playhead_ms: int | None
    local_only: bool = False
    protect_manual_timeline_draft: bool = False
    use_current_editor_selection: bool = False
    llm_connection: dict | None = None


@dataclass(frozen=True)
class ReadTask:
    workspace_id: object
    task_id: object

@dataclass(frozen=True)
class ReadTaskRecord:
    workspace_id: object
    task_id: object

@dataclass(frozen=True)
class ReadTimeline:
    workspace_id: object
    version_id: object

@dataclass(frozen=True)
class ReadCaller:
    workspace_id: object

@dataclass(frozen=True)
class TaskVisible:
    workspace_id: object
    visibility: object
    owner_user_id: object

@dataclass(frozen=True)
class ReadMember:
    workspace_id: object

@dataclass(frozen=True)
class ReadSettings:
    workspace_id: object
    selection: dict | None = None
    conversation_id: str | None = None

@dataclass(frozen=True)
class SafeText:
    value: object
    workspace_id: object

@dataclass(frozen=True)
class RequireActor:
    workspace_id: object

@dataclass(frozen=True)
class BeginTurn:
    conversation_id: object
    scope_kind: object
    scope_id: object
    message: object
    client_request_id: object
    expected_draft_version: object
    request_context: object
    expected_reference_version: object
    authorize_replay: object

@dataclass(frozen=True)
class ReplayTurn:
    turn_id: object
    provider: object
    model: object
    draft_version: object

@dataclass(frozen=True)
class RunTask:
    workspace_id: object
    member_id: object
    task_id: object
    conversation_id: object
    turn_id: object
    message: object
    stage: object
    selected_refs: object
    playhead_ms: object
    caller_user_id: object
    local_diagnostic: object
    profile_reference: object
    knowledge_reference: object
    task_version: object
    material_selection: object
    settings: object = field(repr=False)
    local_edit: LocalEdit | None = None

@dataclass(frozen=True)
class BuildTaskResponse:
    fields: object

@dataclass(frozen=True)
class SerializeView:
    value: object
    mode: object

@dataclass(frozen=True)
class ForgetControl:
    turn_id: object

@dataclass(frozen=True)
class ReadAppliedEdit:
    task_id: object
    turn_id: object
    details: object

@dataclass(frozen=True)
class ResolveQuality:
    preview: object
    task_id: object
    invocation_input_id: object

@dataclass(frozen=True)
class ResolveWindow:
    preview: object
    task_id: object

@dataclass(frozen=True)
class ValidateWindow:
    value: object

@dataclass(frozen=True)
class ResolveSegmentRevision:
    preview: object
    task_id: object
    input_id: object
    actor: object
    workspace_id: object

@dataclass(frozen=True)
class ResolveTimelineRestore:
    preview: object
    task_id: object
    actor: object
    workspace_id: object

@dataclass(frozen=True)
class ResolveStoryboard:
    task_id: object
    turn_id: object
    details: object

@dataclass(frozen=True)
class ResolveScriptTool:
    task_id: object
    turn_id: object
    details: object

@dataclass(frozen=True)
class RelatedMedia:
    task_id: object
    turn_id: object
    conversation_id: object
    details: object

@dataclass(frozen=True)
class ResolveEditRequest:
    task_id: object
    turn_id: object
    details: object

@dataclass(frozen=True)
class SelectMediaFinish:
    turn_id: object
    value: object

@dataclass(frozen=True)
class CompletedMedia:
    task: object
    turn_id: object
    slot: object
    contract: object
    input_refs: object

@dataclass(frozen=True)
class ReadMedia:
    task_id: object
    job_id: object

@dataclass(frozen=True)
class ValidateMedia:
    value: object

@dataclass(frozen=True)
class ReadScript:
    workspace_id: object
    script_id: object

@dataclass(frozen=True)
class ValidateScript:
    value: object

@dataclass(frozen=True)
class ValidateTopics:
    value: object

@dataclass(frozen=True)
class ReadBoundExecution:
    task_id: object
    job_id: object

@dataclass(frozen=True)
class BindObservation:
    task_id: object
    turn_id: object
    details: object
    result: object

@dataclass(frozen=True)
class BindExecution:
    task_id: object
    turn_id: object
    status: object

@dataclass(frozen=True)
class ValidateEditPreview:
    value: object

@dataclass(frozen=True)
class ReadEditProposal:
    workspace_id: object
    proposal_id: object

@dataclass(frozen=True)
class ReadEditIntent:
    workspace_id: object
    intent_id: object

@dataclass(frozen=True)
class RenderEditPreview:
    intent: object
    proposal: object

@dataclass(frozen=True)
class RegisterGoal:
    turn_id: object

@dataclass(frozen=True)
class BindGoalScope:
    goal: object

@dataclass(frozen=True)
class WakeContinuations:
    pass


@dataclass(frozen=True)
class ReadGoalPlan:
    workspace_id: str
    task: object

@dataclass(frozen=True)
class GoalShuttingDown:
    pass

@dataclass(frozen=True)
class GoalStream:
    workspace_id: str

@dataclass(frozen=True)
class RunGoalTask:
    goal: dict
    turn_id: str
    message: str
    stage: str
    selected_refs: list[str]
    playhead_ms: object
    business: object
    native_actor: object
    binding: dict
    task_version: dict
    facts: dict
    continuation_context: dict
    on_event: object


class TaskAssistantTurnUseCase:
    def __init__(self, *, conversations_for, window_case_for, read_event, read_intent, list_events, read_current_tracks=None, read_clip_source=None, read_edit_asset=None):
        self._read_edit_asset = read_edit_asset
        self._read_clip_source = read_clip_source
        self._read_current_tracks = read_current_tracks
        self._conversations_for = conversations_for
        self._window_case_for = window_case_for
        self._read_event, self._read_intent, self._list_events = read_event, read_intent, list_events

    def finish_goal(self, business, claim, reply, preview, runtime_receipt=None):
        message = (yield CleanText(reply, claim['goal']['workspace_id']))
        return business.finish_goal(claim, message, preview, runtime_receipt=runtime_receipt)

    def run_goal(self, claim, fresh):
        goal, context, business = claim['goal'], claim['request_context'], fresh['business']
        task_id, workspace_id, turn_id = goal['task_id'], goal['workspace_id'], claim['turn_id']
        task = (yield ReadTask(workspace_id, task_id))
        stage = context['stage']
        if stage in {'topic', 'script'} and task.confirmed_script_id:
            from app.creation.intent_use_case import CreationIntentUseCase
            adopted_script = (yield ReadScript(workspace_id, task.confirmed_script_id))
            adopted_plan = (yield ReadGoalPlan(workspace_id, task))
            if CreationIntentUseCase.adopted_for_execution(adopted_plan, adopted_script):
                stage = task.stage
        if (claim['event'].get('status') == 'confirmed' and 'adopted_operation' in fresh['facts']
                or stage == 'review' and task.stage == 'montage'):
            stage = task.stage
        message = claim['event']['message'] if claim['event'].get('phase') == 'input' else goal['original_instruction']
        if blocker := clip_tail_blocker(message):
            yield from self.finish_goal(business, claim, blocker, None)
            return
        selection = TaskTurnSelection(stage, [ref for ref in context.get('selected_object_refs', [])
            if ref not in fresh['task_version'].get('removed_selected_refs', [])], context.get('playhead_ms'))
        stage, refs = (yield ResolveTurnScope(workspace_id, task, selection))
        stopped = (yield RegisterControl(turn_id))
        try:
            if (yield GoalShuttingDown()):
                self._conversations_for().finish_turn(turn_id, 'failed', result={'reason': 'api_shutdown'})
                return
            sanitizer, safe_text = (yield GoalStream(workspace_id))
            output_review = final_output_continuation({
                'business_event': claim['event'], 'current_facts': fresh['facts'],
                'completed_output_checkpoint': goal.get('completed_output_checkpoint'),
            }, task_id, fresh['task_version'])

            def on_event(event):
                # Final media claims are published from the persisted receipt.
                # Keep tool activity visible while provisional text is withheld.
                if output_review and event.get('type') in {'text_delta', 'text_end', 'assistant_text'}:
                    return
                self.record_window_event(event, workspace_id=workspace_id, member_id=goal['member_id'],
                    task_id=task_id, turn_id=turn_id)
                safe = (_safe_compaction_event(event) if event.get('type') == 'context_compaction'
                        else sanitizer.activity_event(event))
                if safe is not None:
                    self._conversations_for().append_event(turn_id, safe)

            try:
                binding = {'workspace_id': workspace_id, 'member_id': goal['member_id'], 'task_id': task_id,
                    'conversation_id': goal['conversation_id'], 'turn_id': turn_id, 'goal_revision': str(goal.get('revision', 0)),
                    'input_id': goal.get('source_input_id'), 'input_turn_id': goal.get('source_input_turn_id'),
                    'task_version': fresh['task_version']}
                delivery_action = None
                if (goal.get('creation_adoption') or {}).get('kind') == 'source_task':
                    delivery_action = adopted_source_delivery_action(
                        business.production, self._conversations_for(), goal, claim['event'])
                if delivery_action == "render_adopted":
                    reply, preview = continue_adopted_source(business, binding, claim['event'], stopped)
                    yield from self.finish_goal(business, claim, reply, preview)
                    return
                if delivery_action == "save_only" and claim['event'].get('phase') == 'creation':
                    yield from self.finish_goal(business, claim, "选段已采用，可以在作品中继续编辑。", None)
                    return
                native_actor, _native_task, _native_scope = business.original(goal)
                reply, preview = (yield RunGoalTask(goal, turn_id, message, stage, refs, context.get('playhead_ms'),
                    business, native_actor, binding, fresh['task_version'], fresh['facts'],
                    {'original_turn_id': goal['original_turn_id'], 'business_event': claim['event'],
                     **({'source_delivery_intent': delivery_action} if delivery_action else {}),
                     'source_input_id': goal.get('source_input_id'), 'source_input_turn_id': goal.get('source_input_turn_id'),
                     'current_facts': fresh['facts'], 'round_count': goal['round_count'],
                     'goal_checkpoint': {key: goal[key] for key in ('target_snapshot', 'unfinished_steps', 'handled_event_ids')},
                     'completed_source_slots': goal.get('completed_source_slots', []),
                     'completed_output_checkpoint': goal.get('completed_output_checkpoint'),
                     'unfinished_steps': goal['unfinished_steps'], 'next_checkpoint': goal.get('next_checkpoint')}, on_event))
                on_event({'type': 'text_end'})
                runtime_receipt = preview if isinstance(preview, dict) and preview.get('kind') == 'runtime_receipt' else None
                claim['output_review'] = output_review
                if output_review:
                    claim['partial_output_observation'] = fresh['facts'].get('partial_output_observation')
                yield from self.finish_goal(business, claim, reply, None if runtime_receipt else preview, runtime_receipt)
            except AssistantUnavailable as exc:
                failure_message = safe_text(str(exc))
                self._conversations_for().finish_turn(turn_id, 'failed', failure_message, result={
                    'kind': 'failure', 'message': failure_message,
                    'business_failure': _safe_business_failure(getattr(exc, 'business_failure', None)),
                    **({'settled_device_refusal': True}
                       if getattr(exc, 'settled_device_refusal', False) and not stopped.is_set() else {}),
                    **exc.runtime_receipt, **exc.failure_fields(),
                })
                return
            except AssistantStopped:
                if (yield GoalShuttingDown()):
                    self._conversations_for().finish_turn(turn_id, 'failed', result={'reason': 'api_shutdown'})
                else:
                    self._conversations_for().finish_turn(turn_id, 'stopped',
                        result={'kind': 'task_turn', 'response': {'turn_status': 'stopped'}})
        finally:
            yield ForgetControl(turn_id)

    def turn(self, payload):
        task_id = payload.task_id
        workspace_id = (yield ReadWorkspace())
        task = (yield ReadTask(workspace_id, task_id))
        caller_user_id, local_diagnostic = (yield ReadCaller(workspace_id))
        if not (yield TaskVisible(workspace_id, task.visibility, task.owner_user_id)):
            raise TurnRejected(status_code=404, detail='creation task not found')
        member_id = (yield ReadMember(workspace_id))
        current_version = None
        previous_context = self._conversations_for().request_context(str(payload.client_request_id), str(payload.conversation_id), workspace_id, member_id)
        message = payload.message.strip()
        if (yield CleanText(message, workspace_id)) != message:
            raise TurnRejected(status_code=422, detail='请勿在创作要求中粘贴密钥或口令。')
        request_context = {
            'kind': 'task', 'task_id': task_id, 'stage': payload.context_stage,
            'selected_object_refs': sorted(payload.selected_object_refs), 'playhead_ms': payload.playhead_ms,
            'expected_timeline_version_id': payload.expected_timeline_version_id,
            'expected_timeline_sequence': payload.expected_timeline_sequence,
            'profile_reference': asdict(payload.selected_profile_reference) if payload.selected_profile_reference else None,
            'knowledge_reference': asdict(payload.selected_knowledge_reference) if payload.selected_knowledge_reference else None,
        }
        if payload.llm_connection is not None:
            request_context['llm_connection'] = payload.llm_connection
        if previous_context is not None:
            # These fields come from the receipt writer. Admission still compares
            # the submitted selection and the rest of the original request.
            for key in ('resolved_llm', 'implicit_llm_connection', 'goal_revision', 'source_input_id',
                        'source_input_turn_id', 'goal_instruction'):
                if key in previous_context:
                    request_context[key] = previous_context[key]
        if payload.local_only:
            request_context['local_only'] = True
        if payload.protect_manual_timeline_draft:
            request_context['protect_manual_timeline_draft'] = True
        if payload.use_current_editor_selection:
            if (payload.expected_reference_version != 0
                    or not payload.expected_timeline_version_id or payload.expected_timeline_sequence is None
                    or payload.context_stage not in {'montage', 'review'}
                    or len(payload.selected_object_refs) != 1 or not payload.selected_object_refs[0].startswith('clip:')):
                raise TurnRejected(422, '临时镜头选择须绑定没有固定引用的对话、单个镜头和当前时间线版本。')
            request_context['use_current_editor_selection'] = True
        if payload.expected_reference_version is not None and payload.selected_object_refs:
            # Admission replaces selected_object_refs with the saved selection's
            # effective refs. Keep the nonempty submitted list in request identity.
            request_context['submitted_object_refs'] = request_context['selected_object_refs']
        # Replay still checks request identity in BeginTurn. Only new input is
        # eligible for work on the current stage, selection and timeline.
        if previous_context is None:
            if task.current_timeline_version_id is not None:
                try:
                    current_version = (yield ReadTimeline(workspace_id, task.current_timeline_version_id))
                except KeyError as exc:
                    raise TurnRejected(status_code=409, detail='当前任务的时间线版本不可用') from exc
                if current_version.task_id != task.id:
                    raise TurnRejected(status_code=409, detail='当前时间线不属于此任务')
            task_version = {'timeline_version_id': task.current_timeline_version_id,
                            'timeline_sequence': current_version.sequence if current_version is not None else 0}
            if payload.expected_timeline_sequence is not None and (payload.expected_timeline_sequence != task_version['timeline_sequence'] or payload.expected_timeline_version_id != task.current_timeline_version_id):
                raise TurnRejected(status_code=409, detail={'error': 'creation_task_timeline_version_conflict', 'message': '当前任务版本已变化，请重新查看选中对象后发送。'})
            trusted_stage, trusted_refs = (yield ResolveTurnScope(workspace_id, task, payload))
            material_selection = (yield ReadTaskClipMaterial(task, trusted_refs))
            profile_reference = (yield ProfileSnapshot(payload.selected_profile_reference.kind, payload.selected_profile_reference.profile_id, payload.selected_profile_reference.version)) if payload.selected_profile_reference is not None else None
            knowledge_reference = (yield KnowledgeSnapshot(payload.selected_knowledge_reference.knowledge_item_id, payload.selected_knowledge_reference.version, payload.selected_knowledge_reference.locator)) if payload.selected_knowledge_reference is not None else None
            target_snapshot = {**task_version, 'profile_reference': profile_reference, 'knowledge_reference': knowledge_reference}
            if len(trusted_refs) == 1 and trusted_refs[0].startswith('clip:'):
                target_snapshot['material_selection'] = material_selection
            request_context.update(stage=trusted_stage, selected_object_refs=sorted(trusted_refs), target_snapshot=target_snapshot)
        # Resolve once before consuming a new draft. A replay needs no live credential.
        selected = payload.llm_connection
        play_local_clip = message.rstrip('。！!') == '回放刚才修改的片段'
        settings = None
        local_edit = None
        if previous_context is None and current_version is not None:
            local_edit = resolve_local_edit(message, request_context, current_version,
                read_tracks=lambda: self._read_current_tracks(workspace_id, task_id, current_version.id),
                read_asset=lambda asset_id: self._read_edit_asset(workspace_id, asset_id))
            if local_edit:
                ws, owner, conversation = yield ReadConversationOwner(str(payload.conversation_id))
                if ((ws, owner, conversation['scope_kind'], conversation['scope_id']) !=
                        (workspace_id, member_id, 'task', task_id) or conversation.get('selected_reference')):
                    local_edit = None
                else:
                    validate_source_timing(local_edit, current_version, lambda clip: self._read_clip_source(
                        task, {'member_id': member_id, 'local_diagnostic': local_diagnostic}, clip))
        if previous_context is None and payload.local_only and not local_edit:
            raise invalid_edit('local_edit_not_resolved')
        if previous_context is None and not local_edit and (selected is not None or not play_local_clip):
            conversation_id = str(payload.conversation_id)
            owner_workspace, owner_member, chat = yield ReadConversationOwner(conversation_id)
            if (owner_workspace, owner_member) != (workspace_id, member_id) or (
                    (selected is not None or chat['scope_kind'] == 'task')
                    and (chat['scope_kind'], chat['scope_id']) != ('task', task_id)):
                raise TurnRejected(409, '这条对话不属于当前作品，请切回该作品的对话后发送。')
            settings, snapshot = yield ReadSettings(workspace_id, selected, conversation_id)
            if not play_local_clip:
                if selected is None:
                    request_context['implicit_llm_connection'] = snapshot
                else:
                    request_context['resolved_llm'] = {
                        'provider': settings.effective_llm_provider, 'model': settings.effective_llm_model,
                    }
        turn_id, created, _turn = (yield BeginTurn(
            str(payload.conversation_id), 'task', task_id, message, payload.client_request_id,
            payload.expected_draft_version, request_context, expected_reference_version=payload.expected_reference_version,
            authorize_replay=partial(self.authorize_replay, task_id)))
        if not created:
            # Terminal replay renders the stored response; no connection is needed.
            if _turn['status'] != 'running':
                return (yield ReplayTurn(turn_id, provider=None, model=None,
                                         draft_version=payload.expected_draft_version + 1))
            if payload.local_only:
                return (yield ReplayTurn(turn_id, provider='local', model='本地编辑',
                                         draft_version=payload.expected_draft_version + 1))
            provider, model = self._running_model_identity(
                turn_id, str(payload.conversation_id), workspace_id, member_id, explicit=selected is not None)
            return (yield ReplayTurn(turn_id, provider=provider, model=model,
                                     draft_version=payload.expected_draft_version + 1))
        frozen_context = self._conversations_for().consumed_turn_request_context(turn_id, str(payload.conversation_id), workspace_id, member_id)
        if play_local_clip:
            reply = '已收到片段回放请求。可在右侧播放器核对当前版本的回放状态。'
            response = (yield BuildTaskResponse({'reply': reply, 'provider': 'local', 'model': '本地回放',
                'turn_id': turn_id, 'draft_version': payload.expected_draft_version + 1}))
            yield ForgetControl(turn_id)
            self._conversations_for().finish_turn(turn_id, 'completed', reply,
                {'kind': 'task_turn', 'response': (yield SerializeView(response, 'json'))})
            return response
        trusted_refs = frozen_context.get('selected_object_refs', trusted_refs)
        material_selection = (frozen_context.get('target_snapshot') or {}).get('material_selection')
        if not local_edit and (blocker := clip_tail_blocker(message)):
            return (yield from self.finish(task_id, payload, turn_id, blocker, None, trusted_stage, settings=settings))
        try:
            reply, preview = (yield RunTask(workspace_id, member_id, task_id, str(payload.conversation_id), turn_id, message, trusted_stage, trusted_refs, payload.playhead_ms, caller_user_id, local_diagnostic, profile_reference, knowledge_reference, task_version, material_selection, settings, local_edit))
        except AssistantStopped:
            yield ForgetControl(turn_id)
            saved = self._conversations_for().get_turn(turn_id)
            response = (yield BuildTaskResponse({'reply': public_assistant_text(saved['assistant_text']) if saved else '', 'provider': 'local' if local_edit else settings.effective_llm_provider, 'model': '本地编辑' if local_edit else settings.effective_llm_model, 'turn_id': turn_id, 'turn_status': 'stopped', 'draft_version': payload.expected_draft_version + 1, 'script_window_request': ((saved or {}).get('result') or {}).get('response', {}).get('script_window_request'), 'quality_continuation': ((saved or {}).get('result') or {}).get('response', {}).get('quality_continuation')}))
            self._conversations_for().finish_turn(turn_id, 'stopped', result={'kind': 'task_turn', 'response': (yield SerializeView(response, 'json'))})
            return response
        except AssistantUnavailable as exc:
            yield ForgetControl(turn_id)
            conversation_id = str(payload.conversation_id)
            saved = self._conversations_for().get_turn(turn_id)
            active = latest_consumed_input(saved['events']) if saved else None
            input_id = active['input_id'] if active else frozen_context.get('source_input_id')
            accepted = self.has_accepted_execution(workspace_id, task_id, member_id, conversation_id, turn_id, input_id)
            message = ('制作请求已受理。请在作品中查看本次制作进度，无需重复提交。'
                       if accepted else (yield SafeText(str(exc), workspace_id)))
            self._conversations_for().finish_turn(turn_id, 'failed', assistant_text=message if accepted else None,
                result={'kind': 'failure', 'message': message, **exc.runtime_receipt, **exc.failure_fields()})
            if accepted:
                yield WakeContinuations()
            raise TurnRejected(status_code=503, detail=message) from exc
        runtime_receipt = preview if isinstance(preview, dict) and preview.get('kind') == 'runtime_receipt' else None
        references = (frozen_context.get('target_snapshot') or {}).get('selected_references', [])
        referenced_shot = (has_referenced_shot(references)
                           and settings.effective_llm_provider == 'lmstudio')
        return (yield from self.finish(task_id, payload, turn_id, reply, None if runtime_receipt else preview, trusted_stage,
            runtime_receipt=runtime_receipt, referenced_shot=referenced_shot, settings=settings, local=local_edit))

    def _running_model_identity(self, turn_id, conversation_id, workspace_id, member_id, *, explicit):
        repository = self._conversations_for()
        if explicit:
            context = repository.consumed_turn_request_context(
                turn_id, conversation_id, workspace_id, member_id, original=True)
            if binding := context.get('resolved_llm'):
                return binding['provider'], binding['model']
        # Old receipts and requests without a selection may only have run evidence.
        turn = repository.get_turn(turn_id)
        attempts = ((turn or {}).get('result') or {}).get('model_attempts') or []
        identities = {(attempt.get('provider'), attempt.get('model')) for attempt in attempts
                      if attempt.get('provider') not in (None, '', 'default') and attempt.get('model')}
        return identities.pop() if len(identities) == 1 else ('', '')

    def has_accepted_execution(self, workspace_id, task_id, member_id, conversation_id, turn_id, input_id):
        try:
            event = self._read_event(workspace_id, execution_locator_id(turn_id, input_id))
        except KeyError:
            return False
        if event.event_type != 'assistant_execution_located' or not event.job_id:
            return False
        source = event.payload['source']
        return (source['action'] in {'start', 'resume'}
            and (source['workspace_id'], source['task_id'], source['member_id'], source['conversation_id'],
                 source['assistant_turn_id'], source.get('input_id'))
            == (workspace_id, task_id, member_id, conversation_id, turn_id, input_id))

    def authorize_replay(self, task_id, workspace_id, member_id, context):
        """Read the original references under current access, without rebinding them."""
        if context.get('kind') != 'task' or context.get('task_id') != task_id:
            raise TurnRejected(409, '此请求身份已用于其他内容或对话范围。')
        task, current_member = yield AccessTask(task_id)
        if (task.workspace_id, current_member) != (workspace_id, member_id):
            raise TurnRejected(404, '对话不存在或当前成员无权访问。')

        if profile := context.get('profile_reference'):
            yield ProfileSnapshot(profile['kind'], profile['profile_id'], profile['version'])
        if knowledge := context.get('knowledge_reference'):
            yield KnowledgeSnapshot(knowledge['knowledge_item_id'], knowledge['version'], knowledge.get('locator'))

        reference = context.get('selected_reference')
        references = reference['items'] if reference and reference['kind'] == 'selection' else [reference] if reference else []
        material_selections = []
        timeline_versions = set()
        if context.get('use_current_editor_selection'):
            timeline_versions.add(context['target_snapshot']['timeline_version_id'])
        for item in references:
            if item['kind'] == 'material':
                material_selections.append(item['selection'])
            elif item['kind'] in {'shot', 'narration', 'audio', 'subtitle', 'effect'}:
                if item['task_id'] != task_id:
                    raise TurnRejected(404, '引用不属于当前可读任务。')
                timeline_versions.add(item['version'])
            else:
                yield ValidateReference(item)
        for version_id in timeline_versions:
            yield ReadTimelineForTask(workspace_id, task_id, version_id)

        if clip_material := (context.get('target_snapshot') or {}).get('material_selection'):
            material_selections.append(clip_material)
        for selection in material_selections:
            # Only access to the saved asset/segment matters when reading old work.
            yield ReadMaterialSnapshot({**selection, 'expected_updated_at': None, 'expected_segment_updated_at': None})

    def finish(self, task_id, payload, turn_id, reply, preview, trusted_stage, *, runtime_receipt=None, referenced_shot=False, settings=None, local: LocalEdit | None = None):
        # SDK evidence belongs to the invocation even when its business receipt
        # fails the final ownership check. Mixed business/runtime receipts carry
        # the same evidence as runtime-only replies.
        runtime = {**runtime_receipt_fields(preview), **runtime_receipt_fields(runtime_receipt)}
        reply_only = False
        if preview is None and runtime:
            # A steering input can become active after the model was started.
            # A reply without a business receipt cannot report an unsupported save.
            turn = self._conversations_for().get_turn(turn_id)
            events = (turn or {}).get('events', [])
            current = latest_consumed_input(events)
            if current and (blocker := clip_tail_blocker(current['message'])):
                reply = blocker
            # Public pre-send reads are not Pi tool calls. The write transaction
            # checks this candidate against admitted work for the original input.
            if turn and turn.get('user_message') and not current:
                trace = runtime.get('trace_events')
                reply_only = (not referenced_shot and settled_without_tools(trace)) or (
                    not (turn.get('result') or {}).get('goal_business_actions')
                    and settled_after_read_tools(events, trace, referenced_shot=referenced_shot))
        try:
            return (yield from self._finish(task_id, payload, turn_id, reply, preview,
                                           trusted_stage, runtime_receipt=runtime, referenced_shot=referenced_shot,
                                           reply_only=reply_only, settings=settings, local=local))
        except (TurnRejected, MediaResultRejected, ValidationError) as exc:
            workspace_id = (yield ReadWorkspace())
            message = (yield SafeText(str(getattr(exc, 'detail', exc)), workspace_id))
            saved = self._conversations_for().get_turn(turn_id) or {}
            result = {**(saved.get('result') or {}), **runtime,
                      'kind': 'failure', 'reason': 'final_receipt_rejected', 'message': message}
            self._conversations_for().finish_turn(turn_id, 'failed', result=result)
            if isinstance(exc, TurnRejected):
                raise
            raise TurnRejected(getattr(exc, 'status_code', 502), message) from exc

    def _finish(self, task_id, payload, turn_id, reply, preview, trusted_stage, *, runtime_receipt=None,
                referenced_shot=False, reply_only=False, settings=None, local: LocalEdit | None = None):
        workspace_id = (yield ReadWorkspace())
        reply = (yield CleanText(reply, workspace_id))
        script_draft = None
        execution_action = None
        execution_status = None
        topic_candidates = None
        storyboard_regeneration = None
        script_window_request = None
        quality_continuation = None
        timeline_action = None
        media_authorization_refused = False
        awaiting_device_for_edit = False
        semantic_trim_without_proposal = False
        media_job, edit_request, script_tool, segment_revision, timeline_restore = (None, None, None, None, None)
        if isinstance(preview, dict) and preview.get('kind') in {'execution_action', 'execution_result'} and (preview.get('applied_edit') is not None):
            edit_request = (yield ReadAppliedEdit(task_id, turn_id, preview['applied_edit']))
            timeline_action = 'apply'
        if isinstance(preview, dict) and preview.get('kind') == 'quality_continuation':
            from app.assistant.result_projection import quality_continuation_message
            origin = self._conversations_for().task_turn_source(str(turn_id), workspace_id, (yield ReadMember(workspace_id)), task_id)
            try:
                quality_continuation = (yield ResolveQuality(preview, task_id=task_id, invocation_input_id=origin.get('input_id') or str(turn_id)))
            except ValueError as exc:
                raise TurnRejected(status_code=502, detail=str(exc)) from exc
            reply = quality_continuation_message(quality_continuation)
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') == 'script_window_request':
            from app.assistant.script_window_receipts import script_window_message
            origin = self._conversations_for().task_turn_source(str(turn_id), workspace_id, (yield ReadMember(workspace_id)), task_id)
            if preview.get('input_id') != origin.get('input_id'):
                raise TurnRejected(status_code=502, detail='文案原请求不属于当前输入')
            resolved = (yield ResolveWindow(preview, task_id=task_id))
            script_window_request = (yield ValidateWindow(resolved))
            reply = script_window_message(resolved)
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') == 'segment_revision':
            from app.assistant.result_projection import segment_revision_message
            actor = (yield RequireActor(workspace_id))
            origin = self._conversations_for().task_turn_source(str(turn_id), workspace_id, (yield ReadMember(workspace_id)), task_id)
            segment_revision = (yield ResolveSegmentRevision(preview, task_id=task_id, input_id=origin['input_id'], actor=actor, workspace_id=workspace_id))
            reply = segment_revision_message(segment_revision)
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') == 'timeline_restore_request':
            from app.assistant.result_projection import timeline_restore_message
            actor = (yield RequireActor(workspace_id))
            timeline_restore = (yield ResolveTimelineRestore(preview, task_id=task_id, actor=actor, workspace_id=workspace_id))
            reply = timeline_restore_message(timeline_restore)
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') in {'storyboard_regeneration_receipt', 'storyboard_regeneration_unknown', 'storyboard_regeneration_rejected'}:
            from app.assistant.result_projection import storyboard_regeneration_message
            storyboard_regeneration = (yield ResolveStoryboard(task_id, turn_id, preview))
            reply = storyboard_regeneration_message((yield SerializeView(storyboard_regeneration, 'json')))
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') in {'media_script_tool_result', 'media_script_tool_status'}:
            script_tool, reply = (yield ResolveScriptTool(task_id, turn_id, preview))
            if preview.get('related_media_job') is not None:
                media_job = (yield RelatedMedia(task_id, turn_id, str(payload.conversation_id), preview['related_media_job']))
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') == 'edit_applied':
            edit_request = (yield ReadAppliedEdit(task_id, turn_id, preview))
            timeline_action = 'apply'
            edit_preview = None
            awaiting_device_for_edit = preview.get('awaiting_device_for_edit') is True
            # The projection already distinguishes a committed edit from a
            # failed subsequent render. Do not erase that outcome here.
            reply = reply.strip() or '修改已保存，可撤销；本次尚未重新生成视频。'
        elif isinstance(preview, dict) and preview.get('kind') == 'edit_request_status':
            edit_request = (yield ResolveEditRequest(task_id, turn_id, preview))
            if preview.get('related_media_job') is not None:
                media_job = (yield RelatedMedia(task_id, turn_id, str(payload.conversation_id), preview['related_media_job']))
            edit_preview = None
            detail = (edit_request.result or {}).get('detail')
            media_authorization_refused = edit_request.phase == 'apply' and is_media_edit_refusal(detail)
            refused_observation = edit_request.phase == 'observation' and (edit_request.status in {'rejected', 'not_submitted'}
                or edit_request.result_status_code is not None and edit_request.result_status_code >= 400)
            if media_authorization_refused:
                reply = (yield SafeText(MEDIA_EDIT_REFUSED, workspace_id))
            elif refused_observation:
                if not (media_job is not None and media_job.result_kind == 'observation' and media_job.status == 'succeeded'):
                    detail = (edit_request.result or {}).get('detail') or (preview.get('failure') or {}).get('reason')
                    reply = (yield SafeText('本次输出观察请求被拒绝：' + str(detail or '请查看原请求的具体原因。'), workspace_id))
                # Otherwise keep the analysis and definite refusal. RelatedMedia
                # has just verified ownership and re-read the current Job state.
            else:
                reply = '原编辑请求定位已保存；尚未确认修改完成。' if edit_request.status == 'unknown' else '原编辑请求已回读，请查看实际状态；没有重复提交。'
        elif isinstance(preview, dict) and preview.get('kind') == 'media_job':
            try:
                selected = (yield SelectMediaFinish(turn_id, preview.get('media_job')))
            except MediaResultRejected as exc:
                raise TurnRejected(exc.status_code, exc.detail) from exc
            if selected.completed_slot is not None:
                slot = selected.completed_slot
                task, _member_id = (yield AccessTask(task_id, write=True))
                media_job = (yield ValidateMedia((yield CompletedMedia(task, turn_id, slot, contract=slot['requested_output'], input_refs=slot['input_refs']))))
            else:
                media_job = (yield ValidateMedia((yield ReadMedia(task_id, selected.job_id))))
            if media_job.result_kind == 'observation' and not (
                    preview.get('observation_review') is True and media_job.status == 'succeeded'):
                from app.assistant.projection import media_processing_state_message
                reply = media_processing_state_message(media_job.model_dump(mode='json'))
            edit_preview = None
        elif isinstance(preview, dict) and 'script_id' in preview and ('proposal' not in preview):
            script_id = preview.get('script_id') if isinstance(preview, dict) else None
            if not isinstance(script_id, str):
                raise TurnRejected(status_code=502, detail='对话没有返回可核实的文案草稿。')
            try:
                candidate = (yield ReadScript(workspace_id, script_id))
            except KeyError as exc:
                raise TurnRejected(status_code=502, detail='对话返回的文案草稿不存在。') from exc
            adopted = candidate.selection_status == 'confirmed' and candidate.adoption and ((yield ReadTaskRecord(workspace_id, task_id)).confirmed_script_id == candidate.id)
            if candidate.task_id != task_id or (candidate.selection_status != 'draft' and (not adopted)):
                raise TurnRejected(status_code=502, detail='对话返回的文案草稿不属于当前任务。')
            script_draft = (yield ValidateScript(asdict(candidate)))
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') == 'topic_generation':
            try:
                topics = (yield ValidateTopics(preview.get('topics')))
            except ValidationError as exc:
                raise TurnRejected(status_code=502, detail='对话没有返回可核实的选题候选。') from exc
            if topics.task.id != task_id:
                raise TurnRejected(status_code=502, detail='对话生成的选题不属于当前任务。')
            topic_candidates = topics
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') == 'execution_result':
            status = preview.get('status')
            if not isinstance(status, dict) or status.get('task_id') != task_id or (not isinstance(status.get('job'), dict)):
                raise TurnRejected(status_code=502, detail='没有返回可核验的原制作作业')
            try:
                execution_status = (yield ReadBoundExecution(task_id, status['job']['id']))
                if preview.get('input_id') and execution_status['job']['status'] in {'queued', 'running'}:
                    execution_status = (yield BindObservation(task_id, turn_id, preview, execution_status))
            except TurnRejected as exc:
                if edit_request is None:
                    raise
                execution_status = None
                reply = '修改已保存，可撤销；原制作作业回读未通过核验。' + (yield SafeText(str(exc.detail), workspace_id))
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') == 'execution_action':
            action = preview.get('action')
            status = preview.get('status')
            if action not in {'start', 'resume', 'cancel'} or not isinstance(status, dict) or status.get('task_id') != task_id:
                raise TurnRejected(status_code=502, detail='对话没有返回可核实的制作作业状态。')
            execution_action = action
            try:
                execution_status = (yield ReadBoundExecution(task_id, status['job']['id'])) if action == 'cancel' else (yield BindExecution(task_id, turn_id, status))
            except TurnRejected as exc:
                if edit_request is None:
                    raise
                execution_action, execution_status = (None, None)
                reply = '修改已保存，可撤销；后续制作回执未通过核验。' + (yield SafeText(str(exc.detail), workspace_id))
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') == 'edit_control':
            action = preview.get('action')
            if action not in {'undo', 'redo', 'reject'} or preview.get('task_id') != task_id:
                raise TurnRejected(status_code=502, detail='没有返回可核验的当前编辑控制结果。')
            timeline_action = action
            edit_preview = None
        elif isinstance(preview, dict) and preview.get('kind') == 'semantic_trim_without_proposal':
            semantic_trim_without_proposal = True
            edit_preview = None
        elif preview is not None:
            edit_preview = (yield ValidateEditPreview(preview))
            if edit_preview.proposal.task_id != task_id or edit_preview.proposal.workspace_id != workspace_id:
                raise TurnRejected(status_code=502, detail='对话工具返回了不属于当前任务的编辑提案。')
            try:
                actual_proposal = (yield ReadEditProposal(workspace_id, edit_preview.proposal.id))
                actual_intent = (yield ReadEditIntent(workspace_id, actual_proposal.intent_id))
            except KeyError as exc:
                raise TurnRejected(status_code=502, detail='工具提案没有真实持久结果') from exc
            if actual_proposal.task_id != task_id:
                raise TurnRejected(status_code=502, detail='工具提案不属于当前任务')
            edit_preview = (yield RenderEditPreview(actual_intent, actual_proposal))
        else:
            edit_preview = None
        edit_readiness = None
        saved_with_authorization_block = False
        if edit_request is not None and isinstance(edit_request.result, dict):
            from app.assistant.result_projection import execution_readiness_message
            edit_readiness = edit_request.result.get('execution_readiness')
            readiness_message = execution_readiness_message(edit_readiness)
            if awaiting_device_for_edit and isinstance(edit_readiness, dict):
                saved_with_authorization_block = (
                    edit_readiness.get('status') == 'not_ready' and edit_readiness.get('reason_code') in {
                        'task_authorization_revoked', 'task_authorization_expired', 'task_authorization_outside_scope',
                    }
                )
                if saved_with_authorization_block:
                    reply = '修改已保存，可以撤销。本次制作尚未开始。'
            # The save-time snapshot is older than the verified device refusal.
            # Keep definite permission problems, while dropping inconclusive history.
            historical_readiness = awaiting_device_for_edit and isinstance(edit_readiness, dict) and (
                edit_readiness.get('status') == 'authorization_ready'
                or (edit_readiness.get('status'), edit_readiness.get('reason_code')) == (
                    'not_ready', 'task_authorization_unverified'))
            if readiness_message and not historical_readiness and not reply.endswith(readiness_message):
                reply += ' ' + readiness_message
        completed_local_edit = None
        if edit_request is not None and not any((media_job, edit_preview, execution_status, script_draft,
                timeline_restore, quality_continuation, script_window_request, segment_revision,
                storyboard_regeneration, script_tool, topic_candidates)):
            if not awaiting_device_for_edit:
                completed_local_edit = self._conversations_for().completed_local_edit(turn_id, edit_request.model_dump(mode='json'))
            if completed_local_edit is not None:
                reply = (yield SafeText(completed_local_edit['summary'], workspace_id))
        if local and local.proposal_only:
            if (not edit_preview or edit_preview.proposal.operation.operation_type != local.action['operation_type']
                    or edit_preview.proposal.status != 'proposed'):
                raise TurnRejected(409, '请核对当前作品中的提案。')
        elif local and not local.unchanged and not completed_local_edit:
            raise TurnRejected(409, '暂时无法核实修改结果，请先核对作品中的最新版本。')
        reference_outcome = None
        rejected_preview = (edit_request is not None and edit_request.phase == 'preview'
                            and edit_request.status in {'rejected', 'not_submitted'} and media_job is None)
        if referenced_shot and (preview is None or rejected_preview):
            saved = self._conversations_for().get_turn(turn_id) or {}
            events = saved.get('events', [])
            trace = (runtime_receipt or {}).get('trace_events', [])
            reference_outcome = reference_candidate_outcome(events, trace, rejected_preview=rejected_preview)
            if (rejected_preview and not latest_consumed_input(events)
                    and any(event.get('type') == 'agent_settled' for event in trace)):
                # Keep the original answer separate from the verified refusal,
                # which the user can read in the edit receipt.
                original = (yield SafeText(public_assistant_text(saved.get('assistant_text')), workspace_id))
                if original:
                    reply = original
        if settings is None and not local:
            # Standalone receipt finalization may only carry the conversation and draft version.
            settings = yield ReadSettings(workspace_id, getattr(payload, 'llm_connection', None))
        response = (yield BuildTaskResponse({'quality_continuation': quality_continuation, 'script_window_request': script_window_request, 'storyboard_regeneration': storyboard_regeneration, 'segment_revision': segment_revision, 'timeline_restore': timeline_restore, 'script_tool': script_tool, 'edit_request': edit_request, 'reply': reply, 'provider': 'local' if local else settings.effective_llm_provider, 'model': '本地编辑' if local else settings.effective_llm_model, 'edit_preview': edit_preview, 'script_draft': script_draft, 'execution_action': execution_action, 'execution_status': execution_status, 'topic_candidates': topic_candidates, 'timeline_action': timeline_action, 'media_job': media_job, 'turn_id': turn_id, 'draft_version': payload.expected_draft_version + 1}))
        yield ForgetControl(turn_id)
        result = {'kind': 'task_turn', 'goal_business_actions': self.action_proofs(workspace_id, task_id, turn_id, media_job=media_job, edit_preview=edit_preview, edit_request=edit_request, execution_status=execution_status), 'edit_preview': bool(edit_preview), 'script_draft': script_draft.id if script_draft else None, 'execution_action': execution_action, 'execution_status': execution_status.get('job', {}).get('status') if isinstance(execution_status, dict) and isinstance(execution_status.get('job'), dict) else None, 'topic_candidates': bool(topic_candidates), 'timeline_action': timeline_action, 'storyboard_regeneration': (yield SerializeView(storyboard_regeneration, 'json')) if storyboard_regeneration else None, 'response': (yield SerializeView(response, 'json'))}
        if local and local.unchanged:
            result['local_unchanged'] = {'timeline_version_id': payload.expected_timeline_version_id, 'target': local.target}
        if completed_local_edit is not None:
            result['completed_local_edit'] = completed_local_edit
        if awaiting_device_for_edit and edit_request.status == 'recorded':
            result['reported_edit_request_id'] = str(edit_request.request_id)
            if not saved_with_authorization_block:
                result['awaiting_device_for_edit'] = edit_request.result['operation']['result_version_id']
        if reference_outcome is not None:
            result['reference_edit_outcome'] = reference_outcome
        if reply_only and reply.strip() and not result['goal_business_actions']:
            result['reply_only'] = True
        if semantic_trim_without_proposal:
            result['semantic_trim_without_proposal'] = True
        result.update(runtime_receipt_fields(runtime_receipt))
        self._conversations_for().finish_turn(turn_id, 'completed', reply, result)
        # A complete local command was proved against the saved version above.
        # Never reinterpret it as an open goal if the head advances after finish_turn.
        if local or media_authorization_refused or saved_with_authorization_block or semantic_trim_without_proposal:
            return response
        registered_goal = (yield RegisterGoal(turn_id))
        if registered_goal is not None:
            try:
                yield BindGoalScope(registered_goal)
            except TaskAuthorizationDenied:
                # The saved edit remains valid even though its continuation
                # could not obtain the original production scope.
                if timeline_action != 'apply' or not edit_readiness or edit_readiness.get('status') != 'not_ready':
                    raise
                if awaiting_device_for_edit and edit_readiness.get('reason_code') == 'task_authorization_unverified':
                    scope_reply = '修改已保存，可以撤销。本次制作尚未开始。继续制作前，请先核对作品权限。'
                    if self._conversations_for().record_edit_goal_scope_denial(turn_id, expected_goal=registered_goal,
                            expected_reply=reply, reply=scope_reply):
                        return response.model_copy(update={'reply': scope_reply})
                return response
        yield WakeContinuations()
        return response

    def action_proofs(self, workspace_id, task_id, turn_id, *, media_job, edit_preview, edit_request, execution_status):
        proofs = []

        def append(kind, identity, source):
            if source.get('assistant_turn_id') == turn_id:
                proofs.append({'kind': kind, 'id': identity, **({'input_id': source['input_id']} if source.get('input_id') else {})})
        if media_job:
            start = self._read_event(workspace_id, f'event_{media_job.job_id}_start').payload
            append('media_job', media_job.job_id, start['arguments'].get('_typed_source', {}))
        if edit_preview:
            intent = self._read_intent(workspace_id, edit_preview.proposal.intent_id)
            append('edit_preview', edit_preview.proposal.id, intent.constraints.get('request_source', {}))
        if edit_request or execution_status:
            for event in self._list_events(workspace_id, task_id):
                if edit_request and event.event_type == 'assistant_edit_request_located' and (event.payload['locator']['request_id'] == str(edit_request.request_id)):
                    append('edit_request', str(edit_request.request_id), event.payload['source'])
                if execution_status and event.event_type == 'assistant_execution_located' and (event.job_id == execution_status['job']['id']):
                    append('execution_status', event.job_id, event.payload['source'])
        return proofs

    def record_window_event(self, event, *, workspace_id, member_id, task_id, turn_id):
        if event.get('type') != 'tool_end' or not isinstance(event.get('script_window_request'), dict):
            return False
        window = event['script_window_request']
        if event.get('invocation_input_id') != (window.get('input_id') or turn_id):
            return False
        from app.assistant.script_window_persistence import record_script_window_receipt
        case = self._window_case_for(workspace_id, member_id)
        return record_script_window_receipt(conversations=self._conversations_for(), turn_id=turn_id, workspace_id=workspace_id, member_id=member_id, task_id=task_id, value=window, read_original=lambda request_id, operation, script_id: case.window_request_result(workspace_id, task_id, request_id, member_id=member_id, operation=operation, script_id=script_id))
