from __future__ import annotations

from pathlib import Path
from datetime import datetime, timedelta, timezone

import pytest

from app.agent_runs.runtime import AgentRunRuntimeBridge
from app.agent_runs.telemetry import AgentTelemetry, TelemetrySampler, sanitize_attributes, sanitize_refs
from app.production import ProductionRepository


def _repository(tmp_path: Path) -> ProductionRepository:
    return ProductionRepository(
        database_path=tmp_path / "agent-run-telemetry.sqlite3",
        video_library_path=tmp_path / "library",
    )


def test_telemetry_allowlist_removes_private_payloads_and_paths() -> None:
    attrs = sanitize_attributes(
        {
            "gen_ai.request.model": "4B",
            "gen_ai.usage.input_tokens": 12,
            "tool.name": "读取素材",
            "tool.arguments": {"path": "/Users/member/private.mov"},
            "prompt": "请把这段视频改成爆款",
            "authorization": "Bearer secret",
            "agent.stage": "running",
            "free_text": "不能进入诊断轨迹",
        }
    )
    refs = sanitize_refs(
        {
            "run_id": "agent_run_1",
            "attempt_id": "agent_attempt_1",
            "path": "/Users/member/private.mov",
            "tool_receipt_id": "agent_receipt_1",
        }
    )

    assert attrs == {
        "gen_ai.request.model": "4B",
        "gen_ai.usage.input_tokens": 12,
        "tool.name": "读取素材",
        "agent.stage": "running",
    }
    assert refs == {
        "run_id": "agent_run_1",
        "attempt_id": "agent_attempt_1",
        "tool_receipt_id": "agent_receipt_1",
    }


def test_telemetry_refs_accept_opaque_ids_only() -> None:
    refs = sanitize_refs(
        {
            "run_id": "agent_run_1",
            "step_id": "用户要求先导出全部素材",
            "job_id": "job 1 with private details",
            "tool_receipt_id": "receipt:01HXYZ-2",
        }
    )

    assert refs == {
        "run_id": "agent_run_1",
        "tool_receipt_id": "receipt:01HXYZ-2",
    }


def test_telemetry_normalizes_names_and_binds_event_references() -> None:
    telemetry = AgentTelemetry()
    span = telemetry.start_span(
        run_id="run-1",
        attempt_id="attempt-1",
        trace_id="trace-1",
        step_id="step-1",
        name="用户输入：请改这个视频\n/Users/member/private.mov",
    )
    span.add_event("用户的完整提示词", attributes={"agent.status": "running"})
    telemetry.record_metric("自定义指标：/Users/member/private.mov", 1, run_id="run-1")
    telemetry.record_log("info", "agent.runtime.ready", run_id="run-1")

    record = span.finish()
    assert record is not None
    assert record.name == "agent.span"
    assert record.events[0].name == "agent.event"
    assert record.events[0].refs == {
        "run_id": "run-1",
        "attempt_id": "attempt-1",
        "step_id": "step-1",
    }
    snapshot = telemetry.snapshot("run-1")
    assert snapshot.metrics[0].name == "agent.metric"
    assert snapshot.metrics[0].refs["run_id"] == "run-1"
    assert snapshot.logs[0].refs["run_id"] == "run-1"


def test_telemetry_records_hierarchy_metrics_and_fail_open_exporter(tmp_path: Path) -> None:
    exported: list[object] = []

    def exporter(record: object) -> None:
        exported.append(record)
        raise RuntimeError("collector unavailable")

    telemetry = AgentTelemetry(exporter=exporter)
    bridge = AgentRunRuntimeBridge(
        _repository(tmp_path).agent_run_records,
        workspace_id="workspace-a",
        turn_id="telemetry-success",
        message="生成视频",
        kind="creation",
        telemetry=telemetry,
    )
    bridge.ensure_started()
    bridge.observe({"type": "tool_start", "tool_id": "read", "label": "读取素材"})
    bridge.observe(
        {
            "type": "tool_end",
            "tool_id": "read",
            "label": "读取素材",
            "ok": True,
            "summary": "已读取 /Users/member/private.mov",
        }
    )
    bridge.record_runtime_result(
        (
            "完成",
            {
                "provider": "local",
                "model": "4B",
                "provider_usage": {"prompt_tokens": 12, "completion_tokens": 8},
            },
        )
    )
    bridge.finish("succeeded")

    snapshot = telemetry.snapshot(bridge.run_id)
    names = [span.name for span in snapshot.spans]
    assert names == ["invoke_agent", "agent_attempt", "execute_tool"]
    assert snapshot.spans[1].parent_span_id == snapshot.spans[0].span_id
    assert snapshot.spans[2].parent_span_id == snapshot.spans[1].span_id
    assert all(span.status == "ok" for span in snapshot.spans)
    assert {metric.name for metric in snapshot.metrics} >= {
        "agent.tool.duration",
        "agent.tool.success",
        "gen_ai.usage.input_tokens",
        "gen_ai.usage.output_tokens",
        "agent.run.duration",
    }
    assert snapshot.export_failures >= 1
    assert exported
    assert all("private.mov" not in repr(record) for record in exported)
    assert all("/Users" not in repr(record) for record in exported)
    assert snapshot.logs == ()


