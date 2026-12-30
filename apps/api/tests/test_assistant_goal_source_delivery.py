"""Source delivery guards using committed adoption and input receipts without rendering."""
from dataclasses import replace
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.assistant.adopted_source_delivery import adopted_source_delivery_action, continue_adopted_source
from app.assistant.failures import AssistantUnavailable
from app.assistant_goal_continuation import GoalContinuationService, GoalResultProjection
from app.conversation_repository import ConversationRepository
from app.creation.contracts import ArtifactRecord, JobRun, TimelineVersion
from app.quality_inspection import QualityCheckRepository
from app.schemas import CreationTaskAssistantTurnResponse
from test_source_task_goal_continuation import bind, complete, goal_case, register, source_case  # noqa: F401


def _bound_source(case):
    complete(case)
    root_id, = register(case)
    root = case.conversations.get_turn(root_id)
    event, = root['events']
    goal = case.conversations.get_task_goal(root_id)
    return goal, event


def _append_input(case, *, target_turn_id=None):
    chat = case.conversations.get(case.chat['id'], 'local', case.actor.member_id)
    draft = case.conversations.save_draft(chat['id'], 'local', case.actor.member_id,
        '先保留作品，等我补充要求再出片。', chat['draft_version'])
    item, created = case.conversations.enqueue_input(chat['id'], 'local', case.actor.member_id,
        target_turn_id=target_turn_id or case.turn['id'], client_request_id=str(uuid4()), message=draft['draft_text'],
        mode='steer', expected_draft_version=draft['draft_version'], expected_reference_version=0,
        request_context=case.home_context)
    assert created and item['status'] == 'accepted'
    return item['input_id']


@pytest.mark.parametrize('goal_case', [('保留原声，直接出片。', 'render_adopted')], indirect=True)
@pytest.mark.parametrize('at_commit', [False, True])
def test_source_delivery_does_not_commit_after_a_same_turn_append_is_accepted(goal_case, at_commit):  # noqa: F811 (shared pytest fixture)
    case = goal_case
    pending = None if at_commit else _append_input(case)
    goal, event = _bound_source(case)
    submitted, appended = [], []

    def submit(_operation, arguments, _actor, _task, _goal, _origin, guard):
        if at_commit and not appended:
            candidate, = case.conversations.goal_event_candidates()
            claimed = case.conversations.claim_goal_event(candidate, goal['target_snapshot'], max_rounds=1)
            assert claimed is not None and 'turn_id' in claimed
            assert case.conversations.get_turn(claimed['turn_id'])['status'] == 'running'
            appended.append(_append_input(case, target_turn_id=claimed['turn_id']))
        with case.repo._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            guard(conn)
        submitted.append(arguments['payload']['input_digest'])
        return {'job': {'id': 'original', 'status': 'queued'}, 'task_id': case.task.id}

    def check(*args, **kwargs):
        return case.actor, case.task, goal, {}, {}

    business = SimpleNamespace(production=case.repo, conversations=case.conversations, check=check,
        read_execution=lambda *args: {'job': None}, execute_creation=submit,
        execution=SimpleNamespace(execution=SimpleNamespace(latest=lambda *args: None),
            preview=lambda *args, **kwargs: {'requirements': {'can_continue': True},
                'script_id': None, 'input_digest': 'original-input'}))
    if pending is not None:
        appended.append(pending)

    with pytest.raises(AssistantUnavailable, match='补充要求'):
        continue_adopted_source(business, {'turn_id': goal['current_turn_id']}, event, Event())
    assert not submitted
    assert case.conversations.list_inputs(case.chat['id'], 'local', case.actor.member_id)[0]['status'] == 'accepted'

    case.conversations.transition_input(case.chat['id'], 'local', case.actor.member_id, appended[0], 'withdrawn')
    reply, preview = continue_adopted_source(business, {'turn_id': goal['current_turn_id']}, event, Event())
    assert '提交制作' in reply and preview is None
    assert submitted == ['original-input']


