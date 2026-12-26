"""Real source adoption and conversation scope; no model or media execution."""
import copy
from dataclasses import asdict, replace
from datetime import datetime
import json
from threading import Event
from time import monotonic
from uuid import uuid4
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import app.main as main
from app.artifact_store import ArtifactStore
from app.assistant import home_plan_turn_use_case as home_plan
from app.assistant.adopted_source_delivery import adopted_source_delivery_action
from app.assistant.failures import AssistantUnavailable
from app.assistant.home_plan_http_adapter import HomePlanTurnHTTPAdapter
from app.assistant.source_task_binding import SourceTaskBinding
from app.assistant.task_business_adapter import TaskBusinessAdapter
from app.assistant.task_business_errors import TaskBusinessRejected
from app.assistant_goal_continuation import GoalContinuationService
from app.conversation_repository import ConversationRepository
from app.creation.clip_preview import ClipPreviewUseCase
from app.creation.editing.clips import ClipPreviewCommand, ClipPreviewConflict
from app.creation.editing.metadata_use_case import MetadataEditUseCase
from app.creation.task_authorization import TaskAuthorizationUseCase
from app.creation.source_task_use_case import EvidenceCut, EvidenceSourceTaskCommand, SourceTaskConflict
from app.creation_execution import CpuRenderLimits, CreationExecutionActor, cpu_render_facts
from app.knowledge_files import KnowledgeSection
from app.materials.contracts import MaterialSegment
from app.montage import creation_task_montage_plan_from_payload
from app.production import TimelineVersionConflict
from app.schemas import WorkspaceAssistantPlanTurnRequest
from app.source_repository import SourceRepository
from app.source_types import KnowledgeItem
from app.task_audio import TaskAudio
from test_source_revision_recovery import prepare_recovery
from test_source_task_edit_sources import montage, resolve, save, source_facts
from test_source_task_use_case import source_case as source_case  # noqa: F401


@pytest.fixture
def goal_case(source_case, request):  # noqa: F811 (shared metadata-only source fixture)
    case = source_case
    case.authorizations = TaskAuthorizationUseCase(case.repo, lambda identity: case.verify(
        CreationExecutionActor.from_event(identity['workspace_id'], identity)))
    case.conversations = ConversationRepository(case.repo.database_path,
        task_goal_input_authorized=case.authorizations.adopted_goal_input_valid)
    member = case.actor.member_id
    case.chat = case.conversations.create('local', member, 'home', 'home')
    case.message, delivery_intent = getattr(request, 'param', ('把当前选中的原视频保留原声，继续制作成片。', None))
    case.home_context = {'kind': 'home', 'target_snapshot': {'material_selection': {'asset_id': case.asset.id}}}
    draft = case.conversations.save_draft(case.chat['id'], 'local', member, case.message, 0)
    case.turn, _ = case.conversations.create_turn_idempotent(case.chat['id'], 'local', member,
        case.message, str(uuid4()), draft['draft_version'], request_context=case.home_context)
    case.command = replace(case.command, delivery_intent=delivery_intent)
    payload = json.loads(json.dumps(asdict(case.command), default=lambda value: value.isoformat()))
    if delivery_intent is None:
        del payload['delivery_intent']
    case.source, guard = SourceTaskBinding(case.conversations).prepare(
        case.turn['id'], None, case.actor, case.command.request_id, payload)
    case.receipt = case.use_case.create(case.command, case.actor, source=case.source, write_guard=guard)
    case.task = case.repo.task_records.get_creation_task('local', case.receipt['task_id'])
    case.plan = case.repo.plan_records.get_creation_plan('local', case.task.plan_id)
    case.event, = [event for event in case.repo.execution_records.list_task_events('local', case.task.id)
        if event.event_type == 'source_task_created']
    case.calls = []
    def run(claim, fresh):
        origin = case.conversations.task_turn_source(claim['turn_id'], 'local', member, case.task.id)
        case.calls.append((claim, origin))
        case.conversations.finish_turn(claim['turn_id'], 'completed', '本测试只核接续边界，没有运行模型或制作。')
    case.service = GoalContinuationService(case.conversations, verify_current_goal=lambda goal, event: {
        'status': 'ready', 'task_version': goal['target_snapshot']}, run_goal_turn=run)
    return case


def complete(case):
    case.conversations.finish_turn(case.turn['id'], 'completed', '原片任务已保存。',
        result={'kind': 'source_task', 'receipt': case.receipt})


def test_fixed_source_windows_commit_in_reference_order_and_replay(goal_case):
    case = goal_case
    member = case.actor.member_id
    chat = case.conversations.create('local', member, 'home', 'source-windows')
    message = '将我选中的两个区间按引用顺序接起来并保留原声。'
    selection = {'scope': 'asset', 'asset_id': case.asset.id,
        'expected_updated_at': case.asset.updated_at.isoformat()}
    ranges = [(4250, 6000), (500, 1250)]
    refs = [{'kind': 'material', 'selection': selection, 'source_window': {
        'start_ms': left, 'end_ms': right, 'preserve_audio': True}} for left, right in ranges]
    draft = case.conversations.save_draft(chat['id'], 'local', member, message, 0)
    turn, _ = case.conversations.create_turn_idempotent(chat['id'], 'local', member, message, str(uuid4()),
        draft['draft_version'], request_context={'kind': 'home', 'target_snapshot': {'selected_references': refs}})
    command = replace(case.command, request_id=str(uuid4()), source_start_seconds=.5, source_end_seconds=6)
    body = json.loads(json.dumps(asdict(command), default=lambda value: value.isoformat()))
    source, guard = SourceTaskBinding(case.conversations).prepare(turn['id'], None, case.actor, command.request_id, body)
    with pytest.raises(SourceTaskConflict, match='区间'):
        case.use_case.create(replace(command, source_start_seconds=0), case.actor, source=source, write_guard=guard)
    receipt = case.use_case.create(command, case.actor, source=source, write_guard=guard)
    assert case.use_case.create(command, case.actor, source=source, write_guard=guard) == receipt
    assert case.use_case.read(command.request_id, case.actor) == receipt
    version = case.repo.timeline_records.get_timeline_version('local', receipt['timeline_version_id'])
    montage = version.snapshot['montage']
    assert montage['duration_seconds'] == 2.5
    assert [(item['source_start_seconds'], item['source_end_seconds'], item['timeline_start_seconds'])
        for item in montage['clips']] == [(4.25, 6, 0), (.5, 1.25, 1.75)]
    audio = montage['audio_timeline']['tracks'][0]['clips']
    assert [(item['source_start_ms'], item['source_end_ms'], item['timeline_start_ms'])
        for item in audio] == [(4250, 6000, 0), (500, 1250, 1750)]
    assert receipt['source_media']['source_windows'] == [{'start_ms': left, 'end_ms': right} for left, right in ranges]
    edit_bounds = [case.repo.clip_sources.resolve('local', receipt['task_id'], clip, {}, user_id=member,
        local_diagnostic=False) for clip in creation_task_montage_plan_from_payload(montage).clips]
    assert [(item.start_seconds, item.end_seconds) for item in edit_bounds] == [(4.25, 6), (.5, 1.25)]


