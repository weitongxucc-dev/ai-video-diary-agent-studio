import json

from app.assistant.trace import project_turn_trace, project_usage_ledger
from app.conversation_repository import ConversationRepository


def test_project_usage_ledger_keeps_measured_estimated_and_unknown_separate():
    ledger = project_usage_ledger([
        {'result': {'usage_status': 'known', 'provider_usage': {'input': 2, 'totalTokens': 3}}},
        {'result': {'usage_status': 'estimated', 'provider_usage': {'input': 9, 'totalTokens': 9}}},
        {'result': {'usage_status': 'unknown'}},
    ])
    assert ledger == {'turn_count': 3,
        'usage_status_counts': {'known': 1, 'estimated': 1, 'unknown': 1},
        'measured_usage': {'input': 2, 'totalTokens': 3},
        'estimated_usage': {'input': 9, 'totalTokens': 9}}


def test_confirmed_local_save_contributes_no_model_usage_to_the_ledger():
    local = {
        'kind': 'task_turn',
        'response': {'provider': 'local', 'model': '本地编辑'},
        'completed_local_edit': {'operation_id': 'edit-1', 'result_version_id': 'version-2'},
    }
    turn = {'id': 'turn-local', 'conversation_id': 'conversation-1', 'status': 'completed',
            'sequence': 1, 'created_at': 'now', 'updated_at': 'now', 'result': local}
    trace = project_turn_trace(turn)
    assert trace['model_attempts'] == []
    assert trace['provider'] is None and trace['model'] is None
    assert trace['provider_usage'] is None and trace['estimated_cost'] is None

    historical = [
        {**local, 'response': {'provider': 'deepseek'}, 'usage_status': 'known',
         'provider_usage': {'totalTokens': 12}},
        {**local, 'completed_local_edit': {}},
        {**local, 'model_attempts': [{'id': 'e3a3e884-638c-43ec-bb48-582076b64495:1'}]},
        {**local, 'usage_status': 'unknown'},
        {**local, 'response': {}},
    ]
    ledger = project_usage_ledger([turn, {'result': {**local, 'model_attempts': []}},
                                   *({'result': result} for result in historical)])
    assert ledger == {'turn_count': 7,
                      'usage_status_counts': {'known': 1, 'estimated': 0, 'unknown': 4},
                      'measured_usage': {'totalTokens': 12}, 'estimated_usage': None}


def test_verified_already_satisfied_local_edit_has_no_model_usage():
    unchanged = {
        'kind': 'task_turn', 'response': {'provider': 'local'},
        'local_unchanged': {'timeline_version_id': 'version-2', 'target': 'subtitle-track'},
    }
    turn = {'id': 'turn-unchanged', 'conversation_id': 'conversation-1', 'status': 'completed',
            'sequence': 1, 'created_at': 'now', 'updated_at': 'now', 'result': unchanged}
    trace = project_turn_trace(turn)
    assert trace['model_attempts'] == [] and trace['provider_usage'] is None
    assert trace['estimated_cost'] is None

    ledger = project_usage_ledger([
        turn,
        {'result': {**unchanged, 'local_unchanged': {'timeline_version_id': 'version-2', 'target': ' '}}},
        {'result': {**unchanged, 'local_unchanged': {'timeline_version_id': None, 'target': 'subtitle-track'}}},
        {'result': {**unchanged, 'model_attempts': [{'id': 'e3a3e884-638c-43ec-bb48-582076b64495:1'}]}},
        {'result': {**unchanged, 'usage_status': 'known', 'provider_usage': {'totalTokens': 12}}},
    ])
    assert ledger == {'turn_count': 5,
                      'usage_status_counts': {'known': 1, 'estimated': 0, 'unknown': 3},
                      'measured_usage': {'totalTokens': 12}, 'estimated_usage': None}


def test_persisted_success_failure_cancel_and_retry_receipts_are_read_back(tmp_path):
    repo = ConversationRepository(tmp_path / 'usage.sqlite3')
    chat = repo.create('w', 'm', 'home', 'home')
    for index, status in enumerate(('completed', 'failed', 'stopped', 'completed'), 1):
        draft = repo.save_draft(chat['id'], 'w', 'm', f'instruction-{index}', repo.get(chat['id'], 'w', 'm')['draft_version'])
        turn, created = repo.create_turn_idempotent(chat['id'], 'w', 'm', f'instruction-{index}',
            f'request-{index}', draft['draft_version'])
        assert created
        repo.finish_turn(turn['id'], status, result={
            'provider': 'minimax', 'model': 'MiniMax-M3',
            'usage_status': 'known' if index in {1, 2, 4} else 'unknown',
            'provider_usage': {'input': index, 'output': 1, 'totalTokens': index + 1} if index in {1, 2, 4} else None,
            'usage_details': {'provider': 'minimax', 'model': 'MiniMax-M3',
                'input_tokens': index if index in {1, 2, 4} else None,
                'output_tokens': 1 if index in {1, 2, 4} else None,
                'latency_ms': 100 + index if index in {1, 2, 4} else None,
                'estimated_cost': None},
            'trace_events': ([{'type': 'retry', 'at_ms': 10}] if index == 4 else []),
        })
    restarted = ConversationRepository(tmp_path / 'usage.sqlite3')
    saved = restarted.list_turns(chat['id'])
    assert [project_turn_trace(turn)['status'] for turn in saved] == ['completed', 'failed', 'stopped', 'completed']
    assert project_turn_trace(saved[1])['input_tokens'] == 2
    assert project_turn_trace(saved[2])['status'] == 'stopped'
    assert project_turn_trace(saved[3])['retry_count'] == 1
    ledger = project_usage_ledger(saved)
    assert ledger['usage_status_counts'] == {'known': 3, 'estimated': 0, 'unknown': 1}
    assert ledger['measured_usage'] == {'input': 7, 'output': 3, 'totalTokens': 10}

    # Read through the real adapter after reopening; it must enforce the
    # existing owned-conversation seam and never rewrite receipts.
    from app.assistant.conversation_routes import ConversationHTTPAdapter
    from fastapi import FastAPI, Request, HTTPException
    from fastapi.testclient import TestClient
    def owned(request, conversation_id):
        if request.headers.get('x-fixture-member') != 'm':
            raise HTTPException(403)
        return 'w', 'm', restarted.get(conversation_id, 'w', 'm')
    adapter = ConversationHTTPAdapter(conversations_for=lambda: restarted,
        owned_conversation=owned, **{key: None for key in ('workspace_for', 'member_for',
        'validate_scope', 'clean_text', 'validate_reference', 'recover_request', 'require_actor',
        'segment_for', 'restore_for', 'input_context', 'preflight', 'render_plan')})
    app = FastAPI()
    @app.get('/api/assistant/turns/{turn_id}/trace')
    def trace(turn_id: str, request: Request):
        return adapter.trace(turn_id, request)
    client = TestClient(app)
    for turn in saved:
        response = client.get(f"/api/assistant/turns/{turn['id']}/trace", headers={'x-fixture-member': 'm'})
        assert response.status_code == 200
        assert response.json()['usage_details'] == project_turn_trace(turn)['usage_details']
        assert response.json()['usage_ledger'] == ledger
    assert client.get(f"/api/assistant/turns/{saved[0]['id']}/trace").status_code == 403
    assert restarted.list_turns(chat['id']) == saved


