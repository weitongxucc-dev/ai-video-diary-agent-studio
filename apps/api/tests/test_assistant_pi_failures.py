"""B04：对话失败要说人话。

每一类失败都要有自己的中文说法 + 一个能照做的下一步；
拿不到原因时如实说拿不到；提示里不许出现密钥。
"""
from __future__ import annotations
from assistant_sdk_fixtures import project_event_fixture, sdk_completed, install_sdk_fixture

import json
from subprocess import CompletedProcess
from pathlib import Path
import sys

import pytest

from app import config as config_module
from app.assistant.failures import FAILURE_PROVIDER_UNAVAILABLE
from app.assistant.result_projection import read_sdk_result
from app.assistant.process_runner import AssistantPhaseTimeout
from app.assistant.projection import _PiStreamProjector, _business_event_lines
from app.assistant.trace import MODEL_ATTEMPT_EVIDENCE_MISSING, safe_runtime_trace_events
from app.assistant_pi import (
    FAILURE_ADDRESS_UNREACHABLE,
    FAILURE_KEY_REJECTED,
    FAILURE_RUNTIME_MISSING,
    FAILURE_TIMEOUT,
    FAILURE_TOOL_FAILED,
    FAILURE_UNKNOWN,
    AssistantUnavailable,
    _classify_output,
    _fail,
    run_task_turn,
)
from app.config import LLM_SERVICE_AVAILABLE, LLM_SERVICE_FAILED, LLM_SERVICE_UNVERIFIED, Settings

KEY = "private-test-key"


@pytest.fixture(autouse=True)
def _isolated_host_preflight(monkeypatch):
    # These tests classify synthetic model responses, independently of HTTP
    # task reads. Real preflight and object snapshots have separate coverage.
    monkeypatch.setattr("app.assistant_pi._read_task_before_pi", lambda _extension, env, _cwd: {
        "task_id": env["AI_VIDEO_DIARY_AGENT_TASK_ID"], "selected_refs": [],
    })


@pytest.fixture(autouse=True)
def _clear_verifications():
    with config_module._llm_service_lock:
        config_module._llm_service_verifications.clear()
    yield
    with config_module._llm_service_lock:
        config_module._llm_service_verifications.clear()


def _settings(tmp_path, key: str = KEY) -> Settings:
    (tmp_path / "models").mkdir(exist_ok=True)
    # These simulated provider and host failures exercise classification after admission.
    return Settings(model_root_path=str(tmp_path / "models"), llm_api_key=key,
                    llm_api_key_provider="minimax", llm_goal_budget=None)


def _install_fake_pi(monkeypatch, tmp_path):
    fake_pi = install_sdk_fixture(tmp_path)
    monkeypatch.setenv("AI_VIDEO_DIARY_PI_EXECUTABLE", str(fake_pi))
    return fake_pi


def _turn(monkeypatch, tmp_path, *, returncode=0, stdout="", stderr="", key=KEY, sdk_frame=False):
    _install_fake_pi(monkeypatch, tmp_path)
    settings = _settings(tmp_path, key)

    def fake_run(cmd, **_kwargs):
        assert cmd[-1] == "--version"
        return sdk_completed(cmd, 0, stdout=("1.10.0\n" if Path(cmd[0]).name == "pi" else "v24.16.0\n"), stderr="")

    def fake_stream(cmd, *, on_event, **_kwargs):
        projector = _PiStreamProjector()
        for line in _business_event_lines(stdout):
            event = projector.project(line)
            if event:
                on_event(event)
        result = CompletedProcess if sdk_frame else sdk_completed
        return result(cmd, returncode, stdout=stdout, stderr=stderr)

    monkeypatch.setattr("app.assistant_pi.subprocess.run", fake_run)
    monkeypatch.setattr("app.assistant_pi._run_pi_streaming", fake_stream)
    return run_task_turn(settings, workspace_id="w", task_id="t", message="你好",
                         stage="montage", selected_refs=[], playhead_ms=None)


# ── 分类：日志里真的出现过的才算 ──────────────────────────────────────────

