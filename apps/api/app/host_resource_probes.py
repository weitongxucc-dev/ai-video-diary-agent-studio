"""Measured, fail-closed host probes for explicitly bounded device units.

The caller supplies calibrated per-unit limits. Admission and registered child
groups share native memory pressure/recovery; process accounting is separate.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import sys
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping
from urllib.parse import quote

import psutil

from app.device_scheduler import Grant, ProcessIdentity, RecoveryBlocked, RecoveryState, WorkRequest
from app.platform_browser.base import PUBLISH_OPERATION_TIMEOUT_SECONDS
from app.quality_worker_runtime import (QualityBudget, QUALITY_PHASES, QUALITY_STREAM_PROTOCOL,
    budget_identity, quality_request_byte_limit)
from app.model_runtime import CHINESE_CLIP_VIT_B16
from app.visual_semantics import VisualQueryExecutionLimits, visual_feature_version
from app.host_memory import HostMemoryMonitor, MemoryPolicy
from app.audio_delivery_policy import (AudioEncodeBudget, FinalMuxBudget, DELIVERY_KINDS, audio_delivery_refusal)
from app.packet_copy_policy import (PacketCopyBudget, PACKET_COPY_UNIT_PREFIX,
    packet_copy_refusal, packet_copy_remaining_allocations)


logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CoverBudget:
    max_input_bytes: int
    max_output_bytes: int
    max_receipt_bytes: int
    max_stdout_bytes: int
    max_stderr_bytes: int
    decoder_threads: int
    max_timeout_seconds: float
    max_process_rss_bytes: int
    max_process_threads: int
    runtime_sample_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int

    def __post_init__(self):
        for name, value in vars(self).items():
            if name.endswith("seconds"):
                if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
                    raise ValueError("Cover timing limits must be explicitly positive")
            elif type(value) is not int or value <= 0:
                raise ValueError("Cover limits must be explicitly positive integers")
        if (self.additional_memory_bytes < self.max_process_rss_bytes
                or self.max_process_threads < self.decoder_threads
                or self.runtime_sample_seconds > .25):
            raise ValueError("Cover needs reserved group memory and bounded thread sampling")

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


Y4M_SERIAL_PICTURE_FORMAT = "y4m_yuv420p"


@dataclass(frozen=True)
class CpuRenderBudget:
    """Device-calibrated limits for the explicitly bounded FFmpeg CPU path."""

    max_duration_seconds: float
    max_pixel_seconds: float
    max_width_px: int
    max_height_px: int
    max_input_bytes: int
    max_clip_count: int
    max_overlay_count: int
    max_output_bytes: int
    max_threads: int
    max_timeout_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int
    max_process_threads: int
    running_cpu_policy: RuntimeCpuPolicy | None = None
    max_template_count: int = 0
    serial_picture_format: str | None = None

    def __post_init__(self) -> None:
        if (not math.isfinite(self.max_duration_seconds) or self.max_duration_seconds <= 0
                or not math.isfinite(self.max_pixel_seconds) or self.max_pixel_seconds <= 0
                or not math.isfinite(self.max_timeout_seconds) or self.max_timeout_seconds <= 0):
            raise ValueError("Render duration and timeout budgets must be finite and positive")
        if any(type(value) is not int or value < 0 for value in (
            self.max_width_px, self.max_height_px, self.max_input_bytes,
            self.max_clip_count, self.max_overlay_count, self.max_output_bytes, self.max_threads,
            self.additional_memory_bytes, self.additional_disk_bytes, self.max_process_threads,
            self.max_template_count,
        )) or any(value == 0 for value in (
            self.max_width_px, self.max_height_px, self.max_input_bytes,
            self.max_clip_count, self.max_output_bytes, self.max_threads,
            self.additional_memory_bytes, self.additional_disk_bytes, self.max_process_threads,
        )):
            raise ValueError("Render limits must be explicit nonnegative integers")
        if self.max_process_threads < self.max_threads:
            raise ValueError("Render process thread cap must cover the requested encoder threads")
        if self.running_cpu_policy is not None and not isinstance(self.running_cpu_policy, RuntimeCpuPolicy):
            raise ValueError("Render running CPU policy must be explicit")
        if self.running_cpu_policy is not None and self.running_cpu_policy.mode != "darwin_nice":
            raise ValueError("CPU成片必须使用显式darwin_nice策略")
        if self.serial_picture_format not in {None, Y4M_SERIAL_PICTURE_FORMAT}:
            raise ValueError("未知的串行画面中间格式")

    def allows_template_count(self, count):
        return type(count) is int and 0 <= count <= self.max_template_count

    def allows_picture_size(self, width, height, *, prepared_orientation_only=False):
        """Compare the two calibrated edges while preserving the measured width and height."""
        if prepared_orientation_only:
            return 0 < width <= self.max_width_px and 0 < height <= self.max_height_px
        return (0 < min(width, height) <= min(self.max_width_px, self.max_height_px)
                and max(width, height) <= max(self.max_width_px, self.max_height_px))

    def exceeds_picture_limits(self, resources, picture_timeout, *, preview=False, prepared_orientation_only=False,
                               accelerated=False):
        """Use the same calibrated picture bounds for path selection and admission."""
        width, height = resources["width_px"], resources["height_px"]
        # Extend the media clock only. The existing device calibration still
        # owns all concurrent, process, disk and elapsed-time ceilings.
        duration_limit = max(self.max_duration_seconds, 600) if accelerated else self.max_duration_seconds
        pixel_limit = max(self.max_pixel_seconds, 1920 * 1080 * 600) if accelerated else self.max_pixel_seconds
        return (resources["duration_seconds"] > duration_limit
                or not self.allows_picture_size(width, height, prepared_orientation_only=prepared_orientation_only)
                or width * height * resources["duration_seconds"] * (2 if preview else 1) > pixel_limit
                or resources["input_bytes"] > self.max_input_bytes
                or resources["clip_count"] > self.max_clip_count
                or resources["overlay_count"] > self.max_overlay_count
                or resources["max_output_bytes"] > self.max_output_bytes
                or resources["threads"] > self.max_threads
                or picture_timeout > self.max_timeout_seconds)


def is_accelerated_export(resources) -> bool:
    from app.media_encoder import DIRECT_EXPORT, hardware_encoder_name

    encoder = resources.get("picture_encoder")
    if (resources.get("kind") != "creation_render" or resources.get("picture_export") != DIRECT_EXPORT
            or "picture_fragment_unit" in resources or encoder is None):
        return False
    if encoder == "copy":
        return (resources.get("video_only") is True and "audio_mix" not in resources
                and resources.get("clip_count") == 1 and resources.get("overlay_count") == 0)
    return encoder == hardware_encoder_name()


@dataclass(frozen=True)
class ClipPreviewBudget(CpuRenderBudget):
    preparation_scope_digest: str | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        digest = self.preparation_scope_digest
        if digest is not None and (len(digest) != 64 or any(char not in "0123456789abcdef" for char in digest)):
            raise ValueError("Short preview needs a valid measured scope")


SCENE_PREPARATION_UNIT = "scene-window-prepare:v1"


def scene_resources_digest(resources: Mapping[str, object]) -> str:
    return hashlib.sha256(json.dumps(resources, sort_keys=True, separators=(",", ":"),
                                    allow_nan=False).encode()).hexdigest()


@dataclass(frozen=True)
class SceneWindowBudget:
    """Calibrated cap for one timed FFmpeg source-window decode."""

    allowed_source_codecs: tuple[str, ...]
    max_source_bytes: int
    max_source_width_px: int
    max_source_height_px: int
    max_source_frame_rate_fps: float
    max_scan_seconds: float
    max_output_sample_fps: float
    max_output_width_px: int
    max_output_frames: int
    max_threads: int
    max_timeout_seconds: float
    max_process_rss_bytes: int
    max_process_threads: int
    runtime_sample_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int
    bound_request_id: str | None = None
    bound_resources_digest: str | None = None
    bootstrap_plan_id: str | None = None

    def __post_init__(self) -> None:
        rates = (self.max_source_frame_rate_fps, self.max_scan_seconds,
                 self.max_output_sample_fps, self.max_timeout_seconds,
                 self.runtime_sample_seconds)
        if any(not math.isfinite(value) or value <= 0 for value in rates):
            raise ValueError("Scene timing and decode budgets must be finite and positive")
        integers = (self.max_source_bytes, self.max_source_width_px, self.max_source_height_px,
                    self.max_output_width_px, self.max_output_frames, self.max_threads,
                    self.max_process_rss_bytes, self.max_process_threads,
                    self.additional_memory_bytes, self.additional_disk_bytes)
        if (any(type(value) is not int or value <= 0 for value in integers)
                or not self.allowed_source_codecs
                or any(not isinstance(codec, str) or not codec or codec != codec.lower()
                       for codec in self.allowed_source_codecs)):
            raise ValueError("Scene codec and size budgets must be explicit and positive")
        if (self.additional_memory_bytes < self.max_process_rss_bytes
                or self.runtime_sample_seconds > 0.25):
            raise ValueError("Scene process monitor needs reserved memory and a bounded sample interval")
        if (self.bound_request_id is not None and self.bootstrap_plan_id is not None
                or (self.bound_resources_digest is None) != (
                    self.bound_request_id is None and self.bootstrap_plan_id is None)
                or any(value is not None and re.fullmatch(r"[0-9a-f]{32}", value) is None
                       for value in (self.bound_request_id, self.bootstrap_plan_id))
                or self.bound_resources_digest is not None
                    and re.fullmatch(r"[0-9a-f]{64}", self.bound_resources_digest) is None):
            raise ValueError("Scene preparation must bind one request or bootstrap plan and exact resources")


@dataclass(frozen=True)
class SceneRuntimeLimits:
    max_process_rss_bytes: int
    max_process_threads: int
    min_host_available_memory_bytes: int
    max_host_swap_used_bytes: int | None  # Legacy diagnostic only; never a live gate.
    sample_seconds: float
    memory_monitor: HostMemoryMonitor | None = None
    collect_cpu: bool = False
    cpu_policy: RuntimeCpuPolicy | None = None


@dataclass(frozen=True)
class RuntimeCpuPolicy:
    """Explicit OS scheduling mechanism and its device evidence; no CPU veto window."""
    mode: str
    evidence_reference: str
    nice: int | None = None

    def __post_init__(self):
        if not isinstance(self.evidence_reference, str) or not self.evidence_reference.strip():
            raise ValueError("运行CPU策略必须绑定本机实验证据")
        if self.mode == "darwin_background" and self.nice is None:
            return
        if self.mode == "darwin_nice" and type(self.nice) is int and 1 <= self.nice <= 20:
            return
        raise ValueError("运行CPU策略必须明确指定darwin_background或darwin_nice及正nice值")


def _cpu_counter():
    """Darwin cumulative CPU counters, with the actual read interval."""
    started = time.monotonic()
    counters = psutil.cpu_times()._asdict()
    cores = psutil.cpu_count(logical=True)
    finished = time.monotonic()
    if (set(counters) != {"user", "nice", "system", "idle"}
            or type(cores) is not int or cores <= 0 or finished < started
            or any(type(value) not in {int, float} or not math.isfinite(value) or value < 0
                   for value in counters.values())):
        raise ValueError("Darwin累计CPU计数不可核验")
    return {**counters, "logical_cpu_count": cores, "observed_monotonic": finished,
            "read_started_monotonic": started, "read_seconds": finished - started}


@dataclass(frozen=True)
class NarrationBudget:
    max_text_chars: int
    max_section_count: int
    max_reference_bytes: int
    max_duration_seconds: float
    max_output_bytes: int
    max_threads: int
    max_timeout_seconds: float
    max_process_rss_bytes: int
    max_process_threads: int
    runtime_sample_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int
    running_cpu_policy: RuntimeCpuPolicy | None = None
    # Legacy aggregate caps are not evidence for a single model invocation.
    input_scope: str = "legacy_stage"
    preparation_backend_identity: str | None = None
    preparation_shape_digest: str | None = None
    preparation_receipt_sha256: str | None = None

    def __post_init__(self) -> None:
        for name, value in vars(self).items():
            if name.startswith('preparation_'):
                if value is not None and (not isinstance(value, str) or len(value) != 64
                        or any(char not in '0123456789abcdef' for char in value)):
                    raise ValueError('Narration preparation binding must be a SHA256 identity')
                continue
            if name == "input_scope":
                if value not in {"legacy_stage", "single_call_experiment_v1", "single_call_preparation_v1", "single_call_prepared_v1"}:
                    raise ValueError("配音输入范围须为原阶段或明确的单次受控实验")
                continue
            if name == "running_cpu_policy":
                if value is not None and not isinstance(value, RuntimeCpuPolicy):
                    raise ValueError("配音运行CPU策略必须为显式RuntimeCpuPolicy")
                if value is not None and value.mode != "darwin_background":
                    raise ValueError("配音必须保留darwin_background策略")
                continue
            if name in {"max_duration_seconds", "max_timeout_seconds", "runtime_sample_seconds"}:
                if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
                    raise ValueError("Narration timing limits must be explicit positive values")
            elif type(value) is not int or value <= 0:
                raise ValueError("Narration limits must be explicit positive integers")
        if (self.additional_memory_bytes < self.max_process_rss_bytes
                or self.runtime_sample_seconds > 0.25):
            raise ValueError("Narration monitor needs reserved process memory and a bounded sample interval")
        if self.input_scope == 'single_call_prepared_v1' and any(getattr(self, name) is None for name in (
                'preparation_backend_identity', 'preparation_shape_digest', 'preparation_receipt_sha256')):
            raise ValueError('Prepared narration requires its backend, input shape and original receipt')


def narration_scope_basis(scope):
    return {'legacy_stage': 'legacy_stage',
        'single_call_experiment_v1': 'controlled_experiment_unverified_legacy_cap',
        'single_call_preparation_v1': 'bounded_model_preparation',
        'single_call_prepared_v1': 'recorded_model_preparation'}[scope]


def narration_write_volumes_valid(resources, budget):
    facts = resources.get('write_volumes')
    if not isinstance(facts, dict) or set(facts) != {'paths', 'reservations'}:
        return False
    paths, reservations = facts['paths'], facts['reservations']
    if (not isinstance(paths, dict) or not isinstance(reservations, dict)
            or set(paths) not in ({'database', 'temporary', 'model_cache'},
                                  {'database', 'temporary', 'model_cache', 'output'})
            or set(paths) != set(reservations)
            or any(not isinstance(path, str) or not Path(path).is_absolute() for path in paths.values())
            or any(type(value) is not int or value < 0 for value in reservations.values())):
        return False
    output = resources.get('max_output_bytes')
    return (type(output) is int and output > 0
        and reservations['temporary'] >= budget.additional_disk_bytes + (0 if 'output' in paths else output)
        and reservations.get('output', output) >= output
        and reservations['model_cache'] >= budget.additional_disk_bytes)


@dataclass(frozen=True)
class PresenterBudget:
    max_section_count: int
    max_input_bytes: int
    max_duration_seconds: float
    max_output_bytes: int
    max_threads: int
    max_timeout_seconds: float
    max_process_rss_bytes: int
    max_process_threads: int
    runtime_sample_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int
    bound_model_id: str | None = None
    max_source_width_px: int | None = None
    max_source_height_px: int | None = None
    preparation_scope: str | None = None

    def __post_init__(self) -> None:
        shape_fields = ("bound_model_id", "max_source_width_px", "max_source_height_px", "preparation_scope")
        shape = tuple(getattr(self, name) for name in shape_fields)
        if any(value is not None for value in shape):
            if (not isinstance(self.bound_model_id, str) or not self.bound_model_id
                    or type(self.max_source_width_px) is not int or self.max_source_width_px <= 0
                    or type(self.max_source_height_px) is not int or self.max_source_height_px <= 0
                    or self.preparation_scope not in {"windowed_probe_v1", "windowed_measured_v1"}
                    or self.max_section_count != 1):
                raise ValueError("Presenter preparation requires an explicit model and source shape")
        for name, value in vars(self).items():
            if name in shape_fields:
                continue
            if name in {"max_duration_seconds", "max_timeout_seconds", "runtime_sample_seconds"}:
                if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
                    raise ValueError("Presenter timing limits must be explicitly positive")
            elif type(value) is not int or value <= 0:
                raise ValueError("Presenter limits must be explicit positive integers")
        if self.additional_memory_bytes < self.max_process_rss_bytes or self.runtime_sample_seconds > 0.25:
            raise ValueError("Presenter monitor needs reserved process memory and bounded sampling")


def presenter_scope_fields(budget: PresenterBudget, model_id: str) -> dict[str, object]:
    if budget.preparation_scope is None:
        return {}
    if model_id != budget.bound_model_id:
        raise ValueError("人物请求的模型与设备实测模型不一致。")
    return {
        "presenter_preparation_scope": budget.preparation_scope,
        "presenter_model_id": model_id,
        "presenter_shape_digest": budget_identity(budget),
        "presenter_source_width_px": budget.max_source_width_px,
        "presenter_source_height_px": budget.max_source_height_px,
    }


def presenter_scope_matches(resources, budget: PresenterBudget) -> bool:
    return all(resources.get(name) == value for name, value in
               presenter_scope_fields(budget, budget.bound_model_id).items())


@dataclass(frozen=True)
class MontageBudget:
    max_section_count: int
    max_asset_count: int
    max_input_bytes: int
    max_output_bytes: int
    max_timeout_seconds: float
    additional_memory_bytes: int
    preparation_basis_digest: str | None = None

    def __post_init__(self) -> None:
        for name, value in vars(self).items():
            if name == 'preparation_basis_digest':
                if value is not None and (not isinstance(value, str) or re.fullmatch('[0-9a-f]{64}', value) is None):
                    raise ValueError('Prepared montage needs its exact task input basis')
                continue
            if name == "max_timeout_seconds":
                if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
                    raise ValueError("Montage timing limit must be explicitly positive")
            elif type(value) is not int or value <= 0:
                raise ValueError("Montage limits must be explicit positive integers")


def montage_scope_digest(task_id, dependency_digest, manifest_sha256, authorized_asset_ids):
    basis = {'task_id': task_id, 'dependency_digest': dependency_digest, 'manifest_sha256': manifest_sha256,
             'authorized_asset_ids': sorted(authorized_asset_ids)}
    return hashlib.sha256(json.dumps(basis, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


@dataclass(frozen=True)
class CpuAudioBudget:
    max_input_count: int
    max_input_bytes: int
    max_source_duration_seconds: float
    max_output_duration_seconds: float
    max_sample_rate: int
    max_channels: int
    max_output_bytes: int
    max_threads: int
    max_timeout_seconds: float
    max_process_rss_bytes: int
    max_process_threads: int
    runtime_sample_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int

    def __post_init__(self):
        for name, value in vars(self).items():
            if name.endswith("seconds"):
                if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
                    raise ValueError("CPU audio timing limits must be explicitly positive")
            elif type(value) is not int or value <= 0:
                raise ValueError("CPU audio limits must be explicitly positive integers")
        if self.additional_memory_bytes < self.max_process_rss_bytes or self.runtime_sample_seconds > .25:
            raise ValueError("CPU audio needs reserved process memory and bounded sampling")


@dataclass(frozen=True)
class NativeCommandBudget:
    """Explicitly configured finite task process envelope; no borrowed defaults."""
    max_input_bytes: int
    max_output_bytes: int
    max_file_count: int
    max_stdout_bytes: int
    max_stderr_bytes: int
    max_threads: int
    max_timeout_seconds: float
    max_process_rss_bytes: int
    max_process_threads: int
    runtime_sample_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int

    def __post_init__(self):
        for name,value in vars(self).items():
            if type(value) not in ({int,float} if name.endswith('seconds') else {int}) or not math.isfinite(value) or value<=0:
                raise ValueError('Native command limits require positive configured values')
        if self.additional_memory_bytes<self.max_process_rss_bytes or self.runtime_sample_seconds>.25:
            raise ValueError('Native command process monitoring needs reserved memory and bounded sampling')


@dataclass(frozen=True)
class MediaScriptBudget:
    """Device-calibrated single-process Python/Pillow envelope; no defaults."""

    max_script_bytes: int
    max_parameters_bytes: int
    max_input_count: int
    max_input_bytes: int
    max_output_count: int
    max_width_px: int
    max_height_px: int
    max_output_pixels: int
    max_output_bytes: int
    max_stdout_bytes: int
    max_stderr_bytes: int
    max_threads: int
    max_timeout_seconds: float
    max_process_rss_bytes: int
    max_process_threads: int
    runtime_sample_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int

    def __post_init__(self):
        for name, value in vars(self).items():
            if name.endswith("seconds"):
                if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
                    raise ValueError("Media script timing limits must be explicitly positive")
            elif type(value) is not int or value < (0 if name in {"max_input_count", "max_input_bytes"} else 1):
                raise ValueError("Media script limits need positive integers or an explicit zero-input scope")
        if self.additional_memory_bytes < self.max_process_rss_bytes or self.runtime_sample_seconds > .25:
            raise ValueError("Media script needs reserved process memory and bounded sampling")


@dataclass(frozen=True)
class ObservationBudget:
    """Measured local FFmpeg + Apple Vision envelope; no inferred defaults."""
    worker_sha256: str
    max_samples: int
    max_width_px: int
    max_height_px: int
    max_input_bytes: int
    max_source_pixels: int
    max_output_bytes: int
    max_threads: int
    max_timeout_seconds: float
    max_process_rss_bytes: int
    max_process_threads: int
    runtime_sample_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int

    def __post_init__(self):
        if (not isinstance(self.worker_sha256, str) or len(self.worker_sha256) != 64
                or any(value not in "0123456789abcdef" for value in self.worker_sha256)):
            raise ValueError("Output observation needs the measured OCR worker digest")
        for name, value in vars(self).items():
            if name == "worker_sha256":
                continue
            if name.endswith("seconds"):
                if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
                    raise ValueError("Observation timings must be explicitly finite and positive")
            elif type(value) is not int or value <= 0:
                raise ValueError("Observation limits must be explicitly positive integers")
        if (self.max_samples > 3 or self.max_width_px > 1280 or self.max_height_px > 1280
                or self.additional_memory_bytes < self.max_process_rss_bytes or self.runtime_sample_seconds > .25):
            raise ValueError("Observation needs bounded frames, reserved process memory and bounded sampling")


@dataclass(frozen=True)
class MaterialVisualQueryBudget:
    """One explicitly calibrated isolated Chinese-CLIP text-query envelope."""

    model_id: str
    model_version: str
    max_query_chars: int
    max_timeout_seconds: float
    max_stdout_bytes: int
    max_stderr_bytes: int
    max_output_file_bytes: int
    max_threads: int
    max_process_rss_bytes: int
    max_process_threads: int
    runtime_sample_seconds: float
    additional_memory_bytes: int
    additional_disk_bytes: int

    def __post_init__(self):
        if (self.model_id != CHINESE_CLIP_VIT_B16.id
                or self.model_version != visual_feature_version(self.model_id)):
            raise ValueError("Material visual query calibration must bind the pinned Chinese-CLIP version")
        for name, value in vars(self).items():
            if name in {"model_id", "model_version"}:
                continue
            if name.endswith("seconds"):
                if type(value) not in {int, float} or not math.isfinite(value) or value <= 0:
                    raise ValueError("Material visual query timings must be explicitly finite and positive")
            elif type(value) is not int or value <= 0:
                raise ValueError("Material visual query limits must be explicitly positive integers")
        if (self.max_query_chars > 120 or self.max_process_threads < self.max_threads
                or self.runtime_sample_seconds > .25
                or self.additional_memory_bytes < self.max_process_rss_bytes
                or self.additional_disk_bytes < self.max_output_file_bytes):
            raise ValueError("Material visual query requires bounded text, reserved memory/disk and process monitoring")

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(asdict(self), sort_keys=True).encode()).hexdigest()

    @property
    def execution_limits(self) -> VisualQueryExecutionLimits:
        return VisualQueryExecutionLimits(self.max_timeout_seconds, self.max_stdout_bytes,
            self.max_stderr_bytes, self.max_output_file_bytes, self.max_threads)


def material_visual_query_resources(budget: MaterialVisualQueryBudget, *, query_chars: int) -> dict[str, object]:
    if type(query_chars) is not int or not 1 <= query_chars <= budget.max_query_chars:
        raise ValueError("视觉查询长度超出已标定范围")
    return {"kind": "material_visual_query", "model_id": budget.model_id,
        "model_version": budget.model_version, "query_chars": query_chars, "text_count": 1,
        "execution_limits": asdict(budget.execution_limits), "budget_digest": budget.digest}


def material_visual_query_refusal(resources, budget: MaterialVisualQueryBudget | None) -> str | None:
    if budget is None:
        return "material_visual_query_budget_unavailable"
    if resources.get("budget_digest") != budget.digest:
        return "material_visual_query_profile_changed"
    if (resources.get("model_id") != budget.model_id or resources.get("model_version") != budget.model_version
            or type(resources.get("text_count")) is not int or resources["text_count"] != 1
            or type(resources.get("query_chars")) is not int or resources["query_chars"] <= 0):
        return "material_visual_query_fields_invalid"
    if resources["query_chars"] > budget.max_query_chars:
        return "declared_resources_exceed_budget"
    expected = material_visual_query_resources(budget, query_chars=resources["query_chars"])
    # Exact field/type agreement prevents bool/float aliases and unsealed purpose additions.
    if (resources != expected or json.dumps(resources, sort_keys=True) != json.dumps(expected, sort_keys=True)):
        return "material_visual_query_fields_invalid"
    return None


@dataclass(frozen=True)
class HostBudget:
    max_cpu_percent: float
    min_available_memory_bytes: int
    max_swap_used_bytes: int | None  # Legacy configuration retained only for historical diagnostics.
    min_free_disk_bytes: int
    max_disk_io_bytes_per_second: int | None
    max_unit_input_bytes: int
    sample_seconds: float = 0.1
    cpu_render: CpuRenderBudget | None = None
    scene_window: SceneWindowBudget | None = None
    narration: NarrationBudget | None = None
    montage: MontageBudget | None = None
    presenter: PresenterBudget | None = None
    presenter_cpu_render: CpuRenderBudget | None = None
    cpu_audio: CpuAudioBudget | None = None
    media_script: MediaScriptBudget | None = None
    native_command: NativeCommandBudget | None = None
    observation: ObservationBudget | None = None
    clip_preview: CpuRenderBudget | None = None
    quality: QualityBudget | None = None
    cover: CoverBudget | None = None
    material_visual_query: MaterialVisualQueryBudget | None = None
    memory_policy: MemoryPolicy | None = None
    packet_copy: PacketCopyBudget | None = None
    audio_encode: AudioEncodeBudget | None = None
    final_mux: FinalMuxBudget | None = None

    def __post_init__(self) -> None:
        if not (0 < self.max_cpu_percent <= 100 and self.sample_seconds > 0):
            raise ValueError("CPU budget and sample interval must be positive")
        if any(value < 0 for value in (
            self.min_available_memory_bytes,
            self.min_free_disk_bytes, self.max_unit_input_bytes,
        )):
            raise ValueError("Host budget cannot contain negative limits")
        if self.max_disk_io_bytes_per_second is not None and (type(self.max_disk_io_bytes_per_second) is not int or self.max_disk_io_bytes_per_second < 0):
            raise ValueError("Disk IO threshold must be nonnegative bytes per second or explicitly observation-only")
        if (self.cpu_render is not None or self.presenter_cpu_render is not None or self.clip_preview is not None) and self.sample_seconds > .25:
            raise ValueError("CPU render needs a bounded process sampling interval")
        for name, kind in (('audio_encode', AudioEncodeBudget), ('final_mux', FinalMuxBudget)):
            operation = getattr(self, name)
            if operation is not None and (type(operation) is not kind
                    or self.min_available_memory_bytes == 0 or self.min_free_disk_bytes == 0):
                raise ValueError('Audio delivery requires its own process policy and host headroom')
        if self.packet_copy is not None and (not isinstance(self.packet_copy, PacketCopyBudget)
                or self.min_available_memory_bytes == 0 or self.min_free_disk_bytes == 0):
            raise ValueError("Packet copy requires an explicit process policy and host headroom")
        if self.scene_window is not None and (
            self.min_available_memory_bytes == 0 or self.min_free_disk_bytes == 0
        ):
            raise ValueError("Scene decode requires explicit host memory and disk headroom")
        if self.media_script is not None and (
            self.min_available_memory_bytes == 0 or self.min_free_disk_bytes == 0
        ):
            raise ValueError("Media script requires explicit host memory and disk headroom")
        if self.observation is not None and (self.min_available_memory_bytes == 0 or self.min_free_disk_bytes == 0):
            raise ValueError("Output observation requires explicit host memory and disk headroom")
        if self.material_visual_query is not None and (self.min_available_memory_bytes == 0 or self.min_free_disk_bytes == 0):
            raise ValueError("Material visual query requires explicit host memory and disk headroom")


# Per-kind static caps. These are the device-calibrated upper bounds a declared
# resource kind may request; the live sampled ceiling (see sample_host_capacity)
# can only lower them, never raise them.
CREATION_RENDER_SOURCE_DURATION_S_MAX = 3600.0
CREATION_RENDER_INPUT_COUNT_MAX = 64
CREATION_RENDER_CPU_THREADS_MAX = 16
CREATION_RENDER_WALL_CLOCK_S_MAX = 7200.0
MAT_SCENE_PROBE_CPU_THREADS_MAX = 8
MAT_SCENE_PROBE_WALL_CLOCK_S_MAX = 3600.0
MAT_SCENE_PROBE_MAX_SOURCE_DURATION_S_MAX = 1800.0
MAT_SCENE_PROBE_SAMPLING_FPS_MAX = 30.0


class ResourceSamplingUnavailable(RuntimeError):
    """Real host sampling could not complete; no budget is fabricated."""


class ResourceAdmissionRejected(ValueError):
    """A declared resource request was rejected; the reason is user-readable."""


@dataclass(frozen=True)
class ResourceField:
    """One declared input dimension with its inclusive value range."""

    name: str
    value_type: type  # int or float
    min_value: int | float
    max_value: int | float


@dataclass(frozen=True)
class ResourceKindSpec:
    """Declared dimensions and per-item caps for one resource kind."""

    name: str
    fields: tuple[ResourceField, ...]


@dataclass(frozen=True)
class HostCapacity:
    """A conservative snapshot of the live host, derived from real sampling."""

    cpu_count: int
    cpu_threads_ceiling: int
    available_memory_bytes: int
    load_avg_1m: float | None


@dataclass(frozen=True)
class ResourceAdmission:
    """The deterministic budget handed back for a legal declared request."""

    kind: str
    granted: dict[str, int | float]
    cpu_threads_ceiling: int
    available_memory_bytes: int
    load_avg_1m: float | None


def presenter_render_total_timeout(picture_seconds: float, audio_seconds: float) -> float:
    """Reserve sequential work under the existing wall-clock ceiling."""
    return min(CREATION_RENDER_WALL_CLOCK_S_MAX, picture_seconds + audio_seconds)


_RESOURCE_KINDS: Mapping[str, ResourceKindSpec] = {
    "creation_render": ResourceKindSpec("creation_render", (
        ResourceField("source_duration_s", float, 0.0, CREATION_RENDER_SOURCE_DURATION_S_MAX),
        ResourceField("input_count", int, 1, CREATION_RENDER_INPUT_COUNT_MAX),
        ResourceField("cpu_threads", int, 1, CREATION_RENDER_CPU_THREADS_MAX),
        ResourceField("wall_clock_s", float, 0.0, CREATION_RENDER_WALL_CLOCK_S_MAX),
    )),
    "mat_scene_probe": ResourceKindSpec("mat_scene_probe", (
        ResourceField("cpu_threads", int, 1, MAT_SCENE_PROBE_CPU_THREADS_MAX),
        ResourceField("wall_clock_s", float, 0.0, MAT_SCENE_PROBE_WALL_CLOCK_S_MAX),
        ResourceField("max_source_duration_s", float, 0.0, MAT_SCENE_PROBE_MAX_SOURCE_DURATION_S_MAX),
        ResourceField("sampling_fps", float, 0.0, MAT_SCENE_PROBE_SAMPLING_FPS_MAX),
    )),
}


def resource_kinds() -> Mapping[str, ResourceKindSpec]:
    """The declared resource kind registry (creation_render, mat_scene_probe)."""
    return _RESOURCE_KINDS


def sample_host_capacity(*, thread_margin: int = 1) -> HostCapacity:
    """Sample the real host and derive a conservative thread ceiling.

    ``cpu_threads_ceiling`` is ``cpu_count - thread_margin`` (minimum 1), leaving
    headroom for the host itself. Sampling that cannot complete raises
    :class:`ResourceSamplingUnavailable` rather than fabricating a budget.
    """
    if thread_margin < 0:
        raise ValueError("thread margin must be nonnegative")
    try:
        cores = psutil.cpu_count(logical=True)
        memory = psutil.virtual_memory()
    except (OSError, psutil.Error, AttributeError) as exc:
        raise ResourceSamplingUnavailable("host CPU/memory sampling is unavailable") from exc
    if not isinstance(cores, int) or cores <= 0 or memory is None:
        raise ResourceSamplingUnavailable("host CPU/memory sampling returned no usable values")
    try:
        load = os.getloadavg()[0] if hasattr(os, "getloadavg") else None
    except (OSError, AttributeError):
        load = None
    return HostCapacity(
        cpu_count=cores,
        cpu_threads_ceiling=max(1, cores - thread_margin),
        available_memory_bytes=int(memory.available),
        load_avg_1m=load,
    )


def admit_resource(kind: str, request: Mapping[str, object],
                   *, capacity: HostCapacity) -> ResourceAdmission:
    """Admit a declared resource request; reject with a readable reason otherwise.

    A legal request returns a deterministic :class:`ResourceAdmission`. Nothing
    is silently truncated: an undeclared field, an over-limit value, a type
    mismatch, or a missing field raises :class:`ResourceAdmissionRejected`.
    """
    spec = _RESOURCE_KINDS.get(kind)
    if spec is None:
        raise ResourceAdmissionRejected(f"unknown resource kind: {kind!r}")
    declared = {field.name for field in spec.fields}
    unknown = sorted(set(request) - declared)
    if unknown:
        raise ResourceAdmissionRejected(f"undeclared field(s): {', '.join(unknown)}")
    granted: dict[str, int | float] = {}
    for field in spec.fields:
        if field.name not in request:
            raise ResourceAdmissionRejected(f"missing required field: {field.name}")
        value = request[field.name]
        if field.value_type is int:
            if type(value) is not int:
                raise ResourceAdmissionRejected(
                    f"field {field.name} must be an integer, got {type(value).__name__}")
        else:
            if type(value) not in (int, float) or not math.isfinite(value):
                raise ResourceAdmissionRejected(
                    f"field {field.name} must be a finite number, got {value!r}")
        if not (field.min_value <= value <= field.max_value):
            raise ResourceAdmissionRejected(
                f"field {field.name}={value} outside [{field.min_value}, {field.max_value}]")
        granted[field.name] = value
    threads = int(granted["cpu_threads"])
    if threads > capacity.cpu_threads_ceiling:
        raise ResourceAdmissionRejected(
            f"cpu_threads={threads} exceeds sampled host ceiling {capacity.cpu_threads_ceiling}")
    return ResourceAdmission(
        kind=kind,
        granted=granted,
        cpu_threads_ceiling=capacity.cpu_threads_ceiling,
        available_memory_bytes=capacity.available_memory_bytes,
        load_avg_1m=capacity.load_avg_1m,
    )


@dataclass(frozen=True)
class HostResourceDecision:
    """One probe call's verdict and evidence; never a cached readiness fact."""

    verdict: bool | None
    declared: dict[str, object]
    checks: dict[str, dict[str, object]]
    reason: str | None = None
    observed_interval_seconds: float | None = None

    def diagnostic_payload(self) -> dict:
        """Private numeric evidence only: no paths, request text or raw errors."""
        numeric_fields = {
            "actual", "minimum", "maximum", "passed", "delta_bytes", "window_seconds",
            "required_window_seconds", "window_complete", "sample_started_monotonic",
            "sample_finished_monotonic", "sample_interval_seconds", "window_started_monotonic",
            "window_finished_monotonic", "finite_byte_budget", "verdict", "required_available_bytes",
            "required_commit_headroom_bytes", "stable_elapsed_seconds", "recovery_required_seconds",
            "max_sample_gap_seconds", "system_reserve_bytes", "additional_memory_bytes",
            "interval_seconds", "diagnostic_only", "total_cpu_seconds_delta", "busy_cpu_seconds_delta",
        }
        def numbers(value):
            return {key: item for key, item in value.items() if key in numeric_fields
                and (item is None or type(item) is bool or
                     type(item) in {int, float} and math.isfinite(item))}
        checks = {}
        for name, check in self.checks.items():
            metric = "disk_free_bytes" if name.startswith("disk_free_bytes:") else name
            if metric not in {"cpu_percent", "cpu_observation", "available_memory_bytes", "commit_headroom_bytes",
                              "disk_io_bytes_per_second", "disk_free_bytes", "memory_policy", "memory_pressure"}:
                continue
            item = numbers(check)
            if metric == "cpu_observation":
                if check.get("state") in {"ready", "unknown"}:
                    item["state"] = check["state"]
                for endpoint in ("previous_endpoint", "current_endpoint"):
                    if isinstance(check.get(endpoint), dict):
                        item[endpoint] = {key: value for key, value in check[endpoint].items()
                            if key in {"user", "nice", "system", "idle", "logical_cpu_count",
                                "observed_monotonic", "read_started_monotonic", "read_seconds"}
                            and type(value) in {int, float} and math.isfinite(value)}
            if metric == "memory_policy":
                sample = check.get("sample", {})
                item["sample"] = {key: sample[key] for key in (
                    "observed_monotonic", "available_bytes", "commit_headroom_bytes")
                    if key in sample and (sample[key] is None or
                        type(sample[key]) in {int, float} and math.isfinite(sample[key]))}
                stamp = sample.get("observed_at_utc")
                if isinstance(stamp, str) and re.fullmatch(r"[0-9TZ:+.\-]+", stamp):
                    item["sample"]["observed_at_utc"] = stamp
                for key, allowed in (("platform", {"darwin", "win32", "linux"}),
                                     ("pressure", {"normal", "warning", "critical", "unknown"})):
                    if sample.get(key) in allowed:
                        item["sample"][key] = sample[key]
                pressure = sample.get("facts", {}).get("pressure", {})
                if type(pressure.get("native_value")) is int:
                    item["sample"]["native_pressure_value"] = pressure["native_value"]
                reset = check.get("recovery_reset")
                if isinstance(reset, dict):
                    evidence = {key: value for key, value in reset.items()
                        if key in {"previous_observed_monotonic", "observed_monotonic", "interval_seconds",
                                   "previous_available_bytes", "available_bytes", "system_reserve_bytes"}
                        and (value is None or type(value) in {int, float} and math.isfinite(value))}
                    for key in ("previous_pressure", "pressure"):
                        if reset.get(key) in {"normal", "warning", "critical", "unknown"}:
                            evidence[key] = reset[key]
                    if reset.get("source") in {"background_observer", "host_probe", "child_guard", "other"}:
                        evidence["source"] = reset["source"]
                    reason = reset.get("reason")
                    if isinstance(reason, str) and re.fullmatch(r"memory_[a-z_]+|initial_observation|clock_regressed", reason):
                        evidence["reason"] = reason
                    item["recovery_reset"] = evidence
            if metric == "disk_free_bytes":
                checks.setdefault(metric, []).append(item)
            else:
                checks[metric] = item
        reason = self.reason.partition(":")[0] if self.reason else None
        return {"verdict": self.verdict,
            "reason": reason if reason is None or re.fullmatch(r"[a-z_]+", reason) else None,
            "observed_interval_seconds": self.observed_interval_seconds, "checks": checks}


