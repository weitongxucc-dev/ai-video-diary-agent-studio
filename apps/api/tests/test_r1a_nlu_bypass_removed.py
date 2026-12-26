"""Contract self-check for 004-r1a: the dialogue Pi main-loop NLU bypass is gone.

These assertions are static/import-focused so they stay independent of any live
model, provider or media runtime. They lock the removal boundary: the Chinese
regex/keyword fast paths may not return, while the structural refusal signals,
history read compatibility and the untouched Whisper local_only switch remain.
"""
from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path

import pytest


API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parents[1]


DELETED_MODULES = [
    "app.assistant.local_edit_completion",
    "app.assistant.subtitle_completion",
    "app.assistant.edit_evidence",
    "app.creation.editing.bound_commands",
    "app.creation.editing.fixed_command",
    "app.creation.editing.fixed_shot",
    "app.creation.editing.fixed_audio",
]


@pytest.mark.parametrize("module", DELETED_MODULES)
def test_deleted_nlu_bypass_modules_are_unimportable(module):
    assert importlib.util.find_spec(module) is None, f"{module} should have been removed"


def _source_text(relative_path: str) -> str:
    return (API_ROOT / relative_path).read_text(encoding="utf-8")


def test_local_edit_module_keeps_only_refusal_signals():
    local_edit = importlib.import_module("app.assistant.local_edit")
    for removed in ("LocalEdit", "resolve_local_edit", "apply_local_edit", "parse_gain_change"):
        assert not hasattr(local_edit, removed), f"local_edit.{removed} should have been removed"
    assert local_edit.MEDIA_EDIT_REFUSED
    assert callable(local_edit.is_media_edit_refusal)


def test_intent_use_case_drops_bilingual_and_discussion_regex_helpers():
    use_case = importlib.import_module("app.creation.intent_use_case").CreationIntentUseCase
    for removed in ("is_bilingual_variant_goal", "reject_discussion_only_input"):
        assert not hasattr(use_case, removed), f"CreationIntentUseCase.{removed} should have been removed"
    assert callable(use_case.receive_intent)
    assert callable(use_case.adopted_for_execution)
    assert callable(use_case.production_delegation)


def test_turn_pipeline_no_longer_emits_or_consumes_subtitle_only():
    turn = importlib.import_module("app.assistant.turn")
    assert not hasattr(turn, "standalone_subtitle_context")
    assert callable(turn.run_turn)

    turn_source = _source_text("app/assistant/turn.py")
    for banned in ("subtitle_only", "subtitleOnly", "standalone_subtitle_context", "LEGACY_CLOUD_PROVIDERS"):
        assert banned not in turn_source, f"turn.py still references {banned}"

    session_source = _source_text("agent_runtime/session.mjs")
    for banned in ("subtitleOnly", "subtitleEditView", "subtitleExtension"):
        assert banned not in session_source, f"session.mjs still references {banned}"


def test_whisper_local_only_switch_is_untouched():
    voice_source = _source_text("app/voice.py")
    assert "local_only" in voice_source
    assert "LocalWhisper" in voice_source


def test_history_completed_local_edit_read_compatibility_survives():
    repository_source = _source_text("app/conversation_repository.py")
    assert "completed_local_edit" in repository_source


def test_dialogue_sources_no_longer_contain_chinese_regex_fast_paths():
    intent_source = _source_text("app/creation/intent_use_case.py")
    for banned in ("先讨论", "只写文案", "re.search", "is_bilingual_variant_goal", "reject_discussion_only_input"):
        assert banned not in intent_source, f"intent_use_case.py still contains {banned}"

    home_plan_source = _source_text("app/assistant/home_plan_turn_use_case.py")
    for banned in ("只(?:先)?保存", "不要规划方案", "re.search"):
        assert banned not in home_plan_source, f"home_plan_turn_use_case.py still contains {banned}"

    local_edit_source = _source_text("app/assistant/local_edit.py")
    for banned in ("resolve_local_edit", "apply_local_edit", "回放", "re.search"):
        assert banned not in local_edit_source, f"local_edit.py still contains {banned}"