@pytest.mark.parametrize("log,expected", [
    ('{"error":"invalid api key"}', FAILURE_KEY_REJECTED),
    ("HTTP 401 Unauthorized", FAILURE_KEY_REJECTED),
    ("AuthenticationError: no auth credentials", FAILURE_KEY_REJECTED),
    ("Error: getaddrinfo ENOTFOUND api.minimax.io", FAILURE_ADDRESS_UNREACHABLE),
    ("connect ECONNREFUSED 127.0.0.1:443", FAILURE_ADDRESS_UNREACHABLE),
    ("read timeout after 180s", FAILURE_TIMEOUT),
    ('{"type":"tool_execution_end","isError":true}', FAILURE_TOOL_FAILED),
    ("一切正常，就是没下文", FAILURE_UNKNOWN),
    ("", FAILURE_UNKNOWN),
])
def test_classification_reads_the_log_not_the_exit_code(log, expected):
    assert _classify_output(log) == expected


def test_stderr_is_also_read():
    assert _classify_output("", "401 Unauthorized") == FAILURE_KEY_REJECTED


def test_key_rejection_wins_over_a_merely_slow_log():
    assert _classify_output("401 invalid api key\nread timeout") == FAILURE_KEY_REJECTED


# ── 四类失败：文案 + 下一步 + 不含密钥 ────────────────────────────────────

@pytest.mark.parametrize("failure", ['{"error":"invalid api key"}', "HTTP 401 Unauthorized: no auth credentials"])
def test_authentication_rejection_explains_how_to_check_service_credentials(monkeypatch, tmp_path, failure):
    with pytest.raises(AssistantUnavailable) as caught:
        _turn(monkeypatch, tmp_path, returncode=1, stdout=failure)
    text = str(caught.value)
    assert "未通过身份验证" in text
    assert "服务端是否要求认证" in text and "填写或更新该服务的 API Key" in text
    assert caught.value.cause == FAILURE_KEY_REJECTED
    assert caught.value.service_contacted
    assert KEY not in text


def test_unreachable_address_is_not_blamed_on_the_key(monkeypatch, tmp_path):
    with pytest.raises(AssistantUnavailable) as caught:
        _turn(monkeypatch, tmp_path, returncode=1, stderr="getaddrinfo ENOTFOUND api.minimax.io")
    text = str(caught.value)
    assert "服务地址" in text
    assert "不是密钥的问题" in text
    assert "下一步" in text
    assert caught.value.cause == FAILURE_ADDRESS_UNREACHABLE


def test_bridge_deadline_is_not_a_provider_timeout_or_evidence_of_unchanged_task(monkeypatch, tmp_path):
    def fake_run(cmd, **_kwargs):
        assert cmd[-1] == "--version"
        return sdk_completed(cmd, 0, stdout=("1.10.0\n" if Path(cmd[0]).name == "pi" else "v24.16.0\n"), stderr="")

    def fake_stream(cmd, *, timeout_seconds, **_kwargs):
        assert timeout_seconds == 180
        raise AssistantPhaseTimeout(cmd, "model", timeout_seconds, "", "")

    _install_fake_pi(monkeypatch, tmp_path)
    monkeypatch.setattr("app.assistant_pi.subprocess.run", fake_run)
    monkeypatch.setattr("app.assistant_pi._run_pi_streaming", fake_stream)
    settings = _settings(tmp_path)
    with pytest.raises(AssistantUnavailable) as caught:
        run_task_turn(settings, workspace_id="w", task_id="t", message="你好",
                      stage="montage", selected_refs=[], playhead_ms=None)
    text = str(caught.value)
    assert "本次模型调用等待超时" in text
    assert "任务和时间线没有因此改变" not in text
    assert "先查询原请求" in text
    assert caught.value.cause == "bridge_timeout"
    assert caught.value.service_contacted is False
    assert settings.llm_service_status("w")["state"] == LLM_SERVICE_UNVERIFIED