class HostResourceRefusal(RecoveryBlocked):
    """Carry the exact refusing observation through the existing failure path."""

    def __init__(self, decision: HostResourceDecision) -> None:
        self.decision = decision
        labels = {
            "cpu_percent": ("CPU占用", "%"),
            "available_memory_bytes": ("可用内存", "字节"),
            "swap_used_bytes": ("交换空间已用量", "字节"),
            "disk_io_bytes_per_second": ("磁盘读写速率", "字节/秒"),
            "size_bytes": ("输入大小", "字节"),
            "text_chars": ("配音文字数量", "字"),
            "query_chars": ("画面查询文字数量", "字"),
            "memory_policy": ("内存压力与恢复", ""),
            "memory_pressure": ("操作系统内存压力", "状态"),
            "commit_headroom_bytes": ("Windows提交余量", "字节"),
            "section_count": ("段落数量", "段"),
            "reference_bytes": ("参考音频大小", "字节"),
            "duration_seconds": ("配音时长", "秒"),
            "max_output_bytes": ("输出大小", "字节"),
            "threads": ("线程数量", "个"),
            "timeout_seconds": ("阶段时限", "秒"),
            "asset_count": ("素材数量", "个"),
            "input_bytes": ("素材输入大小", "字节"),
        }
        reasons = {
            "cpu_policy_unavailable": "CPU调度策略尚未准备",
            "cpu_policy_platform_unsupported": "当前平台尚无已核验的CPU调度适配",
            "io_window_incomplete": "磁盘持续观察窗口尚未完成",
            "io_observation_gap": "运行中磁盘持续观察间隔超出窗口",
            "disk_devices_changed": "磁盘采样设备集合变化",
            "disk_io_before_unavailable": "采样前的磁盘读写计数不可读取",
            "disk_io_after_unavailable": "采样后的磁盘读写计数不可读取",
            "sample_interval_nonpositive": "磁盘负载采样时长无效",
            "disk_io_counters_regressed": "磁盘读写计数回退，无法确认当前负载",
            "render_budget_or_execution_mode_unavailable": "成片预算或执行模式不可用",
            "render_numeric_fields_invalid": "成片时长或阶段时限无效",
            "render_integer_fields_invalid": "成片输入的数量或大小字段无效",
            "render_required_fields_zero": "成片必需的尺寸、数量或线程为零",
            "audio_budget_or_execution_mode_unavailable": "CPU 音频预算尚未标定或执行模式不可用",
            "audio_resource_fields_invalid": "CPU 音频资源声明缺失或无效",
            "audio_probe_contract_missing": "CPU 音频缺少固定输入与先探测再解码约定",
            "stage_budget_unavailable": "当前阶段的专属设备预算尚未标定",
            "stage_execution_mode_unavailable": "当前阶段的执行模式不受支持",
            "media_script_budget_or_execution_mode_unavailable": "隔离脚本预算未标定或执行模式不可用",
            "media_script_digest_invalid": "隔离脚本的封存摘要无效",
            "media_script_resource_fields_invalid": "隔离脚本资源声明无效",
            "material_size_invalid": "素材输入大小无效",
            "scene_budget_or_source_codec_unavailable": "场景预算或源视频编码不可用",
            "scene_fields_invalid": "场景检测的输入声明无效",
            "scene_output_sampling_contract_invalid": "场景采样数量与输入时长不一致",
            "unsupported_resource_kind": "当前阶段的资源类型不受支持",
            "material_visual_query_budget_unavailable": "素材画面查询专属预算尚未标定",
            "material_visual_query_profile_changed": "素材画面查询标定已变化，原声明不可执行",
            "material_visual_query_fields_invalid": "素材画面查询的模型、长度或执行声明不一致",
            "memory_policy_unavailable": "当前平台的内存压力与恢复策略尚未准备",
            "memory_pressure_critical": "操作系统报告严重内存压力",
            "memory_headroom_insufficient": "当前可用内存低于系统保留余量",
            "memory_task_budget_insufficient": "当前余量不满足此任务新增需求，其他可运行任务仍可推进",
            "memory_task_commit_budget_insufficient": "当前Windows提交余量不满足此任务新增需求",
            "memory_commit_headroom_insufficient": "Windows系统提交安全余量不足",
            "memory_commit_measurement_unavailable": "Windows提交余量测量不可用",
            "memory_commit_budget_unavailable": "当前任务的Windows提交增量预算尚未准备",
            "memory_measurement_unavailable": "当前平台的内存压力测量不可用",
            "memory_observation_stale": "内存压力观测不连续或已过期",
            "memory_observation_gap": "实际观测间隔超出策略范围，正在重新建立稳定窗口",
            "memory_recovery_stabilizing": "内存压力恢复正在等待已标定的稳定窗口",
            "granted_resources_unreadable": "当前许可的阶段资源记录不可读取",
            "declared_resources_exceed_budget": "阶段输入超出已标定的设备预算",
            "narration_single_call_scope_unavailable": "配音单次受控实验的输入范围尚未明确",
        }
        details = []
        for metric, check in decision.checks.items():
            if metric == 'write_volumes':
                reported = set()
                for volume in check.values():
                    if volume.get('passed') is False and volume['volume_id'] not in reported:
                        reported.add(volume['volume_id'])
                        details.append(f"产物写入磁盘可用空间为{volume['actual']}字节，至少需要{volume['minimum']}字节")
                continue
            if check.get("passed") is not False:
                continue
            if metric in {"memory_policy", "memory_pressure"}:
                details.append(f"{labels[metric][0]}：{check.get('actual', check.get('value', 'unknown'))}")
                continue
            label, unit = (("目标磁盘可用空间", "字节") if metric.startswith("disk_free_bytes:")
                           else labels[metric])
            bound = (f"至少需要{check['minimum']}{unit}" if "minimum" in check else
                     f"上限{check['maximum']}{unit}")
            details.append(f"{label}为{check['actual']}{unit}，{bound}")
        if not details and decision.reason:
            metric = decision.reason.partition(":")[0]
            if metric == "disk_free_bytes":
                details.append("目标磁盘可用空间不可读取")
            elif metric in labels:
                details.append(f"{labels[metric][0]}不可读取")
            elif metric == "stage_field_invalid":
                details.append(f"{labels[decision.reason.split(':', 1)[1]][0]}声明无效")
            else:
                details.append(reasons[decision.reason])
        elif decision.reason in reasons and decision.reason.startswith(("memory_", "cpu_")):
            details.append(reasons[decision.reason])
        super().__init__("运行中资源未知或不足，须在安全边界让出：" + "；".join(details)
                         + "。请检查本机资源与该阶段预算后再试，当前任务保持。")

    @property
    def recoverable_pressure(self) -> bool:
        if self.decision.verdict is None and self.decision.reason in {
            "memory_measurement_unavailable", "memory_observation_stale", "memory_observation_gap", "memory_commit_measurement_unavailable",
            "io_observation_gap",
        }:
            return True
        if self.decision.verdict is not False or self.decision.reason not in {
            None, "memory_pressure_critical", "memory_headroom_insufficient",
            "memory_commit_headroom_insufficient", "memory_recovery_stabilizing",
            "memory_task_budget_insufficient", "memory_task_commit_budget_insufficient",
        }:
            return False
        failed = [name for name, check in self.decision.checks.items() if check.get("passed") is False]
        return bool(failed) and all(name in {
            "cpu_percent", "available_memory_bytes", "memory_pressure", "memory_policy",
            "commit_headroom_bytes", "disk_io_bytes_per_second",
        } or name.startswith("disk_free_bytes:") for name in failed)