def test_project_turn_trace_redacts_text_and_aggregates_known_usage():
    trace = project_turn_trace({
        "id": "turn-1", "conversation_id": "conversation-1", "status": "completed", "sequence": 2,
        "created_at": "2026-11-13T00:00:00Z", "updated_at": "2026-11-13T00:00:01Z",
        "events": [
            {"type": "text_delta", "delta": "private prompt"},
            {"type": "tool_start", "tool_id": 1, "label": "读取素材", "arguments": {"token": "secret"}},
            {"type": "tool_end", "tool_id": 1, "label": "读取素材", "ok": False,
             "failure": {"error": "business_tool_failed", "reason": "secret", "submission_effect": "not_submitted"}},
            {"type": "context_compaction", "status": "completed", "trigger": "threshold",
             "provider_usage": {"input": 10, "output": 3, "totalTokens": 13}},
        ],
    })
    assert trace["usage_status"] == "known"
    assert trace["provider_usage"] == {"input": 10, "output": 3, "totalTokens": 13}
    assert trace["tool_counts"] == {"读取素材": 1}
    assert all("private prompt" not in str(item) and "secret" not in str(item) for item in trace["events"])


def test_project_turn_trace_marks_missing_provider_usage_unknown():
    trace = project_turn_trace({
        "id": "turn-2", "conversation_id": "conversation-1", "status": "running", "sequence": 3,
        "created_at": "now", "updated_at": "now", "events": [],
    })
    assert trace["usage_status"] == "unknown"
    assert trace["provider_usage"] is None


def test_compaction_usage_is_only_a_nonzero_legacy_fallback():
    empty = {"input": 0, "output": 0, "cacheWrite": 0, "totalTokens": 0}
    measured = {"input": 10, "output": 3, "cacheRead": 0, "totalTokens": 13}
    compaction = {"type": "context_compaction", "status": "completed", "trigger": "threshold"}
    turn = {"id": "turn-compaction", "conversation_id": "conversation-1", "status": "completed",
            "sequence": 1, "created_at": "now", "updated_at": "now"}

    for result, usage_samples, expected in (
        ({"usage_status": "unknown"}, [measured], ("unknown", None, None)),
        ({"usage_status": "unknown"}, [empty], ("unknown", None, None)),
        ({}, [empty], ("unknown", None, None)),
        ({}, [empty, measured], ("known", "compaction", measured)),
        ({"usage_status": "known", "provider_usage": empty}, [measured], ("known", "provider", empty)),
        ({"usage_status": "estimated", "provider_usage": {"totalTokens": 5}}, [measured],
         ("estimated", "local_estimate", {"totalTokens": 5})),
    ):
        trace = project_turn_trace({**turn, "result": result, "events": [
            {**compaction, "provider_usage": usage} for usage in usage_samples]})
        assert (trace["usage_status"], trace["usage_source"], trace["provider_usage"]) == expected
        assert trace["estimated_cost"] is None
        assert trace["compaction_count"] == len(usage_samples)
        assert trace["events"] == [{**compaction, "failure_origin": None}] * len(usage_samples)


def test_stopped_turn_with_attempt_receipts_never_uses_compaction_as_turn_usage():
    usage = {"input": 8, "output": 2, "cacheRead": 10, "totalTokens": 20}
    completed = {"id": "e3a3e884-638c-43ec-bb48-582076b64495:1", "status": "succeeded",
                 "provider_usage": usage}
    pending = {"id": "e3a3e884-638c-43ec-bb48-582076b64495:2", "status": "unknown"}
    turn = {"id": "turn-partial", "conversation_id": "conversation-1", "status": "stopped",
            "sequence": 1, "created_at": "now", "updated_at": "now", "events": [
                {"type": "context_compaction", "status": "started"},
                {"type": "context_compaction", "status": "completed", "provider_usage": {"totalTokens": 5}},
            ]}
    trace = project_turn_trace({**turn, "result": {"model_attempts": [completed, completed, pending]}})
    assert (trace["usage_status"], trace["usage_source"], trace["provider_usage"]) == ("unknown", None, None)
    assert trace["compaction_count"] == 2
    assert [event["status"] for event in trace["events"]] == ["started", "completed"]
    assert [row["provider_usage"] for row in trace["model_attempts"]] == [usage, None]

    settled = project_turn_trace({**turn, "status": "completed", "result": {
        "model_attempts": [completed], "usage_status": "known", "provider_usage": usage,
    }})
    assert (settled["usage_status"], settled["usage_source"], settled["provider_usage"]) == (
        "known", "provider", usage,
    )


def test_project_turn_trace_exposes_structured_usage_without_inventing_cost_or_latency():
    trace = project_turn_trace({
        "id": "turn-details", "conversation_id": "conversation-1", "status": "failed", "sequence": 1,
        "created_at": "now", "updated_at": "now", "events": [], "result": {
            "provider": "minimax", "model": "MiniMax-M3", "usage_status": "known",
            "provider_usage": {"input": 7, "output": 3, "totalTokens": 10},
            "usage_details": {"provider": "minimax", "model": "MiniMax-M3", "input_tokens": 7,
                "output_tokens": 3, "latency_ms": 450, "estimated_cost": {"amount": 0.003, "currency": "USD", "source": "sdk_catalog", "status": "estimated"}},
        },
    })
    assert trace["provider"] == "minimax"
    assert trace["model"] == "MiniMax-M3"
    assert trace["input_tokens"] == 7 and trace["output_tokens"] == 3
    assert trace["latency_ms"] == 450
    assert trace["estimated_cost"] == {"amount": 0.003, "currency": "USD", "source": "sdk_catalog", "status": "estimated"}

    unknown = project_turn_trace({
        "id": "turn-unknown-details", "conversation_id": "conversation-1", "status": "stopped", "sequence": 2,
        "created_at": "now", "updated_at": "now", "events": [], "result": {
            "provider": "minimax", "model": "MiniMax-M3", "usage_status": "unknown",
            "usage_details": {"provider": "minimax", "model": "MiniMax-M3", "input_tokens": None,
                "output_tokens": None, "latency_ms": None, "estimated_cost": None},
        },
    })
    assert unknown["usage_status"] == "unknown"
    assert unknown["input_tokens"] is None and unknown["estimated_cost"] is None
 
def test_stopped_turn_keeps_unknown_receipt_and_redacts_provider_secret():
    trace = project_turn_trace({
        "id": "turn-stopped", "conversation_id": "conversation-1", "status": "stopped", "sequence": 4,
        "created_at": "2026-11-17T04:25:26Z", "updated_at": "2026-11-17T04:25:27Z",
        "events": [], "result": {
            "provider": "openai", "model": "gpt-5.4", "usage_status": "unknown",
            "provider_usage": None, "usage_details": {
                "provider": "openai", "model": "gpt-5.4", "input_tokens": None,
                "output_tokens": None, "latency_ms": None, "estimated_cost": None,
            },
            "trace_events": [
                {"type": "agent_end", "event_id": "event-1", "status": "cancelled",
                 "references": {"request_id": "request-1"}},
            ],
            "provider_api_key": "sk-secret-must-not-appear",
        },
    })
    assert trace["status"] == "stopped"
    assert trace["usage_status"] == "unknown"
    assert trace["provider_usage"] is None
    assert trace.get("input_tokens") is None
    assert "sk-secret-must-not-appear" not in str(trace)


def test_project_turn_trace_paginates_older_events_without_changing_usage_or_associations():
    turn = {
        "id": "turn-page", "conversation_id": "conversation-1", "status": "completed", "sequence": 1,
        "created_at": "now", "updated_at": "now",
        "events": [{"type": "tool_start", "tool_id": index, "label": f"工具{index}"} for index in range(5)],
        "result": {"usage_status": "known", "provider_usage": {"input": 4, "output": 2, "totalTokens": 6}},
    }
    latest = project_turn_trace(turn, limit=2)
    assert latest["event_count"] == 5
    assert latest["events_returned"] == 2
    assert latest["next_before"] == 3
    older = project_turn_trace(turn, before=latest["next_before"], limit=2)
    assert [event["tool_id"] for event in older["events"]] == [1, 2]
    assert older["next_before"] == 1
    assert older["provider_usage"] == latest["provider_usage"]


