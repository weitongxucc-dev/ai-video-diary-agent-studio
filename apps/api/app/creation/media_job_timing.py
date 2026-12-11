"""Read-side media timings derived from already persisted unit receipts."""

from dataclasses import dataclass
from datetime import datetime

from app.creation.contracts import TaskEvent


_START = "task_execution_unit_started"
_END = "task_execution_unit_settled"

_SETTLEMENT_PHASES = {
    "audio_assembly_worker_output_measurement": "audio_assembly",
    "audio_delivery_worker_output_measurement": "audio_delivery",
    "picture_packet_worker_output_measurement": "picture_packet_copy",
    "picture_fragment_worker_output_measurement": "picture_fragment",
    "picture_fragment_preflight_no_output": "picture_fragment",
    "subtitle_sidecar_worker_output_measurement": "subtitle_sidecar",
}

_QUEUE_PHASE_PREFIXES = (
    ("render:audio-assembly:", "audio_assembly"),
    ("render:audio-encode:v1:", "audio_delivery"),
    ("render:final-mux:v1:", "final_mux"),
    ("render:packet-copy:v1:", "picture_packet_copy"),
    ("render:picture-fragment:v1:", "picture_fragment"),
    ("render:subtitle-sidecar:v1:", "subtitle_sidecar"),
)


@dataclass(frozen=True)
class DeviceQueueWindow:
    request_id: str
    unit_key: str
    attempt_number: int | None
    epoch: int | None
    permit_generation: int | None
    queued_at: str | None
    granted_at: str | None


def _segment_phase(unit_key: str) -> str | None:
    phase = unit_key.partition(":")[0]
    return phase if phase in {"segment_video", "segment_revision"} else None


def _started_phase(event: TaskEvent) -> str | None:
    phase = event.payload.get("phase")
    if phase in _SETTLEMENT_PHASES.values():
        return phase
    if phase is None:
        return _segment_phase(event.payload["unit_key"])
    return None


def _settled_phase(event: TaskEvent) -> str | None:
    source = event.payload.get("usage_source")
    if source == "local_execution_measurement":
        return _segment_phase(event.payload["unit_key"])
    return _SETTLEMENT_PHASES.get(source)


def project_job_media_timing(events: list[TaskEvent]) -> list[dict]:
    """Measure a media unit from its start receipt to its own settlement."""
    groups = {}
    for event in events:
        request_id = event.payload["request_id"]
        generation = event.payload["permit_generation"]
        if event.payload.get("usage_id") != f"{request_id}:{generation}":
            continue
        key = (event.workspace_id, event.task_id, event.job_id, request_id, event.payload["unit_key"], generation)
        groups.setdefault(key, {_START: [], _END: []})[event.event_type].append(event)

    rows = []
    for group in groups.values():
        starts, ends = group[_START], group[_END]
        phase = next((phase for event in starts if (phase := _started_phase(event)) is not None), None)
        if phase is None:
            phase = next((phase for event in ends if (phase := _settled_phase(event)) is not None), None)
        if phase is None:
            continue
        started = starts[0].created_at if len(starts) == 1 else None
        settled = ends[0].created_at if len(ends) == 1 else None
        started = started if started is not None and started.utcoffset() is not None else None
        settled = settled if settled is not None and settled.utcoffset() is not None else None
        duration_ms = None
        if (started is not None and settled is not None and settled >= started
                and _started_phase(starts[0]) == phase == _settled_phase(ends[0])):
            # Reconciliation can write a picture settlement long after its worker exited.
            # Its zero output footprint cannot establish the original execution endpoint.
            if phase != "picture_fragment" or (ends[0].payload.get("output_bytes") or 0) > 0:
                duration_ms = round((settled - started).total_seconds() * 1000)
        rows.append({"phase": phase, "started_at": started, "settled_at": settled, "duration_ms": duration_ms})
    return rows


def _queue_time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return timestamp if timestamp.utcoffset() is not None else None


def project_job_device_queue(windows: list[DeviceQueueWindow], events: list[TaskEvent]) -> list[dict]:
    phases = {}
    for event in events:
        request_id = event.payload["request_id"]
        generation = event.payload["permit_generation"]
        phase = _started_phase(event) if event.event_type == _START else _settled_phase(event)
        if phase and event.payload.get("usage_id") == f"{request_id}:{generation}":
            phases.setdefault((request_id, event.payload["unit_key"], generation), set()).add(phase)

    rows = []
    for window in windows:
        queued, granted = _queue_time(window.queued_at), _queue_time(window.granted_at)
        duration_ms = (round((granted - queued).total_seconds() * 1000)
                       if queued is not None and granted is not None and granted >= queued else None)
        phase = _segment_phase(window.unit_key) or next(
            (kind for prefix, kind in _QUEUE_PHASE_PREFIXES if window.unit_key.startswith(prefix)), None)
        if phase is None:
            receipt_phases = phases.get((window.request_id, window.unit_key, window.permit_generation), set())
            if len(receipt_phases) == 1:
                phase = next(iter(receipt_phases))
        rows.append({"request_id": window.request_id, "attempt_number": window.attempt_number,
                     "epoch": window.epoch, "permit_generation": window.permit_generation,
                     "phase": phase, "queued_at": queued, "granted_at": granted, "duration_ms": duration_ms})
    return rows