@pytest.mark.parametrize("phone", [False, True])
def test_evidence_cuts_publish_one_ordered_task_and_seal_every_source(goal_case, phone):
    case = goal_case
    member = case.actor.member_id
    second_path = case.path.with_name('second.mp4')
    second_path.write_bytes(b'declared second metadata fixture')
    assets = [case.repo._save_asset(replace(case.asset,
        id=key, file_name=path.name, path=str(path), size_bytes=path.stat().st_size,
        modified_at=datetime.fromtimestamp(path.stat().st_mtime, case.asset.modified_at.tzinfo),
        segments=[MaterialSegment(f'{key}-segment', key, 1., 7.,
                                 description=description, version=3, analysis_version='recorded')]))
        for key, path, description in [(case.asset.id, case.path, '设备铭牌'),
                                      ('second', second_path, '实地操作')]]
    with case.repo._connect() as conn:
        for asset in assets:
            case.repo._claim_workspace_media_reference(conn, workspace_id='local',
                reference=case.repo.workspace_media_reference_for_asset('local', asset.id, connection=conn))
    chat = case.conversations.create('local', member, 'home', 'evidence-cuts')
    message = '找有来源的设备铭牌与实际操作镜头，剪成一条视频。'
    draft = case.conversations.save_draft(chat['id'], 'local', member, message, 0)
    context = {'kind': 'home', 'target_snapshot': {}}
    if phone:
        context.update(companion_device_id='phone', transfer_request_ids=[str(uuid4()), str(uuid4())],
                       transfer_revisions={asset.id: case.repo.material_source_files.material_copy_revision(path.stat())
                                           for asset, path in zip(assets, [case.path, second_path], strict=True)})
        context['target_snapshot']['selected_references'] = [
            {'kind': 'material', 'selection': {'scope': 'asset', 'asset_id': asset.id,
                                               'expected_updated_at': asset.updated_at.isoformat()}}
            for asset in reversed(assets)]
    turn, _ = case.conversations.create_turn_idempotent(chat['id'], 'local', member, message, str(uuid4()),
        draft['draft_version'], request_context=context)
    cuts = tuple(EvidenceCut(asset.id, asset.updated_at, asset.segments[0].id, 3, left, right, sound, reason)
                 for asset, left, right, sound, reason in [
                     (assets[1], 3000, 5500, False, '实地操作展示业务过程'),
                     (assets[0], 1500, 4000, True, '设备铭牌核对型号')])
    command = EvidenceSourceTaskCommand(str(uuid4()), '证据首版', '16:9', cuts, duration_range_seconds=(4, 6))
    body = json.loads(json.dumps(asdict(command), default=lambda timestamp: timestamp.isoformat()))
    if phone:
        first, second = body['cuts']
        for changed in (first, {'cuts': [second, first]}, {'cuts': [first, {**second, 'asset_id': 'foreign'}]},
                        {'cuts': [first, {**second, 'expected_asset_updated_at': '2020-01-01T00:00:00Z'}]}):
            with pytest.raises(SourceTaskConflict, match='手机选择顺序'):
                SourceTaskBinding(case.conversations).prepare(turn['id'], None, case.actor, command.request_id, changed)
    source, guard = SourceTaskBinding(case.conversations, read_asset=case.repo.get_asset).prepare(turn['id'], None, case.actor, command.request_id, body)
    with pytest.raises(SourceTaskConflict, match='原始委托'):
        case.use_case.create_evidence_cut(command, case.actor)
    with pytest.raises(SourceTaskConflict, match='修订'):
        case.use_case.create_evidence_cut(replace(command, cuts=(replace(cuts[0], segment_version=2), cuts[1])),
            case.actor, source=source, write_guard=guard)
    with pytest.raises(SourceTaskConflict, match='超出固定证据片段'):
        case.use_case.create_evidence_cut(replace(command, cuts=(replace(cuts[0], end_ms=8000, start_ms=5500), cuts[1])),
            case.actor, source=source, write_guard=guard)
    assert case.use_case.read(command.request_id, case.actor) is None
    with pytest.raises(ValueError, match="未满足交付约定"):
        replace(command, duration_range_seconds=(2, 4))
    receipt = case.use_case.create_evidence_cut(command, case.actor, source=source, write_guard=guard)
    assert case.use_case.create_evidence_cut(command, case.actor, source=source, write_guard=guard) == receipt
    assert case.use_case.read(command.request_id, case.actor) == receipt
    plan = case.repo.plan_records.get_creation_plan('local', receipt['plan_id'])
    assert plan.duration_mode == "approximate" and tuple(plan.duration_range_seconds) == (4, 6)
    saved = receipt['source_media']['selections']
    assert [(item['asset_id'], item['segment_version'], item['reason']) for item in saved] == [
        (cut.asset_id, 3, cut.reason) for cut in cuts]
    version = case.repo.timeline_records.get_timeline_version('local', receipt['timeline_version_id'])
    montage = version.snapshot['montage']
    assert [(item['asset_id'], item['source_start_seconds'], item['source_end_seconds'], item['timeline_start_seconds'])
        for item in montage['clips']] == [(assets[1].id, 3, 5.5, 0), (assets[0].id, 1.5, 4, 2.5)]
    audio, = montage['audio_timeline']['tracks'][0]['clips']
    assert (audio['source_ref'], audio['source_start_ms'], audio['timeline_start_ms']) == (case.reference, 1500, 2500)
    edited = case.repo.clip_sources.resolve('local', receipt['task_id'],
        creation_task_montage_plan_from_payload(montage).clips[0], {}, user_id=member, local_diagnostic=False)
    assert (edited.start_seconds, edited.end_seconds) == (3, 5.5)
    task = case.repo.task_records.get_creation_task('local', receipt['task_id'])
    plan = case.repo.plan_records.get_creation_plan('local', task.plan_id)
    event, = case.repo.execution_records.list_task_events('local', task.id)
    case.conversations.finish_turn(turn['id'], 'completed', '已采用两段原片。',
                                   result={'kind': 'source_task', 'receipt': receipt})
    assert case.service.register_source_task(turn['id'], 'local', member, event, task, plan)


