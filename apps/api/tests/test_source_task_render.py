"""Source video uses real FFmpeg, the same queue and verified output publication."""
from array import array
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
from types import SimpleNamespace
from uuid import uuid4
import json
import subprocess
import time

import pytest

import app.main as main
from app.artifact_store import ArtifactStore
from app.assistant.source_task_binding import SourceTaskBinding
from app.assistant.task_business import TaskBusiness
from app.assistant_goal_continuation import GoalContinuationService, GoalResultProjection
from app.conversation_repository import ConversationRepository
from app.creation.editing.metadata_use_case import default_subtitle_style
from app.creation.execution_control import CreationExecutionControl
from app.creation.render_result_provenance import rendered_version_provenance
from app.creation.source_task_use_case import EvidenceCut, EvidenceSourceTaskCommand, SourceTaskCommand, SourceTaskUseCase
from app.creation.task_authorization import TaskAuthorizationUseCase
from app.creation_execution import CreationExecutionActor, CreationJobUnitExecutor, submit_creation_stage
from app.host_resource_probes import CpuAudioBudget, CpuRenderBudget, HostBudget, HostResourceProbe
from app.materials.contracts import MaterialAsset, MaterialSegment
from app.montage import _resolve_subtitle_font
from app.schemas import CreationTaskExactEditRequest
from app.task_audio import TaskAudio
from app.video_jobs import VideoJobRunner
from tests.host_memory_boundary import IsolatedMemoryMonitor
from test_creation_execution import _render_version_fixture
from test_host_resource_probes import _render_budget


