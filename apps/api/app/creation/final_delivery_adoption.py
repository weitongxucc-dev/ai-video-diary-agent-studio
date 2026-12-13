"""Adopt a completed delivery in the original Grant's checkpoint transaction."""
from dataclasses import asdict
import hashlib
import json
from fractions import Fraction

from app.creation.contracts import TaskEvent, TimelineVersion, TransformRun
from app.models import utc_now
from app.montage import creation_task_montage_plan_from_payload, creation_task_montage_plan_to_payload
from app.task_audio import media_digest
from app.creation.render_generation import current_render_generation, render_namespace, render_generation_fields, stored_render_scope


def adopt_delivery(delivery, conn, job, *, actor, grant, record, picture_fragments, recovery_plan=None):
    repo = delivery.repository
    manifest = delivery.manifest(job, actor=actor, connection=conn)
    if recovery_plan is None:
        completed = delivery._artifact(job, manifest, 'final_mux', connection=conn)
        expected_producer = (grant.request_id, grant.generation)
    else:
        plan = delivery.adoption_recovery.read_plan(job, recovery_plan['unit_id'], conn)
        if plan != recovery_plan or plan['new_request_id'] != grant.request_id:
            raise ValueError('仅采用恢复没有原后继事务的可信关联')
        original = conn.execute('SELECT * FROM device_work_requests WHERE id=?', (plan['original_request_id'],)).fetchone()
        _manifest, completed, _receipt = delivery.adoption_recovery._known_media(job, original, actor, conn)
        if completed != plan['video']:
            raise ValueError('仅采用恢复的原媒体检查点已变化')
        expected_producer = (plan['original_request_id'], plan['original_generation'])
    if (completed is None or completed['parent']['binding']['artifact_id'] != record.id
            or (completed['parent']['binding']['producer_request_id'], completed['parent']['binding']['producer_generation']) != expected_producer):
        raise ValueError('最终采用不属于本原Job与本次已结算封装许可')
    if recovery_plan is None:
        candidate = compile_delivery_adoption(delivery, conn, job, actor=actor, grant=grant, record=record,
            picture_fragments=picture_fragments, manifest=manifest, completed=completed)
    else:
        candidate = instantiate_adoption_candidate(recovery_plan, grant)
        if candidate['head'] != repo.task_records.get_creation_task(job.workspace_id, job.task_id, connection=conn).current_timeline_version_id:
            raise ValueError('原采用候选HEAD已变化')
    return apply_delivery_adoption(repo, conn, job, candidate)