AUDIO_RESOURCE_LIMITS = {"input_count": "max_input_count", "input_bytes": "max_input_bytes",
              "source_duration_limit_seconds": "max_source_duration_seconds",
              "output_duration_limit_seconds": "max_output_duration_seconds",
              "source_sample_rate_limit": "max_sample_rate", "source_channels_limit": "max_channels",
              "output_sample_rate_limit": "max_sample_rate", "output_channels_limit": "max_channels",
              "max_output_bytes": "max_output_bytes", "threads": "max_threads",
              "timeout_seconds": "max_timeout_seconds"}


PCM_ASSEMBLY_MODE = 'cpu_pcm_wav_assembly'
PCM_METADATA_MAX_BYTES = 16 * 1024


def pcm_assembly_fields_valid(resources, audio):
    """The fixed PCM declaration has separate absolute and incremental caps."""
    baseline = resources.get('pcm_assembly')
    if not isinstance(baseline, dict) or set(baseline) != {
            'work_path','receipt_path','file_identity','committed_pcm_bytes','committed_pcm_sha256',
            'max_new_bytes','header_bytes_allowance','absolute_max_output_bytes'}:
        return False
    for key in ('committed_pcm_bytes','max_new_bytes','header_bytes_allowance','absolute_max_output_bytes'):
        if type(baseline[key]) is not int or baseline[key] < 0:
            return False
    previous = baseline['committed_pcm_bytes']
    identity = baseline['file_identity']
    if previous % 2 or not isinstance(baseline['committed_pcm_sha256'],str) or not re.fullmatch(r'[0-9a-f]{64}',baseline['committed_pcm_sha256']):
        return False
    if identity is None:
        if previous or baseline['header_bytes_allowance'] != 44 or baseline['committed_pcm_sha256'] != hashlib.sha256(b'').hexdigest():
            return False
    elif (not isinstance(identity,dict) or set(identity) != {'device','inode'}
            or any(type(identity[key]) is not int or identity[key] < 0 for key in identity)
            or not identity['inode'] or baseline['header_bytes_allowance'] != 8):
        return False
    if (not baseline['max_new_bytes'] or baseline['max_new_bytes'] > resources['max_output_bytes']
            or not 44 + previous <= baseline['absolute_max_output_bytes'] <= audio.max_output_bytes
            or baseline['absolute_max_output_bytes'] != resources['max_output_bytes']):
        return False
    if not all(isinstance(baseline[key],str) and Path(baseline[key]).is_absolute() for key in ('work_path','receipt_path')):
        return False
    work, receipt = Path(baseline['work_path']), Path(baseline['receipt_path'])
    if work.parent != receipt.parent or len({str(work),str(receipt),str(work)+'.sealed.json'}) != 3:
        return False
    inputs, sources = resources.get('inputs'), resources.get('pcm_sources')
    if (not isinstance(inputs,list) or not isinstance(sources,list) or not 1 <= len(sources) <= audio.max_input_count - int(identity is not None)
            or len(inputs) != len(sources) + (identity is not None) or len(inputs) != resources['input_count']):
        return False
    if any(not isinstance(item,dict) or type(item.get('size_bytes')) is not int or item['size_bytes'] <= 0
           or item.get('sample_rate') != 24000 or item.get('channels') != 1 for item in inputs):
        return False
    return (sum(item['size_bytes'] for item in inputs) == resources['input_bytes']
        and type(resources.get('merge_final')) is bool
        and isinstance(resources.get('merge_source_digest'),str)
        and re.fullmatch(r'[0-9a-f]{64}',resources['merge_source_digest']) is not None)