@pytest.mark.parametrize("with_event_callback", [False, True])
def test_bridge_deadline_keeps_first_business_rejection(monkeypatch, tmp_path, with_event_callback):
    failure = {"error": "creation_window_input_changed", "reason": "所选声音版本已变化。",
        "repair_action": "读取原请求并重规划当前窗口。", "stage": "window_confirmation", "submission_effect": "rejected",
        "request_id": "request-original", "window_id": "window-original", "expected_revision": 1, "current_revision": 2}
    rejected = {"type": "tool_execution_end", "toolName": "prepare_creation_window", "toolCallId": "first", "isError": True,
        "result": {"details": {"failure": failure}}}
    later = {**rejected, "toolCallId": "later", "result": {"details": {"failure": {**failure, "error": "later_conflict", "reason": "稍后的另一项拒绝。"}}}}
    output = json.dumps(rejected, ensure_ascii=False) + "\n" + json.dumps(later, ensure_ascii=False)
    _install_fake_pi(monkeypatch, tmp_path)

    def fake_run(cmd, **_kwargs):
        assert cmd[-1] == "--version"
        return sdk_completed(cmd, 0, stdout=("1.10.0\n" if Path(cmd[0]).name == "pi" else "v24.16.0\n"), stderr="")

    def fake_stream(cmd, *, on_event, timeout_seconds, **_kwargs):
        assert timeout_seconds == 180
        projector = _PiStreamProjector()
        for line in _business_event_lines(output):
            event = projector.project(line)
            if event:
                on_event(event)
        raise AssistantPhaseTimeout(cmd, "model", timeout_seconds, output, "")

    monkeypatch.setattr("app.assistant_pi.subprocess.run", fake_run)
    monkeypatch.setattr("app.assistant_pi._run_pi_streaming", fake_stream)
    settings = _settings(tmp_path)
    events = []
    with pytest.raises(AssistantUnavailable) as caught:
        run_task_turn(settings, workspace_id="w", task_id="t", message="制作视频", stage="montage", selected_refs=[],
            playhead_ms=None, on_event=events.append if with_event_callback else None)
    assert caught.value.cause == FAILURE_TOOL_FAILED
    assert caught.value.service_contacted is False
    assert "creation_window_input_changed" in str(caught.value)
    assert "所选声音版本已变化" in str(caught.value)
    assert "later_conflict" not in str(caught.value)
    assert "读取原请求并重规划" in str(caught.value)
    if with_event_callback:
        assert next(event["failure"] for event in events if "failure" in event) == failure
    assert settings.llm_service_status("w")["state"] == LLM_SERVICE_UNVERIFIED


def test_slow_business_tool_is_not_a_model_service_timeout(monkeypatch, tmp_path):
    _install_fake_pi(monkeypatch, tmp_path)

    def fake_run(cmd, **_kwargs):
        assert cmd[-1] == "--version"
        return sdk_completed(cmd, 0, stdout=("1.10.0\n" if Path(cmd[0]).name == "pi" else "v24.16.0\n"), stderr="")

    def fake_stream(cmd, *, on_event, timeout_seconds, **_kwargs):
        assert timeout_seconds == 180
        output = json.dumps({"type": "tool_execution_start", "toolCallId": "start", "toolName": "start_creation_execution"})
        on_event(_PiStreamProjector().project(output))
        raise AssistantPhaseTimeout(cmd, "tool", timeout_seconds, output, "")

    monkeypatch.setattr("app.assistant_pi.subprocess.run", fake_run)
    monkeypatch.setattr("app.assistant_pi._run_pi_streaming", fake_stream)
    settings = _settings(tmp_path)
    with pytest.raises(AssistantUnavailable) as caught:
        run_task_turn(settings, workspace_id="w", task_id="t", message="开始制作", stage="montage", selected_refs=[],
            playhead_ms=None, on_event=lambda _event: None)
    assert caught.value.cause == FAILURE_TOOL_FAILED
    assert "业务工具执行等待超时" in str(caught.value) and "结果未知" in str(caught.value)
    assert "先查询原请求" in str(caught.value)
    assert settings.llm_service_status("w")["state"] == LLM_SERVICE_UNVERIFIED


def test_missing_pi_runtime_is_its_own_class(monkeypatch, tmp_path):
    # 让三条发现途径都落空：环境变量、PATH、nvm 目录。
    monkeypatch.setenv("AI_VIDEO_DIARY_PI_EXECUTABLE", str(tmp_path / "nope"))
    monkeypatch.setattr("app.assistant_pi.shutil.which", lambda _name, **_kwargs: None)
    monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
    with pytest.raises(AssistantUnavailable) as caught:
        run_task_turn(_settings(tmp_path), workspace_id="w", task_id="t", message="你好",
                      stage="montage", selected_refs=[], playhead_ms=None)
    text = str(caught.value)
    assert caught.value.cause == FAILURE_RUNTIME_MISSING
    assert "没碰到密钥和网络" in text
    assert "npm install -g @earendil-works/pi-coding-agent" in text
    assert "22.19" in text
    assert "@pi/cli" not in text
    assert KEY not in text


def test_missing_extension_points_at_the_business_tool(monkeypatch, tmp_path):
    _install_fake_pi(monkeypatch, tmp_path)
    monkeypatch.setenv("AI_VIDEO_DIARY_PI_EXTENSION", str(tmp_path / "gone.ts"))
    with pytest.raises(AssistantUnavailable) as caught:
        run_task_turn(_settings(tmp_path), workspace_id="w", task_id="t", message="你好",
                      stage="montage", selected_refs=[], playhead_ms=None)
    assert caught.value.cause == FAILURE_RUNTIME_MISSING
    assert "业务工具" in str(caught.value)