def compile_delivery_adoption(delivery, conn, job, *, actor, grant, record, picture_fragments, manifest, completed, recovery_plan=None):
    from app.creation.render_stage_use_case import render_input_payload, render_input_digest_for
    from app.creation.duration_requirement import DurationRequirement
    from app.subtitle_schedule import subtitle_schedule, narration_schedule
    repo = delivery.repository
    task = repo.task_records.get_creation_task(job.workspace_id, job.task_id, connection=conn)
    generation = current_render_generation(repo, job, connection=conn)
    if stored_render_scope(manifest) != (render_generation_fields(generation) or None):
        raise ValueError('最终采用媒体不属于本次重新输出范围')
    leaf_manifest = picture_fragments.manifest(job, actor=actor, connection=conn)
    if leaf_manifest is None or task.current_timeline_version_id != leaf_manifest['head']:
        raise ValueError('最终采用期间当前HEAD已变化，原产物保留')
    subtitle = picture_fragments.subtitle_artifact(job, actor=actor, connection=conn)
    plan = creation_task_montage_plan_from_payload(repo.get_creation_task_montage_plan(job.workspace_id, job.task_id, connection=conn))
    creation_plan = repo.plan_records.read_creation_plan(conn, job.workspace_id, task.plan_id)
    DurationRequirement.require_timeline(creation_plan, plan)
    tracks = picture_fragments.metadata.current_subtitle_tracks(job.workspace_id, task, montage=plan)
    parent_version = repo.timeline_records.get_timeline_version(job.workspace_id, task.current_timeline_version_id) if task.current_timeline_version_id else None
    tracks = tracks if tracks or (parent_version is not None and 'subtitle_track_ids' in parent_version.snapshot) else None
    visible = bool(subtitle_schedule(tracks, plan.duration_seconds)) if tracks is not None else bool(narration_schedule(plan.cues, plan.duration_seconds))
    input_payload = render_input_payload(plan, subtitles_visible=visible,
        subtitle_tracks=json.loads(json.dumps([asdict(track) for track in tracks or []], default=str)),
        timeline_version_id=task.current_timeline_version_id, bind_timeline_version=True)
    version_id = render_namespace(f'timeline_delivery_{job.id}', generation)
    output_refs = [record.logical_ref] + ([subtitle.logical_ref] if subtitle is not None else [])
    transform = TransformRun(id=render_namespace(f'transform_delivery_adoption_{job.id}', generation), workspace_id=job.workspace_id,
        task_id=job.task_id, job_id=job.id, transform_type='montage_delivery', input_digest=job.input_digest,
        input_refs=record.input_refs + ([subtitle.logical_ref] if subtitle is not None else []), output_refs=output_refs,
        engine='original-job-delivery/v1', parameters={'delivery_manifest_digest': manifest['digest'],
            **render_generation_fields(generation),
            'render_input_digest': render_input_digest_for(input_payload),
            'final_mux_transform_id': completed['parent']['binding']['transform_id'],
            'final_mux_transform_digest': completed['parent']['binding']['transform_digest']},
        status='succeeded', started_at=utc_now(), finished_at=utc_now())
    plan.status, plan.output_path = 'rendered', record.logical_ref
    plan.subtitle_path = subtitle.logical_ref if subtitle is not None else None
    plan.message = '成片已生成，等待检查。'
    rendered = creation_task_montage_plan_to_payload(plan)
    version = TimelineVersion(id=version_id, workspace_id=job.workspace_id, task_id=job.task_id,
        parent_version_id=task.current_timeline_version_id,
        sequence=repo.timeline_records.next_timeline_sequence(job.workspace_id, job.task_id, connection=conn),
        created_by_operation_id=None, snapshot={'montage': rendered,
            **picture_fragments.metadata.current_narration_snapshot(job.workspace_id, task),
            'output_refs': output_refs, 'transform_run_id': transform.id, 'audio_delivery': {
                **render_generation_fields(generation), 'origin_timeline_version_id':version_id,
                'manifest_digest': manifest['digest'], 'manifest_event_id': delivery.manifest_id(job, connection=conn),
                'picture_fragment_manifest_event_id': picture_fragments.manifest_id(job, connection=conn),
                'picture_fragment_manifest_digest': leaf_manifest['digest'],
                'job_id': job.id, 'request_id': grant.request_id, 'permit_generation': grant.generation,
                'video_artifact_id': record.id, 'subtitle_artifact_id': subtitle.id if subtitle is not None else None,
                'render_input': input_payload, 'render_input_digest': render_input_digest_for(input_payload),
                'video_parent': completed['parent'], 'video_file_identity': completed['file_identity']}})
    if recovery_plan is not None:
        version.snapshot['audio_delivery']['adoption_recovery'] = {
            'event_id': delivery.adoption_recovery.plan_event_id(job, recovery_plan['unit_id']),
            'unit_id': recovery_plan['unit_id'], 'original_request_id': recovery_plan['original_request_id'],
            'original_generation': recovery_plan['original_generation']}
    from app.creation.transactions import clone_subtitle_track, clone_cover_asset
    cloned_tracks = [clone_subtitle_track(track, timeline_version_id=version.id,
        track_id=render_namespace(f'subtitle_delivery_{job.id}_{index}', generation), artifact_ref=subtitle.logical_ref if subtitle is not None else None,
        transform_id=f'transform_{subtitle.id}' if subtitle is not None else None) for index, track in enumerate(tracks or [])]
    if tracks is None and subtitle is not None:
        initial = picture_fragments.metadata.subtitle_track_from_montage(job.workspace_id, task, version, plan)
        if initial is not None:
            cloned_tracks.append(initial)
    version.snapshot['subtitle_track_ids'] = [track.id for track in cloned_tracks]
    cover = (picture_fragments.metadata.cover_asset_for_version(job.workspace_id, job.task_id, parent_version)
        if parent_version is not None else None)
    cloned_cover = clone_cover_asset(cover, timeline_version_id=version.id) if cover is not None else None
    if cloned_cover is not None:
        version.snapshot['cover_asset_id'] = cloned_cover.id
    event = TaskEvent(render_namespace(f'event_{job.id}_delivery_adopted', generation), job.workspace_id, job.task_id, job.id,
        'render_succeeded', {'timeline_version_id': version.id, 'output_refs': output_refs,
            **render_generation_fields(generation),
            'request_id': grant.request_id, 'permit_generation': grant.generation,
            'delivery_manifest_digest': manifest['digest']})
    return {'head': task.current_timeline_version_id, 'plan_id': plan.id, 'montage': rendered,
        'transform': transform, 'version': version, 'tracks': cloned_tracks, 'cover': cloned_cover, 'event': event}