def test_project_turn_trace_paginates_runtime_events_beyond_default_page():
    turn = {
        "id": "turn-runtime-page", "conversation_id": "conversation-1", "status": "completed", "sequence": 1,
        "created_at": "now", "updated_at": "now",
        "result": {"trace_events": [
            {"type": "retry", "event_id": f"event-{index}", "at_ms": index}
            for index in range(205)
        ]},
        "events": [],
    }
    latest = project_turn_trace(turn)
    assert latest["event_count"] == 205
    assert latest["events_returned"] == 200
    assert latest["next_before"] == 5
    oldest = project_turn_trace(turn, before=5)
    assert oldest["events_returned"] == 5
    assert all(len(event["event_id"]) == 20 for event in oldest["events"])
    assert oldest["events"][0]["event_id"] != latest["events"][0]["event_id"]


def test_project_turn_trace_correlates_redacted_tool_business_job_and_output_refs():
    trace = project_turn_trace({
        "id": "turn-3", "conversation_id": "conversation-1", "status": "completed", "sequence": 1,
        "created_at": "now", "updated_at": "now", "result": {
            "usage_status": "known", "provider_usage": {"input": 4, "output": 2, "totalTokens": 6},
            "continuation": {"status": "succeeded"},
        }, "events": [{"type": "tool_start", "tool_id": 1, "tool_call_id": "call-secret"},
            {"type": "tool_end", "tool_id": 1, "tool_call_id": "call-secret", "ok": True,
             "trace_references": {"request_id": "request-secret", "job_id": "job-secret",
                                   "output_reference": "output-secret"}},
            {"type": "evidence_candidate", "reviewer_kind": "visual_reviewer",
             "candidate_id": "candidate-secret", "status": "pending", "source_refs": ["output-secret"]}],
    })
    assert trace["usage_source"] == "provider"
    assert trace["business_status"] == "succeeded"
    assert {item["kind"] for item in trace["associations"]} == {"conversation", "turn", "tool_call", "business_request", "job", "output"}
    assert all(len(item["ref"]) == 20 for item in trace["associations"])
    assert trace["evidence_candidates"][0]["reviewer_kind"] == "visual_reviewer"
    assert "request-secret" not in str(trace)


def test_project_turn_trace_orders_runtime_fixture_with_duration_failure_retry_and_compaction():
    trace = project_turn_trace({
        "id": "turn-runtime", "conversation_id": "conversation-runtime", "status": "failed",
        "sequence": 1, "created_at": "now", "updated_at": "now", "result": {
            "usage_status": "known", "provider_usage": {"input": 7, "output": 3, "totalTokens": 10},
            "trace_events": [
                {"step": 1, "event_id": "session:1", "type": "turn_start", "at_ms": 1000},
                {"step": 2, "event_id": "session:2", "type": "tool_start", "at_ms": 1100, "tool_call_id": "call-1", "tool_name": "read"},
                {"step": 3, "event_id": "session:3", "parent_event_id": "session:2", "type": "tool_end", "at_ms": 1300, "tool_call_id": "call-1", "tool_name": "read",
                 "status": "failed", "failure_class": "business_tool_failed",
                 "references": {"request_id": "request-1", "job_id": "job-1"}},
                {"step": 4, "event_id": "session:4", "type": "compaction_start", "at_ms": 1400, "status": "started"},
                {"step": 5, "event_id": "session:5", "parent_event_id": "session:4", "type": "compaction_end", "at_ms": 1600, "status": "completed"},
                {"step": 6, "event_id": "session:6", "type": "retry", "at_ms": 1700, "status": "started"},
                {"step": 7, "event_id": "session:7", "parent_event_id": "session:3", "type": "nested_tool", "at_ms": 1800, "tool_call_id": "nested-1",
                 "tool_name": "read_job", "status": "succeeded", "references": {"output_id": "output-1"}},
            ],
        }, "events": [],
    })
    assert trace["started_at"].endswith("00:00:01+00:00")
    assert trace["ended_at"].endswith("00:00:01.800000+00:00")
    assert trace["duration_ms"] == 800
    assert trace["failure_class"] == "business_tool_failed"
    assert trace["retry_count"] == 1
    assert [event["type"] for event in trace["events"]] == [
        "turn_start", "tool_start", "tool_end", "compaction_start", "compaction_end", "retry", "nested_tool"]
    assert trace["events"][2]["duration_ms"] == 200
    assert len(trace["events"][2]["event_id"]) == 20
    assert len(trace["events"][2]["parent_event_id"]) == 20
    assert all("request-1" not in str(event) for event in trace["events"])
    assert {item["kind"] for item in trace["associations"]} >= {"business_request", "job", "output"}
    assert trace["usage_status"] == "known"


def test_project_turn_trace_preserves_estimated_usage_as_estimated():
    trace = project_turn_trace({
        "id": "turn-estimated", "conversation_id": "conversation-1", "status": "completed", "sequence": 1,
        "created_at": "now", "updated_at": "now", "events": [], "result": {
            "usage_status": "estimated", "provider_usage": {"input": 9, "output": 2, "totalTokens": 11},
        },
    })
    assert trace["usage_status"] == "estimated"
    assert trace["usage_source"] == "local_estimate"


def test_chained_usage_requires_both_invocations_to_report_it():
    from app.assistant.trace import append_runtime_receipt, safe_runtime_trace_events

    first = {"session_id": "session", "usage_status": "known", "provider_usage": {"totalTokens": 8},
             "trace_events": [{"type": "turn_end", "step": 1}]}
    following = {"session_id": "session", "trace_events": [{"type": "turn_start", "step": 1}]}
    result = append_runtime_receipt(first, following)
    assert result["usage_status"] == "unknown" and result["provider_usage"] is None
    assert [event["step"] for event in safe_runtime_trace_events(result["trace_events"])] == [1, 2]
    result = append_runtime_receipt(first, {**following, "usage_status": "known", "provider_usage": {"totalTokens": 3}})
    assert result["provider_usage"] == {"totalTokens": 11}


def test_usage_merge_and_invalid_cost_do_not_misattribute_or_leak():
    from app.assistant.trace import append_runtime_receipt, project_usage_details
    first = {'session_id': 's', 'provider': 'one', 'model': 'a', 'usage_status': 'known',
        'provider_usage': {'input': 3, 'output': 1}, 'usage_details': {'latency_ms': 100,
        'estimated_cost': {'amount': 0.01, 'currency': 'USD', 'source': 'sdk_catalog', 'status': 'estimated'}}}
    following = {**first, 'provider': 'two', 'model': 'b', 'usage_details': {'latency_ms': 200}}
    merged = append_runtime_receipt(first, following)
    assert merged['provider'] is None and merged['model'] is None
    assert merged['usage_details']['input_tokens'] == 6
    assert merged['usage_details']['latency_ms'] == 300
    assert merged['usage_details']['estimated_cost'] is None
    assert project_usage_details({'usage_details': {'latency_ms': True, 'estimated_cost': {
        'amount': float('nan'), 'private': 'secret'}}}) == {
        'provider': None, 'model': None, 'input_tokens': None, 'output_tokens': None,
        'latency_ms': None, 'estimated_cost': None}