def test_business_tool_failure_is_not_reported_as_a_key_problem(monkeypatch, tmp_path):
    log = json.dumps({"type": "tool_execution_end", "toolName": "preview_typed_edit",
                      "isError": True}) + "\n"
    with pytest.raises(AssistantUnavailable) as caught:
        _turn(monkeypatch, tmp_path, returncode=1, stdout=log)
    text = str(caught.value)
    assert caught.value.cause == FAILURE_TOOL_FAILED
    assert "本轮业务操作未完成" in text
    assert "工具记录中的具体阻断" in text
    assert "密钥" not in text


def test_unknown_failure_admits_it_cannot_tell():
    text = str(_fail(FAILURE_UNKNOWN))
    assert "拿不到更具体的原因" in text
    assert "下一步" in text


@pytest.mark.parametrize(('decision', 'reason', 'copy'), [
    ('rate_unavailable', 'rate_unavailable', '计费价格'),
    ('limit_exceeded', 'limit_exceeded', '超过本次创作的剩余额度'),
    (False, None, '暂时无法核实费用'),
    ({'allowed':True}, None, '暂时无法核实费用'),
])
def test_budget_refusal_carries_only_verified_reason_and_sends_boolean_denial(tmp_path, decision, reason, copy):
    from app.assistant.failures import FAILURE_BUDGET_BLOCKED
    from app.assistant.model_budget import ModelReservationDecision
    from app.assistant_pi import _run_pi_streaming

    received = tmp_path / 'decision.json'
    child = '''
import json, pathlib, sys
initial = json.loads(sys.stdin.readline())
assert initial['modelBudgetEnabled'] is True
print(json.dumps({'type':'diary_model_reserve','attempt':{'id':'first'}}), flush=True)
pathlib.Path(sys.argv[1]).write_text(sys.stdin.readline())
'''
    def reserve(_event):
        return ModelReservationDecision(False, decision) if isinstance(decision, str) else decision

    with pytest.raises(AssistantUnavailable) as caught:
        _run_pi_streaming([sys.executable, '-c', child, str(received)], message='{"controlEnabled":true}\n',
                          env={}, cwd=tmp_path, timeout_seconds=10, on_event=lambda _: None,
                          reserve_model=reserve)
    assert json.loads(received.read_text()) == {'type':'diary_model_decision', 'attempt_id':'first', 'allowed':False}
    error = caught.value
    assert error.cause == FAILURE_BUDGET_BLOCKED and error.runtime_receipt == {}
    assert copy in str(error) and error.budget_block_reason == reason
    assert error.failure_fields() == {'failure_cause':FAILURE_BUDGET_BLOCKED,
                                      **({'budget_block_reason':reason} if reason else {})}


def test_incomplete_reply_without_a_reason_still_honours_the_old_wording():
    with pytest.raises(AssistantUnavailable) as caught:
        project_event_fixture('{"type":"agent_settled"}')
    text = str(caught.value)
    assert "完整回复" in text
    assert "拿不到更具体的原因" in text


def test_incomplete_reply_with_a_reason_uses_that_reason():
    log = "\n".join(json.dumps(item, ensure_ascii=False) for item in [
        {"type": "error", "message": "401 Unauthorized: invalid api key"},
        {"type": "message_end", "message": {"role": "assistant",
         "stopReason": "error", "content": []}},
    ])
    with pytest.raises(AssistantUnavailable) as caught:
        project_event_fixture(log)
    assert caught.value.cause == FAILURE_KEY_REJECTED
    assert "密钥" in str(caught.value)


def test_unreadable_event_says_so_instead_of_a_fake_reason():
    with pytest.raises(AssistantUnavailable) as caught:
        read_sdk_result("这不是 JSON")
    assert caught.value.cause == FAILURE_UNKNOWN
    assert "无法读取" in str(caught.value)