def publish_repeated_evidence(case, ranges, tmp_path, monkeypatch, *, legacy):
    asset = case.repo._save_asset(replace(case.asset, segments=[MaterialSegment(
        'repeated-segment', case.asset.id, 1, 7, description='同段原片证据', version=3)]))
    cuts = tuple(EvidenceCut(asset.id, asset.updated_at, asset.segments[0].id, 3, start, end, keep_audio,
        f'采用镜头 {index}') for index, (start, end, keep_audio) in enumerate(ranges, 1))
    command = EvidenceSourceTaskCommand(str(uuid4()), '重复使用同段原片', '16:9', cuts)
    member = case.actor.member_id
    chat = case.conversations.create('local', member, 'home', 'overlapping-evidence')
    message = '从同一段素材选多个镜头。'
    draft = case.conversations.save_draft(chat['id'], 'local', member, message, 0)
    turn, _ = case.conversations.create_turn_idempotent(chat['id'], 'local', member, message, str(uuid4()),
        draft['draft_version'], request_context={'kind': 'home', 'target_snapshot': {}})
    body = json.loads(json.dumps(asdict(command), default=lambda timestamp: timestamp.isoformat()))
    source, guard = SourceTaskBinding(case.conversations).prepare(turn['id'], None, case.actor, command.request_id, body)
    with monkeypatch.context() as writer:
        if legacy:
            publish = case.use_case._publish

            def publish_without_identity(conn, plan, task, montage, version_id, **kwargs):
                for binding in plan.source_media['selections']:
                    del binding['source_adoption_id']
                for clip in montage.clips:
                    clip.source_adoption_id = None
                return publish(conn, plan, task, montage, version_id, **kwargs)

            writer.setattr(case.use_case, '_publish', publish_without_identity)
        case.receipt = case.use_case.create_evidence_cut(command, case.actor, source=source, write_guard=guard)
    assert case.use_case.create_evidence_cut(command, case.actor, source=source, write_guard=guard) == case.receipt
    case.task = case.repo.task_records.get_creation_task('local', case.receipt['task_id'])
    case.identity = {'member_id': member, 'local_diagnostic': False}
    store = ArtifactStore(tmp_path / 'outputs')
    case.editor = MetadataEditUseCase(case.repo, store, output_root=tmp_path / 'outputs',
        audio_service=TaskAudio(case.repo, store, tmp_path / 'temporary'))
    return case


def evidence_render_facts(case):
    task = case.repo.task_records.get_creation_task('local', case.task.id)
    plan = case.repo.plan_records.get_creation_plan('local', case.task.plan_id)
    with case.repo.execution_inputs.creation_execution_read() as conn:
        return cpu_render_facts(case.repo, conn, task, plan, CpuRenderLimits(1024 * 1024, 1, 30),
            actor=case.actor, audio_mix_facts=lambda *_args, **_kwargs: {'sources': [], 'resources': {}})


@pytest.mark.parametrize('legacy', [False, True])
def test_nested_evidence_cuts_keep_their_own_audio_and_trim_bounds(goal_case, tmp_path, monkeypatch, legacy):
    case = publish_repeated_evidence(goal_case, [(1000, 7000, True), (2000, 4000, False)],
        tmp_path, monkeypatch, legacy=legacy)
    initial = montage(case)
    audible, quiet = initial.clips
    outer, inner = (resolve(case, clip) for clip in (audible, quiet))
    assert (outer.start_seconds, outer.end_seconds, outer.is_speech) == (1, 7, True)
    assert (inner.start_seconds, inner.end_seconds, inner.is_speech) == (2, 4, False)
    assert outer.source_adoption_id != inner.source_adoption_id
    if not legacy:
        assert [audible.source_adoption_id, quiet.source_adoption_id] == [
            binding['source_adoption_id'] for binding in case.receipt['source_media']['selections']]
    original_track = initial.audio_timeline.tracks[0]
    retained, = original_track.clips
    assert (retained.source_start_ms, retained.source_end_ms, retained.timeline_start_ms) == (1000, 7000, 0)

    preview = ClipPreviewUseCase(case.repo, resolve_presenter_source=None, budget=None)

    def prepare_speed(clip, rate):
        return preview.prepare(case.actor, ClipPreviewCommand(case.task.id, case.task.current_timeline_version_id,
            'ChangeClipSpeed', [clip.id], {'playback_rate': rate}, '镜头变速'))

    assert prepare_speed(quiet, .5)[-1][0].source_end_seconds == 3
    with pytest.raises(ClipPreviewConflict, match='该镜头采用的证据区间'):
        prepare_speed(quiet, 1.5)
    with pytest.raises(ClipPreviewConflict, match='保留原声'):
        prepare_speed(audible, .5)
    with pytest.raises(ValueError, match='裁剪起点'):
        save(case, 'TrimClip', clip_id=quiet.id, source_start_seconds=1.5)
    saved = save(case, 'SplitClip', clip_id=quiet.id, split_time_seconds=7)
    version = case.repo.timeline_records.get_timeline_version('local', saved.operation.result_version_id)
    left, right = creation_task_montage_plan_from_payload(version.snapshot['montage']).clips[1:]
    assert [(part.source_start_seconds, part.source_end_seconds) for part in (left, right)] == [(2, 3), (3, 4)]
    assert left.source_adoption_id == right.source_adoption_id == inner.source_adoption_id
    with pytest.raises(ValueError, match='裁剪起点'):
        save(case, 'TrimClip', clip_id=right.id, source_start_seconds=3.25)
    save(case, 'TrimClip', clip_id=right.id, source_start_seconds=2.25)
    final = montage(case)
    assert final.clips[-1].source_adoption_id == inner.source_adoption_id
    assert not resolve(case, final.clips[-1]).is_speech and final.audio_timeline.tracks[0] == original_track
    windows = source_facts(case)[0]['adopted_windows']
    assert [(item['clip_id'], item['source_adoption_id'], item['preserve_audio']) for item in windows] == [
        (audible.id, outer.source_adoption_id, True), (left.id, inner.source_adoption_id, False),
        (right.id, inner.source_adoption_id, False)]
    assert evidence_render_facts(case)[1]['clip_count'] == 3


