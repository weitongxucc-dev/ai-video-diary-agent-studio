"""Read original task-media results without arranging or executing work."""
import hashlib
import re
from pathlib import Path

from app.graphic_sources import restored_graphic_result_facts
from app.media_execution import EditPlan, FFMPEG_OPERATION
from app.media_execution.bound_cut import BOUND_CUT_FACT, BOUND_CUT_KIND
from app.schemas import TaskMediaJobResponse, TaskMediaPublishedVersion
from app.task_audio import media_digest
from app.task_media_submission_use_case import read_bound_cut_asset


def is_exact_clip_preview(event):
    return event['operation'] == 'exact_edit_preview' and '_clip_preview' in event['arguments']


class MediaResultRejected(ValueError):
    def __init__(self, status_code, detail):
        super().__init__(detail)
        self.status_code, self.detail = status_code, detail


class MediaResultUseCase:
    def __init__(self, repository, outputs):
        self.repository, self.outputs = repository, outputs

    def read(self, media, task_id, job_id, actor, scheduler):
        try:
            job, _event = media.read(actor.workspace_id, job_id)
        except KeyError as exc:
            raise MediaResultRejected(404, "任务媒体作业不存在") from exc
        if job.task_id != task_id:
            raise MediaResultRejected(404, "任务媒体作业不存在")
        return self.receipt(media, job, actor, scheduler)

    def list(self, media, task, actor, scheduler, *, cursor=None, limit=20):
        restored = {}

        def can_read(job, event):
            try:
                receipt = self._restored_graphic_receipt(media, job, event, actor)
            except MediaResultRejected:
                return False
            if receipt is None:
                return media.actor_for_media(job, event) == actor
            restored[job.id] = receipt
            return True

        jobs, next_cursor = media.list(task.workspace_id, task.id, actor, cursor=cursor, limit=limit,
                                       can_read_result=can_read)
        return {'items': [restored[job.id] if job.id in restored else self.receipt(media, job, actor, scheduler)
                          for job in jobs], 'next_cursor': next_cursor}

    def _restored_graphic_receipt(self, media, job, event, actor):
        if (job.status, event.get('operation'), event.get('result_kind')) != (
                'succeeded', 'media_script_preview', 'graphic_source'):
            return None
        try:
            saved = self.repository.execution_records.get_task_event(job.workspace_id, f'event_{job.id}_result')
        except KeyError:
            return None
        result = saved.payload.get('result')
        if ((saved.job_id, saved.task_id, saved.event_type) != (job.id, job.task_id, 'task_media_result')
                or not isinstance(result, dict)):
            return None
        try:
            facts = restored_graphic_result_facts(self.repository, self.outputs.artifact_store, job, result, actor)
            if facts is None:
                return None
            if (media_digest({key: value for key, value in event.items() if key != 'input_digest'}) != job.input_digest
                    or any(result.get(key) != facts[key] for key in (
                        'artifact_id', 'source_ref', 'sha256', 'size_bytes', 'width', 'height'))
                    or result.get('applied') is not False or media.verify_identity(actor) != 'ready'):
                raise ValueError('还原图片回执与当前授权或原输入不一致')
            base_version_id = event['input_facts']['base_version_id']
        except (KeyError, TypeError, ValueError, PermissionError, OSError) as exc:
            raise MediaResultRejected(404, '任务媒体作业不存在') from exc
        return TaskMediaJobResponse(job_id=job.id, status='succeeded', result_kind='graphic_source',
            operation=event['operation'], input_digest=job.input_digest, created_at=job.created_at,
            result_url=f'/api/creation-tasks/{job.task_id}/media-jobs/{job.id}',
            base_version_id=base_version_id, result=result).model_dump(mode='json')

    def output_path(self, media, task_id, job_id, output_index, actor, scheduler) -> Path:
        """Resolve one registered media output without manufacturing a URL."""
        try:
            job, _event = media.read(actor.workspace_id, job_id)
        except KeyError as exc:
            raise MediaResultRejected(404, '任务媒体作业不存在') from exc
        if job.task_id != task_id:
            raise MediaResultRejected(404, '任务媒体作业不存在')
        receipt = self.receipt(media, job, actor, scheduler)
        if receipt['status'] != 'succeeded' or receipt['result_kind'] != 'media_output':
            raise MediaResultRejected(409, '当前媒体作业尚无可预览的有效产物。')
        result = receipt.get('result') or {}
        inner_job_id = result.get('job_id') or result.get('media_job_id')
        refs = result.get('output_refs')
        version_id = result.get('timeline_version_id')
        if (not isinstance(inner_job_id, str) or not inner_job_id
                or not isinstance(refs, list) or not refs
                or not isinstance(version_id, str) or not version_id):
            raise MediaResultRejected(409, '媒体成功回执缺少已登记的版本或产物引用。')
        if not isinstance(output_index, int) or output_index < 1 or output_index > len(refs):
            raise MediaResultRejected(404, '媒体输出序号不存在。')
        try:
            version = self.repository.timeline_records.get_timeline_version(
                actor.workspace_id, version_id)
        except KeyError as exc:
            raise MediaResultRejected(409, '媒体输出对应的时间线版本尚未登记。') from exc
        media_snapshot = version.snapshot.get('media_execution') if isinstance(version.snapshot, dict) else None
        if (version.task_id != task_id or not isinstance(media_snapshot, dict)
                or media_snapshot.get('job_id') != inner_job_id
                or media_snapshot.get('outputs') != refs):
            raise MediaResultRejected(409, '媒体输出与已登记的时间线版本不一致。')
        logical_ref = refs[output_index - 1]
        records = self.repository.execution_records.list_artifact_records(actor.workspace_id, task_id)
        artifact = next((item for item in records
                         if item.logical_ref == logical_ref
                         and item.producer_job_id == inner_job_id
                         and item.kind == 'media_output'), None)
        if artifact is None:
            raise MediaResultRejected(409, '媒体输出尚未登记为可读取产物。')
        try:
            path = self.outputs.artifact_store.resolve_file(logical_ref)
            digest = hashlib.sha256()
            with path.open('rb') as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                    digest.update(chunk)
            if path.stat().st_size != artifact.size_bytes or digest.hexdigest() != artifact.sha256:
                raise MediaResultRejected(409, '媒体输出与登记摘要不一致。')
        except MediaResultRejected:
            raise
        except (FileNotFoundError, OSError, ValueError) as exc:
            raise MediaResultRejected(404, '媒体输出文件当前不可读取。') from exc
        return path

    def _stale_cut_publication(self, media, job, event, actor):
        """Resolve a saved cut's version identity from its registered provenance."""
        resources = event.get("resources")
        if (job.status != "succeeded" or event["operation"] != FFMPEG_OPERATION
                or event["result_kind"] != "media_output" or not isinstance(resources, dict)
                or resources.get("kind") != BOUND_CUT_KIND):
            return None
        workspace_id, task_id = job.workspace_id, job.task_id
        try:
            inputs = event["input_facts"]
            binding = inputs[BOUND_CUT_FACT]
            arguments = event["arguments"]
            preparation_id = binding["preparation"]["request_id"]
            plan = EditPlan.from_value(arguments["edit_plan"])
            if (not preparation_id or arguments.get("preparation_request_id") != preparation_id
                    or (plan.workspace_id, plan.task_id, plan.member_id) != (workspace_id, task_id, actor.member_id)
                    or (plan.request_id, plan.base_version_id) != (inputs["request_id"], inputs["base_version_id"])
                    or media_digest(plan.as_dict()) != inputs["plan_digest"] or len(plan.operations) != 1):
                return None
            cut = plan.operations[0]
            asset_id = cut.options["asset_id"]
            if (cut.operation != "cut" or len(cut.inputs) != 1
                    or asset_id != binding["source"]["asset_id"]):
                return None

            with self.repository.connection_factory() as conn:
                conn.execute("BEGIN")
                current, saved = media.read(workspace_id, job.id, conn)
                if (current.task_id != task_id or current.status != "succeeded" or saved != event
                        or saved.get("input_digest") != current.input_digest
                        or media._read_access(current, saved, actor, connection=conn) != "ready"):
                    return None
                read_bound_cut_asset(self.repository, actor, asset_id, connection=conn)
                records = self.repository.execution_records
                start, completed, verified = (
                    records.get_task_event(workspace_id, f"event_{job.id}_{suffix}", connection=conn)
                    for suffix in ("start", "result", "verified"))
                if any((record.task_id, record.job_id, record.event_type) != (task_id, job.id, event_type)
                       for record, event_type in zip((start, completed, verified),
                           ("task_media_submitted", "task_media_result", "task_media_verified"))):
                    return None
                result = completed.payload["result"]
                if (not isinstance(result, dict) or result.get("status") != "succeeded"
                        or (result.get("request_id"), result.get("base_version_id")) != (plan.request_id, plan.base_version_id)
                        or verified.payload.get("outputs") != {"media_execution": result}):
                    return None
                inner_job_id, version_id = result["job_id"], result["timeline_version_id"]
                if (not isinstance(inner_job_id, str) or not inner_job_id
                        or result.get("media_job_id") != inner_job_id or not isinstance(version_id, str)):
                    return None
                task = self.repository.task_records.get_creation_task(workspace_id, task_id, connection=conn)
                if task.current_timeline_version_id == version_id:
                    return None
                inner_start = records.get_task_event(workspace_id, f"event_{inner_job_id}_media_start", connection=conn)
                expected_plan = {**plan.as_dict(), "metadata": {**plan.metadata, BOUND_CUT_FACT: binding}}
                if ((inner_start.task_id, inner_start.job_id, inner_start.event_type)
                        != (task_id, inner_job_id, "media_execution_submitted")
                        or inner_start.payload.get("request_id") != plan.request_id
                        or inner_start.payload.get("plan") != expected_plan
                        or not self.repository.timeline_history.matches_media_publication(
                            conn, workspace_id, task_id, version_id, base_version_id=plan.base_version_id,
                            job_id=inner_job_id, request_id=plan.request_id, output_refs=result["output_refs"])):
                    return None
            return TaskMediaPublishedVersion(request_id=plan.request_id, base_version_id=plan.base_version_id,
                                             timeline_version_id=version_id)
        except (KeyError, TypeError, ValueError, PermissionError):
            return None

    def receipt(self, media, job, actor, scheduler):
        current, event = media.read(job.workspace_id, job.id)
        restored = self._restored_graphic_receipt(media, current, event, actor)
        if restored is not None:
            return restored
        if media.actor_for_media(current, event) != actor or media.authorization_verdict(current,event,actor,check_scope=False) != "ready":
            raise MediaResultRejected(404, "任务媒体作业不存在")
        if event["operation"] == "ffmpeg_execution" and event["result_kind"] == "media_output":
            operations = event["arguments"]["edit_plan"].get("operations", [])
            for operation in operations:
                asset_id = operation.get("options", {}).get("asset_id")
                if operation.get("operation") == "cut" and asset_id is not None:
                    try:
                        read_bound_cut_asset(self.repository, actor, asset_id)
                    except (KeyError, PermissionError) as exc:
                        raise MediaResultRejected(404, "任务媒体作业不存在") from exc
        verdict = media.check(current, event, actor)
        status = "stale" if verdict != "ready" and current.status not in {"failed", "cancelled"} else current.status
        published_version = self._stale_cut_publication(media, current, event, actor) if verdict == "stale" else None
        result = None
        result_invalid = status == "succeeded" and not self.outputs.published_outputs_current(current)
        if result_invalid:
            status = "failed"
        if status == "succeeded":
            result = dict(self.repository.execution_records.get_task_event(
                job.workspace_id, f"event_{job.id}_result").payload["result"])
            if event["result_kind"] == "media_output":
                refs = result.get("output_refs")
                if isinstance(refs, list) and refs:
                    result["output_urls"] = [
                        f"/api/creation-tasks/{job.task_id}/media-jobs/{job.id}/outputs/{index}"
                        for index, _ref in enumerate(refs, start=1)
                    ]
        device_request_id = waiting_reason = None
        device_request, view = scheduler.task_media_result_request(job.workspace_id, job.id, job.input_digest, actor)
        if device_request is not None:
            device_request_id = device_request.id
            waiting_reason = view.get("wait_reason")
        payload = event["arguments"].get("payload", {})
        refs = payload.get("selected_object_refs", [])
        if not refs and payload.get("clip_ids"):
            refs = [f"clip:{item}" for item in payload["clip_ids"]]
        if not refs and payload.get("clip_id"):
            refs = [f"clip:{payload['clip_id']}"]
        if not refs and payload.get("target_id"):
            refs = [f"audio:{payload['target_id']}"]
        if not refs and payload.get("audio_edit"):
            refs = [f"audio:{payload['audio_edit']['target_id']}"]
        if not refs and payload.get("track_id"):
            refs = [f"subtitle-track:{payload['track_id']}"]
        if not refs and event["operation"] == "audio_waveform":
            refs = [f"audio:{event['arguments']['clip_id']}"]
        refs = [item for item in refs if re.fullmatch(r"(?:clip|audio|cue|overlay|subtitle-track):[A-Za-z0-9_-]{1,120}", item)][:8]
        repair = current.repair_action
        if result_invalid:
            repair = "本次媒体文件已丢失或变化；请恢复原文件。系统不会重渲染已提交产物。"
        elif status == "stale" and waiting_reason == "input_stale" and current.status == "queued":
            repair = "原请求的输入已过期。请确认当前素材和作品版本后重新提交，或取消原请求。"
        receipt = TaskMediaJobResponse(job_id=job.id, status=status, result_kind=event["result_kind"],
            operation=event["operation"], target_refs=refs, input_digest=job.input_digest, created_at=job.created_at,
            result_url=f"/api/creation-tasks/{job.task_id}/media-jobs/{job.id}", base_version_id=event["input_facts"]["base_version_id"],
            device_request_id=device_request_id, waiting_reason=waiting_reason, result=result, published_version=published_version,
            resource_wait=media.resource_admission_receipt(current, event, actor, device_request, status),
            failure_reason="result_invalid" if result_invalid else current.failure_reason,
            repair_action=repair).model_dump(mode="json")
        if device_request is not None and is_exact_clip_preview(event):
            receipt['attempt_number'] = device_request.attempt_number
        if (status == "failed" and event["result_kind"] == "graphic_source"
                and event["arguments"].get("_media_kind") == "media_script"
                and device_request is not None and device_request.last_grant_generation is not None):
            failure_id = f"event_{job.id}_failed_{device_request.last_grant_generation}"
            try:
                failure = self.repository.execution_records.get_task_event(job.workspace_id, failure_id)
            except KeyError:
                pass
            else:
                if (failure.event_type == "task_media_failed" and failure.job_id == job.id
                        and failure.payload.get("device_request_id") == device_request.id
                        and isinstance(failure.payload.get("detail"), dict)):
                    receipt["failure"] = failure.payload["detail"]
        return receipt


    def terminal_receipt(self, media, data, actor, scheduler, *, task_id, base_version_id):
        """Project the already authorized terminal result; do not reclassify it."""
        job, start = data['job'], data['start']
        device_request, _view = scheduler.task_media_result_request(job.workspace_id, job.id, job.input_digest, actor)
        return TaskMediaJobResponse(job_id=job.id,
            status=data['response_status'], operation=start['operation'], input_digest=job.input_digest, created_at=job.created_at,
            result_kind=start['result_kind'], base_version_id=base_version_id,
            failure_reason=job.failure_reason, result=data['result'],
            resource_wait=media.resource_admission_receipt(job, start, actor, device_request, data['status']),
            result_url=f'/api/creation-tasks/{task_id}/media-jobs/{job.id}').model_dump(mode='json')