@pytest.mark.parametrize('goal_case', [('保留原声，直接出片。', 'render_adopted')], indirect=True)
@pytest.mark.parametrize('drift', ['none', 'job', 'version', 'head', 'reretry'])
def test_source_delivery_only_reports_the_current_bound_terminal_output(goal_case, drift):  # noqa: F811 (shared pytest fixture)
    case = goal_case
    goal, adoption = _bound_source(case)
    base = adoption['base_version_id']
    final = 'delivery-version'
    event = {'phase': 'execution', 'status': 'succeeded', 'task_id': case.task.id, 'job_id': 'original',
             'base_version_id': base, 'result_version_id': final}
    task = replace(case.task, current_timeline_version_id=final)
    execution = {'task_id': task.id, 'job': {'id': 'original', 'status': 'succeeded'}, 'video_ready': True,
        'output_version': {'job_id': 'original', 'base_version': {'timeline_version_id': base},
            'result_version': {'timeline_version_id': final}}}

    def check(*args, **kwargs):
        return case.actor, task, goal, {}, {}

    def read(*args, job_id):
        nonlocal task
        assert job_id == event['job_id']
        if drift == 'head':
            task = replace(task, current_timeline_version_id='edited-during-read')
        return execution

    if drift == 'job':
        execution['job']['id'] = 'different-job'
    if drift == 'version':
        execution['output_version']['result_version']['timeline_version_id'] = 'new-delivery'
    if drift == 'reretry':
        execution['job']['status'] = 'queued'
    business = SimpleNamespace(production=case.repo, conversations=case.conversations, check=check, read_execution=read)
    if drift != 'none':
        with pytest.raises(AssistantUnavailable, match='原制作结果'):
            continue_adopted_source(business, {'turn_id': goal['current_turn_id']}, event, Event())
        return
    reply, preview = continue_adopted_source(business, {'turn_id': goal['current_turn_id']}, event, Event())
    assert '成片已生成' in reply
    assert preview == {'kind': 'adopted_source_delivery', 'job_id': event['job_id']}


@pytest.mark.parametrize('goal_case', [('只保存这份选段。', 'save_only')], indirect=True)
def test_source_save_only_requires_the_adopted_version_and_target(goal_case):  # noqa: F811 (shared pytest fixture)
    case = goal_case
    goal, event = _bound_source(case)
    bind(case, [goal['original_turn_id']])
    candidate, = case.conversations.goal_event_candidates()
    assert adopted_source_delivery_action(case.repo, case.conversations, goal, event) == 'save_only'
    assert adopted_source_delivery_action(case.repo, case.conversations, goal,
        {**event, 'result_version_id': 'later-version'}) is None
    assert adopted_source_delivery_action(case.repo, case.conversations, goal,
        {**event, 'task_id': 'different-task'}) is None
    assert adopted_source_delivery_action(case.repo, case.conversations, goal,
        {**event, 'request_id': 'different-request'}) is None
    original = case.repo.timeline_records.get_timeline_version('local', event['result_version_id'])
    case.repo.timeline_records.create_timeline_version(TimelineVersion('later-version', 'local', case.task.id,
        original.id, original.sequence + 1, original.snapshot, None))
    assert adopted_source_delivery_action(case.repo, case.conversations, goal, event) is None
    assert case.conversations.claim_goal_event(candidate, goal['target_snapshot'], max_rounds=1) is None
    assert case.conversations.get_task_goal(goal['original_turn_id'])['status'] == 'invalidated'


def _service(case, verify):
    def forbidden(*args):
        pytest.fail('a bounded source delivery must not dispatch a new continuation')
    return GoalContinuationService(case.conversations, verify_current_goal=verify, run_goal_turn=forbidden)


