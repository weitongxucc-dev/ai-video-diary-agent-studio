"""Host-owned limits on a creation goal. Never accept scope or prices from Pi."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from app.assistant.failures import BudgetBlockReason
from app.assistant.model_usage import TOKEN_FIELDS, public_attempts
from app.assistant.trace import MODEL_ATTEMPT_EVIDENCE_MISSING
from app.config import DEFAULT_LLM_BUDGET_WARNING_PERCENT, DEFAULT_LLM_GOAL_TOKENS, default_llm_goal_budget

LEDGER_MAX = (1 << 53) - 1  # Must also round-trip through the Web usage report.
Price = Annotated[int, Field(gt=0, le=LEDGER_MAX)]

# Provider-confirmed canonical response_model aliases that remain billed under
# the requested model's conservative rate ceiling. These are billing facts:
# DeepSeek's HTTP API reports ``deepseek-flash`` as the response model for the
# legacy ``deepseek-chat``/``deepseek-reasoner`` request names. The Pi model
# directory does not expose bill-equivalence aliases, so they stay explicit.
_PROVIDER_RESPONSE_MODEL_ALIASES: dict[tuple[str, str], frozenset[str]] = {
    ("deepseek", "deepseek-chat"): frozenset({"deepseek-flash"}),
    ("deepseek", "deepseek-reasoner"): frozenset({"deepseek-flash"}),
}


def requires_goal(settings):
    return settings.llm_goal_budget is not None and not settings.llm_allows_anonymous_local


UNBOUND_GOAL = "无法核对这次创作的费用上限，已暂停付费步骤。请先核对本次创作的用量和费用设置。"


class Rate(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    provider: str
    model: str
    base_url: str
    # Administrator-supplied ceilings, including any cache read/write premium.
    input_micros_per_million: Price
    output_micros_per_million: Price
    # Only for provider aliases absent from the pinned catalog. This must
    # be the service's contractual maximum, never a prompt length estimate.
    input_token_ceiling: Price | None = None


class CatalogRates(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    rates: list[Rate]


class GoalBudget(CatalogRates):
    limit_micros: int = Field(ge=0, le=LEDGER_MAX)
    limit_tokens: Price = DEFAULT_LLM_GOAL_TOKENS


_POLICY = TypeAdapter(GoalBudget | CatalogRates)


def _cost(count, rate):
    # Round each class up separately, never round through a binary float.
    return (count * rate + 999_999) // 1_000_000


def _goal(conn, scope, *, require_running=True):
    """Link only persisted, owned receipts. A child may itself be an adopted goal."""
    workspace, member, conversation, turn = scope
    seen = set()
    while turn and turn not in seen:
        row = conn.execute("""
            SELECT t.status,t.result_json,r.scope_kind,r.scope_id,r.request_context_json,
                   c.scope_kind AS conversation_scope_kind,c.scope_id AS conversation_scope_id
            FROM assistant_conversation_turns t
            JOIN assistant_conversations c ON c.id=t.conversation_id
            JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.conversation_id=c.id
            WHERE c.workspace_id=? AND c.member_id=? AND c.id=? AND t.id=?
              AND r.workspace_id=c.workspace_id AND r.member_id=c.member_id AND r.outcome='consumed'
        """, (workspace, member, conversation, turn)).fetchone()
        if row is None or (require_running and not seen and row["status"] != "running") or row["status"] == "stopped":
            return None
        if not seen:
            task = row["scope_id"] if row["scope_kind"] == "task" else None
        seen.add(turn)
        context = json.loads(row["request_context_json"])
        if context.get("kind") == "context_compaction":
            if (len(seen) != 1 or not require_running
                    or (row["scope_kind"], row["scope_id"]) != (row["conversation_scope_kind"], row["conversation_scope_id"])):
                return None
            turn = context.get("source_turn_id")
            continue
        if context.get("source_kind") == "business_event":
            turn = context.get("original_turn_id")
            continue
        result = json.loads(row["result_json"] or "{}")
        if result.get("kind") == "creation_task_adopted":
            goal = result.get("goal_continuation") or {}
            if goal.get("original_turn_id") != turn:
                return None
            turn = (goal.get("creation_adoption") or {}).get("turn_id")
            continue
        return turn, task
    return None


def _prior_unpriced_usage(conn, conversation, root):
    # An older attempt can arrive after this goal's first priced reservation.
    # Reconcile each owned attempt with its hold, including adopted siblings.
    return conn.execute("""
        WITH RECURSIVE linked(id) AS (
          SELECT ?
          UNION
          SELECT t.id FROM linked l
          JOIN assistant_conversation_turns t ON t.conversation_id=?
          JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id
            AND r.conversation_id=t.conversation_id AND r.outcome='consumed'
          WHERE (json_extract(r.request_context_json,'$.source_kind')='business_event'
                   AND json_extract(r.request_context_json,'$.original_turn_id')=l.id)
             OR (json_extract(r.request_context_json,'$.kind')='context_compaction'
                   AND json_extract(r.request_context_json,'$.source_turn_id')=l.id)
             OR (json_extract(t.result_json,'$.kind')='creation_task_adopted'
                   AND json_extract(t.result_json,'$.goal_continuation.creation_adoption.turn_id')=l.id)
        )
        SELECT 1 FROM linked JOIN assistant_conversation_turns t USING(id)
        WHERE EXISTS (
            SELECT 1 FROM json_each(t.result_json,'$.trace_events') e
            WHERE CASE WHEN e.type='object' THEN json_extract(e.value,'$.type') END=?
        ) OR EXISTS (
            SELECT 1 FROM json_each(t.result_json,'$.model_attempts') a
            WHERE NOT EXISTS (
                SELECT 1 FROM assistant_model_reservations b
                WHERE b.attempt_id=CASE WHEN a.type='object' THEN json_extract(a.value,'$.id') END
                    AND b.turn_id=t.id AND b.goal_id=?
            )
        ) OR (COALESCE(json_array_length(t.result_json,'$.model_attempts'), 0)=0 AND (
            json_extract(t.result_json,'$.provider_usage') IS NOT NULL
            OR (COALESCE(json_type(t.result_json,'$.model_attempts'), '')<>'array'
                AND COALESCE(json_extract(t.result_json,'$.provider'), json_extract(t.result_json,'$.response.provider'))
                    NOT IN ('local','ollama','lmstudio'))
            OR (json_extract(t.result_json,'$.reason') IN ('api_restarted','api_shutdown','goal_runner_interrupted')
                AND NOT EXISTS (SELECT 1 FROM assistant_model_reservations b WHERE b.turn_id=t.id AND b.goal_id=?))
        ))
        LIMIT 1
    """, (root, conversation, MODEL_ATTEMPT_EVIDENCE_MISSING, root, root)).fetchone() is not None


@dataclass(frozen=True)
class ModelReservationDecision:
    allowed: bool
    reason: BudgetBlockReason | None = None

    def __bool__(self) -> bool:
        raise TypeError("Use the explicit model reservation decision's allowed field")


def model_connection_identity(provider, endpoint, origin):
    connection = hashlib.sha256(endpoint.encode()).hexdigest()[:20]
    return f"{origin}:{provider}:{connection}" if origin else connection


@dataclass(frozen=True)
class ModelAdmission:
    provider: str
    model: str
    connection: str
    policy: CatalogRates | None
    rate: Rate | None

    @classmethod
    def from_settings(cls, settings):
        provider = settings.effective_llm_provider
        model = settings.effective_llm_model.strip()
        endpoint = settings.effective_llm_base_url
        connection = model_connection_identity(provider, endpoint, settings.llm_connection_origin)
        policy = rate = None
        if settings.llm_goal_budget is not None:
            try:
                policy = _POLICY.validate_json(settings.llm_goal_budget)
                # Only the exact shipped price directory can omit a cap.
                if not isinstance(policy, GoalBudget) and settings.llm_goal_budget != default_llm_goal_budget():
                    return None
            except ValidationError:
                # A malformed hard limit must not silently turn into unlimited use.
                return None
            matches = [r for r in policy.rates if (r.provider, r.model, r.base_url.rstrip("/"))
                       == (provider, model, endpoint)]
            if len(matches) == 1:
                rate = matches[0]
        return cls(provider, model, connection, policy, rate)

    def reserve(self, conn, scope, event) -> ModelReservationDecision:
        denied = ModelReservationDecision(False)
        goal = _goal(conn, scope)
        if not goal:
            return denied
        root, task = goal
        workspace, _, conversation, turn = scope
        if task and conn.execute("""
            SELECT 1 FROM task_authorizations WHERE workspace_id=? AND task_id=? AND
              (revoked_at IS NOT NULL OR (expires_at IS NOT NULL AND
                   COALESCE(julianday(expires_at),0)<=julianday('now')))
        """, (workspace, task)).fetchone():
            return denied
        prior = conn.execute("""
            SELECT currency, SUM(CASE WHEN inconsistent=0 THEN COALESCE(accounted_micros, reserved_micros) END) AS used,
                   SUM(COALESCE(accounted_tokens, reserved_tokens)) AS tokens_used,
                   COUNT(*) - COUNT(reserved_tokens) AS unknown_tokens,
                   MIN(limit_micros) AS money_cap, MIN(limit_tokens) AS token_cap,
                   COUNT(*) != COUNT(CASE WHEN typeof(limit_micros)='integer' AND limit_micros BETWEEN 0 AND ?
                                            AND typeof(limit_tokens)='integer' AND limit_tokens BETWEEN 1 AND ?
                                          THEN 1 END) AS unknown_limits,
                   MAX(inconsistent) AS blocked FROM assistant_model_reservations
            WHERE goal_id=? GROUP BY currency
        """, (LEDGER_MAX, LEDGER_MAX, root)).fetchall()
        if not self.policy:
            # Removing local configuration must not erase a previously sealed cap.
            return ModelReservationDecision(not prior)
        if len(prior) > 1 or _prior_unpriced_usage(conn, conversation, root):
            return denied
        used = 0
        tokens_used = 0
        # The existing ledger has non-null integer columns. Its largest
        # representable value is neutral when taking min with sealed caps.
        money_cap = self.policy.limit_micros if isinstance(self.policy, GoalBudget) else LEDGER_MAX
        token_cap = self.policy.limit_tokens if isinstance(self.policy, GoalBudget) else LEDGER_MAX
        if prior:
            ledger = prior[0]
            if (ledger["currency"] != self.policy.currency or ledger["blocked"]
                    or ledger["unknown_tokens"] or ledger["unknown_limits"]):
                return denied
            used = ledger["used"]
            tokens_used = ledger["tokens_used"]
            # Older reservations can contain several policy levels for this goal.
            money_cap = min(money_cap, ledger["money_cap"])
            token_cap = min(token_cap, ledger["token_cap"])
        attempts = public_attempts([event.get("attempt")])
        if not attempts:
            return denied
        attempt = attempts[0]
        if (attempt["provider"], attempt["model"], attempt["connection"]) != (
                self.provider, self.model, self.connection):
            return denied
        if conn.execute("SELECT 1 FROM assistant_model_reservations WHERE attempt_id=?", (attempt["id"],)).fetchone():
            return denied
        if not self.rate:
            return ModelReservationDecision(False, "rate_unavailable")
        window, output = event.get("context_window"), event.get("max_output")
        if window is None:
            window = self.rate.input_token_ceiling
        if any(type(v) is not int or not 0 < v <= LEDGER_MAX for v in (window, output)):
            return denied
        # Older non-Pi callers (semantic trim) already send their payload
        # estimate in context_window. A missing/invalid new estimate fails closed.
        inputs = event.get("estimated_input", max(window, self.rate.input_token_ceiling or 0))
        if type(inputs) is not int or not 0 < inputs <= LEDGER_MAX:
            return denied
        # Reserve the actual transmitted output allowance, including reasoning.
        # A lower guessed buffer could overspend an explicit administrator cap.
        rate_in, rate_out = self.rate.input_micros_per_million, self.rate.output_micros_per_million
        ceiling = _cost(inputs, rate_in) + _cost(output, rate_out)
        token_ceiling = inputs + output
        if used + ceiling > money_cap or tokens_used + token_ceiling > token_cap:
            return ModelReservationDecision(False, "limit_exceeded")
        soft_warning = (100 * (used + ceiling) >= DEFAULT_LLM_BUDGET_WARNING_PERCENT * money_cap
                        or 100 * (tokens_used + token_ceiling) >= DEFAULT_LLM_BUDGET_WARNING_PERCENT * token_cap)
        # The unique attempt grants at most one transport, including across restarts.
        accepted = conn.execute("""
            INSERT INTO assistant_model_reservations
                (attempt_id,goal_id,turn_id,currency,limit_micros,reserved_micros,
                 rate_in,rate_out,provider,model,connection,reserved_tokens,limit_tokens,soft_warning)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(attempt_id) DO NOTHING
        """, (attempt["id"], root, turn, self.policy.currency, money_cap,
              ceiling, rate_in, rate_out, self.provider, self.model, self.connection,
              token_ceiling, token_cap, int(soft_warning))).rowcount == 1
        return ModelReservationDecision(accepted)


def settle_attempt(conn, turn, attempt, source, *, previous=None):
    """Only authoritative, complete counters can reduce a hold. This is not a bill."""
    if (source != "provider" or attempt["status"] != "succeeded"
            or not 200 <= (attempt["http_status"] or 0) < 300):
        return
    row = conn.execute("""SELECT * FROM assistant_model_reservations
        WHERE attempt_id=? AND turn_id=?""", (attempt["id"], turn)).fetchone()
    if not row or row["inconsistent"]:
        return
    usage = attempt["provider_usage"] or {}
    if not {"input", "output", "totalTokens"} <= usage.keys():
        return
    inputs = usage["input"] + usage.get("cacheRead", 0) + usage.get("cacheWrite", 0)
    if inputs + usage["output"] != usage["totalTokens"]:
        return
    cost = _cost(inputs, row["rate_in"]) + _cost(usage["output"], row["rate_out"])
    earlier_usage = previous['provider_usage'] if previous and previous.get('_provider_counts') else None
    contradictory_usage = earlier_usage is not None and any(
        earlier_usage.get(key, 0) != usage.get(key, 0) for key in TOKEN_FIELDS)
    allowed_response_models = (None, row["model"], *_PROVIDER_RESPONSE_MODEL_ALIASES.get((row["provider"], row["model"]), ()))
    if (any(attempt[k] != row[k] for k in ("provider", "model", "connection"))
            or attempt["response_model"] not in allowed_response_models or cost > row["reserved_micros"]
            or row["accounted_micros"] not in (None, cost) or contradictory_usage
            or row["reserved_tokens"] is not None and usage["totalTokens"] > row["reserved_tokens"]
            or row["accounted_tokens"] not in (None, usage["totalTokens"])):
        # Inconsistent observations require reconciliation before further paid work.
        conn.execute("UPDATE assistant_model_reservations SET inconsistent=1, accounted_micros=NULL, accounted_tokens=NULL WHERE attempt_id=?",
                     (attempt["id"],))
        return
    conn.execute("""UPDATE assistant_model_reservations SET accounted_micros=?, accounted_tokens=?
        WHERE attempt_id=? AND accounted_micros IS NULL""", (cost, usage["totalTokens"], attempt["id"]))
