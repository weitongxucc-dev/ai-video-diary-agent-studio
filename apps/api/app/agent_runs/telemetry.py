"""Fail-open telemetry for AgentRun execution.

AgentRun events are the durable business facts.  This module is a diagnostic
adapter that records a safe, queryable trace projection and optionally mirrors
it to OpenTelemetry when the runtime has an SDK configured.  It never accepts
raw prompts, user content, paths, credentials, tool arguments, or private
reasoning.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import math
import re
import threading
from typing import Callable, Iterable, Mapping

from app.models import utc_now

try:  # OpenTelemetry is optional for local development and tests.
    from opentelemetry import trace as _otel_trace
    from opentelemetry.trace import SpanKind as _OtelSpanKind
    from opentelemetry.trace import Status as _OtelStatus
    from opentelemetry.trace import StatusCode as _OtelStatusCode
except Exception:  # pragma: no cover - exercised by the no-dependency fallback
    _otel_trace = None
    _OtelSpanKind = None
    _OtelStatus = None
    _OtelStatusCode = None


TelemetryStatus = str

_SAFE_KEY = re.compile(r"^[a-z][a-z0-9_.-]{0,95}$")
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_.-]{0,79}$")
_SAFE_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,119}$")
_SAFE_REF_VALUE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,179}$")
_PATH = re.compile(r"^[/\\]|(?:^|[/\\])(?:Users|private|var|tmp|home|Volumes|Applications)(?:[/\\]|$)|^[A-Za-z]:[/\\]|^~[/\\]")
_SAFE_KEYS = frozenset(
    {
        "agent.kind",
        "agent.source",
        "agent.stage",
        "agent.status",
        "agent.outcome",
        "agent.attempt_number",
        "gen_ai.operation.name",
        "gen_ai.provider.name",
        "gen_ai.request.model",
        "gen_ai.request.kind",
        "gen_ai.request.sequence",
        "gen_ai.request.status",
        "gen_ai.response.model",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "tool.name",
        "tool.type",
        "tool.effect",
        "tool.status",
        "tool.result_status",
        "tool.result_digest",
        "job.kind",
        "job.status",
        "job.queue",
        "queue.status",
        "queue.delay_ms",
        "retry.count",
        "verification.status",
        "verification.reason_code",
        "telemetry.sampled",
        "telemetry.exported",
        "telemetry.progress_percent",
    }
)
_SAFE_REF_KEYS = frozenset(
    {
        "run_id",
        "attempt_id",
        "step_id",
        "tool_receipt_id",
        "job_id",
        "timeline_version_id",
        "decision_request_id",
        "artifact_id",
        "conversation_id",
        "creation_task_id",
        "trace_group_id",
        "model_request_id",
        "model_parent_request_id",
        "model_retry_of",
    }
)
_TERMINAL_STATUSES = frozenset({"ok", "error", "cancelled", "unknown", "waiting"})


def _digest(value: str, *, length: int = 20) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]


def _iso(value: datetime) -> str:
    return value.isoformat()


def _safe_name(value: object, fallback: str) -> str:
    """Keep span, event, and metric names machine-readable and low-cardinality."""

    if isinstance(value, str):
        candidate = value.strip()
        if _SAFE_NAME.fullmatch(candidate):
            return candidate
    return fallback


def _safe_scalar(value: object) -> str | int | float | bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, str) and len(value) <= 160 and not _PATH.search(value):
        return value
    return None


def sanitize_attributes(attributes: Mapping[str, object] | None) -> dict[str, object]:
    """Keep only low-cardinality, non-sensitive scalar attributes.

    This is an allowlist-first boundary.  Unknown keys and structured values
    are omitted so a future event cannot accidentally publish a prompt, path,
    request body, or tool payload.
    """

    if not attributes:
        return {}
    safe: dict[str, object] = {}
    for raw_key, raw_value in attributes.items():
        key = str(raw_key).strip().lower()
        if not _SAFE_KEY.fullmatch(key):
            continue
        if key not in _SAFE_KEYS:
            continue
        value = _safe_scalar(raw_value)
        if value is None:
            continue
        safe[key] = value
    return safe


def sanitize_refs(refs: Mapping[str, object] | None) -> dict[str, str]:
    """Keep identifiers as references while rejecting paths and free text."""

    if not refs:
        return {}
    safe: dict[str, str] = {}
    for raw_key, raw_value in refs.items():
        key = str(raw_key).strip()
        if key not in _SAFE_REF_KEYS or not isinstance(raw_value, str):
            continue
        value = raw_value.strip()
        if (
            not value
            or len(value) > 180
            or _PATH.search(value)
            or "\n" in value
            or not _SAFE_REF_VALUE.fullmatch(value)
        ):
            continue
        safe[key] = value
    return safe


def _status_for_otel(status: TelemetryStatus) -> object | None:
    if _OtelStatus is None or _OtelStatusCode is None:
        return None
    if status == "error":
        return _OtelStatus(_OtelStatusCode.ERROR)
    return _OtelStatus(_OtelStatusCode.OK)


@dataclass(frozen=True)
class TelemetryEventRecord:
    name: str
    occurred_at: datetime
    attributes: dict[str, object] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TelemetrySpanRecord:
    span_id: str
    trace_id: str
    run_id: str
    attempt_id: str
    name: str
    kind: str
    parent_span_id: str | None
    step_id: str | None
    status: TelemetryStatus
    started_at: datetime
    ended_at: datetime | None
    duration_ms: int | None
    attributes: dict[str, object]
    refs: dict[str, str]
    events: tuple[TelemetryEventRecord, ...]
    sampled: bool
    otel_trace_id: str | None = None


@dataclass(frozen=True)
class TelemetryMetricRecord:
    name: str
    value: float
    unit: str
    occurred_at: datetime
    attributes: dict[str, object] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TelemetryLogRecord:
    severity: str
    code: str
    occurred_at: datetime
    attributes: dict[str, object] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class TelemetryRunSnapshot:
    run_id: str
    spans: tuple[TelemetrySpanRecord, ...]
    metrics: tuple[TelemetryMetricRecord, ...]
    events: tuple[TelemetryEventRecord, ...]
    logs: tuple[TelemetryLogRecord, ...] = ()
    export_failures: int = 0


@dataclass(frozen=True)
class TelemetrySampler:
    """Deterministic head sampling with outcome-based retention."""

    rate: float = 1.0

    def __post_init__(self) -> None:
        if not isinstance(self.rate, (int, float)) or not 0 <= float(self.rate) <= 1:
            raise ValueError("Telemetry 采样率必须在 0 到 1 之间")

    def should_sample(self, run_id: str, *, force: bool = False) -> bool:
        if force:
            return True
        if self.rate >= 1:
            return True
        if self.rate <= 0:
            return False
        bucket = int(_digest(run_id, length=8), 16) / float(16**8)
        return bucket < float(self.rate)

    @staticmethod
    def retain_for_outcome(status: str | None) -> bool:
        return status in {"error", "cancelled", "unknown", "waiting"}


@dataclass
class _MutableSpan:
    span_id: str
    trace_id: str
    run_id: str
    attempt_id: str
    name: str
    kind: str
    parent_span_id: str | None
    step_id: str | None
    started_at: datetime
    status: TelemetryStatus = "unset"
    ended_at: datetime | None = None
    attributes: dict[str, object] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)
    events: list[TelemetryEventRecord] = field(default_factory=list)
    sampled: bool = True
    otel_span: object | None = None
    otel_trace_id: str | None = None

    def snapshot(self) -> TelemetrySpanRecord:
        duration_ms = None
        if self.ended_at is not None:
            duration_ms = max(0, int((self.ended_at - self.started_at).total_seconds() * 1000))
        return TelemetrySpanRecord(
            span_id=self.span_id,
            trace_id=self.trace_id,
            run_id=self.run_id,
            attempt_id=self.attempt_id,
            name=self.name,
            kind=self.kind,
            parent_span_id=self.parent_span_id,
            step_id=self.step_id,
            status=self.status,
            started_at=self.started_at,
            ended_at=self.ended_at,
            duration_ms=duration_ms,
            attributes=dict(self.attributes),
            refs=dict(self.refs),
            events=tuple(self.events),
            sampled=self.sampled,
            otel_trace_id=self.otel_trace_id,
        )


class TelemetrySpanHandle:
    """Small lifecycle handle returned to runtime adapters."""

    def __init__(self, owner: "AgentTelemetry", span_id: str) -> None:
        self._owner = owner
        self.span_id = span_id

    def add_event(
        self,
        name: str,
        *,
        attributes: Mapping[str, object] | None = None,
        refs: Mapping[str, object] | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        self._owner.record_event(
            name,
            span_id=self.span_id,
            attributes=attributes,
            refs=refs,
            occurred_at=occurred_at,
        )

    def set_attributes(self, attributes: Mapping[str, object] | None) -> None:
        self._owner.set_span_attributes(self.span_id, attributes)

    def finish(
        self,
        status: TelemetryStatus = "ok",
        *,
        attributes: Mapping[str, object] | None = None,
        ended_at: datetime | None = None,
    ) -> TelemetrySpanRecord | None:
        return self._owner.finish_span(
            self.span_id,
            status=status,
            attributes=attributes,
            ended_at=ended_at,
        )


class AgentTelemetry:
    """In-process trace projection with an optional OpenTelemetry mirror.

    Every public method is fail-open.  A broken exporter or unavailable SDK
    cannot change AgentRun execution or make a business operation appear
    successful.
    """

    def __init__(
        self,
        *,
        sampler: TelemetrySampler | None = None,
        exporter: Callable[[TelemetrySpanRecord | TelemetryMetricRecord | TelemetryLogRecord], object] | None = None,
        tracer_name: str = "yaohe.agent_runs",
        max_records_per_run: int = 2_000,
        max_runs: int = 256,
    ) -> None:
        self.sampler = sampler or TelemetrySampler()
        self.exporter = exporter
        self.max_records_per_run = max(100, int(max_records_per_run))
        self.max_runs = max(1, int(max_runs))
        self._lock = threading.RLock()
        self._counter = 0
        self._spans: dict[str, dict[str, _MutableSpan]] = {}
        self._metrics: dict[str, list[TelemetryMetricRecord]] = {}
        self._events: dict[str, list[TelemetryEventRecord]] = {}
        self._logs: dict[str, list[TelemetryLogRecord]] = {}
        self._export_failures: dict[str, int] = {}
        self._run_last_seen: dict[str, float] = {}
        self._tracer = _otel_trace.get_tracer(tracer_name) if _otel_trace is not None else None

    def _touch_run(self, run_id: str) -> None:
        self._run_last_seen[run_id] = utc_now().timestamp()
        if len(self._run_last_seen) <= self.max_runs:
            return
        oldest = min(self._run_last_seen, key=self._run_last_seen.get)
        self._run_last_seen.pop(oldest, None)
        self._spans.pop(oldest, None)
        self._metrics.pop(oldest, None)
        self._events.pop(oldest, None)
        self._logs.pop(oldest, None)
        self._export_failures.pop(oldest, None)

    def _next_span_id(self, run_id: str, name: str) -> str:
        self._counter += 1
        return f"agent_span_{_digest(f'{run_id}:{name}:{self._counter}', length=24)}"

    def start_span(
        self,
        *,
        run_id: str,
        attempt_id: str,
        trace_id: str,
        name: str,
        kind: str = "internal",
        parent: TelemetrySpanHandle | None = None,
        step_id: str | None = None,
        attributes: Mapping[str, object] | None = None,
        refs: Mapping[str, object] | None = None,
        started_at: datetime | None = None,
        force_sample: bool = False,
    ) -> TelemetrySpanHandle:
        """Start a safe local span and, when configured, an OTel span."""

        now = started_at or utc_now()
        safe_attrs = sanitize_attributes(attributes)
        safe_refs = sanitize_refs(refs)
        parent_id = parent.span_id if parent is not None else None
        sampled = self.sampler.should_sample(run_id, force=force_sample)
        with self._lock:
            safe_name = _safe_name(name, "agent.span")
            span_id = self._next_span_id(run_id, safe_name)
            mutable = _MutableSpan(
                span_id=span_id,
                trace_id=trace_id,
                run_id=run_id,
                attempt_id=attempt_id,
                name=safe_name,
                kind=kind,
                parent_span_id=parent_id,
                step_id=step_id,
                started_at=now,
                attributes=safe_attrs,
                refs=safe_refs,
                sampled=sampled,
            )
            if self._tracer is not None:
                try:
                    otel_parent = None
                    if parent is not None:
                        parent_span = self._find_span(parent.span_id)
                        if parent_span is not None and parent_span.otel_span is not None:
                            otel_parent = _otel_trace.set_span_in_context(parent_span.otel_span)
                    otel_attributes = dict(safe_attrs)
                    otel_attributes.update(
                        {
                            "yaohe.agent.run_id": run_id,
                            "yaohe.agent.attempt_id": attempt_id,
                            "yaohe.agent.trace_id": trace_id,
                        }
                    )
                    otel_kind = _OtelSpanKind.INTERNAL if _OtelSpanKind is not None else None
                    mutable.otel_span = self._tracer.start_span(
                        safe_name,
                        context=otel_parent,
                        kind=otel_kind,
                        attributes=otel_attributes,
                    )
                    context = mutable.otel_span.get_span_context()
                    if context is not None and getattr(context, "is_valid", False):
                        mutable.otel_trace_id = format(context.trace_id, "032x")
                except Exception:
                    mutable.otel_span = None
            self._spans.setdefault(run_id, {})[span_id] = mutable
            self._touch_run(run_id)
            return TelemetrySpanHandle(self, span_id)

    def _find_span(self, span_id: str) -> _MutableSpan | None:
        for spans in self._spans.values():
            found = spans.get(span_id)
            if found is not None:
                return found
        return None

    def set_span_attributes(self, span_id: str, attributes: Mapping[str, object] | None) -> None:
        with self._lock:
            span = self._find_span(span_id)
            if span is None or span.ended_at is not None:
                return
            safe_attrs = sanitize_attributes(attributes)
            span.attributes.update(safe_attrs)
            if span.otel_span is not None:
                try:
                    span.otel_span.set_attributes(safe_attrs)
                except Exception:
                    pass

    def record_event(
        self,
        name: str,
        *,
        span_id: str | None = None,
        run_id: str | None = None,
        attributes: Mapping[str, object] | None = None,
        refs: Mapping[str, object] | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        with self._lock:
            span = self._find_span(span_id) if span_id else None
            destination = span.run_id if span is not None else run_id
            if not destination:
                return
            event_refs = sanitize_refs(refs)
            event_refs.setdefault("run_id", destination)
            if span is not None:
                event_refs.setdefault("attempt_id", span.attempt_id)
                if span.step_id:
                    event_refs.setdefault("step_id", span.step_id)
            event = TelemetryEventRecord(
                name=_safe_name(name, "agent.event"),
                occurred_at=occurred_at or utc_now(),
                attributes=sanitize_attributes(attributes),
                refs=event_refs,
            )
            self._touch_run(destination)
            if span is not None:
                if len(span.events) < self.max_records_per_run:
                    span.events.append(event)
                if span.otel_span is not None:
                    try:
                        span.otel_span.add_event(event.name, attributes=event.attributes)
                    except Exception:
                        pass
            else:
                events = self._events.setdefault(destination, [])
                if len(events) < self.max_records_per_run:
                    events.append(event)

    def record_metric(
        self,
        name: str,
        value: int | float,
        *,
        unit: str = "1",
        run_id: str | None = None,
        attributes: Mapping[str, object] | None = None,
        refs: Mapping[str, object] | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            return
        metric = TelemetryMetricRecord(
            name=_safe_name(name, "agent.metric"),
            value=float(value),
            unit=str(unit)[:32],
            occurred_at=occurred_at or utc_now(),
            attributes=sanitize_attributes(attributes),
            refs={"run_id": run_id, **sanitize_refs(refs)},
        )
        if run_id is None:
            return
        with self._lock:
            self._touch_run(run_id)
            metrics = self._metrics.setdefault(run_id, [])
            if len(metrics) < self.max_records_per_run:
                metrics.append(metric)
        self._export(metric)

    def record_log(
        self,
        severity: str,
        code: str,
        *,
        run_id: str,
        attributes: Mapping[str, object] | None = None,
        refs: Mapping[str, object] | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        """Record a structured diagnostic code without a free-form message."""
        safe_severity = severity if severity in {"debug", "info", "warn", "error"} else "info"
        safe_code = code if isinstance(code, str) and _SAFE_CODE.fullmatch(code) else "telemetry.event"
        log = TelemetryLogRecord(
            severity=safe_severity,
            code=safe_code,
            occurred_at=occurred_at or utc_now(),
            attributes=sanitize_attributes(attributes),
            refs={"run_id": run_id, **sanitize_refs(refs)},
        )
        with self._lock:
            self._touch_run(run_id)
            logs = self._logs.setdefault(run_id, [])
            if len(logs) < self.max_records_per_run:
                logs.append(log)
        self._export(log)

    def record_job_queue_delay(
        self,
        *,
        run_id: str,
        job_id: str,
        queued_at: datetime,
        started_at: datetime,
    ) -> None:
        """Record queue latency when JobRun exposes both lifecycle times."""
        delay_ms = max(0, int((started_at - queued_at).total_seconds() * 1000))
        self.record_metric(
            "agent.job.queue_delay",
            delay_ms,
            unit="ms",
            run_id=run_id,
            attributes={"job.status": "started"},
            refs={"run_id": run_id, "job_id": job_id},
            occurred_at=started_at,
        )

    def record_output_verification(
        self,
        *,
        run_id: str,
        status: str,
        reason_code: str | None = None,
        refs: Mapping[str, object] | None = None,
        occurred_at: datetime | None = None,
    ) -> None:
        """Record an output check without storing the output itself."""
        safe_status = status if status in {"observed", "verified", "failed", "unknown", "skipped"} else "unknown"
        safe_reason = reason_code if isinstance(reason_code, str) and _SAFE_CODE.fullmatch(reason_code) else None
        self.record_metric(
            "agent.output.verification",
            1,
            run_id=run_id,
            attributes={
                "verification.status": safe_status,
                "verification.reason_code": safe_reason,
            },
            refs=refs,
            occurred_at=occurred_at,
        )

    def finish_span(
        self,
        span_id: str,
        *,
        status: TelemetryStatus = "ok",
        attributes: Mapping[str, object] | None = None,
        ended_at: datetime | None = None,
    ) -> TelemetrySpanRecord | None:
        status = status if status in _TERMINAL_STATUSES else "unknown"
        with self._lock:
            span = self._find_span(span_id)
            if span is None:
                return None
            if span.ended_at is not None:
                return span.snapshot()
            if attributes:
                span.attributes.update(sanitize_attributes(attributes))
            span.status = status
            span.ended_at = ended_at or utc_now()
            record = span.snapshot()
            if span.otel_span is not None:
                try:
                    otel_status = _status_for_otel(status)
                    if otel_status is not None:
                        span.otel_span.set_status(otel_status)
                    span.otel_span.end(timestamp=int(span.ended_at.timestamp() * 1_000_000_000))
                except Exception:
                    pass
        if record.sampled or self.sampler.retain_for_outcome(record.status):
            self._export(record)
        return record

    def _export(self, record: TelemetrySpanRecord | TelemetryMetricRecord | TelemetryLogRecord) -> None:
        if self.exporter is None:
            return
        run_id = record.run_id if isinstance(record, TelemetrySpanRecord) else record.refs.get("run_id", "unknown")
        try:
            self.exporter(record)
        except Exception:
            with self._lock:
                self._export_failures[run_id] = self._export_failures.get(run_id, 0) + 1

    def snapshot(self, run_id: str) -> TelemetryRunSnapshot:
        with self._lock:
            spans = tuple(
                sorted(
                    (span.snapshot() for span in self._spans.get(run_id, {}).values()),
                    key=lambda item: (item.started_at, item.span_id),
                )
            )
            return TelemetryRunSnapshot(
                run_id=run_id,
                spans=spans,
                metrics=tuple(self._metrics.get(run_id, [])),
                events=tuple(self._events.get(run_id, [])),
                logs=tuple(self._logs.get(run_id, [])),
                export_failures=self._export_failures.get(run_id, 0),
            )

    def clear(self, run_id: str | None = None) -> None:
        with self._lock:
            if run_id is None:
                self._spans.clear()
                self._metrics.clear()
                self._events.clear()
                self._logs.clear()
                self._export_failures.clear()
                self._run_last_seen.clear()
                return
            self._spans.pop(run_id, None)
            self._metrics.pop(run_id, None)
            self._events.pop(run_id, None)
            self._logs.pop(run_id, None)
            self._export_failures.pop(run_id, None)
            self._run_last_seen.pop(run_id, None)


def usage_metrics(usage: Mapping[str, object] | None) -> dict[str, float | int]:
    """Extract only token and cost numbers from provider usage payloads."""

    if not isinstance(usage, Mapping):
        return {}
    candidates: list[Mapping[str, object]] = [usage]
    for key in ("provider_usage", "usage_details"):
        value = usage.get(key)
        if isinstance(value, Mapping):
            candidates.append(value)
    aliases = {
        "input_tokens": ("input_tokens", "prompt_tokens", "input_token_count"),
        "output_tokens": ("output_tokens", "completion_tokens", "output_token_count"),
        "cost": ("cost", "cost_usd", "total_cost", "total_cost_usd"),
    }
    result: dict[str, float | int] = {}
    for target, names in aliases.items():
        for candidate in candidates:
            for name in names:
                value = candidate.get(name)
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    continue
                if math.isfinite(float(value)) and value >= 0:
                    result[target] = int(value) if isinstance(value, int) else float(value)
                    break
            if target in result:
                break
    return result


def record_usage(
    telemetry: AgentTelemetry,
    *,
    run_id: str,
    attempt_id: str,
    usage: Mapping[str, object] | None,
    occurred_at: datetime | None = None,
) -> dict[str, float | int]:
    """Record standard GenAI usage metrics and return the extracted values."""

    values = usage_metrics(usage)
    at = occurred_at or utc_now()
    refs = {"run_id": run_id, "attempt_id": attempt_id}
    if "input_tokens" in values:
        telemetry.record_metric(
            "gen_ai.usage.input_tokens",
            values["input_tokens"],
            unit="token",
            run_id=run_id,
            refs=refs,
            occurred_at=at,
        )
    if "output_tokens" in values:
        telemetry.record_metric(
            "gen_ai.usage.output_tokens",
            values["output_tokens"],
            unit="token",
            run_id=run_id,
            refs=refs,
            occurred_at=at,
        )
    if "cost" in values:
        telemetry.record_metric(
            "gen_ai.cost",
            values["cost"],
            unit="USD",
            run_id=run_id,
            refs=refs,
            occurred_at=at,
        )
    return values


_DEFAULT_TELEMETRY = AgentTelemetry()


def get_default_telemetry() -> AgentTelemetry:
    return _DEFAULT_TELEMETRY