@pytest.mark.parametrize('legacy', [False, True])
def test_same_audio_overlap_requires_adoption_identity(goal_case, tmp_path, monkeypatch, legacy):
    case = publish_repeated_evidence(goal_case, [(1000, 7000, False), (1500, 2500, True), (4000, 7000, False)],
        tmp_path, monkeypatch, legacy=legacy)
    outer, _, inner = montage(case).clips
    unique = resolve(case, outer)
    if legacy:
        with pytest.raises(TimelineVersionConflict, match='无法唯一核实'):
            save(case, 'TrimClip', clip_id=inner.id, source_start_seconds=3)
        with pytest.raises(PermissionError, match='无法唯一核实'):
            evidence_render_facts(case)
    else:
        with pytest.raises(ValueError, match='裁剪起点'):
            save(case, 'TrimClip', clip_id=inner.id, source_start_seconds=3)

    saved = save(case, 'SplitClip', clip_id=outer.id, split_time_seconds=3)
    new_outer_end = saved.montage.clips[1]
    assert (new_outer_end.source_start_seconds, new_outer_end.source_end_seconds) == (4, 7)
    assert new_outer_end.source_adoption_id == unique.source_adoption_id
    assert resolve(case, new_outer_end) == unique
    if legacy:
        with pytest.raises(TimelineVersionConflict, match='无法唯一核实'):
            resolve(case, inner)
    else:
        assert resolve(case, inner).source_adoption_id != unique.source_adoption_id
        assert evidence_render_facts(case)[1]['clip_count'] == 4


def test_source_adoption_keeps_only_consumed_material_references(goal_case):
    case = goal_case
    materials = [{'kind': 'material', 'selection': {'scope': 'asset', 'asset_id': key,
        'expected_updated_at': case.asset.updated_at.isoformat()}} for key in [case.asset.id, 'referenced-b-roll']]
    case.home_context = {'kind': 'home', 'target_snapshot': {'selected_references': [*materials,
        {'kind': 'shot', 'task_id': 'another-task', 'object_id': 'other-clip', 'version': 'other-version'}]}}
    adopt_steered_source(case)
    case.conversations.finish_turn(case.turn['id'], 'failed')
    roots = register(case)
    assert register(case) == roots and len(roots) == 1
    goal = case.conversations.get_task_goal(roots[0])
    assert goal['target_snapshot']['selected_references'] == materials
    assert goal['request_context']['target_snapshot']['selected_references'] == materials
    case.authorizations.bind_business_context(case.task, case.actor, goal, memory={},
        references={'selected_references': goal['target_snapshot']['selected_references']})
    sealed = case.repo.execution_records.get_task_event('local', case.authorizations.business_context_id(goal)).payload
    assert sealed['selected_references'] == materials
    assert 'referenced-b-roll' not in case.authorizations.material_asset_ids('local', case.task.id)


def test_adopted_source_turn_reopens_only_the_consumed_manual_page(goal_case, monkeypatch):
    case = goal_case
    member_id = case.actor.member_id
    sources = SourceRepository(case.repo.database_path)
    for item_id in ('manual', 'other-manual'):
        sources.create_knowledge_item_owned(KnowledgeItem(id=item_id, workspace_id='local',
            content_type='file', title='固定版本说明书', body='测试说明书',
            file_reference='/internal/source.pdf', authorization='user-provided', ownership='user-owned',
            source_item_id=None, version='1', sections=(KnowledgeSection('第3页', '型号', 'ZX-410'),
                KnowledgeSection('第4页', '适用条件', '相似型号 ZX-401'))), verified_user_id=member_id)
    sources.edit_knowledge_item('local', 'manual', expected_version='1', title='新版说明书',
        body='新版本正文', verified_user_id=member_id)
    locator = {'knowledge_item_id': 'manual', 'version': '1', 'locator': '第3页'}
    reference = {'kind': 'knowledge', 'label': '说明书第3页', **locator}
    case.home_context = {'kind': 'home', 'knowledge_reference': locator,
        'target_snapshot': {'selected_references': [reference]}}
    adopt_steered_source(case)
    case.conversations.finish_turn(case.turn['id'], 'failed')
    roots = register(case)
    assert len(roots) == 1 and register(case) == roots
    goal = case.conversations.get_task_goal(roots[0])
    assert goal['request_context']['knowledge_reference'] == locator
    assert goal['target_snapshot']['selected_references'] == [reference]

    monkeypatch.setattr(main, 'production_repo', case.repo)
    monkeypatch.setattr(main, 'conversation_repo', case.conversations)
    monkeypatch.setattr(main, 'source_repository', sources)
    monkeypatch.setattr(main, '_task_authorizations_for_goal', lambda repository=None: case.authorizations)
    monkeypatch.setattr(main, '_require_permit_actor', lambda *_: case.actor)
    monkeypatch.setattr(main, 'current_workspace_id', lambda _: 'local')
    monkeypatch.setattr(main, '_content_identity_http_adapter', lambda: SimpleNamespace(
        reader=lambda *_: (member_id, False)))
    main._bind_goal_business_scope(None, goal)
    business = main._task_business()
    _, _, sealed = business.original(goal)
    assert sealed['selected_references'] == [reference]
    readiness = main._goal_readiness_use_case()
    task_version, _ = readiness.selection_context(goal, case.task, None, sealed, [])
    assert task_version == {'selected_references': [reference]}
    candidate, = case.conversations.goal_event_candidates()
    claim = case.conversations.claim_goal_event(candidate, {**goal['target_snapshot'], **task_version}, max_rounds=8)
    binding = {'workspace_id': 'local', 'member_id': member_id, 'task_id': case.task.id,
        'conversation_id': case.chat['id'], 'turn_id': claim['turn_id'], 'goal_revision': '0',
        'task_version': claim['request_context']['target_snapshot']}

    def call(args):
        return TaskBusinessAdapter(business)('read_selected_knowledge', args, call_id='read-manual',
            tool_call_id=None, source_binding=binding, cancel_event=Event(), deadline_monotonic=monotonic() + 2)

    result = call(locator)
    assert result['ok'], result
    assert result['value']['locator'] == '第3页' and result['value']['version'] == '1'
    assert result['value']['body'] is None
    assert result['value']['sections'] == [{'locator': '第3页', 'title': '型号', 'text': 'ZX-410'}]
    assert 'file_reference' not in result['value']
    for change in ({'version': '2'}, {'locator': None}, {'locator': '第4页'}, {'knowledge_item_id': 'other-manual'}):
        assert call({**locator, **change})['failure']['status_code'] == 404
    broad_read = TaskBusinessAdapter(business)('read_creation_candidate',
        {'domain': 'knowledge', 'object_id': 'manual', 'version': '1'},
        call_id='read-whole-manual', tool_call_id=None, source_binding=binding,
        cancel_event=Event(), deadline_monotonic=monotonic() + 2)
    assert not broad_read['ok']
    sources.set_knowledge_item_use_state('local', 'manual', 'excluded')
    assert call(locator)['failure']['status_code'] == 404