def test_runtime_usage_without_business_preview_is_a_runtime_receipt():
    value = {
        "type": "creation_session_result", "protocol": 1,
        "owner": "pi-coding-agent-sdk", "status": "settled",
        "answer": "已连接。", "tool_results": [],
        "provider_usage": {"input": 12, "output": 4, "totalTokens": 16},
        "usage_status": "known",
        "trace_events": [{"type": "model_end", "at_ms": 10}],
    }
    answer, preview = read_sdk_result(json.dumps(value))
    assert answer == "已连接。"
    assert preview == {
        "kind": "runtime_receipt",
        "provider_usage": {"input": 12, "output": 4, "totalTokens": 16},
        "usage_status": "known",
        "trace_events": [{"type": "model_end", "at_ms": 10}, {"type": MODEL_ATTEMPT_EVIDENCE_MISSING}],
    }


@pytest.mark.parametrize("returncode", [0, 1])
def test_failed_sdk_completion_keeps_measured_runtime_receipt(monkeypatch, tmp_path, returncode):
    output = json.dumps({
        "type": "creation_session_result", "protocol": 1, "owner": "pi-coding-agent-sdk",
        "status": "settled", "answer": "", "failure": "529 provider overloaded",
        "session_id": "untrusted-process-value", "tool_results": [],
        "provider_usage": {"input": 8, "output": 2, "totalTokens": 10}, "usage_status": "known",
        "trace_events": [{"type": "turn_end", "at_ms": 12, "thinking": "private"}],
    })
    with pytest.raises(AssistantUnavailable) as failure:
        _turn(monkeypatch, tmp_path, stdout=output, returncode=returncode, sdk_frame=True)
    receipt = failure.value.runtime_receipt
    assert receipt["session_id"] != "untrusted-process-value"
    assert receipt["provider_usage"]["totalTokens"] == 10
    assert receipt["trace_events"] == [{"type": "turn_end", "at_ms": 12}, {"type": MODEL_ATTEMPT_EVIDENCE_MISSING}]
    assert safe_runtime_trace_events(receipt["trace_events"]) == [{"type": "turn_end", "at_ms": 12}]


@pytest.mark.parametrize("stdout,stderr", [
    ('{"error":"invalid api key"}', ""),
    ("", "401 Unauthorized"),
    ("", "getaddrinfo ENOTFOUND api.minimax.io"),
    ("", "read timeout"),
    ("not json at all", "something odd"),
    ('{"error":"invalid api key: ' + KEY + '"}', ""),
])
def test_no_failure_text_echoes_the_raw_log_or_the_key(monkeypatch, tmp_path, stdout, stderr):
    with pytest.raises(AssistantUnavailable) as caught:
        _turn(monkeypatch, tmp_path, returncode=1, stdout=stdout, stderr=stderr)
    text = str(caught.value)
    assert KEY not in text
    assert not stdout or stdout not in text
    assert not stderr or stderr not in text
    assert "下一步" in text


# ── 什么才能写进服务状态 ──────────────────────────────────────────────────

def test_a_real_rejection_marks_the_service_failed(monkeypatch, tmp_path):
    settings = _settings(tmp_path)
    assert settings.llm_service_status("w")["state"] == LLM_SERVICE_UNVERIFIED
    with pytest.raises(AssistantUnavailable):
        _turn(monkeypatch, tmp_path, returncode=1, stdout='{"error":"invalid api key"}')
    assert settings.llm_service_status("w")["state"] == LLM_SERVICE_FAILED
    assert settings.llm_service_status("w")["cause"] == FAILURE_KEY_REJECTED


def test_a_provider_http_failure_replaces_the_previous_success(monkeypatch, tmp_path):
    settings = _settings(tmp_path)
    config_module.record_llm_service_verification(settings, ok=True, cause="verified", workspace_id="w")
    output = json.dumps({
        "type": "creation_session_result", "protocol": 1, "owner": "pi-coding-agent-sdk",
        "status": "settled", "answer": "", "tool_results": [],
        "model_attempts": [{"id": "attempt-1", "status": "failed", "http_status": 503}],
    })

    with pytest.raises(AssistantUnavailable) as caught:
        _turn(monkeypatch, tmp_path, stdout=output, sdk_frame=True)

    assert caught.value.cause == FAILURE_PROVIDER_UNAVAILABLE
    assert caught.value.service_contacted
    assert "模型服务已返回服务端错误" in str(caught.value)
    status = settings.llm_service_status("w")
    assert status["state"] == LLM_SERVICE_FAILED
    assert status["cause"] == FAILURE_PROVIDER_UNAVAILABLE
    assert "服务端错误" in status["detail"]