def test_main_and_request_workflow_drop_discussion_regex_symbols():
    main_source = _source_text("app/main.py")
    for banned in ("reject_discussion_only_input", "不要|先别|先不|暂不", "覆盖原稿|替换原稿"):
        assert banned not in main_source, f"main.py still contains {banned}"

    workflow_source = _source_text("app/creation/request_workflow_use_case.py")
    for banned in ("is_bilingual_variant_goal", "同(?:一|一个)?主题", "系列|分集", "不同主题|各自主题|多个主题",
                   "多条视频的关系与用户原句不一致"):
        assert banned not in workflow_source, f"request_workflow_use_case.py still contains {banned}"


def test_whisper_local_only_switch_files_are_untouched():
    materials_source = (REPO_ROOT / "apps/web/src/lib/api/materials.ts").read_text(encoding="utf-8")
    assert "local_only" in materials_source

    for relative in ("apps/api/tests/test_setup_preflight.py", "apps/api/tests/test_material_voice_notes.py"):
        assert "local_only" in (REPO_ROOT / relative).read_text(encoding="utf-8"), f"{relative} must keep its local_only coverage"


def test_typed_discussion_is_never_a_production_delegation():
    use_case = importlib.import_module("app.creation.intent_use_case").CreationIntentUseCase
    discussion = {"kind": "discussion", "source": {"kind": "user_action", "member_id": "member", "request_id": "r"}}
    delegation = {"kind": "goal_delegation", "source": {"kind": "user_action", "member_id": "member", "request_id": "r"}}
    fixed = {"kind": "final_script", "source": {"kind": "user_action", "member_id": "member", "request_id": "r"},
             "final_script": {"title": "定稿", "text": "正文"}}

    assert use_case.production_delegation(discussion) is False
    assert use_case.production_delegation(None) is False
    assert use_case.production_delegation(delegation) is True
    assert use_case.production_delegation(fixed) is True

    with pytest.raises(ValueError):
        use_case.adoption(discussion, kind="manual", member_id="member", version="v1")
    with pytest.raises(ValueError):
        use_case.adoption(discussion, kind="delegated_system", member_id="member", version="v1")
    assert use_case.adoption(delegation, kind="delegated_system", member_id="member", version="v1")["kind"] == "delegated_system"


def test_assistant_origin_enforces_typed_delegation_for_adoption(monkeypatch):
    from starlette.requests import Request
    from types import SimpleNamespace
    import app.main as main

    plan = SimpleNamespace(creation_intent={"kind": "goal_delegation", "source": {"member_id": "owner"}})
    origin = {"context": {"kind": "task", "task_id": "task"}, "raw_command": "只讨论", "conversation_id": "c"}

    class _FakeConn:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def execute(self, sql, params=()):
            return SimpleNamespace(fetchone=lambda: None)

    monkeypatch.setattr(main, "current_workspace_id", lambda request: "ws")
    monkeypatch.setattr(main, "_content_identity_http_adapter", lambda: SimpleNamespace(
        reader=lambda request, workspace: ("owner", False)))
    monkeypatch.setattr(main, "conversation_repo", SimpleNamespace(
        task_turn_source=lambda turn_id, workspace_id, member_id, task_id: origin))
    monkeypatch.setattr(main, "production_repo", SimpleNamespace(
        task_records=SimpleNamespace(get_creation_task=lambda workspace_id, task_id: SimpleNamespace(plan_id="plan")),
        plan_records=SimpleNamespace(get_creation_plan=lambda workspace_id, plan_id: plan),
        _connect=lambda: _FakeConn()))

    request = Request({"type": "http", "headers": []})
    # A stale plan delegation alone is not enough: the missing current-turn
    # record must fail closed for a human turn.
    with pytest.raises(main.HTTPException) as failure:
        main._assistant_origin_with_member("task", request, "turn", draft_only=False)
    assert failure.value.status_code == 409

    # draft_only remains a read-only path that never requires delegation.
    allowed = main._assistant_origin_with_member("task", request, "turn", draft_only=True)
    assert allowed == (origin, "owner")

    # A current-turn discussion explicitly rejects even with an old delegation plan.
    origin["understanding"] = {"kind": "query", "summary": "只讨论", "target_refs": []}
    with pytest.raises(main.HTTPException) as failure:
        main._assistant_origin_with_member("task", request, "turn", draft_only=False)
    assert failure.value.status_code == 409

    # A current-turn adoption is an explicit, persisted production delegation.
    origin["understanding"] = {"kind": "adoption", "summary": "采用", "target_refs": []}
    assert main._assistant_origin_with_member("task", request, "turn", draft_only=False) == (origin, "owner")


