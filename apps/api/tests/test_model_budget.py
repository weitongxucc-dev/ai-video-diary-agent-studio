"""Offline budget checks use invented prices and isolated conversation stores."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from uuid import uuid4

import pytest

from test_source_task_goal_continuation import bind, complete, goal_case as goal_case, register
from test_source_task_use_case import source_case  # noqa: F401

from app.assistant.model_budget import ModelAdmission
from app.config import Settings
from app.conversation_repository import ConversationRepository


def settings(limit=120, *, url="https://example.invalid/v1", **changes):
    policy = dict(currency="CNY", limit_micros=limit, rates=[dict(
        provider="deepseek", model="example", base_url=url,
        input_micros_per_million=1_000_000, output_micros_per_million=2_000_000)])
    return Settings.from_env({"LLM_GOAL_BUDGET": json.dumps({**policy, **changes}),
                              "LLM_PROVIDER": "deepseek", "LLM_MODEL": "example", "LLM_BASE_URL": url})


def start(repo, conversation=None, **context):
    if not conversation:
        conversation = repo.create("w", "m", "home", "home")["id"]
    current = repo.get(conversation, "w", "m")
    draft = repo.save_draft(conversation, "w", "m", "要求", current["draft_version"])
    turn, created = repo.create_turn_idempotent(conversation, "w", "m", "要求", str(uuid4()),
                                               draft["draft_version"], context)
    assert created
    return "w", "m", conversation, turn["id"]


def request(admission, **kwargs):
    return dict(attempt=dict(id=f"{uuid4()}:1", provider=admission.provider, model=admission.model,
                             connection=admission.connection), **{"context_window": 100, "max_output": 10, **kwargs})


def test_real_input_estimate_replaces_capacity_but_does_not_bypass_admin_cap(tmp_path):
    repo = ConversationRepository(tmp_path / "estimated.db")
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings())
    small = dict(context_window=1_000_000, estimated_input=100, max_output=10)
    for invalid in [None, 0, False, -1, 1.5]:
        assert not repo.reserve_model_attempt(*scope, admission, request(admission, **{**small, "estimated_input": invalid}))
    too_large = request(admission, **{**small, "estimated_input": 101})
    assert repo.reserve_model_attempt(*scope, admission, too_large, detailed=True).reason == "limit_exceeded"
    events = [request(admission, **small) for _ in range(2)]
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(lambda event: repo.reserve_model_attempt(*scope, admission, event), events)) == [False, True]


def test_concurrent_reservations_and_restarts_share_one_cap(tmp_path):
    repo = ConversationRepository(tmp_path / "budget.db")
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings())
    events = [request(admission, context_window=80) for _ in range(2)]
    with ThreadPoolExecutor(2) as workers:
        accepted = list(workers.map(lambda e: repo.reserve_model_attempt(*scope, admission, e), events))
    assert sorted(accepted) == [False, True]
    first = events[accepted.index(True)]
    reopened = ConversationRepository(repo.database_path)
    small_request = dict(context_window=8, max_output=1)
    assert not reopened.reserve_model_attempt(*scope, admission, request(admission))
    for policy in [settings(999, currency="USD"), replace(settings(), llm_goal_budget=None)]:
        assert not reopened.reserve_model_attempt(*scope, ModelAdmission.from_settings(policy), request(admission, **small_request))
    higher = ModelAdmission.from_settings(settings(240))
    assert not reopened.reserve_model_attempt(*scope, higher, first)
    assert not reopened.reserve_model_attempt(*scope, higher, request(higher))
    assert not reopened.reserve_model_attempt("w", "other", *scope[2:], higher, request(higher, **small_request))
    assert not reopened.reserve_model_attempt("other", *scope[1:], higher, request(higher, **small_request))
    affordable = request(higher, **small_request)
    assert reopened.reserve_model_attempt(*scope, higher, affordable)
    assert not reopened.reserve_model_attempt(*scope, higher, affordable)
    assert reopened.reserve_model_attempt(*scope, higher, request(higher, **small_request))
    assert not reopened.reserve_model_attempt(*scope, higher, request(higher, **small_request))


def test_charged_usage_is_not_paid_amount_or_a_second_reservation(tmp_path):
    from app.assistant.model_usage import report_usage
    from app.production import ProductionRepository

    ProductionRepository(tmp_path / "usage.db", tmp_path / "media")
    repo = ConversationRepository(tmp_path / "usage.db")
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings(130))
    original = request(admission)
    assert repo.reserve_model_attempt(*scope, admission, original)
    # 2 + 1 + 3 input tokens and 2 output at double price = 10 micros.
    usage = dict(input=2, cacheRead=1, cacheWrite=3, output=2, totalTokens=8)
    row = dict(original["attempt"], status="succeeded", provider_usage=usage, usage_source="provider",
               response_model="example", http_status=200)
    for _ in range(2):
        repo.record_model_attempt(*scope, row)
    assert len(repo.get_turn(scope[-1])["result"]["model_attempts"]) == 1
    turns = repo.usage_turns("w", "m", "2000", "2100")
    assert repo.usage_turns("w", "other", "2000", "2100") == []
    detail, = report_usage(turns, lambda *_: True, "provider", None, 0, 10)["details"]
    assert detail["budget"] == dict(currency="CNY", limit_micros=130, reserved_micros=120,
                                    accounted_micros=10, inconsistent=False, limit_tokens=256000, reserved_tokens=110,
                                    accounted_tokens=8, soft_warning=True)
    assert detail["estimated_usd"] is None
    assert not repo.reserve_model_attempt(*scope, ModelAdmission.from_settings(settings(129)), request(admission))
    assert repo.reserve_model_attempt(*scope, admission, request(admission))
    assert not repo.reserve_model_attempt(*scope, admission, request(admission))


def test_token_cap_holds_across_restart_and_releases_only_measured_unused_tokens(tmp_path):
    path = tmp_path / "token-budget.db"
    repo = ConversationRepository(path)
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings(1000, limit_tokens=130))
    first = request(admission)
    assert repo.reserve_model_attempt(*scope, admission, first)
    reopened = ConversationRepository(path)
    assert not reopened.reserve_model_attempt(*scope, admission, request(admission))
    reopened.record_model_attempt(*scope, dict(first["attempt"], status="succeeded", http_status=200,
        response_model="example", usage_source="provider", provider_usage={"input":6,"output":2,"totalTokens":8}))
    assert reopened.reserve_model_attempt(*scope, admission, request(admission))
    assert not reopened.reserve_model_attempt(*scope, admission, request(admission))


def test_compaction_sections_share_the_original_token_cap_after_restart(tmp_path):
    path = tmp_path / "compaction-budget.db"
    repo = ConversationRepository(path)
    origin = start(repo)
    original = ModelAdmission.from_settings(settings(10_000_000, limit_tokens=1_500_000))
    large = dict(context_window=1_000_000, max_output=8_192)
    assert repo.reserve_model_attempt(*origin, original, request(original, **large))
    repo.finish_turn(origin[-1], "completed", result={"session_id": "session", "context_source_entry_id": "reply"})

    reopened = ConversationRepository(path)
    request_id = str(uuid4())
    scope = dict(zip(("workspace_id", "member_id", "conversation_id"), origin[:3]))
    compaction, created = reopened.begin_context_compaction(**scope, request_id=request_id, session_id="session",
        before_entry_id="reply", source_entry_id="reply", binding={"requires_reservation": True})
    assert created
    target = (*origin[:3], compaction["turn_id"])
    raised = ModelAdmission.from_settings(settings(10_000_000, limit_tokens=4_000_000))
    denied = reopened.reserve_model_attempt(*target, raised, request(raised, **large), detailed=True)
    assert not denied.allowed and denied.reason == "limit_exceeded"

    section = dict(context_window=250_000, max_output=8_192)
    assert reopened.reserve_model_attempt(*target, raised, request(raised, **section))
    reopened = ConversationRepository(path)
    denied = reopened.reserve_model_attempt(*target, raised, request(raised, **section), detailed=True)
    assert not denied.allowed and denied.reason == "limit_exceeded"
    reopened.finish_context_compaction(**scope, request_id=request_id, outcome="failed", reason="not_allowed")
    new_goal = start(reopened, origin[2])
    assert reopened.reserve_model_attempt(*new_goal, raised, request(raised, **large))
    assert reopened.reserve_model_attempt(*new_goal, raised, request(raised, **large))


def test_current_lower_caps_still_apply_and_successful_reservation_preserves_them(tmp_path):
    repo = ConversationRepository(tmp_path / "lower-budget.db")
    scope = start(repo)
    original = ModelAdmission.from_settings(settings(300, limit_tokens=300))
    assert repo.reserve_model_attempt(*scope, original, request(original))

    low_money = ModelAdmission.from_settings(settings(239, limit_tokens=300))
    low_tokens = ModelAdmission.from_settings(settings(300, limit_tokens=219))
    for lower in (low_money, low_tokens):
        refused = repo.reserve_model_attempt(*scope, lower, request(lower), detailed=True)
        assert not refused.allowed and refused.reason == "limit_exceeded"
    tight = ModelAdmission.from_settings(settings(239, limit_tokens=219))
    assert repo.reserve_model_attempt(*scope, tight, request(tight, context_window=98))

    reopened = ConversationRepository(repo.database_path)
    still_tight = reopened.reserve_model_attempt(*scope, original, request(original, context_window=1, max_output=1), detailed=True)
    assert not still_tight.allowed and still_tight.reason == "limit_exceeded"


def test_legacy_mixed_cap_rows_preserve_each_lowest_limit(tmp_path):
    repo = ConversationRepository(tmp_path / "legacy-levels.db")
    scope = start(repo)
    current = ModelAdmission.from_settings(settings(300, limit_tokens=300))
    first, second = [request(current, context_window=38, max_output=1) for _ in range(2)]
    for event in (first, second):
        assert repo.reserve_model_attempt(*scope, current, event)
    # Recreate rows recorded under distinct limits before the sticky cap.
    with repo._connect() as conn:
        conn.execute("UPDATE assistant_model_reservations SET limit_micros=130 WHERE attempt_id=?", (first["attempt"]["id"],))
        conn.execute("UPDATE assistant_model_reservations SET limit_tokens=130 WHERE attempt_id=?", (second["attempt"]["id"],))
    reopened = ConversationRepository(repo.database_path)
    money_only = request(current, context_window=40, max_output=10)
    rate = {**current.rate.model_dump(), "input_micros_per_million": 500_000}
    cheaper = ModelAdmission.from_settings(settings(300, limit_tokens=300, rates=[rate]))
    tokens_only = request(cheaper, context_window=52, max_output=1)
    for admission, event in ((current, money_only), (cheaper, tokens_only)):
        refused = reopened.reserve_model_attempt(*scope, admission, event, detailed=True)
        assert not refused.allowed and refused.reason == "limit_exceeded"
    assert reopened.reserve_model_attempt(*scope, current, request(current, context_window=48, max_output=1))


@pytest.mark.parametrize("legacy_limit", [None, 0, "unknown"])
def test_incomplete_legacy_token_limit_cannot_be_replaced_with_current_limit(tmp_path, legacy_limit):
    repo = ConversationRepository(tmp_path / "unknown-cap.db")
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings(300, limit_tokens=300))
    first = request(admission)
    assert repo.reserve_model_attempt(*scope, admission, first)
    assert repo.reserve_model_attempt(*scope, admission, request(admission))
    with repo._connect() as conn:
        conn.execute("UPDATE assistant_model_reservations SET limit_tokens=? WHERE attempt_id=?", (legacy_limit, first["attempt"]["id"]))
    reopened = ConversationRepository(repo.database_path)
    denied = reopened.reserve_model_attempt(*scope, admission, request(admission, context_window=38, max_output=1), detailed=True)
    assert not denied.allowed and denied.reason is None


@pytest.mark.parametrize("changes", [
    {"status":"failed", "http_status":429}, {"status":"interrupted"}, {"usage_source":"sdk"},
    {"provider_usage":{"input":2, "output":1}}, {"provider_usage":{"input":2, "output":1, "totalTokens":6}},
    {"response_model":"unapproved-model"},
])
def test_incomplete_or_unknown_receipts_keep_the_hold(tmp_path, changes):
    repo = ConversationRepository(tmp_path / "budget.db")
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings(150))
    event = request(admission)
    assert repo.reserve_model_attempt(*scope, admission, event)
    row = dict(event["attempt"], status="succeeded", usage_source="provider", http_status=200,
               provider_usage={"input":2,"output":1,"totalTokens":3})
    repo.record_model_attempt(*scope, {**row, **changes})
    retry = request(admission)
    retry["attempt"]["retry_of"] = row["id"]
    assert not repo.reserve_model_attempt(*scope, admission, retry)


def test_late_partial_receipt_keeps_known_charge_but_conflicting_totals_restore_hold(tmp_path):
    from app.assistant.model_usage import report_usage
    from app.assistant.projection import public_history_turn
    from app.assistant.trace import project_turn_trace
    from app.production import ProductionRepository
    from app.schemas import AssistantConversationTurnResponse

    db = tmp_path / 'usage.db'
    ProductionRepository(db, tmp_path / 'media')
    repo = ConversationRepository(db)
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings(240))
    event = request(admission)
    assert repo.reserve_model_attempt(*scope, admission, event)
    usage = dict(input=2, output=1, totalTokens=3)
    complete_receipt = dict(event['attempt'], status='succeeded', http_status=200, usage_source='provider',
                            provider_usage=usage, latency_ms=17)
    repo.record_model_attempt(*scope, complete_receipt)
    repo.finish_turn(scope[-1], 'completed', result={
        'model_attempts': [{**complete_receipt, 'status':'unknown', 'provider_usage':None}],
        'usage_status':'known', 'provider_usage':usage,
    })

    def hold():
        turn, = repo.usage_turns('w', 'm', '2000', '2100')
        return json.loads(turn['budgets'])[event['attempt']['id']]

    def receipt():
        turn = ConversationRepository(db).get_turn(scope[-1])
        history = AssistantConversationTurnResponse.model_validate(public_history_turn(turn, str)).model_dump_json()
        assert '_provider_counts' not in history and '_usage_conflict' not in history
        trace = project_turn_trace(turn)
        detail, = report_usage(repo.usage_turns('w', 'm', '2000', '2100'), lambda *_: True,
                               'provider', None, 0, 10)['details']
        row, = trace['model_attempts']
        assert detail['provider_usage'] == row['provider_usage']
        assert detail['usage_status'] == row['usage_status']
        assert not any(key.startswith('_') or key == 'usage_source' for key in row)
        return trace, row

    repo.record_model_attempt(*scope, {**complete_receipt, 'status':'interrupted', 'provider_usage':{'input':2}})
    trace, row = receipt()
    assert (trace['status'], row['status'], row['provider_usage'], row['latency_ms']) == (
        'completed', 'succeeded', usage, 17)
    assert hold()['accounted_micros'] == 4 and not hold()['inconsistent']
    repo.record_model_attempt(*scope, {**complete_receipt, 'provider_usage':dict(input=3, output=1, totalTokens=4)})
    assert hold() == dict(currency='CNY', limit_micros=240, reserved_micros=120, accounted_micros=None,
                          inconsistent=True, limit_tokens=256000, reserved_tokens=110,
                          accounted_tokens=None, soft_warning=False)
    repo.record_model_attempt(*scope, complete_receipt)
    trace, row = receipt()
    assert (trace['status'], row['status'], row['usage_status'], row['provider_usage']) == (
        'completed', 'succeeded', 'unknown', None)
    assert trace['provider_usage'] is None and trace['usage_status'] == 'unknown'
    assert hold()['accounted_micros'] is None and hold()['inconsistent']
    retry = start(repo, scope[2], source_kind='business_event', original_turn_id=scope[-1])
    assert not repo.reserve_model_attempt(*retry, admission, request(admission))


@pytest.mark.parametrize('rounds_to_same_amount', [False, True])
def test_complete_provider_conflict_blocks_even_when_amount_is_equal(tmp_path, rounds_to_same_amount):
    repo = ConversationRepository(tmp_path / 'budget.db')
    scope = start(repo)
    rate, = json.loads(settings().llm_goal_budget)['rates']
    if rounds_to_same_amount:
        rate.update(input_micros_per_million=1, output_micros_per_million=1)
    admission = ModelAdmission.from_settings(settings(240, rates=[rate]))
    event = request(admission)
    assert repo.reserve_model_attempt(*scope, admission, event)
    original = dict(event['attempt'], status='succeeded', http_status=200, usage_source='provider',
                    provider_usage={'input':2, 'output':1, 'totalTokens':3})
    repo.record_model_attempt(*scope, original)
    replacement = ({'input':3, 'output':1, 'totalTokens':4} if rounds_to_same_amount
                   else {'input':1, 'cacheRead':1, 'output':1, 'totalTokens':3})
    repo.record_model_attempt(*scope, {**original, 'provider_usage':replacement})
    assert not repo.reserve_model_attempt(*scope, admission, request(admission))


def test_terminal_failure_and_distinct_retry_keep_independent_receipts(tmp_path):
    from app.assistant.trace import project_turn_trace

    repo = ConversationRepository(tmp_path / 'budget.db')
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings())
    first, second = request(admission)['attempt'], request(admission)['attempt']
    failure = dict(first, status='failed', http_status=429, request_id='rate-limited')
    repo.record_model_attempt(*scope, failure)
    repo.record_model_attempt(*scope, dict(second, status='unknown', retry_of=first['id'],
                                          provider_usage={'input':5}))
    repo.record_model_attempt(*scope, dict(second, status='succeeded', retry_of=first['id'],
                                          http_status=200, provider_usage={'output':2}))
    repo.finish_turn(scope[-1], 'failed', result={'model_attempts': [first, failure]})
    repo.record_model_attempt(*scope, first)

    trace = project_turn_trace(repo.get_turn(scope[-1]))
    failed, retried = trace['model_attempts']
    assert trace['status'] == 'failed'
    assert (failed['status'], failed['http_status'], failed['request_id'], failed['provider_usage']) == (
        'failed', 429, 'rate-limited', None)
    assert (retried['id'], retried['retry_of'], retried['status'], retried['provider_usage']) == (
        second['id'], first['id'], 'succeeded', {'output':2})


def test_late_unpriced_origin_attempt_blocks_later_bounded_continuation(tmp_path):
    db = tmp_path / 'budget.db'
    repo = ConversationRepository(db)
    origin = start(repo)
    unbounded = ModelAdmission.from_settings(replace(settings(), llm_goal_budget=None))
    earlier = request(unbounded)
    assert repo.reserve_model_attempt(*origin, unbounded, earlier)
    repo.finish_turn(origin[-1], 'completed')

    child = start(repo, origin[2], source_kind='business_event', original_turn_id=origin[-1])
    admission = ModelAdmission.from_settings(settings(240))
    assert repo.reserve_model_attempt(*child, admission, request(admission))
    repo.record_model_attempt(*origin, dict(earlier['attempt'], status='interrupted', http_status=200,
                                            usage_source='provider', provider_usage={'input':2}))

    reopened = ConversationRepository(db)
    assert not reopened.reserve_model_attempt(*child, admission, request(admission))


def test_new_cap_cannot_assume_zero_for_an_interrupted_legacy_turn(tmp_path):
    db = tmp_path / 'budget.db'
    repo = ConversationRepository(db)
    origin = start(repo)
    unbounded = ModelAdmission.from_settings(replace(settings(), llm_goal_budget=None))
    assert repo.reserve_model_attempt(*origin, unbounded, request(unbounded))
    assert ConversationRepository(db).fail_interrupted_turns() == 1

    child = start(repo, origin[2], source_kind='business_event', original_turn_id=origin[-1])
    admission = ModelAdmission.from_settings(settings(240))
    assert not repo.reserve_model_attempt(*child, admission, request(admission))
    fresh = start(repo)
    assert repo.reserve_model_attempt(*fresh, admission, request(admission))


@pytest.mark.parametrize(('prior_result', 'can_continue'), [
    ({'provider':'deepseek', 'usage_status':'unknown', 'provider_usage':None, 'model_attempts':[]}, True),
    ({'provider':'deepseek', 'usage_status':'unknown', 'provider_usage':None}, False),
    ({'provider':'deepseek', 'provider_usage':{'totalTokens':7}, 'model_attempts':[]}, False),
])
def test_no_attempt_terminal_receipt_does_not_infer_charge_from_selected_provider(tmp_path, prior_result, can_continue):
    repo = ConversationRepository(tmp_path / 'budget.db')
    origin = start(repo)
    repo.finish_turn(origin[-1], 'completed', result=prior_result)

    child = start(repo, origin[2], source_kind='business_event', original_turn_id=origin[-1])
    admission = ModelAdmission.from_settings(settings())
    assert repo.reserve_model_attempt(*child, admission, request(admission)) is can_continue


def sdk_receipt(**fields):
    from app.assistant.result_projection import read_sdk_result

    payload = dict(type='creation_session_result', protocol=1, owner='pi-coding-agent-sdk', status='settled',
                   answer='fixture', tool_results=[], provider='deepseek', model='example', session_id='fixture',
                   usage_status='unknown', provider_usage=None)
    return read_sdk_result(json.dumps({**payload, **fields}))[1]


@pytest.mark.parametrize('raw_attempts', [None, [{'id':'legacy-request:1', 'http_status':200}]])
def test_unreadable_sdk_attempt_evidence_stays_unknown_at_next_reservation(tmp_path, raw_attempts):
    from app.assistant.trace import MODEL_ATTEMPT_EVIDENCE_MISSING, project_turn_trace

    repo = ConversationRepository(tmp_path / 'budget.db')
    origin = start(repo)
    receipt = sdk_receipt(model_attempts=raw_attempts)
    repo.finish_turn(origin[-1], 'completed', result=receipt)
    saved = repo.get_turn(origin[-1])
    assert 'model_attempts' not in saved['result']
    assert {'type':MODEL_ATTEMPT_EVIDENCE_MISSING} in saved['result']['trace_events']
    assert MODEL_ATTEMPT_EVIDENCE_MISSING not in json.dumps(project_turn_trace(saved))

    child = start(repo, origin[2], source_kind='business_event', original_turn_id=origin[-1])
    admission = ModelAdmission.from_settings(settings(240))
    assert not repo.reserve_model_attempt(*child, admission, request(admission))


@pytest.mark.parametrize('legacy_usage', [None, {'totalTokens':11}])
def test_explicit_zero_followup_does_not_erase_legacy_receipt(tmp_path, legacy_usage):
    from app.assistant.trace import append_runtime_receipt

    status = 'known' if legacy_usage else 'unknown'
    receipt = append_runtime_receipt(sdk_receipt(provider_usage=legacy_usage, usage_status=status),
                                     sdk_receipt(model_attempts=[]))
    repo = ConversationRepository(tmp_path / 'budget.db')
    origin = start(repo)
    repo.finish_turn(origin[-1], 'completed', result=receipt)
    assert repo.get_turn(origin[-1])['result'].get('provider_usage') == legacy_usage
    child = start(repo, origin[2], source_kind='business_event', original_turn_id=origin[-1])
    admission = ModelAdmission.from_settings(settings(240))
    assert not repo.reserve_model_attempt(*child, admission, request(admission))


@pytest.mark.parametrize('previous_part', ['zero', 'legacy', 'malformed'])
def test_paid_receipt_does_not_hide_unmatched_attempt_evidence(tmp_path, previous_part):
    from app.assistant.trace import append_runtime_receipt

    repo = ConversationRepository(tmp_path / 'budget.db')
    origin = start(repo)
    admission = ModelAdmission.from_settings(settings(240))
    event = request(admission)
    assert repo.reserve_model_attempt(*origin, admission, event)
    usage = {'input':2, 'output':1, 'totalTokens':3}
    row = dict(event['attempt'], status='succeeded', http_status=200, usage_source='provider', provider_usage=usage)
    repo.record_model_attempt(*origin, row)
    raw = [row, {'id':'legacy-request:1', 'http_status':200}] if previous_part == 'malformed' else [row]
    paid = sdk_receipt(model_attempts=raw, usage_status='known', provider_usage=usage)
    if previous_part != 'malformed':
        earlier = sdk_receipt(model_attempts=[]) if previous_part == 'zero' else sdk_receipt()
        paid = append_runtime_receipt(earlier, paid)
    repo.finish_turn(origin[-1], 'completed', result=paid)
    saved, = repo.get_turn(origin[-1])['result']['model_attempts']
    assert saved['id'] == row['id'] and saved['provider_usage'] == usage

    child = start(repo, origin[2], source_kind='business_event', original_turn_id=origin[-1])
    assert repo.reserve_model_attempt(*child, admission, request(admission)) is (previous_part == 'zero')


def test_authority_and_goal_are_read_from_original_receipts(tmp_path):
    repo = ConversationRepository(tmp_path / "budget.db")
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings())
    assert repo.reserve_model_attempt(*scope, admission, request(admission))
    repo.finish_turn(scope[-1], "completed")
    assert not repo.reserve_model_attempt(*scope, admission, request(admission))
    adopted = start(repo, scope[2])
    repo.finish_turn(adopted[-1], "completed", result={
        "kind":"creation_task_adopted", "goal_continuation":{"original_turn_id":adopted[-1],
        "creation_adoption":{"turn_id":scope[-1]}}})
    child = start(repo, scope[2], source_kind="business_event", original_turn_id=adopted[-1])
    assert not repo.reserve_model_attempt(*child, admission, request(admission))
    repo.finish_turn(child[-1], "completed")
    new_goal = start(repo, scope[2])
    assert repo.reserve_model_attempt(*new_goal, admission, request(admission))
    unrelated = start(repo, source_kind="business_event", original_turn_id=scope[-1])
    assert not repo.reserve_model_attempt(*unrelated, admission, request(admission))


def test_unpriced_or_unauthorized_model_never_dispatches_under_a_cap(tmp_path):
    repo = ConversationRepository(tmp_path / "budget.db")
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings())
    for policy in (settings(119), settings(rates=[]), replace(settings(), llm_goal_budget="bad"),
                   replace(settings(), llm_base_url="https://other.invalid/v1")):
        assert not repo.reserve_model_attempt(*scope, ModelAdmission.from_settings(policy), request(admission))
    for field in ["context_window", "max_output"]:
        assert not repo.reserve_model_attempt(*scope, admission, request(admission, **{field:None}))
    event = request(admission)
    event["attempt"]["model"] = "other"
    assert not repo.reserve_model_attempt(*scope, admission, event)
    unbounded = ModelAdmission.from_settings(replace(settings(), llm_goal_budget=None))
    assert repo.reserve_model_attempt(*scope, unbounded, request(admission, max_output=None))
    repo.record_model_attempt(*scope, {**request(admission)["attempt"], "status":"unknown"})
    assert not repo.reserve_model_attempt(*scope, admission, request(admission))


def test_reservation_reports_only_reliable_denial_reasons_without_replacing_boolean_default(tmp_path):
    repo = ConversationRepository(tmp_path / 'budget.db')
    scope = start(repo)
    admission = ModelAdmission.from_settings(settings())
    payload = request(admission)

    def detailed(policy, event=payload):
        return repo.reserve_model_attempt(*scope, policy, event, detailed=True)

    no_rate = ModelAdmission.from_settings(settings(rates=[]))
    too_low = ModelAdmission.from_settings(settings(119))
    assert not detailed(no_rate).allowed and detailed(no_rate).reason == 'rate_unavailable'
    assert not detailed(too_low).allowed and detailed(too_low).reason == 'limit_exceeded'
    assert not detailed(None).allowed and detailed(None).reason is None
    unknown_bound = detailed(too_low, {**payload, 'max_output':None})
    assert not unknown_bound.allowed and unknown_bound.reason is None
    assert repo.reserve_model_attempt(*scope, too_low, payload) is False
    assert repo.reserve_model_attempt(*scope, admission, payload) is True
    duplicate = detailed(too_low)
    assert not duplicate.allowed and duplicate.reason is None


def test_alias_ceiling_never_reduces_a_known_context_window(tmp_path):
    repo = ConversationRepository(tmp_path / "budget.db")
    scope = start(repo)
    rate = json.loads(settings().llm_goal_budget)["rates"][0]
    rate["input_token_ceiling"] = 100
    admission = ModelAdmission.from_settings(settings(rates=[rate]))
    # A 120 micro limit covers 100 input and 10 output, not a larger SDK window.
    assert not repo.reserve_model_attempt(*scope, admission, request(admission, context_window=101))
    assert not repo.reserve_model_attempt(*scope, admission, request(admission, context_window=None, max_output=None))
    assert repo.reserve_model_attempt(*scope, admission, request(admission, context_window=None))
    assert not repo.reserve_model_attempt(*scope, admission, request(admission, context_window=1))


def test_every_builtin_default_flagship_reserves_within_default_budget(tmp_path):
    """The default Pi-derived rates must admit every built-in flagship's first
    reservation and never inject a fixed spending limit."""
    from app.assistant.provider_catalog import _DEFAULT_MODEL_FLAGSHIPS, provider_spec

    repo = ConversationRepository(tmp_path / "budget.db")
    for provider, model in _DEFAULT_MODEL_FLAGSHIPS.items():
        admission = ModelAdmission.from_settings(Settings.from_env({
            "LLM_PROVIDER": provider, "LLM_MODEL": model,
            "LLM_BASE_URL": provider_spec(provider).base_url}))
        assert admission.rate, f"{provider} {model} has no default rate"
        scope = start(repo)
        decision = repo.reserve_model_attempt(
            *scope, admission, request(admission, context_window=8_000, max_output=1_400), detailed=True)
        assert decision.allowed is True, f"{provider} {model} first reservation denied: {decision.reason}"

    flagship = ModelAdmission.from_settings(Settings.from_env({
        "LLM_PROVIDER": "openai", "LLM_MODEL": "gpt-6.3-astra",
        "LLM_BASE_URL": provider_spec("openai").base_url}))
    scope = start(repo)
    for size in (1000, 750_000):
        event = request(flagship, context_window=1_000_000, estimated_input=size, max_output=8192)
        assert repo.reserve_model_attempt(*scope, flagship, event)
        assert not repo.reserve_model_attempt(*scope, flagship, event)
    with repo._connect() as conn:
        holds = conn.execute("SELECT reserved_tokens, reserved_micros FROM assistant_model_reservations "
                             "WHERE turn_id=? ORDER BY reserved_tokens", (scope[-1],)).fetchall()
    assert [row["reserved_tokens"] for row in holds] == [9192, 758192]
    assert holds[1]["reserved_micros"] > 5_000_000


def test_unbound_legacy_cloud_entry_points_do_not_spend_from_a_capped_goal():
    from app import main
    from app.llm import LLMConfigurationError, script_generator_from_settings
    from app.subtitle_tracks import subtitle_translation_provider_from_settings
    from app.topics import CreationTaskScriptGenerationError, CreationTaskTopicGenerationError
    configured = replace(settings(), llm_api_key="fixture", llm_api_key_provider="deepseek")
    assert not subtitle_translation_provider_from_settings(configured).ready
    with pytest.raises(LLMConfigurationError, match="费用"):
        script_generator_from_settings(configured).generate(None, 1)
    for factory, error in [(main._creation_task_topic_generator_for, CreationTaskTopicGenerationError),
                           (main._creation_task_script_generator_for, CreationTaskScriptGenerationError)]:
        with pytest.raises(error, match="费用"):
            factory(configured)
    local = replace(configured, llm_base_url="http://127.0.0.1:1234/v1", llm_provider="lmstudio",
                    llm_api_key_provider=None, llm_api_key=None)
    assert subtitle_translation_provider_from_settings(local).ready


def test_adoption_shares_the_home_allowance_and_rechecks_revocation(goal_case):
    case = goal_case
    repo = case.conversations
    origin = ("local", case.actor.member_id, case.chat["id"], case.turn["id"])
    first = ModelAdmission.from_settings(settings())
    assert repo.reserve_model_attempt(*origin, first, request(first, context_window=70))
    complete(case)
    roots = register(case)
    bind(case, roots)
    candidate, = repo.goal_event_candidates()
    goal = repo.get_task_goal(roots[0])
    claim = repo.claim_goal_event(candidate, goal["target_snapshot"], max_rounds=8)
    child = (*origin[:3], claim["turn_id"])
    assert not repo.reserve_model_attempt(*child, first, request(first))
    raised = ModelAdmission.from_settings(settings(360))
    assert not repo.reserve_model_attempt(*child, raised, request(raised))
    small = dict(context_window=18, max_output=1)
    with ThreadPoolExecutor(2) as workers:
        attempts = [workers.submit(repo.reserve_model_attempt, *child, raised, request(raised, **small)) for _ in range(2)]
    assert sorted(attempt.result() for attempt in attempts) == [False, True]
    records = case.repo.task_authorization_records
    authority = records.get_task_authorization("local", case.task.id)
    records.save_task_authorization(replace(authority, revision=authority.revision+1,
        revoked_at=case.authorizations.clock()), expected_revision=authority.revision)
    assert not repo.reserve_model_attempt(*child, raised, request(raised, context_window=8, max_output=1))


def test_unbounded_continuation_still_rechecks_task_revocation_before_dispatch(goal_case):
    case = goal_case
    repo = case.conversations
    complete(case)
    roots = register(case)
    bind(case, roots)
    candidate, = repo.goal_event_candidates()
    goal = repo.get_task_goal(roots[0])
    claim = repo.claim_goal_event(candidate, goal['target_snapshot'], max_rounds=8)
    child = ('local', case.actor.member_id, case.chat['id'], claim['turn_id'])
    unbounded = ModelAdmission.from_settings(replace(settings(), llm_goal_budget=None))
    assert repo.reserve_model_attempt(*child, unbounded, request(unbounded))

    records = case.repo.task_authorization_records
    authority = records.get_task_authorization('local', case.task.id)
    records.save_task_authorization(replace(authority, revision=authority.revision + 1,
        revoked_at=case.authorizations.clock()), expected_revision=authority.revision)
    assert not repo.reserve_model_attempt(*child, unbounded, request(unbounded))
