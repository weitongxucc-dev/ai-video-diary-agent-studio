"""Measure one authorized silent comparison under the ordinary device permit."""

from contextlib import closing, nullcontext
from dataclasses import asdict, dataclass, replace
import hashlib
import math
from pathlib import Path
import tempfile
import threading
import time

import psutil

from app.clip_preview_resource_contract import (
    CLIP_PREVIEW_MEASUREMENT, CLIP_PREVIEW_PREPARATION_UNIT, clip_preview_scope_digest,
)
from app.creation.clip_preview import CandidateClipPreviewCommand, ClipPreviewCommand
from app.creation_execution import CreationExecutionActor, CreationStageGrantContext
from app.device_resource_configuration import backend_identity
from app.device_resource_preparation import (
    DeviceResourcePreparation, PreparationSamplingIncomplete, _atomic_json, _profile_lock, _profile_state,
)
from app.device_resource_profile import DeviceProfileUnavailable, _digest, host_budget_from_payload, load_device_resource_profile
from app.device_resource_volumes import sample_write_volumes
from app.granted_subprocess import GrantedCommandError
from app.host_memory import sample_host_memory
from app.host_resource_probes import ClipPreviewBudget
from app.media_execution.contracts import MediaExecutionError
from app.montage import MontageClip, render_granted_clip_preview


@dataclass(frozen=True)
class ClipPreviewPreparationShape:
    task_id: str
    candidate_id: str
    version_id: str
    sequence: int
    clip_id: str

    def __post_init__(self):
        if (any(not isinstance(value, str) or not value.strip() or len(value) > 200
                for value in (self.task_id, self.candidate_id, self.version_id, self.clip_id))
                or type(self.sequence) is not int or self.sequence < 1):
            raise ValueError("短预览准备需要当前候选版本和明确镜头")


@dataclass(frozen=True)
class ExactClipPreviewPreparationShape:
    task_id: str
    base_version_id: str
    operation_type: str
    clip_ids: list[str]
    values: dict


def _host_sample():
    memory = sample_host_memory()
    cpu, io = psutil.cpu_times(), psutil.disk_io_counters()
    swap = memory.facts.get("swap_used_bytes", {}).get("value")
    if (memory.available_bytes is None or memory.pressure not in {"normal", "warning", "critical"}
            or swap is None or io is None):
        raise PreparationSamplingIncomplete("缺少短预览的整机资源采样")
    return {"checked_at": memory.observed_at_utc, "monotonic": memory.observed_monotonic,
        "pressure": memory.pressure, "available_memory_bytes": memory.available_bytes, "swap_used_bytes": swap,
        "cpu_time_seconds": cpu._asdict(), "disk_read_bytes": io.read_bytes, "disk_write_bytes": io.write_bytes}