def test_sdk_usage_receipt_survives_business_projection_success_and_failure():
    import json
    import pytest
    from app.assistant.result_projection import read_sdk_result
    from app.assistant.failures import AssistantUnavailable
    result = {'type': 'creation_session_result', 'protocol': 1, 'owner': 'pi-coding-agent-sdk',
        'status': 'settled', 'answer': 'done', 'tool_results': [], 'provider': 'minimax', 'model': 'M3',
        'usage_status': 'known', 'provider_usage': {'input': 2, 'output': 1},
        'usage_details': {'latency_ms': 120, 'estimated_cost': None}}
    answer, receipt = read_sdk_result(json.dumps(result))
    assert answer == 'done' and receipt['usage_details']['latency_ms'] == 120
    assert receipt['provider'] == 'minimax'
    with pytest.raises(AssistantUnavailable) as caught:
        read_sdk_result(json.dumps({**result, 'status': 'failed', 'answer': '', 'failure': 'synthetic error'}))
    assert caught.value.runtime_receipt['usage_details'] == receipt['usage_details']
    assert caught.value.runtime_receipt['provider_usage'] == {'input': 2, 'output': 1}


def _usage_repositories(tmp_path):
    from app.production import ProductionRepository

    database = tmp_path / 'usage.sqlite3'
    production = ProductionRepository(database, tmp_path / 'media')
    return ConversationRepository(database), production


def test_usage_report_scopes_replay_historical_and_partial_usage(tmp_path):
    from app.assistant.model_usage import report_usage
    repo, _ = _usage_repositories(tmp_path)
    identity = 'e3a3e884-638c-43ec-bb48-582076b64495:1'
    attempt = {'id': identity, 'model': 'observed', 'provider':'deepseek', 'status':'interrupted',
               'latency_ms':14, 'provider_usage':{'input':3,'output':1,'cacheRead':2,'totalTokens':6}}
    def save(member, kind, scope, result):
        chat = repo.create('w', member, kind, scope)
        draft = repo.save_draft(chat['id'], 'w', member, 'private message', 0)
        turn, _ = repo.create_turn_idempotent(chat['id'],'w',member,'private message',chat['id'],draft['draft_version'])
        repo.finish_turn(turn['id'],'completed',result=result)
    save('m','task','visible',{'model_attempts':[attempt,attempt], 'usage_status':'known','provider_usage':{'totalTokens':6}})
    save('m','home','home',{'model':'observed','usage_status':'known','provider_usage':{'totalTokens':22}})
    save('m','task','revoked',{'usage_status':'known','provider_usage':{'totalTokens':100}})
    save('other','home','home',{'usage_status':'known','provider_usage':{'totalTokens':200}})
    rows = repo.usage_turns('w','m','2000','2100')
    report = report_usage(rows, lambda _, scope: scope!='revoked', 'model', 'observed', 0, 1)
    group, = report['groups']
    assert (group['attempts'],group['succeeded'],group['measured'],group['latency_samples'])==(1,0,1,1)
    assert group['tokens']['totalTokens']==6 and group['historical_tokens']['totalTokens']==22
    assert report['count']==2 and len(report['details'])==1 and 'private message' not in str(report)


def test_provider_usage_report_preserves_mixed_receipts_after_a_local_save(tmp_path):
    from app.assistant.model_usage import report_usage

    repo, _ = _usage_repositories(tmp_path)
    conversation = repo.create('w', 'm', 'task', 'work')

    def save(request_id, result):
        current = repo.get(conversation['id'], 'w', 'm')
        draft = repo.save_draft(conversation['id'], 'w', 'm', request_id, current['draft_version'])
        turn, created = repo.create_turn_idempotent(conversation['id'], 'w', 'm', request_id,
                                                    request_id, draft['draft_version'])
        assert created
        repo.finish_turn(turn['id'], 'completed', result=result)

    def report(selected=None):
        rows = repo.usage_turns('w', 'm', '2000', '2100')
        return report_usage(rows, lambda kind, scope: (kind, scope) == ('task', 'work'),
                            'provider', selected, 0, 20)

    measured = {'id': 'e3a3e884-638c-43ec-bb48-582076b64495:1', 'provider': 'deepseek',
                'status': 'succeeded', 'provider_usage': {'totalTokens': 12}, 'estimated_usd': 0.003}
    pending = {'id': 'e3a3e884-638c-43ec-bb48-582076b64495:2', 'provider': 'minimax',
               'status': 'unknown', 'http_status': 200, 'usage_status': 'unknown'}
    save('historical-deepseek', {'provider': 'deepseek', 'usage_status': 'known',
                               'provider_usage': {'totalTokens': 20}, 'model_attempts': []})
    save('measured-deepseek', {'model_attempts': [measured, measured]})
    save('pending-minimax', {'model_attempts': [pending], 'usage_status': 'unknown'})
    save('historical-minimax', {'provider': 'minimax', 'usage_status': 'known',
                               'provider_usage': {'totalTokens': 9}})
    before_save = report()
    save('local-edit', {'kind': 'task_turn', 'response': {'provider': 'local'},
                       'completed_local_edit': {'operation_id': 'edit-1', 'result_version_id': 'version-2'}})

    assert report() == before_save
    groups = {group['key']: group for group in before_save['groups']}
    assert set(groups) == {'deepseek', 'minimax'}
    assert (groups['deepseek']['attempts'], groups['deepseek']['historical_turns']) == (1, 1)
    assert groups['deepseek']['tokens'] == {'totalTokens': 12}
    assert groups['deepseek']['historical_tokens'] == {'totalTokens': 20}
    assert (groups['minimax']['attempts'], groups['minimax']['historical_turns']) == (1, 1)
    assert groups['minimax']['historical_tokens'] == {'totalTokens': 9}
    assert groups['minimax']['usage_status_counts'] == {'known': 0, 'estimated': 0, 'unknown': 1}
    assert before_save['count'] == 4
    records = {row['id']: row for row in before_save['details'] if row['id']}
    assert records[measured['id']]['estimated_usd'] == 0.003
    assert records[pending['id']]['estimated_usd'] is None
    assert records[pending['id']]['provider_usage'] is None
    assert report('deepseek')['count'] == 2


def test_usage_report_keeps_attempt_request_and_unknown_usage_attribution():
    from app.assistant.model_usage import report_usage

    rows = [{
        'turn_id': 'turn-attempts', 'sequence': 1, 'created_at': '2026-12-20T00:00:00Z',
        'scope_kind': 'home', 'scope_id': 'home', 'adopted_task': None,
        'conversation_id': 'conversation-1', 'attempts': json.dumps([
            {'id': 'e3a3e884-638c-43ec-bb48-582076b64495:1', 'request_id': 'req-first',
             'provider': 'deepseek', 'model': 'V4', 'status': 'failed',
             'usage_status': 'unknown', 'retry_of': None},
            {'id': 'e3a3e884-638c-43ec-bb48-582076b64495:2', 'request_id': 'req-second',
             'provider': 'deepseek', 'model': 'V4', 'status': 'succeeded',
             'usage_status': 'known', 'retry_of': 'e3a3e884-638c-43ec-bb48-582076b64495:1',
             'provider_usage': {'input': 4, 'output': 2}},
        ]),
        'production_interruption': None,
        'provider_usage': None, 'usage_status': 'unknown',
    }]

    report = report_usage(rows, lambda _kind, _scope: True, 'model', None, 0, 10)
    group, = report['groups']
    assert (group['attempts'], group['succeeded'], group['failed'], group['unknown']) == (2, 1, 1, 0)
    assert group['retry_count'] == 1
    assert group['usage_status_counts'] == {'known': 1, 'estimated': 0, 'unknown': 1}
    details = {row['request_id']: row for row in report['details']}
    assert details['req-first']['attempt_number'] == 1
    assert details['req-first']['usage_status'] == 'unknown'
    assert details['req-second']['attempt_number'] == 2
    assert details['req-second']['retry_of'] == 'e3a3e884-638c-43ec-bb48-582076b64495:1'