@pytest.mark.parametrize("retry_succeeds", [False, True])
def test_service_observation_preserves_a_saved_edit_after_a_model_failure(monkeypatch, tmp_path, retry_succeeds):
    settings = _settings(tmp_path)
    config_module.record_llm_service_verification(settings, ok=True, cause="verified", workspace_id="w")
    attempt_prefix = "a1b2c3d4-1111-2222-3333-aabbccddeeff"
    attempts = [
        {"id": f"{attempt_prefix}:1", "status": "succeeded", "http_status": 200},
        {"id": f"{attempt_prefix}:2", "status": "failed", "http_status": 503},
    ]
    if retry_succeeds:
        attempts.append({"id": f"{attempt_prefix}:3", "status": "succeeded", "http_status": 200})
    output = json.dumps({
        "type": "creation_session_result", "protocol": 1, "owner": "pi-coding-agent-sdk",
        "status": "settled", "answer": "已完成。" if retry_succeeds else "", "input_id": "turn",
        "tool_results": [{
            "type": "tool_execution_end", "toolName": "apply_typed_edit", "isError": False,
            "result": {"details": {
                "kind": "edit_applied", "request_id": "original-edit", "invocation_input_id": "turn",
                "result": {"operation": {"result_version_id": "edited-v2"}},
            }},
        }],
        "model_attempts": attempts,
    })

    reply, receipt = _turn(monkeypatch, tmp_path, stdout=output, sdk_frame=True)

    assert "修改已保存" in reply
    assert receipt["kind"] == "edit_applied" and receipt["request_id"] == "original-edit"
    assert receipt["result"]["operation"]["result_version_id"] == "edited-v2"
    status = settings.llm_service_status("w")
    if retry_succeeds:
        assert status["state"] == LLM_SERVICE_AVAILABLE and status["cause"] == "verified"
    else:
        assert status["state"] == LLM_SERVICE_FAILED and status["cause"] == FAILURE_PROVIDER_UNAVAILABLE


def test_a_missing_runtime_does_not_mark_the_service_failed(monkeypatch, tmp_path):
    """服务压根没被问过，不能因此说它坏了——这正是 B03 要修的那种谎。"""
    settings = _settings(tmp_path)
    _install_fake_pi(monkeypatch, tmp_path)
    monkeypatch.setenv("AI_VIDEO_DIARY_PI_EXTENSION", str(tmp_path / "gone.ts"))
    with pytest.raises(AssistantUnavailable):
        run_task_turn(settings, workspace_id="w", task_id="t", message="你好",
                      stage="montage", selected_refs=[], playhead_ms=None)
    assert settings.llm_service_state == LLM_SERVICE_UNVERIFIED


def test_a_business_tool_failure_does_not_mark_the_service_failed(monkeypatch, tmp_path):
    settings = _settings(tmp_path)
    log = json.dumps({"type": "tool_execution_end", "toolName": "preview_typed_edit",
                      "isError": True}) + "\n"
    with pytest.raises(AssistantUnavailable):
        _turn(monkeypatch, tmp_path, returncode=1, stdout=log)
    assert settings.llm_service_state == LLM_SERVICE_UNVERIFIED


def test_a_successful_turn_marks_the_service_available(monkeypatch, tmp_path):
    settings = _settings(tmp_path)
    answer, _preview = _turn(monkeypatch, tmp_path, stdout="\n".join([
        json.dumps({"type": "message_end", "message": {"role": "assistant",
                    "stopReason": "stop", "content": [{"type": "text", "text": "收到。"}]}}),
        '{"type":"agent_settled"}',
    ]))
    assert answer == "收到。"
    assert settings.llm_service_status("w")["state"] == LLM_SERVICE_AVAILABLE


@pytest.mark.parametrize("version,ready", [("v22.18.0", False), ("v22.19.0", True), ("v24.16.0", True)])
def test_node_requirement_uses_the_same_path_as_the_launcher(monkeypatch, tmp_path, version, ready):
    from app.assistant_pi import pi_runtime_checks
    pi = _install_fake_pi(monkeypatch, tmp_path)
    seen = {}
    def which(name, path=None):
        assert name == "node"
        seen["path"] = path
        return str(tmp_path / "node")
    monkeypatch.setattr("app.assistant_pi.shutil.which", which)
    monkeypatch.setattr("app.assistant_pi.subprocess.run", lambda cmd, **kwargs:
                        sdk_completed(cmd, 0, stdout=("1.10.0" if Path(cmd[0]).name == "pi" else version), stderr=""))
    checks = {c["id"]: c for c in pi_runtime_checks()}
    assert seen["path"].split(__import__("os").pathsep)[0] == str(pi.parent)
    assert (checks["pi_node"]["status"] == "ready") == ready
    assert checks["pi"]["version"] == ("1.10.0" if ready else None)