def register(case):
    return case.service.register_source_task(case.turn['id'], 'local', case.actor.member_id,
        case.event, case.task, case.plan)


def bind(case, roots):
    for root in roots:
        case.authorizations.bind_business_context(case.task, case.actor,
            case.conversations.get_task_goal(root), memory={})


def human(case, message, context=None):
    member = case.actor.member_id
    chat = case.conversations.get(case.chat['id'], 'local', member)
    draft = case.conversations.save_draft(chat['id'], 'local', member, message, chat['draft_version'])
    turn, _ = case.conversations.create_turn_idempotent(chat['id'], 'local', member, message,
        str(uuid4()), draft['draft_version'], request_context=context or {'kind': 'home'})
    return turn


def adopt_steered_source(case):
    """Adopt the actual latest consumed input, independent of the old Task."""
    member = case.actor.member_id
    chat = case.conversations.get(case.chat['id'], 'local', member)
    message = '改用当前原片的完整原声，继续制作。'
    draft = case.conversations.save_draft(chat['id'], 'local', member, message, chat['draft_version'])
    input_id = str(uuid4())
    case.conversations.enqueue_input(chat['id'], 'local', member, target_turn_id=case.turn['id'],
        client_request_id=input_id, message=message, mode='steer', expected_draft_version=draft['draft_version'],
        expected_reference_version=0, request_context=case.home_context)
    case.conversations.transition_input(chat['id'], 'local', member, input_id, 'consumed')
    command = replace(case.command, request_id=str(uuid4()))
    case.source, guard = SourceTaskBinding(case.conversations).prepare(case.turn['id'], input_id,
        case.actor, command.request_id, json.loads(json.dumps(asdict(command), default=lambda value: value.isoformat())))
    case.receipt = case.use_case.create(command, case.actor, source=case.source, write_guard=guard)
    case.task = case.repo.task_records.get_creation_task('local', case.receipt['task_id'])
    case.plan = case.repo.plan_records.get_creation_plan('local', case.task.plan_id)
    case.event, = [event for event in case.repo.execution_records.list_task_events('local', case.task.id)
        if event.event_type == 'source_task_created']
    return input_id


def failure_adapter(case, *, created=True):
    """Real home failure orchestration with a model-free failure boundary."""
    def forbidden(*args, **kwargs):
        pytest.fail('failed home must preserve its actual result, not generate another response')
    def model_failed(*args, **kwargs):
        raise AssistantUnavailable('model response lost after the source task committed')
    def reconcile(request, turn_id, creation_request):
        assert turn_id == case.turn['id'] and creation_request is None
        roots = register(case)
        bind(case, roots)  # The live HTTP actor still passes the real TaskAuth owner.
        case.recovered_roots = roots
    def replay(*args, **kwargs):
        raise HTTPException(503, 'original failed model response')
    admission = SimpleNamespace(begin=lambda *args, **kwargs: (case.turn['id'], created,
        case.conversations.get_turn(case.turn['id'])), frozen_references=lambda *args: [],
        input_delivery=lambda *args: None, replay=replay)
    case.recovered_roots = []
    case.home_failure = HomePlanTurnHTTPAdapter(
        creation_plan_preview_response_type_for=forbidden, creation_request_response_type_for=forbidden,
        http_exception_type_for=lambda: HTTPException, material_assistant_result_response_type_for=forbidden,
        workspace_assistant_plan_turn_response_type_for=lambda: SimpleNamespace,
        assistant_creation_request_for_turn_for=forbidden, assistant_knowledge_snapshot_for=forbidden,
        assistant_profile_snapshot_for=forbidden, assistant_stream_safe_text_for=lambda: lambda text, ws: text,
        assistant_text_without_credentials_for=forbidden,
        content_reader_for=lambda: lambda request, ws: (case.actor.member_id, False),
        creation_request_or_404_for=forbidden, creation_request_response_for=forbidden,
        home_plan_turn_use_case_for=lambda: lambda: home_plan.HomePlanTurnUseCase(
            case.conversations.get_turn, case.conversations.finish_turn, forbidden,
            case.conversations.fail_unadopted_source_turn),
        local_member_token_for=lambda: lambda request: None,
        register_adopted_creation_goals_for=lambda: reconcile,
        task_turn_http_adapter_for=lambda: lambda: admission,
        workspace_settings_for_for=lambda: lambda ws: SimpleNamespace(effective_llm_provider='fixture', effective_llm_model='no-model'),
        current_workspace_id_for=lambda: lambda request: 'local',
        forget_turn_control_for=lambda: lambda turn_id: None,
        home_plan_for=lambda: home_plan, run_plan_turn_for=lambda: model_failed)
    return case.home_failure


@pytest.mark.parametrize('steered', [False, True])
def test_source_committed_before_model_failure_registers_once_and_failed_replay_keeps_the_receipt(goal_case, steered):
    case = goal_case
    if steered:
        adopt_steered_source(case)
    payload = WorkspaceAssistantPlanTurnRequest(message=case.message, conversation_id=case.chat['id'],
        client_request_id=uuid4(), expected_draft_version=1)
    request = SimpleNamespace(headers={})
    with pytest.raises(HTTPException) as failure:
        failure_adapter(case).execute(request, payload, None)
    assert failure.value.status_code == 503
    roots = case.recovered_roots
    assert len(roots) == 1
    assert case.conversations.get_turn(case.turn['id'])['status'] == 'failed'
    with pytest.raises(HTTPException) as replay:
        failure_adapter(case, created=False).execute(request, payload, None)
    assert replay.value.status_code == 503 and case.recovered_roots == roots
    assert case.service.reconcile() == 1 and case.service.reconcile() == 0
    assert case.calls[0][0]['goal']['task_id'] == case.task.id