def audio_resource_refusal(resources, audio):
    """Reuse one calibrated CPU-audio declaration check in previews and render."""
    if audio is None or resources.get("execution_mode") not in {"cpu_ffmpeg", PCM_ASSEMBLY_MODE}:
        return (None, "audio_budget_or_execution_mode_unavailable")
    for name, limit in AUDIO_RESOURCE_LIMITS.items():
        value = resources.get(name)
        numeric = name.endswith("seconds")
        if (type(value) not in ({int, float} if numeric else {int})
                or not math.isfinite(value) or value < 0
                or (value == 0 and name not in {"input_count", "input_bytes"})):
            return (None, "audio_resource_fields_invalid")
        if value > getattr(audio, limit):
            return (False, "declared_resources_exceed_budget")
    pcm = resources.get('execution_mode') == PCM_ASSEMBLY_MODE
    if resources.get("input_policy") != ('fixed_pcm_header' if pcm else 'probe_then_bounded_decode') or not isinstance(resources.get("inputs"), list):
        return (None, "audio_probe_contract_missing")
    if pcm and not pcm_assembly_fields_valid(resources,audio):
        return (None, 'audio_resource_fields_invalid')
    if "dynamic_input_count_limit" in resources or "dynamic_input_bytes_limit" in resources:
        for name, actual, cap in (("dynamic_input_count_limit", "input_count", audio.max_input_count),
                                  ("dynamic_input_bytes_limit", "input_bytes", audio.max_input_bytes)):
            value = resources.get(name)
            if type(value) is not int or not resources[actual] <= value <= cap:
                return (None, "audio_resource_fields_invalid")
    return None


def _quality_stream_fields_valid(resources, budget):
    """Validate sealed streaming facts; the quality owner binds the actual artifact."""
    source_bytes = resources.get("source_bytes")
    digest = resources.get("artifact_digest")
    provenance = resources.get("workload_provenance")
    if (resources.get("phase") not in QUALITY_PHASES or type(source_bytes) is not int or source_bytes <= 0
            or type(resources.get("input_bytes")) is not int or type(resources.get("size_bytes")) is not int
            or resources["input_bytes"] != source_bytes or resources["size_bytes"] != source_bytes
            or not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None
            or not isinstance(provenance, dict)):
        return False
    required = {"mode", "deadline_source", "deadline_seconds", "coverage"}
    if (not required <= set(provenance) or set(provenance) - required - {"decoded_audio"}
            or provenance["mode"] != "bounded_preparation"
            or provenance["deadline_source"] != "sealed_quality_preparation_budget"
            or provenance["coverage"] != "complete_stream_required"
            or type(provenance["deadline_seconds"]) not in {int, float}
            or provenance["deadline_seconds"] != budget.max_timeout_seconds
            or provenance["deadline_seconds"] != resources.get("timeout_seconds")):
        return False
    audio = provenance.get("decoded_audio")
    if audio is not None:
        if resources["phase"] != "clipping" or not isinstance(audio, dict):
            return False
        count = audio.get("sample_count")
        if (audio.get("source") != "ffprobe_complete_frame_scan"
                or count is not None and (type(count) is not int or count < 0)
                or type(audio.get("sample_rate")) is not int or audio["sample_rate"] <= 0
                or type(audio.get("output_channels")) is not int or audio["output_channels"] != 1
                or audio.get("sample_format") != "s16le"
                or audio.get("mapping_verification") != "pending_pcm_eof"
                or (audio.get("expected_pcm_bytes_per_pass") is not None if count is None else
                    type(audio.get("expected_pcm_bytes_per_pass")) is not int or audio["expected_pcm_bytes_per_pass"] != count * 2)):
            return False
    return True