def test_stopped_turn_preserves_scoped_attempt_through_late_receipt(tmp_path):
    import json
    from app.conversation_repository import ConversationRepository

    repo = ConversationRepository(tmp_path / 'usage.sqlite')
    chat = repo.create('workspace', 'member', 'home', 'home')
    draft = repo.save_draft(chat['id'], 'workspace', 'member', 'consult', 0)
    turn, _ = repo.create_turn_idempotent(chat['id'], 'workspace', 'member', 'consult',
                                          chat['id'], draft['draft_version'])
    receipt = {'id': 'e3a3e884-638c-43ec-bb48-582076b64495:1', 'status': 'unknown'}
    def store(member, row):
        repo.record_model_attempt('workspace', member, chat['id'], turn['id'], row)
    store('member', receipt)
    repo.finish_turn(turn['id'], 'stopped', result={'reason': 'user_stop'})
    final = {**receipt, 'status': 'interrupted', 'http_status': 200}
    store('member', final)
    store('member', final)
    store('another-member', {**final, 'status': 'succeeded'})
    saved = repo.get_turn(turn['id'])
    assert saved['status'] == 'stopped'
    result = json.loads(saved['result_json'])
    assert result['reason'] == 'user_stop'
    row, = result['model_attempts']
    assert (row['id'], row['status'], row['http_status'], row['provider_usage']) == (
        receipt['id'], 'interrupted', 200, None)