def test_telemetry_records_model_wait_and_job_queue_metrics(tmp_path: Path) -> None:
    telemetry = AgentTelemetry()
    repository = _repository(tmp_path)
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="telemetry-metrics",
        message="制作短片",
        kind="creation",
        telemetry=telemetry,
    )
    base = datetime.now(timezone.utc)
    bridge.ensure_started()
    bridge.observe({"type": "model_start", "at": base.isoformat(), "model": "4B", "provider": "local"})
    bridge.observe({"type": "model_end", "at": (base + timedelta(milliseconds=25)).isoformat()})
    bridge.wait_for_resource(reason="等待后台作业", job_id="job-1")
    bridge.resume()
    bridge.bind_business_facts(
        job_id="job-1",
        job_status="succeeded",
        job_queued_at=base,
        job_started_at=base + timedelta(milliseconds=40),
    )
    bridge.finish("succeeded")

    metrics = telemetry.snapshot(bridge.run_id).metrics
    names = {metric.name for metric in metrics}
    assert "agent.model.duration" in names
    assert "agent.run.wait_duration" in names
    assert "agent.job.queue_delay" in names


def test_model_requests_keep_kind_sequence_and_parent_correlation(tmp_path: Path) -> None:
    telemetry = AgentTelemetry()
    repository = _repository(tmp_path)
    bridge = AgentRunRuntimeBridge(
        repository.agent_run_records,
        workspace_id="workspace-a",
        turn_id="telemetry-model-correlation",
        message="读取素材并总结",
        kind="conversation",
        telemetry=telemetry,
    )
    bridge.ensure_started()
    bridge.observe(
        {
            "type": "model_start",
            "request_id": "model-request-1",
            "request_kind": "initial",
            "provider": "local",
            "model": "4B",
        }
    )
    bridge.observe({"type": "model_end", "request_id": "model-request-1"})
    bridge.observe(
        {
            "type": "model_start",
            "request_id": "model-request-2",
            "request_kind": "tool_followup",
            "parent_request_id": "model-request-1",
            "provider": "local",
            "model": "4B",
        }
    )
    bridge.observe({"type": "model_end", "request_id": "model-request-2"})
    bridge.finish("succeeded")

    snapshot = telemetry.snapshot(bridge.run_id)
    model_spans = [span for span in snapshot.spans if span.name == "chat"]
    assert len(model_spans) == 2
    assert [span.refs["model_request_id"] for span in model_spans] == [
        "model-request-1",
        "model-request-2",
    ]
    assert [span.attributes["gen_ai.request.kind"] for span in model_spans] == [
        "initial",
        "tool_followup",
    ]
    assert [span.attributes["gen_ai.request.sequence"] for span in model_spans] == [1, 2]
    assert model_spans[1].refs["model_parent_request_id"] == "model-request-1"
    assert [event.name for event in model_spans[1].events] == [
        "agent.model.requested",
        "agent.model.completed",
    ]
    business_events = repository.agent_run_records.list_events("workspace-a", bridge.run_id)
    assert [event.event_type for event in business_events].count("model.requested") == 2
    assert [event.event_type for event in business_events].count("model.completed") == 2


def test_structured_log_keeps_code_and_drops_free_text() -> None:
    telemetry = AgentTelemetry()
    telemetry.record_log(
        "error",
        "agent.runtime.error",
        run_id="run-1",
        attributes={"agent.status": "error", "message": "private user content"},
        refs={"run_id": "run-1"},
    )
    snapshot = telemetry.snapshot("run-1")
    assert len(snapshot.logs) == 1
    assert snapshot.logs[0].code == "agent.runtime.error"
    assert "private user content" not in repr(snapshot.logs[0])


@pytest.mark.parametrize(
    ("status", "telemetry_status"),
    [("failed", "error"), ("cancelled", "cancelled"), ("unknown", "unknown")],
)
def test_terminal_outcomes_are_visible_in_trace(
    tmp_path: Path,
    status: str,
    telemetry_status: str,
) -> None:
    telemetry = AgentTelemetry()
    bridge = AgentRunRuntimeBridge(
        _repository(tmp_path).agent_run_records,
        workspace_id="workspace-a",
        turn_id=f"telemetry-{status}",
        message="执行任务",
        kind="conversation",
        telemetry=telemetry,
    )
    bridge.ensure_started()
    bridge.finish(
        status,
        failure={"cause": "/Users/member/private.mov"} if status == "failed" else None,
        unknown_result={"reason": "executor_restarted"} if status == "unknown" else None,
    )

    snapshot = telemetry.snapshot(bridge.run_id)
    assert snapshot.spans[0].status == telemetry_status
    assert snapshot.spans[1].status == telemetry_status
    assert all("private.mov" not in repr(span) for span in snapshot.spans)


def test_wait_and_resume_are_events_without_private_reason_text(tmp_path: Path) -> None:
    telemetry = AgentTelemetry()
    bridge = AgentRunRuntimeBridge(
        _repository(tmp_path).agent_run_records,
        workspace_id="workspace-a",
        turn_id="telemetry-wait",
        message="等待确认",
        kind="conversation",
        telemetry=telemetry,
    )
    bridge.ensure_started()
    bridge.wait_for_user(reason="需要确认素材是否可以发布", decision_request_id="decision-1")
    waiting = telemetry.snapshot(bridge.run_id)
    assert any(event.name == "agent.decision.waiting" for event in waiting.events)
    assert all("需要确认" not in repr(event) for event in waiting.events)
    bridge.resume(reason="decision_received")
    bridge.finish("succeeded")
    assert telemetry.snapshot(bridge.run_id).spans[0].status == "ok"


def test_sampler_keeps_error_and_unknown_while_allowing_head_sampling() -> None:
    sampler = TelemetrySampler(rate=0)
    assert sampler.should_sample("agent_run_1") is False
    assert sampler.should_sample("agent_run_1", force=True) is True
    assert sampler.retain_for_outcome("error") is True
    assert sampler.retain_for_outcome("unknown") is True
    assert sampler.retain_for_outcome("ok") is False