def test_node_missing_blocks_before_provider_and_does_not_change_saved_key(monkeypatch, tmp_path):
    _install_fake_pi(monkeypatch, tmp_path)
    monkeypatch.setattr("app.assistant_pi.shutil.which", lambda *args, **kwargs: None)
    settings = _settings(tmp_path)
    with pytest.raises(AssistantUnavailable) as caught:
        run_task_turn(settings, workspace_id="w", task_id="t", message="你好",
                      stage="montage", selected_refs=[], playhead_ms=None)
    assert caught.value.cause == FAILURE_RUNTIME_MISSING
    assert not caught.value.service_contacted
    assert "Node.js" in str(caught.value)
    assert settings.effective_llm_api_key == KEY
    assert settings.llm_service_status("w")["state"] == LLM_SERVICE_UNVERIFIED


def test_missing_business_tool_import_has_reinstall_action_not_pi_install(monkeypatch, tmp_path):
    from app.assistant_pi import pi_runtime_checks
    _install_fake_pi(monkeypatch, tmp_path)
    extension = tmp_path / "diary_tools.ts"
    extension.write_text('import {rankByQuery} from "./retrieval.ts";\n')
    monkeypatch.setenv("AI_VIDEO_DIARY_PI_EXTENSION", str(extension))
    checks = {c["id"]: c for c in pi_runtime_checks()}
    assert checks["pi_tools"]["status"] == "missing"
    assert "相对导入文件和子目录" in checks["pi_tools"]["repair_action"]
    assert checks["pi_tools"]["fix_command"] is None


@pytest.mark.parametrize("missing", ["diary/runtime.ts", "diary/transport.ts", "materials/selection.ts"])
def test_runtime_check_requires_actual_nested_packaged_imports(monkeypatch, tmp_path, missing):
    import shutil
    from app.assistant_pi import pi_runtime_checks
    from app.assistant.tool_sources import tool_sources_readable
    source = Path(__file__).parents[1] / "agent_tools"
    target = tmp_path / "agent-tools"
    shutil.copytree(source, target, ignore=shutil.ignore_patterns("*.mjs"))
    shutil.copytree(Path(__file__).parents[1] / "agent_runtime", target.parent / "agent_runtime")
    extension = target / "diary_tools.ts"
    assert tool_sources_readable(extension)
    (target / missing).unlink()
    monkeypatch.setenv("AI_VIDEO_DIARY_PI_EXTENSION", str(extension))
    monkeypatch.setattr("app.assistant_pi._pi_executable", lambda: None)
    monkeypatch.setattr("app.assistant_pi.shutil.which", lambda *args, **kwargs: None)
    checks = {item["id"]: item for item in pi_runtime_checks()}
    assert checks["pi_tools"]["status"] == "missing"
    assert checks["pi_tools"]["fix_command"] is None


def test_tool_readiness_uses_import_graph_instead_of_fixed_module_names(tmp_path):
    from app.assistant.tool_sources import tool_sources_readable
    extension = tmp_path / "diary_tools.ts"
    module = tmp_path / "specific" / "runtime.ts"
    module.parent.mkdir()
    extension.write_text('export {register} from "./specific/runtime.ts";\n')
    module.write_text('export function register() {}\n')
    assert tool_sources_readable(extension)
    module.write_text('import "../missing.ts";\n')
    assert not tool_sources_readable(extension)


def test_tool_readiness_allows_packaged_runtime_mjs_sibling_but_rejects_escape(tmp_path):
    from app.assistant.tool_sources import tool_sources_readable

    tools = tmp_path / "agent_tools"
    runtime = tmp_path / "agent_runtime" / "skills"
    runtime.mkdir(parents=True)
    tools.mkdir()
    extension = tools / "diary_tools.ts"
    extension.write_text('import "../agent_runtime/skills/manifest.mjs";\n')
    (runtime / "manifest.mjs").write_text("export const fixture = true;\n")
    assert tool_sources_readable(extension)

    extension.write_text('import "../../outside.mjs";\n')
    (tmp_path.parent / "outside.mjs").write_text("export const fixture = true;\n")
    try:
        assert not tool_sources_readable(extension)
    finally:
        (tmp_path.parent / "outside.mjs").unlink()