def serialized_adoption_candidate(candidate):
    return json.loads(json.dumps({key: ([asdict(track) for track in value] if key == 'tracks' else
        asdict(value) if key in {'transform', 'version', 'event', 'cover'} and value is not None else value)
        for key, value in candidate.items()}, ensure_ascii=False, default=str))


def adoption_candidate_bytes(candidate):
    return len(json.dumps(candidate, ensure_ascii=False, sort_keys=True, allow_nan=False).encode())


def instantiate_adoption_candidate(plan, grant):
    from datetime import datetime
    from app.creation.contracts import SubtitleTrack, SubtitleCue, CoverAsset
    template = json.loads(json.dumps(plan['adoption_candidate']))
    saved = template['version']['snapshot']['audio_delivery']
    saved['request_id'], saved['permit_generation'] = grant.request_id, grant.generation
    saved['adoption_recovery'] = {'event_id': f'event_{plan["job_id"]}_delivery_adoption_{plan["unit_id"]}',
        'unit_id': plan['unit_id'], 'original_request_id': plan['original_request_id'],
        'original_generation': plan['original_generation']}
    template['event']['payload']['request_id'] = grant.request_id
    template['event']['payload']['permit_generation'] = grant.generation
    if adoption_candidate_bytes(template) > plan['metadata_bytes']:
        raise ValueError('实际采用元数据超过原候选序列化分配')
    def restore(kind, payload):
        values = dict(payload)
        for key in ('created_at', 'updated_at', 'started_at', 'finished_at'):
            if values.get(key) is not None:
                values[key] = datetime.fromisoformat(values[key])
        if kind is SubtitleTrack:
            values['cues'] = [SubtitleCue(**cue) for cue in values['cues']]
        return kind(**values)
    return {**template, 'transform': restore(TransformRun, template['transform']),
        'version': restore(TimelineVersion, template['version']), 'event': restore(TaskEvent, template['event']),
        'tracks': [restore(SubtitleTrack, track) for track in template['tracks']],
        'cover': restore(CoverAsset, template['cover']) if template['cover'] is not None else None}


def apply_delivery_adoption(repo, conn, job, candidate):
    version, transform = candidate['version'], candidate['transform']
    repo.lineage_records.create_transform_run(transform, connection=conn)
    repo.montage_plan_adoption.save_creation_task_montage_plan(job.workspace_id, job.task_id, candidate['plan_id'], candidate['montage'],
        connection=conn, expected_current_version_id=candidate['head'])
    repo.timeline_records.create_timeline_version(version, connection=conn, expected_current_version_id=candidate['head'])
    for track in candidate['tracks']:
        repo.subtitle_records.create_subtitle_track(track, connection=conn)
    if candidate['cover'] is not None:
        repo.cover_records.create_cover_asset(candidate['cover'], connection=conn)
    repo.execution_records.append_task_event(candidate['event'], connection=conn)
    return version


def delivery_clock_matches_plan(clock, frame_count, duration_seconds):
    # picture-fragment-assembly/v2 compiles editorial seconds to 30 fps. Its
    # rounded frame clock, rather than display milliseconds, owns delivery time.
    picture, audio = clock['picture'], clock['audio']
    duration = Fraction(frame_count, 30)
    return (frame_count == round(Fraction(str(duration_seconds)) * 30) and frame_count > 0
        and picture['packet_count'] == frame_count and picture['first_pts'] == 0
        and picture['time_base_num'] == 1 and picture['time_base_den'] == 90000
        and Fraction(picture['last_end_pts'], picture['time_base_den']) == duration
        and audio['sample_rate'] == 48000 and audio['channels'] == 2
        and audio['time_base_num'] == 1 and audio['time_base_den'] == audio['sample_rate']
        and Fraction(audio['sample_count'], audio['sample_rate']) == duration
        and audio['last_end_pts'] == audio['sample_count'])