@pytest.mark.parametrize('edit,preserve_audio', [
    ('', True), ('ripple', True), ('', False), ('replace', True), ('subtitle', True), ('subtitle', False),
    ('evidence', True), ('evidence_both', True), ('published_retry', True), ('missing_audio_budget', True),
    ('evidence_missing_job_refs', True),
    ('full_silent', False), ('fragment_silent', False), ('queued_legacy', False),
])
def test_source_video_renders_requested_sound_without_script_or_narration(tmp_path, monkeypatch, edit, preserve_audio):
    if edit == 'subtitle':
        try:
            _resolve_subtitle_font(default_subtitle_style()['font_family'])
        except OSError as exc:
            pytest.skip(str(exc))
    repo, _, _, _, actor, execution, owner, scheduler, _, members = _render_version_fixture(tmp_path, source_seconds=4)
    store = ArtifactStore(tmp_path / 'source-artifacts')
    settings = replace(main.settings, video_output_path=str(tmp_path/'source-output'),
        video_inbox_path=str(tmp_path/'library'), temporary_root_path=str(tmp_path/'source-temp'),
        native_portrait_worker_path=None, native_ocr_worker_path=None)
    monkeypatch.setattr(main, 'production_repo', repo)
    monkeypatch.setattr(main, 'artifact_store', store)
    monkeypatch.setattr(main, 'video_job_runner', VideoJobRunner(repo.job_records))
    monkeypatch.setattr(main, 'settings', settings)
    monkeypatch.setattr(main, 'local_members_service', members)
    asset = repo.get_asset('local', 'asset_1')
    source_case = SourceTaskUseCase(repo, lambda current: 'ready' if current == actor else 'unauthorized')
    other_source = None
    both = edit == 'evidence_both'
    missing_job_refs = edit == 'evidence_missing_job_refs'
    if both or missing_job_refs:
        edit = 'evidence'
    if edit == 'evidence':
        path = tmp_path/'library'/'second-source.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:size=160x90:rate=30',
            *(['-f', 'lavfi', '-i', 'sine=frequency=630:sample_rate=48000'] if both else []),
            '-t', '4', '-pix_fmt', 'yuv420p', str(path)], check=True, capture_output=True)
        info = path.stat()
        other_source = repo._save_asset(MaterialAsset('second', 'local', path.name, str(path), info.st_size,
            datetime.fromtimestamp(info.st_mtime, timezone.utc), duration_seconds=4, analysis_status='ready',
            owner_user_id=actor.member_id, segments=[MaterialSegment('other-clip', 'second', 2, 4,
                description='红色取景，保留原声' if both else '红色取景，无音轨')]))
        with repo._connect() as conn:
            repo._claim_workspace_media_reference(conn, workspace_id='local',
                reference=repo.workspace_media_reference_for_asset('local', other_source.id, connection=conn))
        command = EvidenceSourceTaskCommand(str(uuid4()), '证据双原片', '16:9', (
            EvidenceCut(asset.id, asset.updated_at, 'segment_1', 1, 0, 1000, True, '保留一秒原声'),
            EvidenceCut(other_source.id, other_source.updated_at, 'other-clip', 1, 2300, 3300, both, '选用红色画面'),
        ), duration_range_seconds=(2, 3), delivery_intent='render_adopted')
        auth = TaskAuthorizationUseCase(repo, lambda identity: owner.verify_identity(
            CreationExecutionActor.from_event(identity['workspace_id'], identity)))
        conversations = ConversationRepository(repo.database_path, task_goal_input_authorized=auth.adopted_goal_input_valid)
        chat = conversations.create('local', actor.member_id, 'home', 'direct-output')
        instruction = '帮我从两个机位剪一条 2 到 3 秒的横屏回顾，留点现场原声，剪好直接导出。'
        draft = conversations.save_draft(chat['id'], 'local', actor.member_id, instruction, 0)
        home_turn, _ = conversations.create_turn_idempotent(chat['id'], 'local', actor.member_id, instruction,
            str(uuid4()), draft['draft_version'], request_context={'kind': 'home', 'target_snapshot': {}})
        payload = json.loads(json.dumps(asdict(command), default=lambda value: value.isoformat()))
        source, guard = SourceTaskBinding(conversations).prepare(home_turn['id'], None, actor, command.request_id, payload)
        receipt = source_case.create_evidence_cut(command, actor, source=source, write_guard=guard)
        conversations.finish_turn(home_turn['id'], 'completed', '选段已保存。', result={'kind': 'source_task', 'receipt': receipt})
    else:
        receipt = source_case.create(SourceTaskCommand(str(uuid4()), asset.id, asset.updated_at, 0, 2,
            '原片真实音轨', '16:9', preserve_audio), actor)
    task_id = receipt['task_id']
    expected_duration = 2
    replacement = None
    if edit in {'ripple', 'fragment_silent'}:
        from app.creation.contracts import EditCommand
        task = repo.task_records.get_creation_task('local', task_id)
        outcome = main._linked_timeline_use_case().apply(EditCommand('local', task_id,
            {'member_id': actor.member_id, 'local_diagnostic': False}, task.current_timeline_version_id,
            'RemoveTimelineRanges', {'range_edit': {'removed_ranges_ms': [[500, 1000]],
                'reason': '删除已定位停顿，成片须使用实际采用的精剪时钟'}}))
        expected_duration = 1.5
        assert outcome.montage.duration_seconds == expected_duration
        assert repo.plan_records.get_creation_plan('local', task.plan_id).duration_target_seconds == 2
    elif edit == 'replace':
        path = tmp_path / 'library' / 'replacement.mp4'
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=red:size=160x90:rate=30',
            '-t', '4', '-pix_fmt', 'yuv420p', str(path)], check=True, capture_output=True)
        info = path.stat()
        replacement = repo._save_asset(MaterialAsset('replacement', 'local', path.name, str(path),
            info.st_size, datetime.fromtimestamp(info.st_mtime, timezone.utc), duration_seconds=4,
            analysis_status='ready', review_status='approved', usage_role='b_roll', owner_user_id=actor.member_id,
            segments=[MaterialSegment('replacement-range', 'replacement', .5, 3.5,
                description='QA 红色替换镜头', review_status='approved', usage_role='b_roll')]))
        replacement_ref = repo.workspace_media_reference_for_asset('local', replacement.id)
        with repo._connect() as conn:
            repo._claim_workspace_media_reference(conn, workspace_id='local', reference=replacement_ref)
        identity = {'member_id': actor.member_id, 'local_diagnostic': False}
        task = repo.task_records.get_creation_task('local', task_id)
        main._task_authorizations_for_goal().ensure(task, actor, interactive=True)
        command = CreationTaskExactEditRequest(operation_type='ReplaceClip', request_id=uuid4(),
            clip_id='clip-source', asset_id=replacement.id, segment_id='replacement-range',
            source_start_seconds=1, expected_replacement_asset_updated_at=replacement.updated_at,
            expected_timeline_version_id=receipt['timeline_version_id'], expected_timeline_sequence=1)
        case = main._exact_preview_use_case()
        result = case.apply(task, actor, command, identity=identity)
        assert result.status_code == 200, result.value
        assert case.apply(task, actor, command, identity=identity).value == result.value
        applied, = repo.edit_records.list_edit_operations('local', task_id)
        assert applied.operation_type == 'ReplaceClip' and applied.base_version_id == receipt['timeline_version_id']
        assert repo.task_records.get_creation_task('local', task_id).current_timeline_version_id == applied.result_version_id
    elif edit == 'subtitle':
        task = repo.task_records.get_creation_task('local', task_id)
        main._task_authorizations_for_goal().ensure(task, actor, interactive=True)
        command = CreationTaskExactEditRequest(operation_type='AddFirstSubtitleCue', request_id=uuid4(),
            text='Original audio', start_seconds=.25, end_seconds=1.25, language='en-US',
            expected_timeline_version_id=receipt['timeline_version_id'], expected_timeline_sequence=1)
        result = main._exact_preview_use_case().apply(task, actor, command,
            identity={'member_id': actor.member_id, 'local_diagnostic': False})
        assert result.status_code == 200, result.value
        applied, = repo.edit_records.list_edit_operations('local', task_id)
    audio = TaskAudio(repo, store, settings.effective_temporary_root_path)
    cap = CpuAudioBudget(3, 8_000_000, 60, 10, 48000, 2, 4_000_000, 1, 60,
        512*1024**2, 16, .05, 1024**3, 1_000_000)
    if edit in {'full_silent', 'fragment_silent'}:
        owner.audio_assembly, owner.narration_audio_budget = audio, cap
    elif (not preserve_audio and edit != 'queued_legacy') or edit == 'missing_audio_budget':
        cap = None
        owner.audio_assembly = audio
    owner.audio_mix_facts = lambda ws, task, montage, *, actor, connection=None: audio.mix_facts(ws, task,
        montage.audio_timeline, montage.duration_seconds, actor=actor,
        normalize_voice_sources=montage.narration_linkage_created_audio_timeline, budget=cap, connection=connection)
    render_cap = CpuRenderBudget(10, 30_000_000, 1920, 1920, 8_000_000, 4, 0, 8_000_000, 1, 60,
        512*1024**2, 64*1024**2, 16, running_cpu_policy=_render_budget().running_cpu_policy)
    if edit in {'full_silent', 'fragment_silent'}:
        from app.audio_delivery_policy import AudioEncodeBudget, FinalMuxBudget
        from app.creation.audio_delivery_assembly import AudioDeliveryAssembly
        from app.creation.packet_copy_assembly import PacketCopyAssembly
        from app.creation.picture_fragment_assembly import PictureFragmentAssembly
        from app.packet_copy_policy import PacketCopyBudget

        work = tmp_path / 'work'
        _, metadata, renderer = main._picture_preview_components(repo)
        if edit == 'fragment_silent':
            render_cap = replace(render_cap, max_clip_count=1)
        packet = owner.packet_copy_assembly = PacketCopyAssembly(repo, store, work, reserve_bytes=1024,
            budget=PacketCopyBudget('a'*64, 1024**3, 1024**3, 32, 1, .1, 16384, 32768, 65536, 30))
        owner.picture_fragments = PictureFragmentAssembly(repo, store, work, metadata=metadata,
            picture_renderer=renderer, render_budget=render_cap, packet_copy_assembly=packet)
        owner.audio_delivery = AudioDeliveryAssembly(repo, store, work, audio=audio,
            packet_copy_assembly=packet, reserve_bytes=1024,
            audio_budget=AudioEncodeBudget('b'*64, 1024**3, 1024**3, 32, 1, .1, 24576, 49152, 65536, 30),
            mux_budget=FinalMuxBudget('c'*64, 1024**3, 1024**3, 32, 1, .1, 24576, 49152, 65536, 30))
    scheduler.resources = HostResourceProbe(repo.database_path, disk_paths=(tmp_path,),
        budget=HostBudget(100, 1, 2**63, 0, 2**63, 8_000_000, sample_seconds=.01,
            cpu_render=render_cap, cpu_audio=cap), memory_monitor=IsolatedMemoryMonitor())
    try:
        snapshot = repo.execution_inputs.read_creation_execution_snapshot('local', task_id)
        assert snapshot.script_header is None
        if edit == 'evidence':
            task = snapshot.task
            auth.ensure(task, actor, interactive=True)
            owner.task_authorizations = auth
            runtime = SimpleNamespace(scheduler=scheduler, task_authorizations=auth, last_error=None,
                                      registrations={'creation_job': SimpleNamespace(owner=owner)},
                                      wake=lambda: None)
            control = CreationExecutionControl(repo, execution, main._render_stage_use_case(), owner.verify_identity)
            business = TaskBusiness(repo, conversations, auth, runtime=lambda: runtime, execution=control,
                workspace_facts=None, script_context=None, script_case=None, script_facts=None,
                generate_topics=None, topic_facts=None, edit_capabilities=None, script_capabilities=None,
                tool_capabilities=None, material_facts=None, observation_facts=None, observe_output=None,
                request_result=None, media_result=None, record_adoption=None)
            monkeypatch.setattr(main, 'conversation_repo', conversations)
            monkeypatch.setattr(main, '_task_business', lambda: business)
            monkeypatch.setattr(main, '_goal_readiness_observations', lambda *_: {})
            def forbidden_model(*_args, **_kwargs):
                pytest.fail('已完成内容决策的原片委托无需再次调用模型')
            monkeypatch.setattr(main, 'run_task_turn', forbidden_model)
            projection = GoalResultProjection(repo, conversations)
            readiness = main._goal_readiness_use_case()
            monkeypatch.setattr(main, 'settings', replace(settings, device_resource_mode='normal',
                device_resource_profile_path=str(tmp_path / 'not-prepared.json')))
            monkeypatch.setattr(main, 'device_runtime', None)
            service = GoalContinuationService(conversations, verify_current_goal=readiness.verify,
                run_goal_turn=main._task_turn_http_adapter().run_goal)
            source_event, = [event for event in repo.execution_records.list_task_events('local', task_id)
                             if event.event_type == 'source_task_created']
            goal_id, = service.register_source_task(home_turn['id'], 'local', actor.member_id,
                source_event, task, snapshot.plan)
            auth.bind_business_context(task, actor, conversations.get_task_goal(goal_id), memory={})
            assert service.reconcile() == 0
            reopened = ConversationRepository(repo.database_path, task_goal_input_authorized=auth.adopted_goal_input_valid)
            waiting = reopened.get_task_goal(goal_id)
            assert waiting['status'] == 'waiting_result'
            assert waiting['waiting_reason'] == 'await_render_device_preparation'
            assert waiting['handled_event_ids'] == [] and waiting['round_count'] == 0
            assert execution.latest('local', task_id) is None
            # A new worker consumes the original event only once after device setup.
            service = GoalContinuationService(reopened, verify_current_goal=readiness.verify,
                run_goal_turn=main._task_turn_http_adapter().run_goal)
            assert service.reconcile() == 0
            monkeypatch.setattr(main, 'device_runtime', SimpleNamespace(
                registrations={'device_preparation': object()}, last_error=None))
            assert service.reconcile() == 0
            # A normal driver can be running with only non-render operations
            # after the packaged media backend changes.
            monkeypatch.setattr(main, 'device_runtime', runtime)
            with monkeypatch.context() as partial:
                partial.setattr(owner, 'cpu_render_limits', None)
                assert service.reconcile() == 0
                assert execution.latest('local', task_id) is None
                assert reopened.get_task_goal(goal_id)['handled_event_ids'] == []
            # A usable picture budget alone cannot deliver adopted source audio.
            # Keep the original event pending across both a missing and too-small audio profile.
            prepared = cap
            source_size = asset.size_bytes + (other_source.size_bytes if both else 0)
            limits = [None, replace(prepared, max_input_bytes=source_size - 1)]
            if both:
                limits.append(replace(prepared, max_input_count=1))
            for cap in limits:
                runtime.resource_profile = SimpleNamespace(budget=replace(scheduler.resources.budget, cpu_audio=cap))
                assert service.reconcile() == 0
                assert execution.latest('local', task_id) is None
                assert reopened.get_task_goal(goal_id)['handled_event_ids'] == []
            cap = replace(prepared, max_input_bytes=source_size)
            runtime.resource_profile = SimpleNamespace(budget=replace(scheduler.resources.budget, cpu_audio=cap))
            assert service.reconcile() == 1
            assert service.reconcile() == 0
            saved_goal = conversations.get_task_goal(goal_id)
            assert saved_goal['status'] == 'waiting_result'
            pending_turn = conversations.get_turn(saved_goal['current_turn_id'])
            assert '成片已生成' not in pending_turn['assistant_text']
            job, = execution.jobs('local', task_id)
            assert pending_turn['result']['response']['execution_status']['job']['id'] == job.id
            assert not pending_turn['result']['response']['execution_status']['video_ready']
            request, = repo.job_records.active_creation_request_ids('local', job.id)
            request_id = request['id']
        else:
            job = execution.start('local', task_id, None, snapshot.input_digest, actor=actor)
            if edit == 'queued_legacy':
                # Seed the pre-upgrade planning decision, retaining real queue and mix facts.
                with monkeypatch.context() as old:
                    old.setattr('app.creation_execution.is_silent_source_render', lambda *_: False)
                    original = submit_creation_stage(execution, scheduler, job, actor)
                assert 'audio_mix' in scheduler._get(original).resources
                assert submit_creation_stage(execution, scheduler, job, actor) == original
                assert len(repo.job_records.active_creation_request_ids('local', job.id)) == 1
                return
            if edit == 'missing_audio_budget':
                with pytest.raises(ValueError, match='音频组装缺少已标定CPU音频预算'):
                    submit_creation_stage(execution, scheduler, job, actor)
                assert repo.job_records.get_job_run('local', job.id).status == 'failed'
                assert not repo.job_records.active_creation_request_ids('local', job.id)
                assert not repo.task_records.get_creation_task('local', task_id).output_ready
                return
            if edit == "published_retry":
                from app.creation.render_generation import render_generation_event
                start = repo.execution_records.get_task_event("local", f"event_{job.id}_start")
                repo.execution_records.append_task_event(render_generation_event(job, snapshot.task, start, actor))
            request_id = submit_creation_stage(execution, scheduler, job, actor)
        if edit == 'fragment_silent':
            resources = scheduler._get(request_id).resources
            assert resources['picture_fragment_unit'] and resources['clip_count'] == 1
            assert 'audio_mix' not in resources
            return
        if edit == 'full_silent':
            assert scheduler._get(request_id).resources.get('video_only') is True
            assert submit_creation_stage(execution, scheduler, job, actor) == request_id
        deadline = time.monotonic()+scheduler.resources.io_window_seconds+2
        grant = scheduler.pick_and_grant()
        while grant is None and time.monotonic() < deadline:
            time.sleep(.1)
            grant = scheduler.pick_and_grant()
        assert grant is not None and grant.request_id == request_id
        executor = CreationJobUnitExecutor(repo,
            render_action=lambda w,t,context: main._render_creation_task_montage_for_workspace(w,t,render_context=context),
            render_is_valid=lambda w,t,context: main._creation_render_is_valid(w,t,render_context=context))
        if edit == "published_retry":
            # Fail after the inner publication, as if its final grant check was interrupted.
            validate = executor.render_is_valid
            executor.render_is_valid = lambda *_: False
            executor.execute(grant, scheduler)
            scheduler.assert_released(grant)
            assert repo.job_records.get_job_run("local", job.id).status == "failed"
            published = repo.task_records.get_creation_task("local", task_id).current_timeline_version_id
            executor.render_is_valid = validate
            # Reopening under a newer device profile must preserve the original
            # input proof without building another packet assembly or audio mix.
            cap = replace(cap, max_timeout_seconds=cap.max_timeout_seconds + 1)
            owner.packet_copy_assembly = object()
            executor.render_action = lambda *_: pytest.fail("再次渲染已发布成片")
            runtime = SimpleNamespace(scheduler=scheduler, registrations={"creation_job": SimpleNamespace(owner=owner)},
                                      wake=lambda: None)
            control = CreationExecutionControl(repo, execution, main._render_stage_use_case(), owner.verify_identity)
            control.resume("local", task_id, actor, runtime, verify_media=False)
            deadline = time.monotonic() + scheduler.resources.io_window_seconds + 3
            grant = None
            while grant is None and time.monotonic() < deadline:
                grant = scheduler.pick_and_grant()
                if grant is None:
                    time.sleep(.1)
            assert grant is not None and grant.request_id == request_id and grant.attempt_number == 2
        executor.execute(grant, scheduler)
        scheduler.assert_released(grant)
        if edit == "published_retry":
            assert repo.task_records.get_creation_task("local", task_id).current_timeline_version_id == published
        finished = repo.job_records.get_job_run('local', job.id)
        assert finished.status == 'succeeded', finished.failure_reason
        task = repo.task_records.get_creation_task('local', task_id)
        assert task.confirmed_script_id is None and task.narration_cache_key is None and task.output_ready
        montage = repo.get_creation_task_montage_plan('local', task_id)
        assert montage['output_path'] in finished.output_refs
        version = repo.timeline_records.get_timeline_version('local', task.current_timeline_version_id)
        assert finished.output_refs == version.snapshot['output_refs']
        if edit == 'evidence':
            assert projection.project_execution_results(read_authorized_execution=main._read_authorized_assistant_execution,
                observe=service.observe_business_result) == 1
            if missing_job_refs:
                # Leave the published version, artifacts and projected event intact.
                with repo._connect() as conn:
                    changed = conn.execute("UPDATE job_runs SET output_refs_json='[]' WHERE workspace_id=? AND id=?",
                                           ('local', job.id)).rowcount
                    assert changed == 1
                assert repo.job_records.get_job_run('local', job.id).output_refs == []
                assert service.reconcile() == 0
                waiting = ConversationRepository(repo.database_path).get_task_goal(goal_id)
                assert waiting['status'] == 'waiting_unknown'
                assert waiting['waiting_reason'] == 'read_original_request_result'
            else:
                assert service.reconcile() == 1 and service.reconcile() == 0
                reopened = ConversationRepository(repo.database_path)
                saved_goal = reopened.get_task_goal(goal_id)
                assert saved_goal['status'] == 'production_completed'
                assert saved_goal['production_result']['timeline_version_id'] == task.current_timeline_version_id
                result = reopened.get_turn(saved_goal['current_turn_id'])
                assert result['result']['response']['execution_status']['job']['id'] == job.id
                assert '成片已生成' in result['assistant_text']
                assert len(business.execution_sources(saved_goal)) == 1
        assert montage['script_id'] is None and montage['cues'] == []
        if other_source is not None:
            first, second = montage['clips']
            assert (first['asset_id'], second['asset_id']) == (asset.id, other_source.id)
            assert (second['source_start_seconds'], second['source_end_seconds']) == (2.3, 3.3)
            for source in (asset, other_source):
                current = repo.get_asset('local', source.id)
                assert current.updated_at == source.updated_at
                assert current.segments[0].updated_at == source.segments[0].updated_at
                assert current.segments[0].usage_count == source.segments[0].usage_count + 1
        elif replacement is None:
            assert all(clip['segment_id'] is None for clip in montage['clips'])
        else:
            clip, = montage['clips']
            assert (clip['asset_id'], clip['segment_id']) == (replacement.id, 'replacement-range')
            assert (clip['source_start_seconds'], clip['source_end_seconds']) == (1, 3)
        output = store.resolve_file(montage['output_path'])
        if edit == 'evidence':
            version = repo.timeline_records.get_timeline_version('local', task.current_timeline_version_id)
            assert version.parent_version_id == receipt['timeline_version_id']
            assert rendered_version_provenance(repo, version)['job_id'] == job.id
            record, = [item for item in repo.execution_records.list_artifact_records('local', task_id)
                       if item.kind == 'rendered_video']
            assert record.logical_ref == montage['output_path']
            assert record.logical_ref in finished.output_refs
            assert record.logical_ref in version.snapshot['output_refs']
            assert record.sha256 == hashlib.sha256(output.read_bytes()).hexdigest()
        if replacement is not None:
            rendered = repo.timeline_records.get_timeline_version('local', task.current_timeline_version_id)
            assert rendered.parent_version_id == applied.result_version_id
            assert rendered_version_provenance(repo, rendered)['job_id'] == job.id
            record, = [item for item in repo.execution_records.list_artifact_records('local', task_id)
                if item.kind == 'rendered_video']
            transform = repo.lineage_records.get_transform_run('local', rendered.snapshot['transform_run_id'])
            inner_job = repo.job_records.get_job_run('local', record.producer_job_id)
            assert inner_job.kind == 'creation_task_montage_render' and inner_job.status == 'succeeded'
            assert inner_job.id == transform.job_id and inner_job.task_id == task_id
            assert record.logical_ref == montage['output_path'] and record.logical_ref in transform.output_refs
            assert main._creation_task_output_path('local', task_id, subtitle=False) == output
            assert record.sha256 == hashlib.sha256(output.read_bytes()).hexdigest()
            pixels = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output),
                '-vf', 'scale=1:1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'],
                check=True, capture_output=True).stdout
            assert len(pixels) >= 3 and len(pixels) % 3 == 0
            assert all(red > 180 and max(green, blue) < 60
                       for red, green, blue in zip(pixels[::3], pixels[1::3], pixels[2::3]))
        probe = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_streams', '-of', 'json', str(output)],
            check=True, capture_output=True, text=True).stdout)
        assert {stream['codec_type'] for stream in probe['streams']} == ({'video', 'audio'} if preserve_audio else {'video'})
        assert abs(float(next(s for s in probe['streams'] if s['codec_type']=='video')['duration'])-expected_duration) < .04
        if preserve_audio:
            decoded = subprocess.run(['ffmpeg', '-v', 'error', '-i', str(output), '-t', '1', '-vn',
                '-ac', '1', '-ar', '16000', '-f', 's16le', '-'], check=True, capture_output=True).stdout
            assert max(abs(value) for value in array('h', decoded)) > 500
        if both:
            second_pcm = subprocess.run(['ffmpeg', '-v', 'error', '-ss', '1.20', '-i', str(output), '-t', '0.5',
                '-ac', '1', '-ar', '16000', '-f', 's16le', '-'], check=True, capture_output=True).stdout
            assert max(abs(value) for value in array('h', second_pcm)) > 500
        if other_source is not None:
            pixel = subprocess.run(['ffmpeg', '-v', 'error', '-ss', '1.50', '-i', str(output), '-frames:v', '1',
                '-vf', 'scale=1:1', '-pix_fmt', 'rgb24', '-f', 'rawvideo', '-'], check=True, capture_output=True).stdout
            assert len(pixel) == 3 and pixel[0] > 180 and max(pixel[1:]) < 60
        subtitle_text = store.resolve_file(montage['subtitle_path']).read_text().strip()
        if edit == 'subtitle':
            rendered = repo.timeline_records.get_timeline_version('local', task.current_timeline_version_id)
            assert rendered.parent_version_id == applied.result_version_id
            assert rendered_version_provenance(repo, rendered)['job_id'] == job.id
            assert subtitle_text == '1\n00:00:00,250 --> 00:00:01,250\nOriginal audio'
            brightness = []
            for seconds in ('0.10', '0.50', '1.50'):
                frame = subprocess.run(['ffmpeg', '-v', 'error', '-ss', seconds, '-i', str(output),
                    '-frames:v', '1', '-vf', 'crop=iw:ih/2:0:ih/2,format=gray', '-f', 'rawvideo', '-'],
                    check=True, capture_output=True).stdout
                assert frame
                brightness.append(sum(value > 210 for value in frame))
            assert brightness[0] == brightness[2] == 0 and brightness[1] > 100
        else:
            assert subtitle_text == ''
        assert not repo.script_records.list_creation_task_scripts('local', task_id)
        assert not repo.narration_records.list_narration_segments('local', task_id, None)
    finally:
        scheduler.close()