class HostResourceProbe:
    """Admit measured material work and explicitly bounded CPU render only."""

    _SUPPORTED_KINDS = frozenset({"material_hash", "material_probe_meta", "platform_publish"})

    def __init__(self, database_path: str | Path, *, disk_paths: tuple[str | Path, ...] | Mapping[str, str | Path],
                 budget: HostBudget, io_paths: Mapping[str, str | Path] | None = None,
                 memory_monitor: HostMemoryMonitor | None = None) -> None:
        if not disk_paths:
            raise ValueError("At least one material/output disk path is required")
        self.database_path = Path(database_path).expanduser().resolve()
        self.disk_roles = ({name: Path(path).expanduser().resolve() for name, path in disk_paths.items()}
                           if isinstance(disk_paths, Mapping) else None)
        if self.disk_roles is not None and set(self.disk_roles) != {"database", "output", "temporary"}:
            raise ValueError("Host write paths need database, output and temporary roles")
        self.disk_paths = tuple(self.disk_roles.values()) if self.disk_roles is not None else tuple(
            Path(path).expanduser().resolve() for path in disk_paths)
        self.budget = budget
        self.memory_monitor = memory_monitor or HostMemoryMonitor(budget.memory_policy)
        # Measurement history only; permissions and readiness are always fresh.
        # Bounded startup burst per grant, not hardware calibration.
        self.io_window_seconds = 3.0
        self._admission_io = deque()
        self._running_io = deque()
        self._running_io_key = None
        self._running_io_unavailable: str | None = None
        self._running_io_exceeded = None
        self._diagnostic_lock = threading.Lock()
        self._diagnostic_io = None
        self._running_cpu_key = None
        self._running_cpu = None
        self._cut_disk_progress = {}
        self._io_lock = threading.RLock()
        self._observer_lock = threading.Lock()
        self._observer_stop = threading.Event()
        self._observer_thread: threading.Thread | None = None
        self.io_paths = {name: Path(path).resolve() for name, path in (io_paths or {}).items()}
        self.io_paths.update({f"output_{i}": path for i, path in enumerate(self.disk_paths)})

    @property
    def observing(self) -> bool:
        with self._observer_lock:
            return self._observer_thread is not None and self._observer_thread.is_alive()

    def start_observing(self, *, interval_seconds: float) -> None:
        """One base observer for the existing memory policy and admission IO history."""
        policy = self.memory_monitor.policy
        if (type(interval_seconds) not in {int, float} or not math.isfinite(interval_seconds)
                or interval_seconds <= 0 or interval_seconds + self.budget.sample_seconds >= self.io_window_seconds
                or policy is not None and interval_seconds + self.budget.sample_seconds >= policy.max_sample_gap_seconds):
            raise ValueError("Base observation cadence must fit the existing memory and IO gaps")
        with self._observer_lock:
            if self._observer_thread is not None and self._observer_thread.is_alive():
                if self._observer_stop.is_set():
                    raise RuntimeError("Base resource observation is still stopping")
                return
            self._observer_stop.clear()
            self._observer_thread = threading.Thread(target=self._observe, args=(interval_seconds,),
                name="device-resource-observation", daemon=True)
            try:
                self._observer_thread.start()
            except (RuntimeError, OSError):
                self._observer_thread = None
                self._observer_stop.set()
                raise

    def _observe(self, interval_seconds: float) -> None:
        while not self._observer_stop.is_set():
            _, unavailable = self._observe_base()
            if unavailable:
                logger.warning("Host IO observation unavailable: %s", unavailable)
            self._observer_stop.wait(interval_seconds)

    def _observe_base(self):
        self.memory_monitor.check(system_reserve_bytes=self.budget.min_available_memory_bytes,
                                  additional_commit_bytes=0)
        with self._io_lock:
            try:
                before = psutil.disk_io_counters(perdisk=True)
                if not before:
                    return self._io_observation_failed("disk_io_before_unavailable")
                start = time.monotonic()
                time.sleep(self.budget.sample_seconds)
                after = psutil.disk_io_counters(perdisk=True)
                end = time.monotonic()
                if not after:
                    return self._io_observation_failed("disk_io_after_unavailable")
                if end <= start:
                    return self._io_observation_failed("sample_interval_nonpositive")
                evidence, unavailable = self._io_evidence(before, after, start, end, self._admission_io)
                if unavailable:
                    return self._io_observation_failed(unavailable)
                if self._running_io_key is not None and self._running_io_unavailable is None:
                    measured, self._running_io_unavailable = self._io_evidence(before, after, start, end, self._running_io)
                    # A later quiet window cannot erase an overrun between safe points.
                    if measured is not None and not measured["passed"] and self._running_io_exceeded is None:
                        self._running_io_exceeded = measured
                return evidence, None
            except (OSError, psutil.Error, ValueError):
                return self._io_observation_failed("disk_io_measurement_unavailable")

    def _io_observation_failed(self, reason):
        self._admission_io.clear()
        if self._running_io_key is not None:
            self._running_io.clear()
            # Later healthy samples cannot hide a failure from the active grant.
            self._running_io_unavailable = self._running_io_unavailable or reason
        return None, reason

    def stop_observing(self, timeout_seconds: float) -> bool:
        if timeout_seconds < 0:
            raise ValueError("Base observation stop timeout must be nonnegative")
        with self._observer_lock:
            self._observer_stop.set()
            thread = self._observer_thread
            if thread is not None:
                thread.join(timeout_seconds)
                return not thread.is_alive()
            return True

    def _io_evidence(self, before, after, start, end, history):
        if set(before) != set(after):
            history.clear()
            return None, "disk_devices_changed"
        if history and start - history[-1][0] > self.io_window_seconds:
            history.clear()  # Backoff is not a long averaging window or readiness cache.
            if history is self._running_io:
                return None, "io_observation_gap"
        if history and set(history[-1][1]) != set(before):
            history.clear()
            return None, "disk_devices_changed"
        if history and any(before[key].read_bytes < history[-1][1][key].read_bytes
                           or before[key].write_bytes < history[-1][1][key].write_bytes for key in before):
            history.clear()
            return None, "disk_io_counters_regressed"
        if not history:
            history.append((start, before))
        history.append((end, after))
        while len(history) > 2 and history[1][0] <= end - self.io_window_seconds:
            history.popleft()
        anchor, initial = history[0]
        fields = ("read_bytes", "write_bytes", "read_count", "write_count", "read_time", "write_time", "busy_time")
        metrics = {}
        for device in before:
            metrics[device] = {}
            for field in fields:
                left, right = getattr(initial[device], field, None), getattr(after[device], field, None)
                if left is None or right is None:
                    metrics[device][field] = "UNAVAILABLE"
                    if field in {"read_bytes", "write_bytes"}:
                        history.clear()
                        return None, "disk_io_after_unavailable"
                elif right < left:
                    history.clear()
                    return None, "disk_io_counters_regressed"
                else:
                    metrics[device][field] = {"before": left, "after": right, "delta": right - left}
            for direction in ("read", "write"):
                count, duration = metrics[device][direction + "_count"], metrics[device][direction + "_time"]
                metrics[device][direction + "_request_mean_ms"] = (
                    duration["delta"] / count["delta"]
                    if isinstance(count, dict) and isinstance(duration, dict) and count["delta"] > 0
                    else "UNAVAILABLE")
        elapsed = end - anchor
        delta = sum(after[key].read_bytes + after[key].write_bytes - initial[key].read_bytes - initial[key].write_bytes for key in after)
        if delta < 0:
            history.clear()
            return None, "disk_io_counters_regressed"
        byte_budget = (None if self.budget.max_disk_io_bytes_per_second is None else
                       self.budget.max_disk_io_bytes_per_second * max(self.io_window_seconds, elapsed))
        mappings = {}
        try:
            partitions = psutil.disk_partitions(all=True)
            for name, path in self.io_paths.items():
                matches = [p for p in partitions if path.is_relative_to(Path(p.mountpoint))]
                partition = max(matches, key=lambda p: len(p.mountpoint)) if matches else None
                device = Path(partition.device).name if partition else "UNAVAILABLE"
                physical = re.match(r"^(disk\d+)(?:s\d+)*$", device)
                counter = physical.group(1) if physical else device
                mappings[name] = {"st_dev": path.stat().st_dev, "device": device,
                                  "counter": counter if counter in after else "UNAVAILABLE"}
        except (OSError, psutil.Error) as exc:
            mappings = {"status": "UNAVAILABLE", "reason": type(exc).__name__}
        return {"actual": delta / elapsed, "maximum": self.budget.max_disk_io_bytes_per_second,
                "passed": byte_budget is None or delta <= byte_budget, "delta_bytes": delta,
                **({"diagnostic_only": True} if byte_budget is None else {}),
                "window_seconds": elapsed, "required_window_seconds": self.io_window_seconds,
                "window_complete": elapsed >= self.io_window_seconds,
                "finite_byte_budget": byte_budget, "sample_started_monotonic": start,
                "sample_finished_monotonic": end, "sample_interval_seconds": end - start,
                "window_started_monotonic": anchor, "window_finished_monotonic": end,
                "devices": metrics, "path_devices": mappings,
                "busy_percent": "UNAVAILABLE: request times are not utilization",
                "process_io": "UNAVAILABLE: host counters cannot attribute a process"}, None

    def _runtime_cpu_observation(self, grant):
        key = (grant.request_id, grant.workspace_id, grant.owner_type, grant.owner_id,
               grant.unit_key, grant.input_digest, grant.attempt_number, grant.generation) if grant else None
        if key != self._running_cpu_key:
            self._running_cpu_key = key
            self._running_cpu = None
        previous = self._running_cpu
        check = {"diagnostic_only": True, "state": "unknown", "actual": None,
                 "previous_endpoint": previous, "current_endpoint": None, "interval_seconds": None}
        try:
            sample = _cpu_counter()
        except (OSError, psutil.Error, ValueError):
            self._running_cpu = None
            reason = "cpu_counters_unavailable"
        else:
            self._running_cpu = sample
            check["current_endpoint"] = sample
            reason = "cpu_previous_endpoint_unavailable"
            if previous is not None:
                elapsed = sample["observed_monotonic"] - previous["observed_monotonic"]
                check["interval_seconds"] = elapsed
                deltas = {name: sample[name] - previous[name] for name in ("user", "nice", "system", "idle")}
                if sample["logical_cpu_count"] != previous["logical_cpu_count"]:
                    reason = "cpu_core_count_changed"
                elif elapsed <= 0 or any(value < 0 for value in deltas.values()):
                    reason = "cpu_counters_regressed"
                elif sum(deltas.values()) == 0:
                    reason = "cpu_counters_not_advancing"
                else:
                    total = sum(deltas.values())
                    busy = total - deltas["idle"]
                    check.update(actual=100 * busy / total, state="ready",
                                 total_cpu_seconds_delta=total, busy_cpu_seconds_delta=busy)
                    reason = None
        if grant is not None:
            logger.warning("Runtime CPU observation: %s", json.dumps({
                "request_id": grant.request_id, "workspace_id": grant.workspace_id,
                "owner_id": grant.owner_id, "attempt_number": grant.attempt_number,
                "permit_generation": grant.generation, "observed_at_utc": datetime.now(timezone.utc).isoformat(),
                "reason": reason, "cpu": check,
            }, ensure_ascii=False))
        return check

    def _sample(self, resources: dict[str, object], *, running_io: bool = False, running_render: bool = False,
                running: bool = False, cpu_grant: Grant | None = None) -> HostResourceDecision:
        checks: dict[str, dict[str, object]] = {}

        def decision(verdict: bool | None, reason: str | None = None,
                     interval: float | None = None) -> HostResourceDecision:
            return HostResourceDecision(verdict, dict(resources), checks, reason, interval)

        kind, size = resources.get("kind"), resources.get("size_bytes")
        cpu_budget = (self.budget.narration if kind == "creation_narration" else
                      self.budget.cpu_render if kind in {"creation_render", "task_video_cut"} else None)
        cpu_policy = cpu_budget.running_cpu_policy if cpu_budget is not None else None
        if cpu_budget is not None and cpu_policy is None:
            return decision(None, "cpu_policy_unavailable")
        if cpu_policy is not None and sys.platform != "darwin":
            return decision(None, "cpu_policy_platform_unsupported")
        render = (self.budget.presenter_cpu_render if kind == "creation_presenter_render"
                  else self.budget.cpu_render if kind == "creation_render"
                  else self.budget.clip_preview if kind == "task_clip_preview" else None)
        if kind in DELIVERY_KINDS:
            delivery = getattr(self.budget, DELIVERY_KINDS[kind][0])
            refusal = audio_delivery_refusal(resources, delivery,
                sidecar_output_limit=self.budget.cpu_render.max_output_bytes if self.budget.cpu_render is not None else None)
            if refusal is not None:
                return decision(None if delivery is None or refusal == 'audio_delivery_filesystem_unavailable' else False, refusal)
            if kind == 'creation_delivery_adoption' and resources['database_path'] != str(self.database_path):
                return decision(False, 'delivery_adoption_database_mismatch')
            checks['audio_delivery_policy'] = {'limits': asdict(delivery),
                'throughput_verification': 'unknown', 'source_bytes': resources['source_bytes'],
                'input_count': resources['input_count'], 'resident_allocation': False}
            required_memory = self.budget.min_available_memory_bytes + (0 if running_io else delivery.additional_memory_bytes)
            required_disk = self.budget.min_free_disk_bytes
        elif kind == 'creation_packet_copy':
            copy = self.budget.packet_copy
            refusal = packet_copy_refusal(resources, copy)
            if refusal is not None:
                return decision(None if copy is None or refusal == 'packet_copy_filesystem_unavailable' else False, refusal)
            checks['packet_copy_policy'] = {'limits': asdict(copy),
                'throughput_verification': 'unknown', 'source_bytes': resources['source_bytes'],
                'input_count': resources['input_count'], 'resident_allocation': False}
            required_memory = self.budget.min_available_memory_bytes + (0 if running_io else copy.additional_memory_bytes)
            required_disk = self.budget.min_free_disk_bytes
        elif kind == "material_visual_query":
            query = self.budget.material_visual_query
            if query is not None:
                checks["material_visual_query_budget"] = {"limits": asdict(query)}
                if type(resources.get("query_chars")) is int:
                    checks["query_chars"] = {"actual": resources["query_chars"], "maximum": query.max_query_chars,
                        "passed": 1 <= resources["query_chars"] <= query.max_query_chars}
            refusal = material_visual_query_refusal(resources, query)
            if refusal is not None:
                return decision(None if query is None else False, refusal)
            required_memory = self.budget.min_available_memory_bytes + (0 if running_io else query.additional_memory_bytes)
            required_disk = self.budget.min_free_disk_bytes + query.additional_disk_bytes
        elif kind == "cover_generation":
            cover = self.budget.cover
            if cover is None or resources.get("execution_mode") != "isolated_cover_python":
                return decision(None, "cover_budget_or_execution_mode_unavailable")
            if resources.get("budget_digest") != cover.digest:
                return decision(False, "cover_profile_changed")
            bounds = {"input_bytes": cover.max_input_bytes, "timeout_seconds": cover.max_timeout_seconds,
                      "threads": cover.decoder_threads, "max_output_bytes": cover.max_output_bytes,
                      "max_receipt_bytes": cover.max_receipt_bytes,
                      "max_stdout_bytes": cover.max_stdout_bytes, "max_stderr_bytes": cover.max_stderr_bytes}
            for name, cap in bounds.items():
                value = resources.get(name)
                if type(value) not in ({int, float} if name == "timeout_seconds" else {int}) or not math.isfinite(value) or value <= 0:
                    return decision(None, "cover_resource_fields_invalid")
                if value > cap:
                    return decision(False, "declared_resources_exceed_budget")
            if resources["input_bytes"] > self.budget.max_unit_input_bytes:
                return decision(False, "declared_resources_exceed_budget")
            checks["cover_budget"] = {"limits": asdict(cover)}
            required_memory = self.budget.min_available_memory_bytes + (0 if running_io else cover.additional_memory_bytes)
            required_disk = self.budget.min_free_disk_bytes + cover.additional_disk_bytes + cover.max_output_bytes + cover.max_receipt_bytes
        elif kind == "quality_check":
            quality = self.budget.quality
            if quality is None or resources.get("execution_mode") != "isolated_quality_python":
                return decision(None, "quality_budget_or_execution_mode_unavailable")
            if resources.get("budget_digest") != budget_identity(quality):
                return decision(False, "quality_profile_changed")
            streaming = resources.get("read_mode") == "stream"
            if streaming and not _quality_stream_fields_valid(resources, quality):
                return decision(None, "quality_stream_contract_invalid")
            if resources.get("read_mode") not in {None, "bulk", "stream"}:
                return decision(None, "quality_read_mode_invalid")
            bounds = {"timeout_seconds": quality.max_timeout_seconds, "threads": quality.decoder_threads,
                      "max_output_bytes": quality.max_report_bytes, "max_stderr_bytes": quality.max_stderr_bytes}
            if not streaming:
                # Original sealed bulk requests retain their original finite caps.
                bounds.update(input_bytes=quality.max_input_bytes, max_pcm_bytes=quality.max_pcm_bytes,
                              max_frame_json_bytes=quality.max_frame_json_bytes)
            for name, cap in bounds.items():
                value = resources.get(name)
                if type(value) not in ({int, float} if name == "timeout_seconds" else {int}) or not math.isfinite(value) or value <= 0:
                    return decision(None, "quality_resource_fields_invalid")
                if value > cap:
                    return decision(False, "declared_resources_exceed_budget")
            if not streaming and resources["input_bytes"] > self.budget.max_unit_input_bytes:
                return decision(False, "declared_resources_exceed_budget")
            if streaming:
                checks["source_stream"] = {"source_bytes": resources["source_bytes"],
                    "phase": resources["phase"], "resident_allocation": False,
                    "deadline_mode": resources["workload_provenance"]["mode"]}
            checks["quality_budget"] = {"max_process_rss_bytes": quality.max_process_rss_bytes,
                                        "max_process_threads": quality.max_process_threads}
            required_memory = self.budget.min_available_memory_bytes + (0 if running_io else quality.additional_memory_bytes)
            required_disk = self.budget.min_free_disk_bytes + quality.additional_disk_bytes
            if streaming:
                request_bytes = quality_request_byte_limit({"protocol": QUALITY_STREAM_PROTOCOL, "budget": asdict(quality)})
                checks["quality_budget"]["sealed_request_bytes"] = request_bytes
                required_disk += request_bytes
        elif kind == "task_video_cut":
            refusal = self._cut_refusal(resources)
            if refusal is not None:
                return decision(None if self.budget.cpu_render is None or self.disk_roles is None else False, refusal)
            checks["cut_cpu_budget"] = {"limits": asdict(cpu_budget)}
            required_memory = self.budget.min_available_memory_bytes + (0 if running_render else cpu_budget.additional_memory_bytes)
            required_disk = self.budget.min_free_disk_bytes + resources["work_bytes"] + resources["max_output_bytes"]
        elif kind in {"creation_render", "creation_presenter_render", "task_clip_preview"}:
            if render is None or resources.get("execution_mode") != "cpu_ffmpeg":
                return decision(None, "render_budget_or_execution_mode_unavailable")
            numeric_fields = ("duration_seconds", "timeout_seconds")
            integer_fields = ("width_px", "height_px", "input_bytes", "clip_count",
                              "overlay_count", "max_output_bytes", "threads")
            if any(type(resources.get(name)) not in {int, float}
                   or not math.isfinite(resources[name]) or resources[name] <= 0
                   for name in numeric_fields):
                return decision(None, "render_numeric_fields_invalid")
            if any(type(resources.get(name)) is not int or resources[name] < 0
                   for name in integer_fields):
                return decision(None, "render_integer_fields_invalid")
            if any(resources[name] == 0 for name in
                   ("width_px", "height_px", "clip_count", "max_output_bytes", "threads")):
                return decision(None, "render_required_fields_zero")
            if kind == "creation_render" and "picture_fragment_unit" in resources:
                temporary = resources.get("picture_temporary_limit_bytes")
                if type(temporary) is not int or temporary <= 0:
                    return decision(None, "render_integer_fields_invalid")
                checks["picture_temporary_limit_bytes"] = {
                    "actual": temporary, "maximum": render.additional_disk_bytes,
                    "passed": temporary <= render.additional_disk_bytes,
                }
                if temporary > render.additional_disk_bytes:
                    return decision(False, "declared_resources_exceed_budget")
            if kind == "task_clip_preview" and (resources.get("silent") is not True or resources.get("clip_preview") is not True
                    or resources.get("output_count") != 2 or resources.get("preview_window_limit_seconds") != 5.
                    or resources["duration_seconds"] > 5 or resources["clip_count"] != 1 or resources["overlay_count"] != 0
                    or "audio_mix" in resources):
                return decision(False, "clip_preview_scope_invalid")
            if (kind == "task_clip_preview" and isinstance(render, ClipPreviewBudget)
                    and render.preparation_scope_digest is not None
                    and resources.get("preparation_scope_digest") != render.preparation_scope_digest):
                return decision(False, "clip_preview_preparation_scope_changed")
            checks["render_budget"] = {"limits": asdict(render)}
            if not render.allows_template_count(resources.get('template_count', 0)):
                return decision(False, 'template_render_preparation_required')
            if "dynamic_clip_count_limit" in resources or "dynamic_overlay_count_limit" in resources:
                for name, actual, cap in (("dynamic_clip_count_limit", "clip_count", render.max_clip_count),
                                          ("dynamic_overlay_count_limit", "overlay_count", render.max_overlay_count)):
                    value = resources.get(name)
                    if type(value) is not int or not resources[actual] <= value <= cap:
                        return decision(None, "render_integer_fields_invalid")
            picture_timeout = resources["timeout_seconds"]
            if "picture_timeout_seconds" in resources:
                picture_timeout = resources["picture_timeout_seconds"]
                audio_mix = resources.get("audio_mix")
                audio_timeout = audio_mix.get("timeout_seconds") if isinstance(audio_mix, dict) else None
                if (kind != "creation_presenter_render" or render.serial_picture_format != Y4M_SERIAL_PICTURE_FORMAT
                        or any(type(seconds) not in {int, float} or not math.isfinite(seconds) or seconds <= 0
                               for seconds in (picture_timeout, audio_timeout))
                        or picture_timeout >= resources["timeout_seconds"]
                        or resources["timeout_seconds"] != presenter_render_total_timeout(picture_timeout, audio_timeout)):
                    return decision(False, "render_phase_timeout_contract_invalid")
            accelerated = is_accelerated_export(resources)
            if "picture_encoder" in resources and not accelerated:
                return decision(False, "direct_encoder_scope_invalid")
            if render.exceeds_picture_limits(resources, picture_timeout, preview=kind == "task_clip_preview",
                    accelerated=accelerated,
                    prepared_orientation_only=kind != "creation_render"):
                return decision(False, "declared_resources_exceed_budget")
            required_memory = self.budget.min_available_memory_bytes + (0 if running_render else render.additional_memory_bytes)
            required_disk = (self.budget.min_free_disk_bytes + render.additional_disk_bytes
                             + resources["max_output_bytes"])
            if "audio_mix" in resources:
                audio_resources = resources["audio_mix"]
                if not isinstance(audio_resources, dict) or audio_resources.get("kind") != "task_audio":
                    return decision(None, "audio_probe_contract_missing")
                refusal = audio_resource_refusal(audio_resources, self.budget.cpu_audio)
                if refusal is not None:
                    return decision(*refusal)
                checks["audio_budget"] = {"limits": asdict(self.budget.cpu_audio)}
                required_memory = self.budget.min_available_memory_bytes + (0 if running_render else max(
                    render.additional_memory_bytes, self.budget.cpu_audio.additional_memory_bytes))
                required_disk += self.budget.cpu_audio.additional_disk_bytes + audio_resources["max_output_bytes"]
        elif kind == "task_output_observation":
            observation = self.budget.observation
            if observation is None or resources.get("execution_mode") != "local_ffmpeg_apple_vision":
                return decision(None, "observation_budget_or_execution_mode_unavailable")
            if resources.get("worker_sha256") != observation.worker_sha256:
                return decision(False, "observation_worker_not_calibrated")
            bounds = {"sample_count": "max_samples", "width_px": "max_width_px", "height_px": "max_height_px",
                      "source_pixels": "max_source_pixels",
                      "input_bytes": "max_input_bytes", "max_output_bytes": "max_output_bytes",
                      "threads": "max_threads", "timeout_seconds": "max_timeout_seconds"}
            for name, cap in bounds.items():
                value = resources.get(name)
                if (type(value) not in ({int, float} if name == "timeout_seconds" else {int})
                        or not math.isfinite(value) or value <= 0):
                    return decision(None, "observation_resource_fields_invalid")
                if value > getattr(observation, cap):
                    return decision(False, "declared_resources_exceed_budget")
            checks["observation_budget"] = {"limits": asdict(observation)}
            required_memory = self.budget.min_available_memory_bytes + observation.additional_memory_bytes
            required_disk = self.budget.min_free_disk_bytes + observation.additional_disk_bytes + resources["max_output_bytes"]
        elif kind == 'native_command':
            native = self.budget.native_command
            if native is None or resources.get('execution_mode')!='isolated_task_shell':
                return decision(None,'native_command_budget_or_execution_mode_unavailable')
            bounds = {'input_bytes':'max_input_bytes','file_count':'max_file_count','max_output_bytes':'max_output_bytes',
                'max_stdout_bytes':'max_stdout_bytes','max_stderr_bytes':'max_stderr_bytes','threads':'max_threads','timeout_seconds':'max_timeout_seconds'}
            for name,maximum in bounds.items():
                value = resources.get(name)
                if type(value) not in ({int,float} if name=='timeout_seconds' else {int}) or not math.isfinite(value) or value<0 or name not in {'input_bytes','file_count'} and value==0:
                    return decision(None,'native_command_resource_fields_invalid')
                if value>getattr(native,maximum):
                    return decision(False,'declared_resources_exceed_budget')
            checks['native_command_budget']={'limits':asdict(native)}
            required_memory = self.budget.min_available_memory_bytes+native.additional_memory_bytes
            required_disk = self.budget.min_free_disk_bytes+native.additional_disk_bytes+resources['max_output_bytes']
        elif kind == "media_script":
            script = self.budget.media_script
            if script is None or resources.get("execution_mode") != "isolated_python_pillow":
                return decision(None, "media_script_budget_or_execution_mode_unavailable")
            digest = resources.get("script_digest")
            if (type(digest) is not str or len(digest) != 64
                    or any(c not in "0123456789abcdef" for c in digest)):
                return decision(None, "media_script_digest_invalid")
            for name in ("script_bytes", "parameters_bytes", "input_count", "input_bytes",
                         "output_count", "width_px", "height_px", "output_pixels", "max_output_bytes",
                         "max_stdout_bytes", "max_stderr_bytes", "threads", "timeout_seconds"):
                value = resources.get(name)
                if (type(value) not in ({int, float} if name == "timeout_seconds" else {int})
                        or not math.isfinite(value) or value < 0
                        or (value == 0 and name not in {"input_count", "input_bytes", "max_stdout_bytes", "max_stderr_bytes"})):
                    return decision(None, "media_script_resource_fields_invalid")
                limit = getattr(script, name if name.startswith("max_") else "max_" + name)
                if value > limit:
                    checks["media_script_budget"] = {"limits": asdict(script)}
                    return decision(False, "declared_resources_exceed_budget")
            checks["media_script_budget"] = {"limits": asdict(script)}
            required_memory = self.budget.min_available_memory_bytes
            if not running_io:
                required_memory += script.additional_memory_bytes
            required_disk = self.budget.min_free_disk_bytes + script.additional_disk_bytes + resources["max_output_bytes"]
        elif kind == "task_audio":
            audio = self.budget.cpu_audio
            if audio is None or resources.get("execution_mode") not in {"cpu_ffmpeg", PCM_ASSEMBLY_MODE}:
                return decision(None, "audio_budget_or_execution_mode_unavailable")
            refusal = audio_resource_refusal(resources, audio)
            if refusal is not None:
                if refusal == (False, 'declared_resources_exceed_budget'):
                    checks.update({name: {'actual': resources[name], 'maximum': getattr(audio, cap),
                        'passed': resources[name] <= getattr(audio, cap)} for name, cap in AUDIO_RESOURCE_LIMITS.items()
                        if type(resources.get(name)) in {int, float}})
                return decision(*refusal)
            checks["audio_budget"] = {"limits": asdict(audio)}
            required_memory = self.budget.min_available_memory_bytes + audio.additional_memory_bytes
            required_disk = self.budget.min_free_disk_bytes + audio.additional_disk_bytes + resources["max_output_bytes"]
        elif kind in {"creation_narration", "creation_person_render", "creation_montage_plan"}:
            stage = (self.budget.presenter if kind == "creation_person_render" else
                     self.budget.narration if kind == "creation_narration" else self.budget.montage)
            if stage is None:
                return decision(None, "stage_budget_unavailable")
            if kind == "creation_person_render" and not presenter_scope_matches(resources, stage):
                return decision(False, "presenter_preparation_binding_changed")
            if (kind == 'creation_montage_plan' and stage.preparation_basis_digest is not None
                    and resources.get('preparation_basis_digest') != stage.preparation_basis_digest):
                return decision(False, 'montage_preparation_binding_changed')
            if kind == "creation_narration" and resources.get("input_scope") is not None:
                if (stage.input_scope not in {'single_call_experiment_v1', 'single_call_preparation_v1', 'single_call_prepared_v1'}
                        or resources.get("input_scope") != stage.input_scope
                        or resources.get("budget_basis") != narration_scope_basis(stage.input_scope)
                        or resources.get("section_count") != 1):
                    return decision(None, "narration_single_call_scope_unavailable")
                if stage.input_scope == 'single_call_prepared_v1' and any(resources.get(name) != getattr(stage, name)
                        for name in ('preparation_backend_identity', 'preparation_shape_digest', 'preparation_receipt_sha256')):
                    return decision(None, 'narration_preparation_binding_changed')
                if stage.input_scope in {'single_call_preparation_v1', 'single_call_prepared_v1'} and not narration_write_volumes_valid(resources, stage):
                    return decision(None, 'narration_write_volumes_unavailable')
            elif kind == 'creation_narration' and stage.input_scope in {'single_call_preparation_v1', 'single_call_prepared_v1'}:
                return decision(None, 'narration_single_call_scope_unavailable')
            bounds = ({"text_chars": stage.max_text_chars, "section_count": stage.max_section_count,
                       "reference_bytes": stage.max_reference_bytes, "duration_seconds": stage.max_duration_seconds,
                       "max_output_bytes": stage.max_output_bytes, "threads": stage.max_threads,
                       "timeout_seconds": stage.max_timeout_seconds}
                      if kind == "creation_narration" else
                      {"section_count": stage.max_section_count, "input_bytes": stage.max_input_bytes,
                       "duration_seconds": stage.max_duration_seconds, "max_output_bytes": stage.max_output_bytes,
                       "threads": stage.max_threads, "timeout_seconds": stage.max_timeout_seconds}
                      if kind == "creation_person_render" else
                      {"section_count": stage.max_section_count, "asset_count": stage.max_asset_count,
                       "input_bytes": stage.max_input_bytes, "max_output_bytes": stage.max_output_bytes,
                       "timeout_seconds": stage.max_timeout_seconds})
            expected_mode = ("isolated_avatar_lipsync" if kind == "creation_person_render" else
                             "isolated_qwen3_tts" if kind == "creation_narration" else "metadata_only")
            if resources.get("execution_mode") != expected_mode:
                return decision(None, "stage_execution_mode_unavailable")
            for name, limit in bounds.items():
                value = resources.get(name)
                expected_types = {int, float} if name in {"duration_seconds", "timeout_seconds"} else {int}
                if type(value) not in expected_types or not math.isfinite(value) or value < 0:
                    return decision(None, f"stage_field_invalid:{name}")
                checks[name] = {"actual": value, "maximum": limit, "passed": value <= limit}
                if value > limit:
                    return decision(False, "declared_resources_exceed_budget")
            required_memory = self.budget.min_available_memory_bytes
            if kind != "creation_narration" or not running_io:
                required_memory += stage.additional_memory_bytes
            required_disk = self.budget.min_free_disk_bytes + stage.max_output_bytes
            if kind in {"creation_narration", "creation_person_render"}:
                required_disk += stage.additional_disk_bytes
        elif kind == "platform_publish":
            timeout = resources.get("timeout_seconds")
            if type(size) is not int or size <= 0:
                return decision(None, "platform_publish_size_invalid")
            if type(timeout) not in {int, float} or not math.isfinite(timeout) or timeout <= 0:
                return decision(None, "platform_publish_timeout_invalid")
            checks["size_bytes"] = {
                "actual": size, "maximum": self.budget.max_unit_input_bytes,
                "passed": size <= self.budget.max_unit_input_bytes,
            }
            checks["timeout_seconds"] = {
                "actual": timeout, "maximum": PUBLISH_OPERATION_TIMEOUT_SECONDS,
                "passed": timeout <= PUBLISH_OPERATION_TIMEOUT_SECONDS,
            }
            if size > self.budget.max_unit_input_bytes or timeout > PUBLISH_OPERATION_TIMEOUT_SECONDS:
                return decision(False, "declared_resources_exceed_budget")
            required_memory = self.budget.min_available_memory_bytes
            required_disk = self.budget.min_free_disk_bytes
        elif kind in self._SUPPORTED_KINDS - {"platform_publish"}:
            if type(size) is not int or size < 0:
                return decision(None, "material_size_invalid")
            checks["size_bytes"] = {"actual": size, "maximum": self.budget.max_unit_input_bytes,
                                    "passed": size <= self.budget.max_unit_input_bytes}
            if size > self.budget.max_unit_input_bytes:
                return decision(False, "declared_resources_exceed_budget")
            required_memory = self.budget.min_available_memory_bytes
            required_disk = self.budget.min_free_disk_bytes
        elif kind == "material_scene_window":
            scene = self.budget.scene_window
            if scene is None or resources.get("source_codec") not in scene.allowed_source_codecs:
                return decision(None, "scene_budget_or_source_codec_unavailable")
            real_fields = ("source_frame_rate_fps", "scan_seconds", "output_sample_fps",
                           "timeout_seconds")
            int_fields = ("size_bytes", "source_width_px", "source_height_px",
                          "output_max_width_px", "output_max_frames", "ffmpeg_threads")
            if (any(type(resources.get(name)) not in {int, float}
                    or not math.isfinite(resources[name]) or resources[name] <= 0
                    for name in real_fields)
                    or any(type(resources.get(name)) is not int or resources[name] <= 0
                           for name in int_fields)):
                return decision(None, "scene_fields_invalid")
            checks["scene_budget"] = {"limits": asdict(scene)}
            if (resources["size_bytes"] > scene.max_source_bytes
                    or resources["source_width_px"] > scene.max_source_width_px
                    or resources["source_height_px"] > scene.max_source_height_px
                    # The reported rate screens calibrated profiles; it is not
                    # an upper bound on VFR or long-GOP decoded input frames.
                    or resources["source_frame_rate_fps"] > scene.max_source_frame_rate_fps
                    or resources["scan_seconds"] > scene.max_scan_seconds
                    or resources["output_sample_fps"] > scene.max_output_sample_fps
                    or resources["output_max_width_px"] > scene.max_output_width_px
                    or resources["output_max_frames"] > scene.max_output_frames
                    or resources["ffmpeg_threads"] > scene.max_threads
                    or resources["timeout_seconds"] > scene.max_timeout_seconds):
                return decision(False, "declared_resources_exceed_budget")
            if resources["output_sample_fps"] * resources["scan_seconds"] > resources["output_max_frames"]:
                return decision(None, "scene_output_sampling_contract_invalid")
            required_memory = self.budget.min_available_memory_bytes + scene.additional_memory_bytes
            required_disk = self.budget.min_free_disk_bytes + scene.additional_disk_bytes
        else:
            return decision(None, "unsupported_resource_kind")
        memory_running = running or running_io or running_render
        scheduled_runtime = memory_running and cpu_policy is not None
        additional_memory = max(0, required_memory - self.budget.min_available_memory_bytes)
        if memory_running:
            required_memory = self.budget.min_available_memory_bytes
        # Known thresholds remain available even when a later metric is unreadable.
        checks.update({
            "cpu_percent": {"maximum": self.budget.max_cpu_percent},
            "available_memory_bytes": {"minimum": required_memory},
            "disk_io_bytes_per_second": {"maximum": self.budget.max_disk_io_bytes_per_second},
            **{f"disk_free_bytes:{path}": {"minimum": required_disk} for path in self.disk_paths},
        })
        if scheduled_runtime:
            del checks["cpu_percent"]
        sampling = "disk_io_before"
        duration = None
        try:
            observation_only_io = self.budget.max_disk_io_bytes_per_second is None
            diagnostic_runtime = scheduled_runtime and observation_only_io
            sustained = not observation_only_io and (running_render or kind in DELIVERY_KINDS or kind in {"creation_narration", "creation_person_render", "media_script", "native_command", "quality_check", "cover_generation", "material_visual_query", "creation_packet_copy"})
            def io_counters():
                try:
                    return psutil.disk_io_counters(perdisk=True) if sustained else psutil.disk_io_counters()
                except (OSError, psutil.Error):
                    if not observation_only_io:
                        raise
                    return None
            # Only the OS-scheduled, unbounded-IO path has no interval-based gate.
            # Observe successive endpoints without queuing behind the base sampler.
            with self._diagnostic_lock if diagnostic_runtime else self._io_lock:
                history = self._running_io if running_io or running_render else self._admission_io
                before = io_counters()
                if not observation_only_io and (before is None or (sustained and not before)):
                    if sustained:
                        history.clear()
                    return decision(None, "disk_io_before_unavailable")
                start = time.monotonic()
                if scheduled_runtime:
                    if not observation_only_io:
                        time.sleep(self.budget.sample_seconds)
                    checks["cpu_observation"] = self._runtime_cpu_observation(cpu_grant)
                    cpu_passed = True  # The broker verifies the OS scheduling policy before exec.
                else:
                    sampling = "cpu_percent"
                    cpu = psutil.cpu_percent(interval=self.budget.sample_seconds)
                    cpu_passed = cpu <= self.budget.max_cpu_percent
                    checks["cpu_percent"] = {"actual": cpu, "maximum": self.budget.max_cpu_percent,
                                             "passed": cpu_passed}
                sampling = "disk_io_after"
                if diagnostic_runtime:
                    previous = self._diagnostic_io
                    after, end = before, start
                    key = (cpu_grant.request_id, cpu_grant.generation) if cpu_grant else None
                    self._diagnostic_io = (key, after, end) if key and after is not None else None
                    before = None
                    if previous and previous[0] == key and 0 < end - previous[2] <= self.io_window_seconds:
                        before, start = previous[1:]
                        duration = end - start
                else:
                    after = io_counters()
                    end = time.monotonic()
                    duration = end - start
                if not observation_only_io and (after is None or (sustained and not after)):
                    if sustained:
                        history.clear()
                    return decision(None, "disk_io_after_unavailable", duration)
                if duration is not None and duration <= 0:
                    if sustained:
                        history.clear()
                    return decision(None, "sample_interval_nonpositive", duration)
                if sustained:
                    evidence, unavailable = self._io_evidence(before, after, start, end, history)
                    if unavailable:
                        return decision(None, unavailable, duration)
                    checks["disk_io_bytes_per_second"] = evidence
                else:
                    io_bytes = (None if before is None or after is None else
                        after.read_bytes - before.read_bytes + after.write_bytes - before.write_bytes)
                    if io_bytes is not None and io_bytes < 0:
                        if not observation_only_io:
                            checks["disk_io_bytes"] = {"actual": io_bytes, "before_read_bytes": before.read_bytes,
                                "before_write_bytes": before.write_bytes, "after_read_bytes": after.read_bytes,
                                "after_write_bytes": after.write_bytes}
                            return decision(None, "disk_io_counters_regressed", duration)
                        io_bytes = None
                    checks["disk_io_bytes_per_second"] = {
                        "actual": None if io_bytes is None else io_bytes / duration,
                        "maximum": self.budget.max_disk_io_bytes_per_second,
                        "passed": observation_only_io or io_bytes / duration <= self.budget.max_disk_io_bytes_per_second,
                        "delta_bytes": io_bytes,
                        **({"diagnostic_only": True, "state": "unknown" if io_bytes is None else "observed"}
                           if observation_only_io else {}),
                    }
            sampling = "available_memory_bytes"
            memory_decision = self.memory_monitor.check(system_reserve_bytes=self.budget.min_available_memory_bytes,
                additional_memory_bytes=0 if memory_running else additional_memory,
                additional_commit_bytes=0 if memory_running else resources.get("additional_commit_bytes"))
            memory = memory_decision.sample
            checks[sampling] = {"actual": memory.available_bytes, "minimum": required_memory,
                "passed": None if memory.available_bytes is None else memory.available_bytes >= required_memory}
            checks["memory_pressure"] = {**memory.facts.get("pressure", {}),
                "passed": None if memory.pressure == "unknown" else memory.pressure != "critical"}
            checks["memory_policy"] = {"passed": memory_decision.verdict, **memory_decision.payload()}
            if memory.platform == "win32":
                checks["commit_headroom_bytes"] = {"actual": memory.commit_headroom_bytes,
                    "minimum": memory_decision.required_commit_headroom_bytes,
                    "passed": None if memory.commit_headroom_bytes is None or memory_decision.required_commit_headroom_bytes is None
                    else memory.commit_headroom_bytes >= memory_decision.required_commit_headroom_bytes}
            checks["swap_used_bytes"] = {**memory.facts.get("swap_used_bytes", {"value": None}),
                "diagnostic_only": True, "legacy_configured_limit": self.budget.max_swap_used_bytes}
            disk_passed = True
            if kind == 'creation_delivery_adoption':
                from app.device_resource_volumes import sample_write_volumes
                sampling = 'delivery_adoption_database_volume'
                checks['write_volumes'] = sample_write_volumes(resources['write_paths'], resources['write_allocations'],
                    reserve_bytes=self.budget.min_free_disk_bytes)
                disk_passed = all(item['passed'] for item in checks['write_volumes'].values())
            elif kind == 'creation_packet_copy' or kind in DELIVERY_KINDS:
                from app.device_resource_volumes import sample_write_volumes
                sampling = 'audio_delivery_write_volumes' if kind in DELIVERY_KINDS else 'packet_copy_write_volumes'
                allocations = packet_copy_remaining_allocations(resources, running=memory_running)
                checks['write_volumes'] = sample_write_volumes(resources['write_paths'], allocations,
                    reserve_bytes=self.budget.min_free_disk_bytes)
                disk_passed = all(item['passed'] for item in checks['write_volumes'].values())
            elif kind == 'creation_narration' and resources.get('input_scope') in {'single_call_preparation_v1', 'single_call_prepared_v1'}:
                from app.device_resource_volumes import sample_write_volumes
                sampling = 'write_volumes'
                facts = resources['write_volumes']
                checks['write_volumes'] = sample_write_volumes(facts['paths'], facts['reservations'],
                    reserve_bytes=self.budget.min_free_disk_bytes)
                disk_passed = all(item['passed'] for item in checks['write_volumes'].values())
            elif kind == "task_video_cut":
                sampling = "cut_output_volume"
                disks = self._cut_disk_checks(resources, cpu_grant)
                checks.update(disks)
                disk_passed = all(item["passed"] for item in disks.values())
            elif self.disk_roles is not None and (kind in {
                    "creation_render", "creation_presenter_render", "task_clip_preview", "task_audio"}
                    or kind == "quality_check" and resources.get("read_mode") == "stream"):
                from app.device_resource_volumes import sample_write_volumes
                sampling = "write_volumes"
                # The staged file and published copy may coexist. Workspace bytes
                # belong to the actual temporary volume; a DB on another volume
                # does not need to reserve the media workspace a second time.
                # Quality returns stdout; its sealed package is temporary only.
                allocations = {"database": 0,
                    "output": 0 if kind == "quality_check" else resources["max_output_bytes"],
                    "temporary": max(0, required_disk - self.budget.min_free_disk_bytes)}
                disks = sample_write_volumes(self.disk_roles, allocations,
                    reserve_bytes=self.budget.min_free_disk_bytes)
                for role, facts in disks.items():
                    checks[f"disk_free_bytes:{self.disk_roles[role]}"] = facts
                disk_passed = all(item["passed"] for item in disks.values())
            else:
                # Other execution families retain their existing conservative
                # reservation until their actual write lifecycle is modeled.
                for path in self.disk_paths:
                    sampling = f"disk_free_bytes:{path}"
                    disk = psutil.disk_usage(str(path))
                    checks[sampling] = {"actual": disk.free, "minimum": required_disk,
                                        "passed": disk.free >= required_disk}
                    disk_passed = disk_passed and disk.free >= required_disk
        except (OSError, psutil.Error, ValueError) as exc:
            return decision(None, f"{sampling}: {type(exc).__name__}: {exc}", duration)
        if memory_decision.verdict is not True:
            return decision(memory_decision.verdict, memory_decision.reason, duration)
        # Runtime scheduling is verified in the grant exec broker.
        passed = (cpu_passed
                        and disk_passed
                        and checks["disk_io_bytes_per_second"]["passed"])
        if sustained and passed and not (running_io or running_render) and not evidence["window_complete"]:
            return decision(None, "io_window_incomplete", duration)
        return decision(passed, interval=duration)

    def _cut_refusal(self, resources):
        from app.media_execution.bound_cut import bound_cut_resource_refusal

        refusal = bound_cut_resource_refusal(resources, self.budget.cpu_render)
        if refusal is not None:
            return refusal
        if self.disk_roles is None or resources.get("output_root") != str(self.disk_roles["output"]):
            return "cut_output_volume_unverified"
        if resources["input_bytes"] > self.budget.max_unit_input_bytes:
            return "declared_resources_exceed_budget"
        return None

    def track_cut_disk(self, grant: Grant):
        from app.media_execution.cut_disk import CutDiskProgress

        resources = self._grant_resources(grant)
        if (resources is None or resources.get("kind") != "task_video_cut"
                or self._cut_refusal(resources) is not None or grant in self._cut_disk_progress):
            raise ValueError("截取磁盘进度缺少唯一且有效的原许可")
        progress = CutDiskProgress(self.disk_roles["output"], source_bytes=resources["input_bytes"],
                                   output_bytes=resources["max_output_bytes"])
        self._cut_disk_progress[grant] = progress
        return progress

    def _cut_disk_checks(self, resources, grant):
        from app.device_resource_volumes import sample_write_volumes

        progress = self._cut_disk_progress.get(grant)
        # Terms are additional writes. With no trusted live progress, including
        # at admission, reserve the full snapshot, staging and copy.
        output = (resources["work_bytes"] + resources["max_output_bytes"]
                  if progress is None else progress.remaining_bytes())
        disks = sample_write_volumes(self.disk_roles, {"database": 0, "temporary": 0, "output": output},
                                     reserve_bytes=self.budget.min_free_disk_bytes)
        return {f"disk_free_bytes:{self.disk_roles[role]}": facts for role, facts in disks.items()}

    def check_cut_publication_disk(self, grant: Grant):
        resources = self._grant_resources(grant)
        if (resources is None or resources.get("kind") != "task_video_cut"
                or self._cut_refusal(resources) is not None or grant not in self._cut_disk_progress):
            raise ValueError("截取发布磁盘进度无法绑定到原许可")
        checks = self._cut_disk_checks(resources, grant)
        if not all(item["passed"] for item in checks.values()):
            raise HostResourceRefusal(HostResourceDecision(False, resources, checks, "cut_output_volume_insufficient"))

    @staticmethod
    def _cut_owner_matches(work) -> bool:
        return (work.owner_type == "creation_job" and work.owner_id.startswith("job_media_")
                and work.unit_key == f"task_media:{work.input_digest}")

    def _scene_scope_matches(self, work, resources) -> bool:
        scene = self.budget.scene_window
        prepare = getattr(work, "owner_type", None) == "device_preparation"
        if scene is None or scene.bound_resources_digest is None:
            return not prepare
        if scene.bootstrap_plan_id is not None:
            matches = (prepare and work.unit_key == SCENE_PREPARATION_UNIT
                       and work.owner_id == scene.bootstrap_plan_id)
        else:
            request_id = work.request_id if isinstance(work, Grant) else work.id
            matches = (work.owner_type == "material_asset" and work.unit_key.startswith("scene-window:v1:")
                       and request_id == scene.bound_request_id)
        return matches and scene_resources_digest(resources) == scene.bound_resources_digest

    def _effective_render_resources(self, work, resources):
        if (resources.get("kind") not in {"creation_render", "creation_presenter_render"}
                or not isinstance(work, (WorkRequest, Grant)) or work.owner_type != "creation_job"
                or work.attempt_number < 2 or not work.unit_key.startswith("render:")):
            return resources
        from app.creation.render_generation import published_verification_artifact
        request_id = work.request_id if isinstance(work, Grant) else work.id
        with sqlite3.connect(f"file:{quote(str(self.database_path))}?mode=ro", uri=True) as conn:
            artifact = published_verification_artifact(conn, work.workspace_id, work.owner_id, request_id)
        if artifact is not None:
            # This phase reads one registered file for digest and ffprobe. Its
            # producing renderer's budget stays sealed on the original request.
            return {"kind": "material_probe_meta", "size_bytes": artifact[1]}
        return resources

    def admit(self, request: WorkRequest) -> HostResourceDecision:
        resources = request.resources
        accelerated = is_accelerated_export(resources)
        if accelerated:
            if request.owner_type != "creation_job" or not request.unit_key.startswith("render:"):
                return HostResourceDecision(False, dict(resources), {}, "direct_export_owner_invalid")
        if (request.resources.get("kind") == "material_scene_window"
                and not self._scene_scope_matches(request, request.resources)):
            return HostResourceDecision(None, {}, {}, "scene_preparation_scope_mismatch")
        if request.resources.get("kind") == "task_video_cut" and not self._cut_owner_matches(request):
            return HostResourceDecision(False, dict(request.resources), {}, "cut_owner_invalid")
        if (request.resources.get('kind') in DELIVERY_KINDS
                and (request.owner_type != 'creation_job' or request.unit_key !=
                     DELIVERY_KINDS[request.resources['kind']][1] + str(request.resources.get('unit_id')))):
            return HostResourceDecision(False, dict(request.resources), {}, 'audio_delivery_owner_invalid')
        if (request.resources.get('kind') == 'creation_packet_copy'
                and (request.owner_type != 'creation_job'
                     or request.unit_key != PACKET_COPY_UNIT_PREFIX + str(request.resources.get('unit_id')))):
            return HostResourceDecision(False, dict(request.resources), {}, 'packet_copy_owner_invalid')
        if (request.resources.get('input_scope') == 'single_call_preparation_v1'
                and (request.owner_type != 'device_preparation' or request.unit_key != 'narration-prepare:v1')):
            return HostResourceDecision(False, dict(request.resources), {}, 'narration_preparation_owner_invalid')
        decision = self._sample(self._effective_render_resources(request, request.resources))
        if (decision.verdict is True and accelerated and decision.declared.get("kind") == "creation_render"
                and resources["picture_encoder"] != "copy"
                and self.budget.cpu_render.exceeds_picture_limits(resources, resources["timeout_seconds"])):
            # Only the expanded envelope requires a live encoder. Under the
            # same permit the renderer rechecks it before accepting any frames.
            from app.media_encoder import probe_export_hardware

            if probe_export_hardware(resources["width_px"], resources["height_px"], resources["threads"]) != resources["picture_encoder"]:
                decision = HostResourceDecision(False, decision.declared, decision.checks,
                                                "direct_encoder_unavailable", decision.observed_interval_seconds)
        if decision.verdict is not True:
            logger.warning("Device resource admission: %s", json.dumps({
                "request_id": request.id,
                "verdict": decision.verdict,
                # Only resource dimensions, never the full request or its content.
                "declared": {name: decision.declared[name] for name in (
                    "size_bytes", "duration_seconds", "timeout_seconds",
                    "width_px", "height_px", "input_bytes", "clip_count",
                    "overlay_count", "max_output_bytes", "threads", "text_chars",
                    "section_count", "reference_bytes", "source_frame_rate_fps",
                    "scan_seconds", "output_sample_fps", "source_width_px",
                    "source_height_px", "output_max_width_px", "output_max_frames",
                    "ffmpeg_threads",
                ) if type(decision.declared.get(name)) in {int, float}},
                "checks": decision.checks,
                "reason": decision.reason,
                "observed_interval_seconds": decision.observed_interval_seconds,
            }, ensure_ascii=False))
        return decision

    def _grant_resources(self, grant: Grant) -> dict[str, object] | None:
        if grant.database_path != self.database_path:
            return None
        try:
            with sqlite3.connect(f"file:{quote(str(self.database_path))}?mode=ro", uri=True) as conn:
                row = conn.execute(
                    """SELECT resources_json FROM device_work_requests WHERE id=?
                    AND workspace_id=? AND owner_type=? AND owner_id=?
                    AND unit_key=? AND input_digest=? AND attempt_number=?
                    AND last_grant_generation=? AND state IN ('granted','yield_requested')""",
                    (grant.request_id, grant.workspace_id, grant.owner_type, grant.owner_id,
                     grant.unit_key, grant.input_digest, grant.attempt_number, grant.generation),
                ).fetchone()
            resources = json.loads(row[0]) if row else None
            if (isinstance(resources, dict) and resources.get("kind") == "material_scene_window"
                    and not self._scene_scope_matches(grant, resources)):
                return None
            if (isinstance(resources, dict) and resources.get("kind") == "task_video_cut"
                    and not self._cut_owner_matches(grant)):
                return None
            if (isinstance(resources, dict) and resources.get('input_scope') == 'single_call_preparation_v1'
                    and (grant.owner_type != 'device_preparation' or grant.unit_key != 'narration-prepare:v1')):
                return None
            if (isinstance(resources, dict) and resources.get('kind') in DELIVERY_KINDS
                    and (grant.owner_type != 'creation_job' or grant.unit_key !=
                         DELIVERY_KINDS[resources['kind']][1] + str(resources.get('unit_id')))):
                return None
            if (isinstance(resources, dict) and resources.get('kind') == 'creation_delivery_adoption'
                    and resources.get('database_path') != str(self.database_path)):
                return None
            if (isinstance(resources, dict) and resources.get('kind') == 'creation_packet_copy'
                    and (grant.owner_type != 'creation_job'
                         or grant.unit_key != PACKET_COPY_UNIT_PREFIX + str(resources.get('unit_id')))):
                return None
            return self._effective_render_resources(grant, resources) if isinstance(resources, dict) else None
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return None

    def continue_unit(self, grant: Grant) -> bool | None:
        resources = self._grant_resources(grant)
        render = resources is not None and resources.get("kind") in {
            "creation_render", "creation_presenter_render", "task_clip_preview", "task_video_cut"}
        tracked = (resources is not None and (resources.get("kind") in DELIVERY_KINDS or resources.get("kind") in {"creation_narration", "creation_person_render", "quality_check", "cover_generation", "material_visual_query", "creation_packet_copy"})
                and (getattr(self.budget, DELIVERY_KINDS[resources["kind"]][0]) if resources["kind"] in DELIVERY_KINDS else
                     self.budget.packet_copy if resources["kind"] == "creation_packet_copy" else
                     self.budget.material_visual_query if resources["kind"] == "material_visual_query" else
                     self.budget.cover if resources["kind"] == "cover_generation" else
                     self.budget.quality if resources["kind"] == "quality_check" else
                     self.budget.presenter if resources["kind"] == "creation_person_render" else self.budget.narration) is not None)
        if (render or tracked) and self.budget.max_disk_io_bytes_per_second is not None:
            with self._io_lock:
                key = (grant.request_id, grant.generation)
                if key != self._running_io_key:
                    self._running_io.clear()
                    self._running_io_key = key
                    self._running_io_unavailable = None
                    self._running_io_exceeded = None
                if self._running_io_unavailable is not None:
                    decision = HostResourceDecision(None, resources, {}, self._running_io_unavailable)
                elif self._running_io_exceeded is not None:
                    io = self._running_io_exceeded
                    decision = HostResourceDecision(False, resources, {"disk_io_bytes_per_second": io},
                                                    observed_interval_seconds=io["sample_interval_seconds"])
                else:
                    decision = self._sample(resources, running_io=tracked, running_render=render, cpu_grant=grant)
                    if decision.reason == "io_observation_gap":
                        self._running_io_unavailable = decision.reason
        elif render or tracked:
            decision = self._sample(resources, running_io=tracked, running_render=render, cpu_grant=grant)
        else:
            decision = (self._sample(resources, running=True) if resources is not None else
                    HostResourceDecision(None, {}, {}, "granted_resources_unreadable"))
        if decision.verdict is not True:
            raise HostResourceRefusal(decision)
        return True

    def scene_runtime_limits(self, grant: Grant, *, purpose: str | None = None) -> SceneRuntimeLimits | None:
        resources = self._grant_resources(grant)
        if resources is None:
            raise RecoveryBlocked("获许可资源事实不可读取，不能执行子进程")
        if isinstance(grant, Grant) and grant.owner_type == "creation_job" and grant.unit_key.startswith("segment_revision:"):
            from app.profile_reference_media import prepared_segment_revision_reference

            try:
                prepared_segment_revision_reference(grant, resources)
            except PermissionError as exc:
                raise RecoveryBlocked(str(exc)) from exc
            narration = self.budget.narration
            duration = resources.get("duration_seconds")
            if (purpose is not None or narration is None or narration.input_scope != resources["input_scope"]
                    or type(duration) not in {int, float} or not 0 < duration <= narration.max_duration_seconds
                    or any(resources.get(name) != getattr(narration, name) for name in (
                        "preparation_backend_identity", "preparation_shape_digest", "preparation_receipt_sha256"))
                    or not narration_write_volumes_valid(resources, narration)):
                raise RecoveryBlocked("段落改写的配音许可与单次标定预算不一致")
        if resources.get("kind") == "task_video_cut":
            if purpose is not None or sys.platform != "darwin" or self._cut_refusal(resources) is not None:
                raise RecoveryBlocked("截取许可与当前 CPU 进程或产物卷预算不一致")
            cut = self.budget.cpu_render
            return SceneRuntimeLimits(cut.additional_memory_bytes, cut.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes,
                self.budget.sample_seconds, self.memory_monitor, collect_cpu=True, cpu_policy=cut.running_cpu_policy)
        cpu_policy = (self.budget.cpu_render.running_cpu_policy
            if resources.get("kind") == "creation_render" and self.budget.cpu_render is not None else None)
        if resources.get("kind") == "creation_render" and cpu_policy is None:
            raise RecoveryBlocked("成片CPU调度策略尚未准备")
        if resources.get('kind') in DELIVERY_KINDS:
            operation = DELIVERY_KINDS[resources['kind']][0]
            delivery = getattr(self.budget, operation)
            expected_purpose = {'creation_delivery_adoption': 'delivery_adoption',
                'creation_subtitle_sidecar': 'subtitle_sidecar'}.get(resources['kind'], operation)
            if (purpose not in {None, expected_purpose}
                    or audio_delivery_refusal(resources, delivery,
                        sidecar_output_limit=self.budget.cpu_render.max_output_bytes if self.budget.cpu_render is not None else None) is not None):
                raise RecoveryBlocked('音频交付许可、原单元或过程策略不一致')
            return SceneRuntimeLimits(delivery.max_process_rss_bytes, delivery.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes,
                delivery.runtime_sample_seconds, self.memory_monitor)
        if resources.get('kind') == 'creation_packet_copy':
            copy = self.budget.packet_copy
            if purpose not in {None, 'packet_copy'} or packet_copy_refusal(resources, copy) is not None:
                raise RecoveryBlocked('封装拼接许可、原单元或过程策略不一致')
            return SceneRuntimeLimits(copy.max_process_rss_bytes, copy.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes,
                copy.runtime_sample_seconds, self.memory_monitor)
        if resources.get("kind") == "material_visual_query" or purpose == "material_visual_query":
            query = self.budget.material_visual_query
            if (grant.owner_type != "material_retrieval" or not grant.unit_key.startswith("visual-query:v1:")
                    or purpose not in {None, "material_visual_query"}
                    or resources.get("kind") != "material_visual_query"
                    or material_visual_query_refusal(resources, query) is not None):
                raise RecoveryBlocked("视觉查询许可、专属标定或执行用途不一致")
            return SceneRuntimeLimits(query.max_process_rss_bytes, query.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes, query.runtime_sample_seconds, self.memory_monitor)
        if resources.get("kind") == "cover_generation":
            cover = self.budget.cover
            if cover is None or resources.get("budget_digest") != cover.digest:
                raise RecoveryBlocked("封面独立进程预算尚未标定或已经变化")
            return SceneRuntimeLimits(cover.max_process_rss_bytes, cover.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes, cover.runtime_sample_seconds, self.memory_monitor)
        if resources.get("kind") == "quality_check":
            quality = self.budget.quality
            if quality is None or resources.get("budget_digest") != budget_identity(quality):
                raise RecoveryBlocked("质检独立进程预算尚未标定或已经变化")
            return SceneRuntimeLimits(quality.max_process_rss_bytes, quality.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes, quality.runtime_sample_seconds, self.memory_monitor)
        if purpose == 'task_audio':
            if (grant.owner_type != 'creation_job' or not grant.unit_key.startswith(('narration:merge:v1:', 'narration_edit:pcm:'))
                    or resources.get('kind') != 'task_audio' or resources.get('execution_mode') != PCM_ASSEMBLY_MODE
                    or audio_resource_refusal(resources,self.budget.cpu_audio) is not None):
                raise RecoveryBlocked('原PCM组装许可、单元或CPU音频预算不一致')
        elif purpose is not None:
            if (purpose != "audio_mix" or resources.get("kind") not in {"creation_render", "creation_presenter_render"}
                    or not isinstance(resources.get("audio_mix"), dict)
                    or resources["audio_mix"].get("kind") != "task_audio"):
                raise RecoveryBlocked("当前许可未封存组合音频执行用途")
            refusal = audio_resource_refusal(resources["audio_mix"], self.budget.cpu_audio)
            if refusal is not None:
                raise RecoveryBlocked("组合音频子进程预算尚未标定或许可声明无效")
            resources = resources["audio_mix"]
        if resources.get("kind") in {"creation_render", "creation_presenter_render", "task_clip_preview"}:
            render = (self.budget.presenter_cpu_render if resources["kind"] == "creation_presenter_render"
                      else self.budget.clip_preview if resources["kind"] == "task_clip_preview" else self.budget.cpu_render)
            if render is None or resources.get("execution_mode") != "cpu_ffmpeg":
                raise RecoveryBlocked("CPU 成片进程预算尚未标定或执行模式无效")
            if (resources["kind"] == "task_clip_preview" and isinstance(render, ClipPreviewBudget)
                    and render.preparation_scope_digest is not None
                    and resources.get("preparation_scope_digest") != render.preparation_scope_digest):
                raise RecoveryBlocked("短预览的进程许可不匹配已测范围")
            return SceneRuntimeLimits(render.additional_memory_bytes, render.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes, self.budget.sample_seconds, self.memory_monitor,
                collect_cpu=cpu_policy is not None, cpu_policy=cpu_policy)
        if resources.get('kind')=='native_command':
            native = self.budget.native_command
            if native is None or resources.get('execution_mode')!='isolated_task_shell':
                raise RecoveryBlocked('原生进程资源策略尚未校准')
            return SceneRuntimeLimits(native.max_process_rss_bytes,native.max_process_threads,
                self.budget.min_available_memory_bytes,self.budget.max_swap_used_bytes,native.runtime_sample_seconds,self.memory_monitor)
        if resources.get("kind") == "media_script":
            script = self.budget.media_script
            if script is None or resources.get("execution_mode") != "isolated_python_pillow":
                raise RecoveryBlocked("隔离脚本进程预算尚未标定或执行模式无效")
            return SceneRuntimeLimits(script.max_process_rss_bytes, script.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes, script.runtime_sample_seconds, self.memory_monitor)
        if resources.get("kind") == "task_output_observation":
            observation = self.budget.observation
            if observation is None or resources.get("execution_mode") != "local_ffmpeg_apple_vision":
                raise RecoveryBlocked("本地输出 OCR 进程预算尚未标定")
            return SceneRuntimeLimits(observation.max_process_rss_bytes, observation.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes, observation.runtime_sample_seconds, self.memory_monitor)
        if resources.get("kind") == "task_audio":
            audio = self.budget.cpu_audio
            if audio is None:
                raise RecoveryBlocked("CPU 音频进程预算尚未标定")
            return SceneRuntimeLimits(audio.max_process_rss_bytes, audio.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes, audio.runtime_sample_seconds, self.memory_monitor,
                collect_cpu=cpu_policy is not None, cpu_policy=cpu_policy)
        if resources.get("kind") in {"creation_narration", "creation_person_render"}:
            narration = (self.budget.presenter if resources["kind"] == "creation_person_render"
                         else self.budget.narration)
            if narration is None:
                raise RecoveryBlocked("配音进程预算尚未标定")
            if resources["kind"] == "creation_person_render":
                if not presenter_scope_matches(resources, narration):
                    raise RecoveryBlocked("人物口型许可的模型、画幅或实测预算已变化")
                if narration.preparation_scope == "windowed_probe_v1" and (
                        grant.owner_type != "device_preparation" or grant.unit_key != "presenter-prepare:v1"):
                    raise RecoveryBlocked("候选人物口型标定预算只能执行本次正式设备准备")
            return SceneRuntimeLimits(
                narration.max_process_rss_bytes, narration.max_process_threads,
                self.budget.min_available_memory_bytes, self.budget.max_swap_used_bytes,
                narration.runtime_sample_seconds, self.memory_monitor,
                collect_cpu=resources["kind"] == "creation_narration" and narration.running_cpu_policy is not None,
                cpu_policy=narration.running_cpu_policy if resources["kind"] == "creation_narration" else None,
            )
        if resources.get("kind") != "material_scene_window":
            return None
        scene = self.budget.scene_window
        if scene is None:
            raise RecoveryBlocked("场景进程预算未配置，不能执行子进程")
        return SceneRuntimeLimits(
            scene.max_process_rss_bytes, scene.max_process_threads,
            self.budget.min_available_memory_bytes,
            self.budget.max_swap_used_bytes, scene.runtime_sample_seconds, self.memory_monitor,
        )

    def released(self, grant: Grant) -> bool | None:
        resources = self._grant_resources(grant)
        # This probe owns no persistent browser context: Chrome is held by the
        # application-scoped session manager and closed on API shutdown. The
        # grant's registered process groups are independently checked by the
        # DeviceScheduler before this per-unit resource lease is released.
        if resources is None:
            return None
        if resources.get("kind") == "material_visual_query":
            if grant.owner_type != "material_retrieval" or not grant.unit_key.startswith("visual-query:v1:"):
                return None
            return True  # The scheduler independently proves the encoder's registered group exited.
        if resources.get('kind') == 'creation_packet_copy' or resources.get('kind') in DELIVERY_KINDS:
            return True  # The scheduler separately proves every registered child group exited.
        if resources.get("kind") in {"quality_check", "cover_generation"}:
            return True  # Scheduler separately proves the registered Python/native group exited.
        if resources.get("kind") in self._SUPPORTED_KINDS:
            return True
        if (resources.get("kind") == "task_output_observation"
                and resources.get("execution_mode") == "local_ffmpeg_apple_vision"):
            return True  # Scheduler proves registered decode/OCR child groups exited.
        if resources.get("kind") == "creation_narration" and resources.get("execution_mode") == "isolated_qwen3_tts":
            # The scheduler first proves every registered child group exited.
            # MLX exists only inside that group, never the API process.
            return True
        if resources.get("kind") == "creation_person_render" and resources.get("execution_mode") == "isolated_avatar_lipsync":
            return True  # Resident model allocations live only in the proven-exited child group.
        if resources.get("kind") == "creation_montage_plan" and resources.get("execution_mode") == "metadata_only":
            return True
        if resources.get("kind") == "task_video_cut" and resources.get("execution_mode") == "cpu_ffmpeg":
            self._cut_disk_progress.pop(grant, None)
            return True  # Scheduler has already proved all registered child groups exited.
        if (resources.get("kind") in {"creation_render", "creation_presenter_render", "task_clip_preview"}
                and resources.get("execution_mode") == "cpu_ffmpeg"):
            return True
        if resources.get("kind") == "task_audio" and resources.get("execution_mode") in {"cpu_ffmpeg", PCM_ASSEMBLY_MODE}:
            return True
        if resources.get('kind')=='native_command' and resources.get('execution_mode')=='isolated_task_shell':
            return True
        if resources.get("kind") == "media_script" and resources.get("execution_mode") == "isolated_python_pillow":
            return True  # Existing scheduler first proves the registered single-process group exited.
        if resources.get("kind") == "material_scene_window":
            return True
        return None