@pytest.mark.parametrize('goal_case', [('只保存这份选段。', 'save_only')], indirect=True)
def test_save_only_waits_for_append_then_reuses_original_event_after_withdrawal(goal_case):  # noqa: F811 (shared pytest fixture)
    case = goal_case
    pending = _append_input(case)
    goal, event = _bound_source(case)
    root_id = goal['original_turn_id']
    bind(case, [root_id])
    candidate, = case.conversations.goal_event_candidates()
    assert case.conversations.claim_goal_event(candidate, goal['target_snapshot'], max_rounds=1) is None
    wait = case.conversations.get_turn(root_id)
    assert wait['result']['goal_continuation']['waiting_reason'] == 'await_source_delivery_input'
    assert event['event_id'] not in wait['result']['goal_continuation']['handled_event_ids']

    case.conversations = ConversationRepository(case.repo.database_path,
        task_goal_input_authorized=case.authorizations.adopted_goal_input_valid)
    service = _service(case, lambda goal, event: {'status': 'ready', 'task_version': goal['target_snapshot']})
    assert service.reconcile() == 0
    assert case.conversations.get_turn(root_id)['updated_at'] == wait['updated_at']
    case.conversations.transition_input(case.chat['id'], 'local', case.actor.member_id, pending, 'withdrawn')
    assert service.reconcile() == 1 and service.reconcile() == 0
    root = case.conversations.get_turn(root_id)
    final = root['result']['goal_continuation']
    assert final['handled_event_ids'] == [event['event_id']] and final['unfinished_steps'] == []
    assert final['round_count'] == 0 and root['assistant_text'] == wait['assistant_text']
    assert '选段已采用' in case.conversations.get_turn(final['current_turn_id'])['assistant_text']


def _recorded_delivery(case, goal, adoption):
    repo, conversations = case.repo, case.conversations
    workspace, task_id = case.task.workspace_id, case.task.id
    case.repo.job_records.create_job_run(JobRun('original', workspace, task_id,
        'creation_task_execution', 'execution-key', 'execution-input'))
    artifact = repo.execution_records.create_artifact_record(ArtifactRecord('recorded-output', workspace, task_id,
        'rendered_video', 'artifacts/delivery.mp4', 'a' * 64, 150, 'original', []))
    repo.job_records.claim_job_run(workspace, 'original')
    job = repo.job_records.finish_job_run(workspace, 'original', status='succeeded', output_refs=[artifact.logical_ref])
    base = repo.timeline_records.get_timeline_version(workspace, adoption['base_version_id'])
    version = repo.timeline_records.create_timeline_version(TimelineVersion('delivered', workspace, task_id, base.id,
        base.sequence + 1, {'montage': {'output_path': artifact.logical_ref}, 'output_refs': [artifact.logical_ref]}, None))
    execution = {'task_id': task_id, 'job': {'id': job.id, 'status': job.status, 'input_digest': job.input_digest},
        'video_ready': True, 'output_version': {'job_id': job.id, 'base_version': {'timeline_version_id': base.id},
            'result_version': {'timeline_version_id': version.id}}}
    terminal = {'type': 'business_result', 'event_id': 'last-render', 'phase': 'execution', 'task_id': task_id,
        'status': 'succeeded', 'job_id': job.id, 'base_version_id': base.id, 'result_version_id': version.id, 'video_ready': True}
    root_id = goal['original_turn_id']
    assert conversations.update_goal_checkpoint(root_id, status='waiting_result', waiting_reason='read_original_request_result',
        event_id=adoption['event_id'])
    assert conversations.project_business_result(root_id, workspace, case.actor.member_id, terminal,
        response_patch={'execution_status': execution}, message='制作结果已核对。')
    return version, artifact, execution