def test_hard_restart_preserves_committed_source_input_but_does_not_create_private_scope(goal_case):
    case = goal_case
    input_id = adopt_steered_source(case)
    assert case.conversations.fail_interrupted_turns() == 1
    original = case.conversations.get_turn(case.turn['id'])
    assert original['status'] == 'failed' and original['result']['reason'] == 'api_restarted'
    consumed, = [event for event in original['events'] if event.get('type') == 'assistant_input']
    assert consumed['input_id'] == input_id and consumed['status'] == 'consumed'
    assert consumed['business_effect'] == {'request_id': case.receipt['request_id'], 'status': 'created',
        'source_task_event_id': case.event.id}
    case.conversations = ConversationRepository(case.repo.database_path,
        task_goal_input_authorized=case.authorizations.adopted_goal_input_valid)
    case.service.repo = case.conversations
    with case.conversations._connect() as connection:
        candidates = case.conversations._committed_source_task_inputs(connection, case.turn['id'])
        assert len(candidates) == 1 and candidates[0]['event_id'] == case.event.id
    roots = register(case)
    assert len(roots) == 1 and register(case) == roots
    assert case.repo.task_authorization_records.get_task_authorization('local', case.task.id) is None
    goal = case.conversations.get_task_goal(roots[0])
    with case.conversations._connect() as connection:
        assert case.conversations._goal_origin_current(connection, case.conversations._goal_root(connection, roots[0]))
        assert not case.authorizations.adopted_goal_input_valid(goal, connection=connection)
    bind(case, roots)  # A later trusted interactive actor can bind the original task.
    assert case.service.reconcile() == 1


@pytest.mark.parametrize('change', ['stopped', 'new_turn', 'new_input', 'discussion', 'wrong_member', 'wrong_workspace'])
def test_failed_source_recovery_never_expands_the_original_input_or_identity(goal_case, change):
    case = goal_case
    if change == 'stopped':
        case.conversations.finish_turn(case.turn['id'], 'stopped')
    elif change != 'new_input':
        case.conversations.finish_turn(case.turn['id'], 'failed')
    if change == 'new_turn':
        human(case, '不要继续刚才的作品。')
    elif change == 'new_input':
        member = case.actor.member_id
        chat = case.conversations.get(case.chat['id'], 'local', member)
        draft = case.conversations.save_draft(chat['id'], 'local', member, '先不要继续。', chat['draft_version'])
        input_id = str(uuid4())
        case.conversations.enqueue_input(chat['id'], 'local', member, target_turn_id=case.turn['id'],
            client_request_id=input_id, message=draft['draft_text'], mode='steer', expected_draft_version=draft['draft_version'],
            expected_reference_version=0, request_context=case.home_context)
        case.conversations.transition_input(chat['id'], 'local', member, input_id, 'consumed')
        case.conversations.finish_turn(case.turn['id'], 'failed')
    elif change == 'discussion':
        with case.conversations._connect() as connection:
            connection.execute('UPDATE assistant_conversation_turns SET user_message=? WHERE id=?',
                ('先讨论，不要制作。', case.turn['id']))
    member = 'another-member' if change == 'wrong_member' else case.actor.member_id
    workspace = 'another-workspace' if change == 'wrong_workspace' else 'local'
    if change in {'wrong_workspace', 'wrong_member'}:
        with pytest.raises(ValueError, match='采用回执'):
            case.service.register_source_task(case.turn['id'], workspace, member, case.event, case.task, case.plan)
    else:
        assert register(case) == []
    assert case.conversations.goal_event_candidates() == []


def test_failed_turn_does_not_promote_an_ordinary_window_to_a_source_adoption(goal_case):
    case = goal_case
    case.conversations.finish_turn(case.turn['id'], 'failed')
    ordinary = {'request_id': str(uuid4()), 'window_id': 'not-a-real-window',
        'input_fingerprint': 'ordinary', 'source': case.source}
    assert case.conversations.register_creation_task_goals(case.turn['id'], 'local', case.actor.member_id,
        ordinary, [{'kind': 'task', 'task_id': case.task.id}]) == []


def test_source_adoption_continues_once_without_a_creation_request_or_fake_message(goal_case):
    case = goal_case
    complete(case)
    roots = register(case)
    assert len(roots) == 1 and register(case) == roots
    goal = case.conversations.get_task_goal(roots[0])
    assert goal['creation_adoption'] == {'kind': 'source_task', 'event_id': case.event.id,
        'request_id': case.receipt['request_id'], 'plan_id': case.plan.id,
        'input_fingerprint': case.event.payload['input_digest'], 'source': case.source, 'turn_id': case.turn['id']}
    assert 'window_id' not in goal['creation_adoption']
    event, = case.conversations.get_turn(roots[0])['events']
    assert event['source_task_event_id'] == case.event.id and 'window_id' not in event
    bind(case, roots)
    assert case.service.reconcile() == 1 and case.service.reconcile() == 0
    claim, origin = case.calls[0]
    assert claim['goal']['task_id'] == case.task.id and origin['raw_command'] == case.message
    assert claim['request_context']['stage'] == 'montage'
    with case.repo._connect() as connection:
        assert connection.execute('SELECT count(*) FROM creation_requests').fetchone()[0] == 0
        assert connection.execute('SELECT count(*) FROM creation_request_windows').fetchone()[0] == 0
        assert connection.execute('SELECT count(*) FROM creation_task_scripts').fetchone()[0] == 0
        messages = [row[0] for row in connection.execute('SELECT user_message FROM assistant_conversation_turns WHERE conversation_id=?', (case.chat['id'],)) if row[0]]
    assert messages == [case.message]


@pytest.mark.parametrize('goal_case,expected_intent', [
    (('帮我从至少两个机位剪一条 10 到 16 秒的科大管院工业软件 AI 测评活动竖屏回顾，留点现场原声，剪好直接导出。',
      'render_adopted'), 'render_adopted'),
    (('帮我从两个机位剪活动回顾，先加好英文字幕，再导出。', 'pending_edits'), 'pending_edits'),
    (('帮我选好两个机位的画面，先不要导出。', 'save_only'), 'save_only'),
    (('帮我选出两个有现场原声的机位。', None), None),
], indirect=['goal_case'])
def test_source_delivery_uses_the_original_frozen_decision(goal_case, expected_intent, monkeypatch):
    case = goal_case
    complete(case)
    goal_id, = register(case)
    reopened = ConversationRepository(case.repo.database_path)
    goal = reopened.get_task_goal(goal_id)
    event, = reopened.get_turn(goal_id)['events']
    assert goal['original_instruction'] == case.message
    assert adopted_source_delivery_action(case.repo, reopened, goal, event) == expected_intent
    assert adopted_source_delivery_action(case.repo, reopened, goal, {**event, 'source_task_event_id': 'other-adoption'}) is None
    assert adopted_source_delivery_action(case.repo, reopened, {**goal, 'revision': 1}, event) is None
    if expected_intent in {'pending_edits', 'save_only'}:
        monkeypatch.setattr(main, 'production_repo', case.repo)
        monkeypatch.setattr(main, 'conversation_repo', reopened)
        monkeypatch.setattr(main, '_task_authorizations_for_goal', lambda *_: case.authorizations)
        business = main._task_business()
        bind(case, [goal_id])
        monkeypatch.setattr(main, '_goal_readiness_observations', lambda *_: {})
        readiness = main._goal_readiness_use_case()
        readiness.render_preparation_required = lambda *_: True
        assert readiness.verify(goal, event)['status'] == 'ready'
        def forbidden_runtime():
            pytest.fail('延期交付不能装配制作运行时')
        monkeypatch.setattr(business, 'runtime', forbidden_runtime)
        with pytest.raises(TaskBusinessRejected, match='须等修改实际保存|原委托要求先保留作品'):
            business.execute_creation('start_creation_execution', {}, case.actor, case.task, goal,
                {'raw_command': case.message, 'context': {'source_kind': 'business_event'}}, None)
        assert case.repo.job_records.list_job_runs('local', case.task.id) == []