class HostProcessProbe:
    """Track exact PID/start/boot plus the POSIX process group owned by a child."""

    def __init__(self) -> None:
        if os.name != "posix" or sys.platform not in {"darwin", "linux"}:
            raise RuntimeError("Host process probe supports macOS and Linux only")
        self.last_group_observation = None  # Diagnostic only; never a release verdict cache.

    @staticmethod
    def _boot_id() -> str:
        if sys.platform == "linux":
            return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        return f"darwin:{psutil.boot_time():.0f}"

    def identity(self, pid: int) -> ProcessIdentity:
        return ProcessIdentity(pid, f"{psutil.Process(pid).create_time():.6f}", self._boot_id())

    def current(self) -> ProcessIdentity:
        return self.identity(os.getpid())

    def _state(self, child: ProcessIdentity, *, group: bool) -> RecoveryState:
        observation = {"registered": {"pid": child.pid, "start_token": child.start_token, "boot_id": child.boot_id},
                       "step": "boot"}
        if group:
            self.last_group_observation = observation
        def unknown(reason, exc=None):
            observation["reason"] = reason
            if exc is not None:
                observation["error"] = {"type": type(exc).__name__, "errno": getattr(exc, "errno", None),
                                        "message": str(exc)[:160]}
            return "unknown"
        try:
            boot = self._boot_id()
            observation["observed_boot_id"] = boot
            if not boot:
                return unknown("boot_id_unavailable")
            if child.boot_id != boot:
                return "released"
            try:
                observation["step"] = "identity"
                observed = self.identity(child.pid)
            except psutil.NoSuchProcess:
                observed = None
                observation["identity_not_found"] = True
            except (OSError, psutil.Error, RuntimeError) as exc:
                observation["identity_error"] = {"type": type(exc).__name__, "errno": getattr(exc, "errno", None),
                                                  "message": str(exc)[:160]}
                # macOS create_time reads kinfo_proc through sysctl. Its exact
                # short-read error can race exit; unrelated RuntimeError still
                # propagates, and holder handling retains the original rule.
                if isinstance(exc, RuntimeError) and (
                    not group or sys.platform != "darwin" or str(exc) != "sysctl() size mismatch"
                ):
                    raise
                if not group:
                    return unknown("identity_unavailable")
                # Only the already registered PGID's definite absence proves
                # release. A surviving descendant, EPERM or any other error
                # keeps the metadata failure unknown.
                try:
                    observation["step"] = "pgid"
                    os.killpg(child.pid, 0)
                    observation["killpg_result"] = "exists"
                except OSError as group_error:
                    observation["killpg_errno"] = group_error.errno
                    if group_error.errno == errno.ESRCH:
                        return "released"
                return unknown("identity_unavailable_group_unproven")
            if observed is not None:
                observation["observed_identity"] = {"pid": observed.pid, "start_token": observed.start_token,
                                                    "boot_id": observed.boot_id}
            if observed is not None and observed.start_token != child.start_token:
                return unknown("identity_mismatch") if group else "released"
            if group:
                # Wrapper makes its PID the session and process-group ID before
                # registration. A surviving grandchild retains this group ID.
                try:
                    observation["step"] = "pgid"
                    os.killpg(child.pid, 0)
                    observation["killpg_result"] = "exists"
                except ProcessLookupError:
                    observation["killpg_errno"] = errno.ESRCH
                    return "released"
                except PermissionError as exc:
                    observation["killpg_errno"] = exc.errno
                    return unknown("pgid_permission_denied", exc)
                return "active"
            return "active" if observed is not None else "released"
        except (OSError, psutil.Error, ValueError) as exc:
            return unknown("process_probe_error", exc)

    def children_released(self, children: tuple[ProcessIdentity, ...]) -> bool | None:
        states = tuple(self._state(child, group=True) for child in children)
        if "active" in states:
            return False
        if "unknown" in states:
            return None
        return True

    def recovery_state(self, holder: ProcessIdentity,
                       children: tuple[ProcessIdentity, ...]) -> RecoveryState:
        states = (self._state(holder, group=False),
                  *(self._state(child, group=True) for child in children))
        if "active" in states:
            return "active"
        if "unknown" in states:
            return "unknown"
        return "released"