def _queue_quality(case, store, version, artifact, *, interrupted=False):
    workspace, task_id = case.task.workspace_id, case.task.id
    check = store.begin(workspace, task_id, version, artifact.logical_ref, artifact.sha256)
    job = case.repo.job_records.create_job_run(JobRun(f'job_quality_{check}', workspace, task_id, 'quality_check',
        check, f'check-input:{check}'))
    if interrupted:
        case.repo.job_records.claim_job_run(workspace, job.id)
        case.repo.job_records.finish_job_run(workspace, job.id, status='interrupted', failure_reason='process_interrupted',
            impact='原成片和已有检查回执保留。', repair_action='执行条件恢复后回读原检查。')
    now = job.created_at.isoformat()
    with case.repo._connect() as conn:
        conn.execute("""INSERT INTO device_work_requests (id,workspace_id,member_id,owner_type,owner_id,input_digest,
            unit_key,source_refs_json,work_class,policy,first_ready_at_utc,state,wait_reason,resources_json,created_at,updated_at)
            VALUES (?,?,?,'quality_check',?,?,?,'[]','normal_make','asap',?,?,?,'{}',?,?)""",
            (check, workspace, case.actor.member_id, job.id, job.input_digest, 'quality:fixture', now,
                'blocked' if interrupted else 'waiting', 'worker_interrupted' if interrupted else None, now, now))
    return check


@pytest.mark.parametrize('goal_case', [('保留原声，直接出片。', 'render_adopted')], indirect=True)
@pytest.mark.parametrize('quality_state', ['checking', 'paused', 'missing', 'other-version'])
def test_render_waits_only_for_an_active_check_of_its_own_delivery(goal_case, quality_state):  # noqa: F811 (shared pytest fixture)
    case = goal_case
    goal, adoption = _bound_source(case)
    root_id = goal['original_turn_id']
    bind(case, [root_id])
    version, artifact, execution = _recorded_delivery(case, goal, adoption)
    source_turn = case.conversations.get_turn(root_id)
    store = QualityCheckRepository(case.repo.database_path)
    check = None
    if quality_state in {'checking', 'paused'}:
        check = _queue_quality(case, store, version.id, artifact, interrupted=quality_state == 'paused')
    elif quality_state == 'other-version':
        _queue_quality(case, store, 'other-version', artifact)

    task = replace(case.task, current_timeline_version_id=version.id)
    service = _service(case, lambda goal, event: GoalResultProjection.ready(task, version, case.actor,
        {'execution_status': execution}, False, [], [], None))
    if quality_state == 'checking':
        assert service.reconcile() == 0
        wait = case.conversations.get_turn(root_id)
        assert wait['result']['goal_continuation']['waiting_reason'] == 'await_source_delivery_quality'
        assert 'last-render' not in wait['result']['goal_continuation']['handled_event_ids']
        assert service.reconcile() == 0 and case.conversations.get_turn(root_id)['updated_at'] == wait['updated_at']

    def finish_check(check_id):
        store.finish(task.workspace_id, task.id, check_id, evidence={'status': 'clean',
            '_source_receipt': {'artifact_id': artifact.id, 'check_id': check_id}})

    if quality_state == 'checking':
        finish_check(check)
    assert service.reconcile() == 1 and service.reconcile() == 0
    delivered = case.conversations.get_task_goal(root_id)
    assert delivered['status'] == 'production_completed' and delivered['round_count'] == 0
    assert delivered['handled_event_ids'].count('last-render') == 1
    child_id = delivered['current_turn_id']
    before = case.conversations.get_turn(child_id)
    assert case.conversations.get_turn(root_id)['assistant_text'] == source_turn['assistant_text']
    expected = {'checking': '质检已通过', 'paused': '质检已暂停', 'missing': '暂时没有', 'other-version': '暂时没有'}
    assert expected[quality_state] in before['assistant_text']
    if quality_state != 'checking':
        finish_check(check or _queue_quality(case, store, version.id, artifact))
    _queue_quality(case, store, 'replacement-version', artifact)
    cold = ConversationRepository(case.repo.database_path)
    reread = cold.get_turn(child_id)
    response = CreationTaskAssistantTurnResponse.model_validate(reread['result']['response'])
    assert '质检已通过' in reread['assistant_text'] == response.reply
    assert (response.provider, response.model, response.draft_version) == ('local', '本机处理', None)
    with case.repo._connect() as conn:
        assert conn.execute('SELECT assistant_text FROM assistant_conversation_turns WHERE id=?',
            (child_id,)).fetchone()[0] == before['assistant_text']