@pytest.mark.parametrize('goal_case', [('保留音频，直接做成片。', 'render_adopted')], indirect=True)
@pytest.mark.parametrize('changed', ['instruction', 'version', 'revoked', 'expired'])
def test_device_preparation_does_not_revive_superseded_source_goals(goal_case, changed, monkeypatch, tmp_path):
    case = goal_case
    complete(case)
    root, = register(case)
    bind(case, [root])
    monkeypatch.setattr(main, 'production_repo', case.repo)
    monkeypatch.setattr(main, 'conversation_repo', case.conversations)
    monkeypatch.setattr(main, 'creation_execution', main._new_creation_execution(case.repo))
    monkeypatch.setattr(main, '_task_authorizations_for_goal', lambda *_: case.authorizations)
    readiness = main._goal_readiness_use_case()
    readiness.render_preparation_required = lambda *_: True
    case.service.verify_current_goal = readiness.verify
    assert case.service.reconcile() == 0
    first = case.conversations.get_turn(root)
    assert first['result']['goal_continuation']['waiting_reason'] == 'await_render_device_preparation'
    assert case.service.reconcile() == 0
    assert case.conversations.get_turn(root)['updated_at'] == first['updated_at']

    if changed == 'instruction':
        human(case, '取消之前的制作。')
    elif changed == 'version':
        case.identity = {'member_id': case.actor.member_id, 'local_diagnostic': False}
        store = ArtifactStore(tmp_path / 'outputs')
        case.editor = MetadataEditUseCase(case.repo, store, output_root=tmp_path / 'outputs',
            audio_service=TaskAudio(case.repo, store, tmp_path / 'temporary'))
        save(case, 'SplitClip', split_time_seconds=4)
    else:
        records = case.repo.task_authorization_records
        authority = records.get_task_authorization('local', case.task.id)
        if changed == 'expired':
            monkeypatch.setattr(case.authorizations, 'clock', lambda: authority.expires_at)
        else:
            records.save_task_authorization(replace(authority, revision=authority.revision + 1,
                revoked_at=case.authorizations.clock()), expected_revision=authority.revision)
    readiness.render_preparation_required = lambda *_: False
    assert case.service.reconcile() == 0 and case.calls == []
    goal = case.conversations.get_task_goal(root)
    assert goal['status'] == ('waiting_identity' if changed in {'revoked', 'expired'} else 'invalidated')
    assert goal['round_count'] == 0
    assert case.repo.job_records.list_job_runs('local', case.task.id) == []


@pytest.mark.parametrize('goal_case', [('先用原声，再直接制作成片。', 'render_adopted')], indirect=True)
def test_wait_for_preparation_does_not_claim_a_job_from_another_entry(goal_case, monkeypatch, request):
    from assistant_turn_control_fixtures import isolate_assistant_turn_control

    isolate_assistant_turn_control(monkeypatch, request)
    case = goal_case
    complete(case)
    root, = register(case)
    bind(case, [root])
    execution = main._new_creation_execution(case.repo)
    monkeypatch.setattr(main, 'production_repo', case.repo)
    monkeypatch.setattr(main, 'conversation_repo', case.conversations)
    monkeypatch.setattr(main, 'creation_execution', execution)
    monkeypatch.setattr(main, '_task_authorizations_for_goal', lambda *_: case.authorizations)
    monkeypatch.setattr(main, '_goal_readiness_observations', lambda *_: {})
    readiness = main._goal_readiness_use_case()
    readiness.render_preparation_required = lambda *_: True
    service = GoalContinuationService(case.conversations, verify_current_goal=readiness.verify,
        run_goal_turn=main._task_turn_http_adapter().run_goal)
    assert service.reconcile() == 0
    snapshot = case.repo.execution_inputs.read_creation_execution_snapshot('local', case.task.id)
    other = execution.start('local', case.task.id, None, snapshot.input_digest, actor=case.actor)
    assert service.reconcile() == 1 and service.reconcile() == 0
    goal = case.conversations.get_task_goal(root)
    turn = case.conversations.get_turn(goal['current_turn_id'])
    assert turn['status'] == 'failed' and '其他来源' in turn['assistant_text']
    assert execution.jobs('local', case.task.id) == [other]
    assert main._task_business().execution_sources(goal) == []


@pytest.mark.parametrize('changed', ['event_id', 'receipt', 'source', 'plan_adoption', 'source_media_pair'])
def test_source_goal_requires_the_actual_persisted_adoption(goal_case, changed):
    case = goal_case
    complete(case)
    event, plan = case.event, case.plan
    if changed == 'event_id':
        event = replace(event, id='invented-source-event')
    elif changed == 'plan_adoption':
        plan = replace(plan, adoption={**plan.adoption, 'version': 'invented-version'})
    else:
        payload = copy.deepcopy(event.payload)
        if changed == 'source_media_pair':
            payload['receipt']['source_media']['asset_id'] = 'invented-asset'
            plan = replace(plan, source_media=payload['receipt']['source_media'])
        elif changed == 'receipt':
            payload['receipt']['task_id'] = 'invented-task'
        else:
            payload['source']['message_digest'] = 'forged-input'
        event = replace(event, payload=payload)
    with pytest.raises(ValueError, match='采用回执'):
        case.service.register_source_task(case.turn['id'], 'local', case.actor.member_id, event, case.task, plan)
    assert case.conversations.goal_event_candidates() == []


def test_an_additional_consumed_home_input_cannot_authorize_the_old_source(goal_case):
    case = goal_case
    member = case.actor.member_id
    chat = case.conversations.get(case.chat['id'], 'local', member)
    draft = case.conversations.save_draft(chat['id'], 'local', member, '先停止刚才的制作。', chat['draft_version'])
    input_id = str(uuid4())
    case.conversations.enqueue_input(chat['id'], 'local', member, target_turn_id=case.turn['id'],
        client_request_id=input_id, message=draft['draft_text'], mode='steer', expected_draft_version=draft['draft_version'],
        expected_reference_version=0, request_context=case.home_context)
    case.conversations.transition_input(chat['id'], 'local', member, input_id, 'consumed')
    complete(case)
    assert register(case) == [] and case.conversations.goal_event_candidates() == []