class ClipPreviewPreparation(DeviceResourcePreparation):
    unit_key = CLIP_PREVIEW_PREPARATION_UNIT

    def __init__(self, *, clip_preview, task_authorizations, **kwargs):
        super().__init__(**kwargs)
        self.root = self.root / "clip-preview"
        self.clip_preview = clip_preview
        self.task_authorizations = task_authorizations
        self.cancel = threading.Event()

    def request_stop(self):
        self.cancel.set()

    def _shape_payload(self, shape):
        return asdict(shape)

    def _pair(self, shape, actor, request_id, *, connection=None):
        task_id = shape["task_id"]
        repository = self.clip_preview.repository
        with (closing(repository.connection_factory()) if connection is None else nullcontext(connection)) as conn:
            if connection is None:
                conn.execute("BEGIN")
            if "operation_type" in shape:
                command = ClipPreviewCommand(**shape, raw_command="准备镜头预览")
                facts, resources = self.clip_preview.prepare_edit_pair(actor, command)
            else:
                command = CandidateClipPreviewCommand(
                    **{key: value for key, value in shape.items() if key != "task_id"}, request_id=request_id)
                facts, resources = self.clip_preview.prepare_candidate_pair(actor, task_id, command, connection=conn)
            clips = facts["selected_clips"]
            references = {f'asset:{clip["asset_id"]}' for clip in clips if clip["asset_id"] is not None}
            references.update(clip["source_path"] for clip in clips
                if clip["source_path"].startswith(("workspace://", "artifact://", "artifacts/", "person-render://")))
            if self.task_authorizations.verdict(actor, task_id, "task_media", references=references,
                    connection=conn) != "ready":
                raise PermissionError("当前任务授权不允许准备此原片")
        return facts, resources

    def _prepare_new(self, shape, actor, *, plan_id, request_binding):
        task = self.clip_preview.repository.task_records.get_creation_task(actor.workspace_id, shape.task_id)
        if task.owner_user_id != (actor.user_id or actor.member_id):
            raise PermissionError("只有作品所有者可准备短预览")
        # Exact-edit preflight can report the missing profile before registering
        # its first media job. Use the same initial task grant as media submit.
        # The default non-interactive ensure does not renew an expired grant.
        self.task_authorizations.ensure(task, actor)
        facts, resources = self._pair(asdict(shape), actor, request_binding["request_id"])
        with _profile_lock(self.profile_path):
            current = load_device_resource_profile(self.profile_path, device=self.device,
                backend_identities=lambda name, operation: backend_identity(name, operation, settings=self.settings))
            revision, digest = _profile_state(self.profile_path)
        ceiling = current.budget.cpu_render
        identity = backend_identity("clip_preview", None, settings=self.settings)
        if ceiling is None or identity is None:
            raise DeviceProfileUnavailable("请先完成同设备 CPU 准备，再测量静音双侧预览")
        width, height, duration = (resources[key] for key in ("width_px", "height_px", "duration_seconds"))
        pixels = width * height * duration * 2
        if (not 0 < duration <= 5 or width > ceiling.max_width_px or height > ceiling.max_height_px
                or duration > ceiling.max_duration_seconds or pixels > ceiling.max_pixel_seconds * 2
                or not 0 < resources["input_bytes"] <= min(ceiling.max_input_bytes, current.budget.max_unit_input_bytes)):
            raise DeviceProfileUnavailable("该原片或预览范围超出当前设备允许的准备范围")
        scope = clip_preview_scope_digest(facts)
        # This cap is used only by this preparation owner. The published
        # profile comes from both measured sides, never from the CPU ceiling.
        limit = ClipPreviewBudget(duration, pixels, width, height, resources["input_bytes"], 1, 0,
            ceiling.max_output_bytes, ceiling.max_threads,
            min(ceiling.max_timeout_seconds, self.policy.timeout_seconds), ceiling.additional_memory_bytes,
            ceiling.additional_disk_bytes, ceiling.max_process_threads, preparation_scope_digest=scope)
        budget = replace(current.budget, clip_preview=limit)
        reservations = {"database": 0, "output": 0, "temporary": limit.max_output_bytes + limit.additional_disk_bytes}
        disks = sample_write_volumes(self.write_paths, reservations,
            reserve_bytes=budget.min_free_disk_bytes, verify_writable=True)
        if not all(item["passed"] for item in disks.values()):
            raise DeviceProfileUnavailable("短预览准备的临时卷空间不足或不可写")
        resources.update(max_output_bytes=limit.max_output_bytes, threads=limit.max_threads,
            timeout_seconds=limit.max_timeout_seconds, preparation_scope_digest=scope)
        plan = {"format_version": 1, "id": plan_id, "device": asdict(self.device), "kind": "clip_preview",
            "request_binding": request_binding, "actor_identity": actor.identity_payload(),
            "workspace_id": actor.workspace_id, "member_id": actor.member_id, "shape": asdict(shape),
            "backends": {"clip_preview": identity}, "write_paths": self.write_paths,
            "facts": facts, "resources": resources, "scope_digest": scope, "method": CLIP_PREVIEW_MEASUREMENT,
            "measured_margin": self.policy.measured_margin, "bootstrap_budget": asdict(budget),
            "build_identity": current.build_identity, "expected_revision": revision, "expected_profile_digest": digest}
        plan["input_digest"] = _digest(plan)
        _atomic_json(self._plan_path(plan_id), plan)
        return plan_id, budget

    def bootstrap_budget(self, plan_id):
        return host_budget_from_payload(self._plan(plan_id)["bootstrap_budget"])

    def _resources(self, plan):
        return plan["resources"]

    def _check_pair(self, plan, actor, *, connection=None):
        facts, _ = self._pair(plan["shape"], actor, plan["request_binding"]["request_id"], connection=connection)
        if facts != plan["facts"]:
            raise ValueError("原候选版本、媒体或授权范围已变化")

    def check_current(self, request, conn):
        verdict = super().check_current(request, conn)
        if verdict != "ready":
            return verdict
        plan = self._plan(request.owner_id)
        if plan.get("method") != CLIP_PREVIEW_MEASUREMENT:
            return "stale"
        try:
            self._check_pair(plan, CreationExecutionActor.from_event(plan["workspace_id"], plan["actor_identity"]),
                connection=conn)
        except PermissionError:
            return "unauthorized"
        except (KeyError, OSError, ValueError):
            return "stale"
        return "ready"

    def capture_local(self, request, conn):
        return None

    def check_local(self, request, conn, observed):
        return self.check_current(request, conn)

    def execute(self, grant, scheduler):
        plan = self._plan(grant.owner_id)
        started = time.monotonic()
        limit = self.bootstrap_budget(plan["id"]).clip_preview
        context = CreationStageGrantContext(scheduler, grant, started + limit.max_timeout_seconds,
            limit.max_output_bytes, limit.max_threads, cancel_event=self.cancel)
        facts = plan["facts"]
        sides, samples = {}, {}
        total_bytes = 0
        try:
            context.check()
            samples["baseline"] = _host_sample()
            with tempfile.TemporaryDirectory(prefix="clip-preview-preparation-", dir=self.write_paths["temporary"]) as directory:
                for side, clip in (("before", facts["clip"]), ("after", facts["candidates"][0])):
                    remaining_bytes = limit.max_output_bytes - total_bytes
                    if remaining_bytes <= 0:
                        raise ValueError("短预览双侧累计输出空间不足")
                    output = Path(directory) / f"{side}.mp4"
                    observed = []
                    def record(resource):
                        if (resource is None or not resource.rss_sample_complete or not resource.threads_sample_complete
                                or not resource.peak_rss_bytes or not resource.peak_threads):
                            raise PreparationSamplingIncomplete("短预览子进程组资源采样不完整")
                        observed.append(asdict(resource))
                    measured = render_granted_clip_preview(MontageClip(**clip), Path(facts["source_path"]), output,
                        replace(context, max_output_bytes=remaining_bytes),
                        aspect_ratio=facts["aspect_ratio"], record_resources=record)
                    size = output.stat().st_size
                    total_bytes += size
                    context.check()
                    with output.open("rb") as handle:
                        sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
                    sides[side] = {**measured, "bytes": size, "sha256": sha256, "process_samples": observed}
                    samples[side] = _host_sample()
            context.check()
            samples["children_released"] = _host_sample()
            receipt = {"format_version": 1, "plan_id": plan["id"], "request_id": grant.request_id,
                "generation": grant.generation, "elapsed_seconds": time.monotonic() - started, "sides": sides,
                "pair_output_bytes": total_bytes, "peak_temporary_bytes": total_bytes, "host_samples": samples,
                **{key: plan[key] for key in ("device", "backends", "shape", "scope_digest", "input_digest", "method")}}
            self._measured_budget(plan, receipt)
            digest = _atomic_json(self.root / "receipts" / f"{grant.request_id}-{grant.generation}.json", receipt)
        except (GrantedCommandError, MediaExecutionError, ValueError, OSError, KeyError, psutil.Error) as exc:
            scheduler.fail_unit(grant, reason=("device_preparation_sampling_incomplete"
                if isinstance(exc, PreparationSamplingIncomplete) else "device_preparation_failed"),
                failure_write=lambda conn, current: None)
            return
        scheduler.complete_unit(grant, checkpoint_database_path=scheduler.database_path,
            checkpoint_write=lambda conn, current: f"device-resource-preparation:{digest}")

    def _measured_budget(self, plan, receipt):
        limit = self.bootstrap_budget(plan["id"]).clip_preview
        sides = receipt["sides"]
        if (plan.get("method") != CLIP_PREVIEW_MEASUREMENT or receipt.get("method") != CLIP_PREVIEW_MEASUREMENT
                or receipt["scope_digest"] != plan["scope_digest"] or set(sides) != {"before", "after"}
                or set(receipt["host_samples"]) != {"baseline", "before", "after", "children_released"}):
            raise PreparationSamplingIncomplete("缺少同一许可下的双侧短预览测量")
        samples = [sample for side in sides.values() for sample in side["process_samples"]]
        if (any(len(side["process_samples"]) != 2 or side["silent"] is not True
                or (side["width_px"], side["height_px"]) != (limit.max_width_px, limit.max_height_px)
                or not math.isfinite(side["duration_seconds"])
                or not 0 < side["bytes"] <= limit.max_output_bytes
                or abs(side["duration_seconds"] - limit.max_duration_seconds) > .1 for side in sides.values())
                or any(not sample["rss_sample_complete"] or not sample["threads_sample_complete"]
                       or not 0 < sample["peak_rss_bytes"] <= limit.additional_memory_bytes
                       or not 0 < sample["peak_threads"] <= limit.max_process_threads for sample in samples)
                or not 0 < receipt["elapsed_seconds"] <= limit.max_timeout_seconds
                or receipt["peak_temporary_bytes"] != receipt["pair_output_bytes"]
                or not 0 < receipt["pair_output_bytes"] == sum(side["bytes"] for side in sides.values()) <= limit.max_output_bytes):
            raise PreparationSamplingIncomplete("短预览测量不完整或超出许可边界")
        margin = plan["measured_margin"]
        return replace(limit, max_output_bytes=min(limit.max_output_bytes, math.ceil(receipt["pair_output_bytes"] * margin)),
            additional_disk_bytes=min(limit.additional_disk_bytes, math.ceil(receipt["peak_temporary_bytes"] * margin)),
            additional_memory_bytes=min(limit.additional_memory_bytes,
                math.ceil(max(sample["peak_rss_bytes"] for sample in samples) * margin)),
            max_process_threads=min(limit.max_process_threads,
                max(limit.max_threads, math.ceil(max(sample["peak_threads"] for sample in samples) * margin))),
            max_timeout_seconds=min(limit.max_timeout_seconds, math.ceil(receipt["elapsed_seconds"] * margin)))

    def finalize(self, *, database_path, request_id, actor):
        plan, receipt, identities, _ = self._completed_receipt(database_path=database_path, request_id=request_id, actor=actor)
        self._check_pair(plan, actor)
        prepared = self._measured_budget(plan, receipt)
        def evidence(name, payload):
            return {"format_version": 1, "device": plan["device"],
                "backend_identity": identities.get(name), "budget_digest": _digest(payload),
                "method": CLIP_PREVIEW_MEASUREMENT,
                "input_range": {"scope_digest": plan["scope_digest"], "shape": plan["shape"],
                    "duration_seconds": prepared.max_duration_seconds},
                "observations": receipt}
        budget = replace(self.bootstrap_budget(plan["id"]), clip_preview=prepared)
        return self._publish_profile(plan, receipt, identities, budget, {"clip_preview"}, measurement_evidence=evidence)