def test_pi_launch_check_failure_is_not_a_provider_key_rejection(monkeypatch, tmp_path):
    _install_fake_pi(monkeypatch, tmp_path)
    settings = _settings(tmp_path)
    def failed_pi_version(cmd, **kwargs):
        assert cmd[-1] == "--version"  # No conversation request reached the provider.
        if Path(cmd[0]).name == "pi":
            return sdk_completed(cmd, 1, stdout="", stderr="401 private-test-key")
        return sdk_completed(cmd, 0, stdout="v24.16.0", stderr="")
    monkeypatch.setattr("app.assistant_pi.subprocess.run", failed_pi_version)
    with pytest.raises(AssistantUnavailable) as caught:
        run_task_turn(settings, workspace_id="w", task_id="t", message="你好",
                      stage="montage", selected_refs=[], playhead_ms=None)
    assert caught.value.cause == FAILURE_RUNTIME_MISSING
    assert not caught.value.service_contacted
    assert KEY not in str(caught.value)
    assert settings.llm_service_status("w")["state"] == LLM_SERVICE_UNVERIFIED


def test_edit_scope_refusal_never_projects_a_fabricated_save():
    from app.assistant.result_projection import project_business_result
    from app.creation.editing.edit_scope import CLIP_TAIL_UNAVAILABLE

    result = {
        'status': 'settled',
        'answer': '已经裁短并保存。',
        'tool_results': [{
            'type': 'tool_execution_end', 'toolName': 'apply_typed_edit', 'isError': True,
            'result': {'details': {'failure': {'error': 'edit_scope_conflict',
                'reason': CLIP_TAIL_UNAVAILABLE, 'submission_effect': 'not_submitted'}}},
        }],
    }
    assert project_business_result(result) == (CLIP_TAIL_UNAVAILABLE, None)


def test_model_billing_refusal_uses_structured_receipt_without_guessing_from_user_text(monkeypatch, tmp_path):
    from app.assistant.failures import FAILURE_BILLING_REQUIRED, _classify_output, turn_billing_failure

    attempt = {"id": "a1b2c3d4-1111-2222-3333-aabbccddeeff:1", "status": "failed", "http_status": 402}
    output = json.dumps({
        "type": "creation_session_result", "protocol": 1, "owner": "pi-coding-agent-sdk",
        "status": "settled", "answer": "", "tool_results": [], "model_attempts": [attempt],
    })
    with pytest.raises(AssistantUnavailable) as caught:
        _turn(monkeypatch, tmp_path, stdout=output, sdk_frame=True)
    assert caught.value.cause == FAILURE_BILLING_REQUIRED and "余额" in str(caught.value)
    status = _settings(tmp_path).llm_service_status("w")
    assert status["state"] == LLM_SERVICE_FAILED and "计费" in status["detail"]
    assert _classify_output('{"type":"message_end","message":{"role":"user","text":"402"}}') == FAILURE_UNKNOWN
    from app.assistant.failures import EMPTY_ANSWER, _fail
    turn = {"status": "failed", "result": {"kind": "failure", "model_attempts": [attempt],
                                          "message": str(_fail(FAILURE_UNKNOWN, explanation=EMPTY_ANSWER))}}
    assert turn_billing_failure(turn)
    assert not turn_billing_failure({**turn, "result": {**turn["result"], "failure_cause": "tool_failed"}})
    assert not turn_billing_failure({**turn, "result": {**turn["result"], "goal_business_actions": [{}]}})
    frame = json.loads(output)
    frame["tool_results"] = [{"type": "tool_execution_end", "toolName": "start_creation_execution",
                              "isError": True, "result": {"details": {"failure": {
                                  "error": "device_profile_unprepared", "reason": "DEVICE_CPU_RENDER_PROFILE"}}}}]
    with pytest.raises(AssistantUnavailable) as tool:
        read_sdk_result(json.dumps(frame))
    assert tool.value.cause == FAILURE_TOOL_FAILED
    frame["status"] = "failed"
    with pytest.raises(AssistantUnavailable) as failed:
        _turn(monkeypatch, tmp_path / "nonzero", returncode=1, stdout=json.dumps(frame), sdk_frame=True)
    assert failed.value.cause == FAILURE_TOOL_FAILED
    assert not turn_billing_failure({"status": "failed", "result": {
        "kind": "failure", "message": str(tool.value), **tool.value.runtime_receipt}})
    assert not turn_billing_failure({**turn, "assistant_text": "制作请求已受理"})
    assert not turn_billing_failure({**turn, "result": {**turn["result"], "submission_effect": "unknown"}})