def test_persisted_source_change_invalidates_the_registered_goal_before_a_round(goal_case):
    case = goal_case
    complete(case)
    roots = register(case)
    bind(case, roots)
    with case.repo._connect() as connection:
        connection.execute("UPDATE task_events SET payload_json=json_set(payload_json,'$.source.message_digest','changed') WHERE id=?", (case.event.id,))
    assert case.service.reconcile() == 0 and case.calls == []
    assert case.conversations.get_task_goal(roots[0])['status'] == 'invalidated'


def test_registered_source_goal_reopens_after_a_formal_revision_recovery(goal_case):
    case = goal_case
    complete(case)
    roots = register(case)
    bind(case, roots)
    task, _, command = prepare_recovery(case, case.receipt)
    case.use_case.recover_revision(task.id, command, case.actor)
    case.plan = case.repo.plan_records.get_creation_plan('local', task.plan_id)
    # Reconciliation checks durable proof only. No source read is needed to reopen the goal.
    case.path.unlink()
    assert register(case) == roots
    assert case.service.reconcile() == 1
    assert len(case.calls) == 1


@pytest.mark.parametrize('drift', ['another_source_event', 'another_range', 'missing_receive_proof'])
def test_source_goal_rejects_a_recovery_without_its_original_proof(goal_case, drift):
    case = goal_case
    complete(case)
    roots = register(case)
    bind(case, roots)
    task, _, command = prepare_recovery(case, case.receipt)
    case.use_case.recover_revision(task.id, command, case.actor)
    with case.repo._connect() as connection:
        if drift == 'another_source_event':
            connection.execute("UPDATE task_events SET payload_json=json_set(payload_json,'$.source_event_id','other') "
                "WHERE task_id=? AND event_type='source_revision_recovered'", (task.id,))
        elif drift == 'another_range':
            current = case.repo.plan_records.read_creation_plan(connection, 'local', task.plan_id)
            case.repo.plan_records.write_plan_payload(connection, 'local', replace(current,
                source_media={**current.source_media, 'source_start_seconds': 1}))
        else:
            connection.execute('DELETE FROM material_discovery_receipts')
    case.plan = case.repo.plan_records.get_creation_plan('local', task.plan_id)
    with pytest.raises(ValueError, match='采用回执'):
        register(case)
    assert case.service.reconcile() == 0 and case.calls == []
    assert case.conversations.get_task_goal(roots[0])['status'] == 'invalidated'


@pytest.mark.parametrize('outside', [False, True])
def test_home_resume_keeps_original_source_and_scope_without_inventing_a_window(goal_case, outside):
    case = goal_case
    complete(case)
    roots = register(case)
    bind(case, roots)
    authorization = case.repo.task_authorization_records.get_task_authorization('local', case.task.id)
    context = {'kind': 'home', 'target_snapshot': {'material_selection': {
        'asset_id': 'other-source' if outside else case.asset.id}}}
    turn = human(case, '继续刚才的原片任务，先核对原请求回执。', context)
    result = case.service.resume_creation_request('local', case.actor.member_id, turn['id'], None,
        case.receipt['request_id'], case.authorizations)
    assert result['status'] == ('blocked' if outside else 'resumed')
    current = case.conversations.get_task_goal(roots[0])
    assert case.repo.task_authorization_records.get_task_authorization('local', case.task.id) == authorization
    if not outside:
        resumed = current['creation_resume']
        assert resumed['kind'] == 'source_task' and resumed['source_task_event_id'] == case.event.id
        assert 'window_id' not in resumed
        assert case.service.resume_creation_request('local', case.actor.member_id, turn['id'], None,
            case.receipt['request_id'], case.authorizations)['status'] == 'already_running'
        case.conversations.finish_turn(turn['id'], 'completed', '已沿原任务恢复。')
        with case.conversations._connect() as connection:
            root = case.conversations._goal_root(connection, roots[0])
            assert case.conversations._goal_origin_current(connection, root)
        assert current['revision'] == 1
    else:
        assert 'creation_resume' not in current


def test_background_candidates_reuse_editor_ranking_with_only_task_and_frozen_assets(goal_case):
    from app.assistant.material_reads import read_goal_materials
    from app.creation.editing.metadata_use_case import MetadataEditUseCase
    from app.materials.contracts import MaterialSegment
    from app.montage import creation_task_montage_plan_from_payload
    case = goal_case
    broll_path = case.path.with_name('b-roll.mp4')
    broll_path.write_bytes(case.path.read_bytes())
    import os
    os.utime(broll_path, ns=(case.path.stat().st_atime_ns, case.path.stat().st_mtime_ns))
    outside_path = case.path.with_name('outside.mp4')
    outside_path.write_bytes(case.path.read_bytes())
    os.utime(outside_path, ns=(case.path.stat().st_atime_ns, case.path.stat().st_mtime_ns))
    extra = case.repo._save_asset(replace(case.asset, id='referenced-b-roll',
        path=str(broll_path), usage_role='b_roll',
        segments=[MaterialSegment('b-roll-segment', 'referenced-b-roll', 0, 9.25, usage_role='b_roll')]))
    # An equally suitable unreferenced asset must never reach the candidate list.
    case.repo._save_asset(replace(extra, id='outside', path=str(outside_path), segments=[
        MaterialSegment('outside-segment', 'outside', 0, 9.25, usage_role='b_roll')]))
    case.authorizations.ensure(case.task, case.actor, interactive=True)
    plan = creation_task_montage_plan_from_payload(case.repo.get_creation_task_montage_plan('local', case.task.id))
    editor = MetadataEditUseCase(case.repo, None, output_root=None, audio_service=None)
    sealed = {'selected_references': [{'kind': 'material', 'selection': {'scope': 'asset',
        'asset_id': extra.id, 'expected_updated_at': extra.updated_at.isoformat()}}]}
    result = read_goal_materials(case.repo, case.authorizations, case.actor, case.task.id,
        'read_clip_candidates', {'clip_id': plan.clips[0].id}, sealed=sealed,
        montage_edits=editor, material_facts=lambda value: value)
    assert [(item['asset_id'], item['segment_id']) for item in result] == [(extra.id, 'b-roll-segment')]
    assert extra.id not in case.authorizations.material_asset_ids('local', case.task.id)