@pytest.mark.parametrize("kind, allowed", [
    ("adoption", True), ("effective_modification", True), ("query", False),
    ("clarification", False), ("candidate", False), (None, False),
])
def test_business_event_inherits_manual_task_root_understanding(tmp_path, kind, allowed):
    from app.conversation_repository import ConversationRepository
    from app.creation.intent_use_case import CreationIntentUseCase
    from test_assistant_input_goals import emit, started

    repo = ConversationRepository(tmp_path / "manual-task.sqlite")
    chat, root = started(repo)
    if kind is not None:
        repo.record_input_understanding(chat["id"], "w", "m", root["id"], None,
            kind=kind, summary=root["user_message"], target_refs=["task:t"])
    repo.finish_turn(root["id"], "completed", result={"kind": "task_turn", "response": {
        "execution_status": {"task_id": "t", "job": {"id": "original-job", "status": "queued"}}}})
    emit(repo, root, None, "original-result")
    candidate, = repo.goal_event_candidates()
    claim = repo.claim_goal_event(candidate, {"timeline_version_id": "v1", "timeline_sequence": 1}, max_rounds=6)
    reopened = ConversationRepository(repo.database_path)
    origin = reopened.task_execution_source(claim["turn_id"], "w", "m", "t")
    assert origin["context"]["source_kind"] == "business_event"
    assert origin["understanding"] == ({"kind": kind, "summary": root["user_message"],
                                        "target_refs": ["task:t"]} if kind else None)
    assert CreationIntentUseCase.current_turn_delegation(origin, plan_intent=None) is allowed
    if allowed:
        reopened.record_input_understanding(chat["id"], "w", "m", claim["turn_id"], None,
            kind="query", summary="只核对结果", target_refs=[])
        current = reopened.task_execution_source(claim["turn_id"], "w", "m", "t")
        assert current["understanding"]["kind"] == "query"
        assert not CreationIntentUseCase.current_turn_delegation(current, plan_intent=None)


def test_business_event_inherits_only_the_bound_append_across_turns(tmp_path):
    from app.conversation_repository import ConversationRepository
    from app.creation.intent_use_case import CreationIntentUseCase
    from test_assistant_input_goals import consume, emit, result, started

    repo = ConversationRepository(tmp_path / "appended-task.sqlite")
    chat, turn = started(repo)
    repo.record_input_understanding(chat["id"], "w", "m", turn["id"], None,
        kind="query", summary="只核对原作业", target_refs=[])
    for index in (1, 2):
        input_id = consume(repo, chat, turn, message=f"采用第 {index} 次修订", mode="follow_up")
        result(repo, turn, input_id, f"job-{index}")
        emit(repo, turn, input_id, f"result-{index}")
        candidate, = repo.goal_event_candidates()
        claim = repo.claim_goal_event(candidate, {"timeline_version_id": "v1", "timeline_sequence": 1}, max_rounds=6)
        origin = repo.task_execution_source(claim["turn_id"], "w", "m", "t", input_id=input_id)
        assert (origin["input_turn_id"], origin["input_id"]) == (turn["id"], input_id)
        assert origin["understanding"]["kind"] == "effective_modification"
        assert CreationIntentUseCase.current_turn_delegation(origin, plan_intent=None)
        turn = repo.get_turn(claim["turn_id"])