def valid_delivery(repository, store, task, version, plan, *, metadata, render_context=None):
    from app.creation.render_stage_use_case import readback_render_input_payload, render_input_digest_for
    from app.creation.audio_delivery_assembly import _identity
    saved = version.snapshot['audio_delivery']
    job = repository.job_records.get_job_run(task.workspace_id, saved['job_id'])
    transform = repository.lineage_records.get_transform_run(task.workspace_id, version.snapshot['transform_run_id'])
    if (job.task_id != task.id or job.kind != 'creation_task_execution' or job.status != 'succeeded'
            or transform.transform_type != 'montage_delivery' or transform.job_id != job.id or transform.status != 'succeeded'
            or transform.output_refs != version.snapshot['output_refs']
            or transform.input_digest != job.input_digest or transform.engine != 'original-job-delivery/v1'):
        return False
    event = repository.execution_records.get_task_event(task.workspace_id, saved['manifest_event_id'])
    manifest = event.payload
    if (event.event_type != 'audio_delivery_manifest' or event.job_id != job.id or event.task_id != task.id or manifest['input_digest'] != job.input_digest
            or manifest['digest'] != saved['manifest_digest'] or manifest['digest'] != media_digest({
                key: value for key, value in manifest.items() if key != 'digest'})
            or transform.parameters['delivery_manifest_digest'] != manifest['digest']):
        return False
    original_input = saved['render_input']
    scope = stored_render_scope(saved)
    if stored_render_scope(manifest) != scope or stored_render_scope(transform.parameters) != scope:
        return False
    if scope is not None:
        from dataclasses import replace
        from app.creation.render_generation import render_generation_event
        from app.creation_execution import CreationExecutionActor
        start = repository.execution_records.get_task_event(task.workspace_id, f'event_{job.id}_start')
        expected_scope = render_generation_event(job, replace(task,
            current_timeline_version_id=scope['render_input_timeline_version_id']), start,
            CreationExecutionActor.from_event(task.workspace_id, start.payload))
        sealed_scope = repository.execution_records.get_task_event(task.workspace_id, expected_scope.id)
        if ((sealed_scope.id, sealed_scope.task_id, sealed_scope.job_id, sealed_scope.event_type, sealed_scope.payload) != (
                expected_scope.id, expected_scope.task_id, expected_scope.job_id, expected_scope.event_type, expected_scope.payload)
                or scope['render_input_timeline_version_id'] != original_input['timeline_version_id']):
            return False
    origin = repository.timeline_records.get_timeline_version(task.workspace_id,
        saved.get('origin_timeline_version_id', f'timeline_delivery_{job.id}'))
    if (origin.task_id != task.id or origin.parent_version_id != original_input['timeline_version_id']
            or origin.snapshot['audio_delivery'] != saved
            or origin.snapshot['transform_run_id'] != version.snapshot['transform_run_id']
            or origin.snapshot['output_refs'] != version.snapshot['output_refs']):
        return False
    expected = readback_render_input_payload(creation_task_montage_plan_from_payload(plan),
        original_montage=origin.snapshot['montage'], sealed_digest=saved['render_input_digest'],
        subtitles_visible=original_input['subtitles_visible'], subtitle_tracks=original_input['subtitle_tracks'],
        timeline_version_id=original_input['timeline_version_id'])
    if (expected != original_input or render_input_digest_for(expected) != saved['render_input_digest']
            or transform.parameters['render_input_digest'] != saved['render_input_digest']):
        return False
    final_transform = repository.lineage_records.get_transform_run(task.workspace_id, saved['video_parent']['binding']['transform_id'])
    video = repository.execution_records.get_artifact_record(task.workspace_id, saved['video_artifact_id'])
    if (video.producer_job_id != job.id or video.task_id != task.id or video.kind != 'rendered_video'
            or video.logical_ref != plan['output_path'] or video.sha256 != saved['video_parent']['binding']['sha256']
            or final_transform.status != 'succeeded' or final_transform.job_id != job.id
            or final_transform.output_refs != [video.logical_ref] or final_transform.transform_type != 'final_mux'
            or media_digest(asdict(final_transform)) != saved['video_parent']['binding']['transform_digest']
            or final_transform.parameters['manifest_digest'] != manifest['digest']
            or final_transform.task_id != task.id or final_transform.parameters['clock'] != saved['video_parent']['clock']):
        return False
    with repository._connect() as conn:
        request = conn.execute("SELECT * FROM device_work_requests WHERE workspace_id=? AND id=? AND owner_id=? "
            "AND owner_type='creation_job' AND state='done' AND last_grant_generation=?",
            (task.workspace_id, saved['request_id'], job.id, saved['permit_generation'])).fetchone()
        settled = conn.execute("SELECT 1 FROM task_events WHERE workspace_id=? AND job_id=? "
            "AND event_type='task_execution_unit_settled' AND json_extract(payload_json,'$.usage_id')=?",
            (task.workspace_id, job.id, f'{saved["request_id"]}:{saved["permit_generation"]}')).fetchone()
    if request is None or settled is None:
        return False
    resources = json.loads(request['resources_json'])
    if stored_render_scope(resources) != scope or stored_render_scope(final_transform.parameters) != scope:
        return False
    recovery = saved.get('adoption_recovery')
    if recovery is None:
        if (resources['kind'] != 'creation_final_mux' or resources['manifest_digest'] != manifest['digest']
                or resources['unit_id'] != final_transform.input_digest):
            return False
    else:
        plan_event = repository.execution_records.get_task_event(task.workspace_id, recovery['event_id'])
        recovery_plan = plan_event.payload
        if (plan_event.event_type != 'delivery_adoption_prepared' or plan_event.job_id != job.id or plan_event.task_id != task.id
                or recovery_plan['unit_id'] != recovery['unit_id'] or recovery_plan['new_request_id'] != request['id']
                or recovery_plan['input_digest'] != job.input_digest or recovery_plan['manifest_digest'] != manifest['digest']
                or recovery_plan['head'] != version.parent_version_id or recovery_plan['video']['parent'] != saved['video_parent']
                or recovery_plan['video']['file_identity'] != saved['video_file_identity'] or recovery_plan['resources'] != resources
                or resources['kind'] != 'creation_delivery_adoption' or resources['max_output_bytes'] != 0
                or recovery_plan['unit_id'] != media_digest({key: value for key, value in recovery_plan.items()
                    if key not in {'unit_id', 'new_request_id', 'resources'}})):
            return False
        with repository._connect() as conn:
            original = conn.execute("SELECT * FROM device_work_requests WHERE workspace_id=? AND id=? AND owner_id=? "
                "AND owner_type='creation_job' AND state='failed' AND last_grant_generation=?",
                (task.workspace_id, recovery['original_request_id'], job.id, recovery['original_generation'])).fetchone()
            old_receipt = conn.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND id=? AND job_id=? "
                "AND event_type='task_execution_unit_settled' AND json_extract(payload_json,'$.usage_id')=?",
                (task.workspace_id, recovery_plan['original_receipt_id'], job.id,
                    f'{recovery["original_request_id"]}:{recovery["original_generation"]}')).fetchone()
            recovered_receipt = conn.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND job_id=? "
                "AND event_type='task_execution_unit_settled' AND json_extract(payload_json,'$.usage_id')=?",
                (task.workspace_id, job.id, f'{request["id"]}:{saved["permit_generation"]}')).fetchone()
        if (original is None or original['input_digest'] != job.input_digest or old_receipt is None
                or json.loads(old_receipt[0])['output_bytes'] is None or recovered_receipt is None
                or json.loads(recovered_receipt[0])['output_bytes'] != 0
                or saved['video_parent']['binding']['producer_request_id'] != original['id']
                or saved['video_parent']['binding']['producer_generation'] != original['last_grant_generation']):
            return False
        original_resources = json.loads(original['resources_json'])
        if (original_resources['kind'] != 'creation_final_mux' or original_resources['manifest_digest'] != manifest['digest']
                or original_resources['unit_id'] != final_transform.input_digest):
            return False
    video_path = store.resolve_file(video.logical_ref)
    if _identity(video_path) != saved['video_file_identity'] or video_path.stat().st_size != video.size_bytes:
        return False
    if saved['subtitle_artifact_id'] is not None:
        subtitle = repository.execution_records.get_artifact_record(task.workspace_id, saved['subtitle_artifact_id'])
        st = repository.lineage_records.get_transform_run(task.workspace_id, f'transform_{subtitle.id}')
        if (subtitle.producer_job_id != job.id or subtitle.task_id != task.id or subtitle.logical_ref != plan['subtitle_path']
                or st.status != 'succeeded' or st.job_id != job.id or st.output_refs != [subtitle.logical_ref]
                or _identity(store.resolve_file(subtitle.logical_ref)) != st.parameters['file_identity']):
            return False
    elif plan.get('subtitle_path') is not None:
        return False
    from app.creation_execution import CreationExecutionActor
    leaf_event = repository.execution_records.get_task_event(task.workspace_id, saved['picture_fragment_manifest_event_id'])
    leaf = leaf_event.payload
    if (leaf_event.event_type != 'picture_fragment_manifest' or leaf_event.job_id != job.id or leaf_event.task_id != task.id
            or leaf['digest'] != media_digest({key: value for key, value in leaf.items() if key != 'digest'})
            or leaf['input_digest'] != job.input_digest or stored_render_scope(leaf) != scope):
        return False
    if leaf['version'] == 'picture-fragment-assembly/v3':
        from app.creation.subtitle_delivery_sidecar import completed_sidecar
        if leaf['digest'] != saved.get('picture_fragment_manifest_digest') or leaf['head'] != origin.parent_version_id:
            return False
        with repository.execution_inputs.creation_execution_read() as conn:
            sidecar = completed_sidecar(repository, store, job, leaf, connection=conn)
        if (sidecar.id if sidecar is not None else None) != saved['subtitle_artifact_id']:
            return False
    start = repository.execution_records.get_task_event(task.workspace_id, f'event_{job.id}_start')
    original = CreationExecutionActor.from_event(task.workspace_id, start.payload)
    actual_plan = creation_task_montage_plan_from_payload(plan)
    from app.creation.source_task_use_case import resolve_adopted_manual_source
    with repository.execution_inputs.creation_execution_read() as conn:
        creation_plan = repository.plan_records.read_creation_plan(conn, task.workspace_id, task.plan_id)
        manual = resolve_adopted_manual_source(repository, task, creation_plan, original, connection=conn)
        options = {}
        if manual is not None:
            source = leaf['sources'].get(manual.reference)
            if (start.task_id != task.id or start.job_id != job.id
                    or start.payload.get('input_digest') != job.input_digest
                    or source is None or source.get('manual_window') != manual.window_binding()
                    or source['path'] != str(manual.path)):
                return False
            options = {'manual_source': manual}
        files, _images = metadata.picture_renderer.qualified_picture_sources(
            task.workspace_id, task, actual_plan, [actual_plan], original, connection=conn, **options)
    if json.loads(json.dumps(files)) != leaf['qualified_files']:
        return False
    for source in leaf['sources'].values():
        if _identity(source['path']) != source['file_identity']:
            return False
    clock = saved['video_parent']['clock']
    if not delivery_clock_matches_plan(clock, leaf['units'][-1]['window']['timeline_end_frame'], actual_plan.duration_seconds):
        return False
    # Immutable producer SHA + fresh stat is sufficient for a read projection.
    # A caller that holds a real media Grant may also ask for full-byte checking.
    if render_context is not None:
        for ref, expected_sha in [(video.logical_ref, video.sha256)] + ([(subtitle.logical_ref, subtitle.sha256)]
                if saved['subtitle_artifact_id'] is not None else []):
            render_context.check()
            with render_context.scheduler.stream_dependency_check(render_context.grant) as check_current:
                digest = hashlib.sha256()
                with store.resolve_file(ref).open('rb') as stream:
                    while True:
                        render_context.check_execution_limits()
                        check_current()
                        part = stream.read(65536)
                        if not part:
                            break
                        digest.update(part)
            if digest.hexdigest() != expected_sha:
                return False
            render_context.check()
    return True