def test_restart_replays_original_request_without_claiming_an_unsettled_model_attempt(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    repo, _ = _usage_repositories(tmp_path)
    chat = repo.create('w', 'm', 'home', 'home')
    draft = repo.save_draft(chat['id'], 'w', 'm', '核对原请求', 0)
    request_id = 'original-request'
    args = (chat['id'], 'w', 'm', draft['draft_text'], request_id, draft['draft_version'])
    turn, created = repo.create_turn_idempotent(*args)
    assert created
    attempt_id = 'e3a3e884-638c-43ec-bb48-582076b64495:1'
    repo.record_model_attempt('w', 'm', chat['id'], turn['id'], {
        'id': attempt_id, 'provider': 'deepseek', 'model': 'deepseek-flash',
        'status': 'unknown', 'usage_status': 'unknown', 'http_status': 200,
        'provider_usage': {'input': 3, 'cacheRead': 2},
    })

    reopened = ConversationRepository(repo.database_path)
    assert reopened.fail_interrupted_turns() == 1
    ready = Barrier(2)

    def replay():
        owner = ConversationRepository(repo.database_path, initialize=False)
        ready.wait(timeout=5)
        original, claimed = owner.create_turn_idempotent(*args)
        return original['id'], claimed

    with ThreadPoolExecutor(max_workers=2) as workers:
        replies = [workers.submit(replay) for _ in range(2)]
        assert [reply.result(timeout=10) for reply in replies] == [(turn['id'], False)] * 2

    receipt = reopened.get_request_receipt(request_id, chat['id'], 'w', 'm')
    assert (receipt['turn_id'], receipt['turn_status']) == (turn['id'], 'failed')
    [saved] = reopened.list_turns(chat['id'])
    trace = project_turn_trace(saved)
    [attempt] = trace['model_attempts']
    assert (attempt['id'], attempt['usage_status'], attempt['provider_usage']) == (
        attempt_id, 'unknown', {'input': 3, 'cacheRead': 2},
    )
    assert trace['usage_status'] == 'unknown'
    assert trace['estimated_cost'] is None


def test_conversation_usage_is_scoped_and_counts_unpriced_records_across_all_pages(tmp_path):
    from uuid import uuid4
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from app.assistant.conversation_routes import ConversationHTTPAdapter, build_conversation_router

    repo, _ = _usage_repositories(tmp_path)

    def add(cid, result):
        current = repo.get(cid, 'w', 'owner')
        draft = repo.save_draft(cid, 'w', 'owner', 'private request', current['draft_version'])
        turn, _ = repo.create_turn_idempotent(cid, 'w', 'owner', 'private request', str(uuid4()), draft['draft_version'])
        repo.finish_turn(turn['id'], 'completed', result=result)
        with repo._connect() as conn:
            conn.execute("UPDATE assistant_conversation_turns SET created_at='2021-01-01T00:00:00Z' WHERE id=?", (turn['id'],))
        return turn['id']

    def usage(*costs):
        return {'model_attempts': [{'id': f'{uuid4()}:1', 'model': 'private-model', 'provider': 'deepseek',
                                    'status': 'succeeded', 'estimated_usd': cost} for cost in costs]}

    def path(cid):
        return f'/api/assistant/conversations/{cid}/usage'

    home = repo.create('w', 'owner', 'home', 'home')['id']
    add(home, usage(*([0.01] * 101), None))
    concealed = add(home, usage(47))
    add(home, {'kind': 'creation_task_adopted', 'goal_continuation': {
        'task_id': 'revoked', 'creation_adoption': {'turn_id': concealed}}})
    other_id = repo.create('w', 'owner', 'task', 'task')['id']
    add(other_id, usage(None))
    add(other_id, {'usage_status': 'unknown'})
    target, other = path(home), path(other_id)
    revoked = path(repo.create('w', 'owner', 'task', 'revoked')['id'])

    def owned(request, cid):
        member = request.headers.get('X-Test-Member', 'owner')
        row = repo.get(cid, 'w', member)
        if not row:
            raise HTTPException(404)
        return 'w', member, row

    def validate(_request, _kind, scope):
        if scope == 'revoked':
            raise HTTPException(403)

    adapter = ConversationHTTPAdapter(conversations_for=lambda: repo, owned_conversation=owned, validate_scope=validate,
        **{key: None for key in ('workspace_for', 'member_for', 'clean_text', 'validate_reference', 'recover_request',
            'require_actor', 'segment_for', 'restore_for', 'input_context', 'preflight', 'render_plan')})
    app = FastAPI()
    app.include_router(build_conversation_router(lambda: adapter))
    with TestClient(app) as client:
        assert client.get(target).json() == {'records': 102, 'estimated_records': 101, 'estimated_usd': 1.01}
        assert client.get(other).json() == {'records': 1, 'estimated_records': 0, 'estimated_usd': None}
        assert client.get(target, headers={'X-Test-Member': 'other'}).status_code == 404
        assert client.get(revoked).status_code == 403


def test_usage_route_reads_connection_attribution_after_reopen(tmp_path):
    from uuid import uuid4

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.assistant.conversation_routes import ConversationHTTPAdapter, build_conversation_router
    from app.conversation_repository import ConversationRepository

    repo, _ = _usage_repositories(tmp_path)
    workspace, member = "workspace", "member"
    conversation_id = repo.create(workspace, member, "task", "task")["id"]
    digest = "0123456789abcdef0123"
    default, extra = f"default:deepseek:{digest}", f"extra:deepseek:{digest}"
    for connection, tokens in ((default, 11), (extra, 23), (digest, 7)):
        chat = repo.get(conversation_id, workspace, member)
        draft = repo.save_draft(conversation_id, workspace, member, "read current task", chat["draft_version"])
        turn, _ = repo.create_turn_idempotent(conversation_id, workspace, member, "read current task",
                                             str(uuid4()), draft["draft_version"])
        attempt = {"id": f"{uuid4()}:1", "model": "same-model", "provider": "deepseek",
                   "connection": connection, "status": "unknown"}
        repo.record_model_attempt(workspace, member, conversation_id, turn["id"], attempt)
        complete = {**attempt, "status": "succeeded", "provider_usage": {"totalTokens": tokens}}
        repo.finish_turn(turn["id"], "completed", result={"model_attempts": [complete]})

    def cold_repo():
        return ConversationRepository(repo.database_path, initialize=False)

    adapter = ConversationHTTPAdapter(conversations_for=cold_repo, workspace_for=lambda _: workspace,
        member_for=lambda _request, _workspace: member, validate_scope=lambda *_: None,
        **{key: None for key in ("owned_conversation", "clean_text", "validate_reference", "recover_request",
            "require_actor", "segment_for", "restore_for", "input_context", "preflight", "render_plan")})
    app = FastAPI()
    app.include_router(build_conversation_router(lambda: adapter))
    day = turn["created_at"][:10]
    params = {"start": day, "end": day, "group_by": "connection"}
    with TestClient(app) as client:
        response = client.get("/api/assistant/usage", params=params)
        assert response.status_code == 200
        assert {group["key"]: (group["attempts"], group["tokens"]["totalTokens"])
                for group in response.json()["groups"]} == {default: (1, 11), extra: (1, 23), digest: (1, 7)}
        selected = client.get("/api/assistant/usage", params={**params, "selected": extra})
        assert selected.status_code == 200
        assert [(row["connection"], row["provider_usage"]["totalTokens"])
                for row in selected.json()["details"]] == [(extra, 23)]


def test_usage_diagnostics_filters_persisted_reasons_without_counting_them_as_model_failures(tmp_path):
    from app.assistant.model_usage import report_usage

    repo, _ = _usage_repositories(tmp_path)

    def save(task, status, result, events=(), member='owner'):
        conversation = repo.create('w', member, 'task', task)
        draft = repo.save_draft(conversation['id'], 'w', member, 'private request', 0)
        turn, _ = repo.create_turn_idempotent(
            conversation['id'], 'w', member, 'private request', conversation['id'], draft['draft_version'])
        for event in events:
            repo.append_event(turn['id'], event)
        if goal := result.get('goal_continuation'):
            result = {**result, 'goal_continuation': {**goal, 'task_id': task, 'workspace_id': 'w',
                                                    'conversation_id': conversation['id']}}
        repo.finish_turn(turn['id'], status, result=result)
        return turn['id']

    succeeded = {'id': 'e3a3e884-638c-43ec-bb48-582076b64495:1', 'model': 'test-model', 'status': 'succeeded'}
    goal = {'waiting_reason': 'output_not_checked', 'production_result': {'job_id': 'job-original', 'status': 'succeeded', 'video_ready': True}}
    unchecked = save('a', 'completed', {'model_attempts': [succeeded], 'goal_continuation': goal})
    save('b', 'completed', {'goal_continuation': {**goal, 'completed_output_checkpoint': {'status': 'completed'}}})
    refusal = {'type': 'tool_end', 'ok': False, 'failure': {'submission_effect': 'rejected', 'reason': 'private error'}}
    runtime = [{'type': 'tool_end', 'failure_class': 'business_tool_failed'}]
    rejected = save('c', 'failed', {'kind': 'failure', 'trace_events': runtime}, (refusal,))
    two_failures = save('f', 'failed', {'kind': 'failure', 'trace_events': runtime}, (
        refusal, {'type': 'tool_end', 'ok': False, 'failure': {'submission_effect': 'not_submitted'}},))
    provider_failure = save('g', 'failed', {'model_attempts': [
        {'id': 'e3a3e884-638c-43ec-bb48-582076b64495:2', 'model': 'test-model', 'status': 'failed', 'http_status': 503}]})
    unknown = save('d', 'failed', {'kind': 'failure', 'message': 'looks like a timeout'})
    failed_job = save('e', 'completed', {'goal_continuation': {
        'production_result': {'job_id': 'job-failed-original', 'status': 'failed'}}})
    save('revoked', 'failed', {}, member='other')
    save('hidden', 'failed', {})
    text_only = {'kind': 'task_turn', 'reply_only': True, 'model_attempts': [], 'usage_status': 'unknown'}
    no_measurement = save('reply', 'completed', text_only)
    save('reply', 'completed', text_only, member='other')
    save('measured', 'completed', {**text_only, 'usage_status': 'known', 'provider_usage': {'totalTokens': 11}})
    rows = repo.usage_turns('w', 'owner', '2000', '2100', include_without_usage=True)
    visible = lambda _, task: task != 'hidden'  # noqa: E731

    report = report_usage(rows, visible, 'model', None, 0, 25, 'reply_only')
    assert report['count'] == 2
    assert [row['turn_id'] for row in report['details'] if row['diagnostic_only']] == [no_measurement]
    group, = report['groups']
    assert (group['attempts'], group['historical_turns'], group['historical_tokens']) == (0, 1, {'totalTokens': 11})

    report = report_usage(rows, visible, 'model', 'test-model', 0, 25, 'output_not_checked')
    row, = report['details']
    assert (row['turn_id'], row['status'], row['turn_status'], row['diagnostic_reasons']) == (
        unchecked, 'succeeded', 'completed', ['output_not_checked'])

    report = report_usage(rows, visible, 'task', None, 0, 25, 'tool_rejected')
    assert {row['turn_id'] for row in report['details']} == {rejected, two_failures}
    assert all(row['diagnostic_only'] for row in report['details'])
    assert all(group['attempts'] == group['historical_turns'] == 0 for group in report['groups'])
    assert 'private' not in str(report)

    report = report_usage(rows, visible, 'task', None, 0, 25, 'tool_failed')
    assert [row['turn_id'] for row in report['details']] == [two_failures]
    report = report_usage(rows, visible, 'model', 'test-model', 0, 25, 'provider_error')
    row, = report['details']
    assert (row['turn_id'], row['http_status'], row['diagnostic_reasons']) == (provider_failure, 503, ['provider_error'])

    report = report_usage(rows, visible, 'task', None, 0, 25, 'failure_unknown')
    assert [row['turn_id'] for row in report['details']] == [unknown]
    assert report_usage(rows, visible, 'task', None, 0, 25, 'timeout')['count'] == 0
    report = report_usage(rows, visible, 'task', None, 0, 25, 'production_failed')
    assert [row['turn_id'] for row in report['details']] == [failed_job]


def test_usage_route_finds_only_verified_original_production_interruptions(tmp_path):
    from dataclasses import replace

    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from app.assistant.conversation_routes import ConversationHTTPAdapter, build_conversation_router
    from app.creation.contracts import CreationTask, JobRun, TaskEvent, TimelineVersion
    from app.creation.plan_contracts import CreationPlan

    repo, production = _usage_repositories(tmp_path)

    def save(case, *, member='owner', workspace='w'):
        task = f'task-{case}'
        plan = CreationPlan(f'plan-{case}', workspace, 'Review receipt', 'Diagnostic plan',
            1, 'zh-CN', '9:16', 4, [], [], None, [], 0, 0, '', [], [], [], f'fingerprint-{case}')
        production.plan_confirmation.confirm_creation_plan(plan,
            CreationTask(task, workspace, plan.id, 'Diagnostic task', 'knowledge_explanation'),
            verified_owner_user_id=member)
        conversation = repo.create(workspace, member, 'task', task)
        draft = repo.save_draft(conversation['id'], workspace, member, 'private instruction', 0)
        context = {'kind': 'task', 'task_id': task}
        if case == 'different-input':
            context['source_input_id'] = 'another-input'
        turn, _ = repo.create_turn_idempotent(conversation['id'], workspace, member, 'private instruction',
            f'command-{case}', draft['draft_version'], request_context=context)
        turn_id = turn['id']
        if case == 'added-input':
            repo.append_event(turn_id, {'type': 'assistant_input', 'input_id': 'change', 'status': 'completed'})
        job = JobRun(f'job-{case}', workspace, task, 'creation_task_execution', case, 'a' * 64)
        source = {'workspace_id': workspace, 'task_id': task, 'member_id': member, 'conversation_id': conversation['id'],
                  'assistant_turn_id': turn_id, 'action': 'start'}
        if case == 'wrong-task':
            source['task_id'] = 'another-task'
        legacy_cases = {'no-locator', 'legacy-locator', 'reused-queued', 'reused-narration'}
        start_payload = {'member_id': member, 'input_digest': job.input_digest}
        production.creation_execution_jobs.create_creation_execution_job(job, start_payload=start_payload,
            execution_source=None if case in legacy_cases else source)
        if case == 'reused-narration':
            production.execution_records.append_task_event(TaskEvent(
                'earlier-narration-start', workspace, task, job.id, 'creation_narration_unit_started', {}))
        if case in {'legacy-locator', 'reused-narration'}:
            production.creation_execution_jobs.bind_creation_execution_source(job, source)
        if case == 'reused-queued':
            reused = production.creation_execution_jobs.create_creation_execution_job(
                replace(job, id='unused-new-job'), start_payload=start_payload, execution_source=source)
            assert reused.id == job.id
        if case != 'no-locator':
            located = production.execution_records.get_task_event(workspace, f'event_assistant_execution_locator_{turn_id}')
            assert located.payload.get('original_start_event_id') == (
                None if case in legacy_cases else f'event_{job.id}_start')
        if case == 'new-output':
            production.execution_records.append_task_event(TaskEvent(
                f'generation-{case}', workspace, task, job.id, 'creation_render_generation', {}))
        if case == 'legacy-output':
            production.execution_records.append_task_event(TaskEvent(
                f'request-output-{case}', workspace, task, job.id, 'creation_execution_stage',
                {'stage': 'render', 'status': 'pending', 'execution_purpose': 'render_current'}))
        if case == 'another-turn':
            production.creation_execution_jobs.bind_creation_execution_source(job,
                {**source, 'assistant_turn_id': 'another-turn', 'action': 'resume'})

        request_id = f'permit-{case}'
        retry = case in {'presenter-retry', 'wrong-retry'}
        narration = case == 'original-narration' or retry
        unit_key = 'narration:test' if narration else 'render:picture-fragment:test'
        with repo._connect() as conn:
            conn.execute("""INSERT INTO device_work_requests
                (id,workspace_id,member_id,owner_type,owner_id,input_digest,unit_key,source_refs_json,
                 work_class,policy,first_ready_at_utc,state,resources_json,created_at,updated_at,last_grant_generation)
                VALUES (?,?,?,'creation_job',?,?,?,'[]','normal_make','asap','2026-12-09','done','{}',
                        '2026-12-09','2026-12-09',7)""",
                (request_id, workspace, 'other' if case == 'wrong-member' else member, job.id,
                 'b' * 64 if case == 'wrong-digest' else job.input_digest, unit_key))
            if case != 'normal-five-units':
                conn.execute("""INSERT INTO device_request_events
                    (request_id,attempt_number,permit_generation,event_type,reason,prior_state,created_at_utc)
                    VALUES (?,1,?,'deferred','worker_interrupted','granted','2026-12-09')""",
                    (request_id, 6 if case == 'different-permit' else 7))
        production.execution_records.append_task_event(TaskEvent(
            f'unit-{case}', workspace, task, job.id,
            'creation_narration_unit_started' if narration else 'task_execution_unit_started',
            {'request_id': request_id, 'permit_generation': 7, 'unit_key': unit_key, 'usage_id': f'{request_id}:7'}))
        if case != 'normal-five-units':
            production.execution_records.append_task_event(TaskEvent(
                f'stage-{case}', workspace, task, job.id, 'creation_execution_stage',
                {'stage': 'narration' if narration else 'render', 'status': 'interrupted',
                 'request_id': request_id, 'permit_generation': 7}))
        if retry or case in {'original-recovered', 'new-generation', 'wrong-output', 'revoked', 'cpu', 'wrong-cpu'}:
            single = retry or case in {'cpu', 'wrong-cpu'}
            version_id = f'timeline_inner_{case}' if single else f'timeline_delivery_{job.id}'
            final_id, final_key = f'final-{case}', 'render:cpu' if single else 'render:final-mux:v1:test'
            parent = f'input-{case}' if retry else None
            if retry:
                production.timeline_records.create_timeline_version(TimelineVersion(
                    parent, workspace, task, None, 1, {}, None))
                prior = f'prior-{case}'
                final_key = f'render:cpu:retry:{prior}'
                production.execution_records.append_task_event(TaskEvent(
                    f'resume-{case}', workspace, task, job.id, 'creation_execution_stage',
                    {'stage': 'render', 'status': 'pending', 'execution_purpose': 'render_current',
                     'input_timeline_version_id': parent, 'unit_key': final_key, 'input_digest': job.input_digest,
                     'previous_request_id': prior, 'new_request_id': 'other' if case == 'wrong-retry' else final_id}))
            with repo._connect() as conn:
                if retry:
                    conn.execute("""INSERT INTO device_work_requests
                        (id,workspace_id,member_id,owner_type,owner_id,input_digest,unit_key,source_refs_json,
                         work_class,policy,first_ready_at_utc,state,resources_json,created_at,updated_at,
                         last_grant_generation,last_failure_reason)
                        SELECT ?,workspace_id,member_id,owner_type,owner_id,input_digest,'render:cpu',source_refs_json,
                            work_class,policy,first_ready_at_utc,'failed','{"kind":"creation_presenter_render"}',
                            created_at,updated_at,8,'creation_render_failed' FROM device_work_requests WHERE id=?""",
                        (prior, request_id))
                conn.execute("""INSERT INTO device_work_requests
                    (id,workspace_id,member_id,owner_type,owner_id,input_digest,unit_key,source_refs_json,
                     work_class,policy,first_ready_at_utc,state,resources_json,created_at,updated_at,last_grant_generation)
                    SELECT ?,workspace_id,member_id,owner_type,owner_id,input_digest,?,source_refs_json,
                        work_class,policy,first_ready_at_utc,state,resources_json,created_at,updated_at,8
                    FROM device_work_requests WHERE id=?""", (final_id, final_key, request_id))
            if case == 'new-generation':
                production.execution_records.append_task_event(TaskEvent(
                    'later-generation', workspace, task, job.id, 'creation_render_generation', {}))
            if single:
                snapshot = {'creation_render_request_id': 'other' if case == 'wrong-cpu' else final_id,
                            'render_input_timeline_version_id': parent}
            else:
                snapshot = {'audio_delivery': {'job_id': job.id if case != 'wrong-output' else 'other-job',
                             'origin_timeline_version_id': version_id, 'request_id': final_id}}
            snapshot['output_refs'] = ['private-path']
            production.timeline_records.create_timeline_version(TimelineVersion(
                version_id, workspace, task, parent, 2 if retry else 1, snapshot, None))
            production.execution_records.append_task_event(TaskEvent(
                f'event_{job.id}_render_succeeded', workspace, task, job.id, 'creation_execution_stage',
                {'stage': 'render', 'status': 'completed', 'output': f'{version_id}:private-path',
                 'request_id': final_id, 'unit_key': final_key}))
            # A subsequent edit must not change the delivery shown for the original request.
            production.timeline_records.create_timeline_version(TimelineVersion(
                f'newer-{case}', workspace, task, version_id, 3 if retry else 2, {}, None))
        if case == 'original-cancelled':
            production.job_records.finish_job_run(workspace, job.id, status='cancelled',
                failure_reason='user_cancelled', impact='Original output unavailable', repair_action='Read the original job')
            successor = JobRun('replacement-job', workspace, task, 'creation_task_execution', 'replacement', job.input_digest)
            production.job_records.create_job_run(successor)
            production.job_records.claim_job_run(workspace, successor.id)
            production.job_records.finish_job_run(workspace, successor.id, status='succeeded')
        else:
            if case == 'normal-five-units':
                with repo._connect() as conn:
                    conn.execute("UPDATE job_runs SET attempt=4 WHERE id=?", (job.id,))
            production.job_records.claim_job_run(workspace, job.id)
            production.job_records.finish_job_run(workspace, job.id, status='succeeded')
        result = {'kind': 'failure'}
        if case == 'original-recovered':
            result.update({
                'model_attempts': [{'id': f'{turn_id}:1', 'model': 'model-proof', 'status': 'succeeded'}],
                'goal_continuation': {'task_id': task, 'workspace_id': workspace, 'conversation_id': conversation['id'],
                    'waiting_reason': 'output_not_checked',
                    'production_result': {'job_id': job.id, 'status': 'succeeded', 'video_ready': True}},
            })
        repo.finish_turn(turn_id, 'failed' if case == 'original-cancelled' else 'completed', result=result)
        return turn_id

    cancelled = save('original-cancelled')
    recovered = save('original-recovered')
    narration = save('original-narration')
    presenter = save('presenter-retry')
    wrong_retry = save('wrong-retry')
    cpu = save('cpu')
    wrong_cpu = save('wrong-cpu')
    later = save('new-generation')
    unrelated = save('wrong-output')
    for case in ('normal-five-units', 'no-locator', 'legacy-locator', 'reused-queued', 'reused-narration',
                 'added-input', 'different-input', 'new-output', 'legacy-output', 'another-turn',
                 'wrong-task', 'wrong-member', 'wrong-digest', 'different-permit'):
        save(case)
    save('revoked')
    save('other-owner', member='other')
    save('other-workspace', workspace='other')

    def visible(_request, kind, scope):
        assert kind == 'task'
        if scope == 'task-revoked':
            raise HTTPException(403)

    adapter = ConversationHTTPAdapter(conversations_for=lambda: repo, workspace_for=lambda _: 'w',
        member_for=lambda _request, _workspace: 'owner', validate_scope=visible,
        **{k: None for k in ('owned_conversation', 'clean_text', 'validate_reference', 'recover_request',
            'require_actor', 'segment_for', 'restore_for', 'input_context', 'preflight', 'render_plan')})
    app = FastAPI()
    app.include_router(build_conversation_router(lambda: adapter))
    client = TestClient(app)
    date = repo.get_turn(cancelled)['created_at'][:10]
    query = {'start': date, 'end': date}
    response = client.get('/api/assistant/usage',
        params={**query, 'group_by': 'task', 'failure_reason': 'production_interrupted'})
    assert response.status_code == 200
    rows = {row['turn_id']: row for row in response.json()['details']}
    assert set(rows) == {cancelled, recovered, narration, later, unrelated, cpu, wrong_cpu, presenter, wrong_retry}
    assert rows[narration]['diagnostic_reasons'] == ['production_interrupted']
    assert rows[cancelled]['diagnostic_reasons'] == ['failure_unknown', 'production_interrupted']
    assert rows[recovered]['diagnostic_reasons'] == [
        'output_not_checked', 'production_interrupted', 'production_recovered']
    assert rows[recovered]['production_interruption'] == {'job_id': 'job-original-recovered', 'version': 1}
    for other in (cancelled, narration, later, unrelated, wrong_cpu, wrong_retry):
        assert rows[other]['production_interruption']['version'] is None
    recovered_only = client.get('/api/assistant/usage', params={**query, 'failure_reason': 'production_recovered'})
    assert recovered_only.status_code == 200
    assert {row['turn_id'] for row in recovered_only.json()['details']} == {recovered, cpu, presenter}
    assert rows[presenter]['production_interruption'] == {'job_id': 'job-presenter-retry', 'version': 2}
    assert rows[cpu]['production_interruption'] == {'job_id': 'job-cpu', 'version': 1}
    assert 'private-path' not in response.text
    assert rows[recovered]['status'] == 'succeeded'
    assert production.job_records.get_job_run('w', 'job-original-cancelled').status == 'cancelled'
    assert production.job_records.get_job_run('w', 'replacement-job').status == 'succeeded'

    by_model = client.get('/api/assistant/usage', params={**query, 'group_by': 'model',
        'selected': 'model-proof', 'failure_reason': 'production_interrupted'})
    assert by_model.json()['details'] == [rows[recovered]]


def test_pi_final_answer_requires_real_stop_and_no_pending_discovery():
    import json
    from app.assistant.projection import _PiStreamProjector, public_history_turn
    from app.schemas import AssistantStreamEvent

    for tool in ("codemode", "tool_search"):
        projector = _PiStreamProjector()

        def project(kind, **fields):
            return projector.project(json.dumps(dict(type=kind, **fields)))

        def end(reason, *blocks):
            return project("message_end", message=dict(role="assistant", stopReason=reason, content=list(blocks)))

        text = dict(type="text", text="已核对")
        assert not end("toolUse", text).get("final_answer")
        assert not end("stop", text, dict(type="toolCall", id="nested")).get("final_answer")
        assert not end("stop", dict(type="text", text=" "))
        call = dict(toolName=tool, toolCallId="discovery-1")
        start = project("tool_execution_start", **call)
        update = project("tool_execution_update", **call, partialResult={"details": {"progress": 0.4}})
        assert not end("stop", text).get("final_answer")
        finish = project("tool_execution_end", **call, result={})
        assert start["tool_id"] == update["tool_id"] == finish["tool_id"]
        assert [item["type"] for item in (start, update, finish)] == ["tool_start", "tool_progress", "tool_end"]
        assert not finish.get("final_answer")
        assert not project("message_update", assistantMessageEvent=dict(type="text_delta", delta=""))
        assert not end("length", text).get("final_answer")
        final = end("stop", text)
        assert final["final_answer"] is True
        settled = project("agent_end")
        assert settled["final_answer"] is True
        events = [AssistantStreamEvent.model_validate(e).model_dump(exclude_none=True) for e in [final, settled]]
        history = public_history_turn({"events": events}, lambda value: value)
        assert all(e["final_answer"] for e in history["events"])
        assert not project("agent_end", willRetry=True)


def test_pi_stream_flushes_visible_text_before_final_phase():
    import json
    from app.assistant.projection import _PiStreamProjector, _business_event_lines
    from app.assistant.stream_response import AssistantStreamTextSanitizer

    projector = _PiStreamProjector()
    sanitizer = AssistantStreamTextSanitizer("qa", known_secrets=[], safe_text=lambda text, _: text)
    message = {"role": "assistant", "stopReason": "stop", "content": [{"type": "text", "text": "已完成"}]}
    raw = [{"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "已完成"}},
           {"type": "message_end", "message": message}, {"type": "agent_end", "messages": [message]}]
    lines = _business_event_lines("\n".join(map(json.dumps, raw)))
    events = [safe for line in lines if (event := projector.project(line)) and (safe := sanitizer.activity_event(event))]
    assert events == [{"type": "text_delta", "delta": "已完成"},
                      {"type": "message_end", "final_answer": True}, {"type": "agent_end", "final_answer": True}]
