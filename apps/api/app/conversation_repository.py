from __future__ import annotations



import json
import hashlib
import sqlite3
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime, timezone
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5
from app.assistant.inputs import active_input, latest_consumed_input
from app.assistant.goal_inputs import input_goal_authorization


GOAL_TERMINAL_STATUSES = {"invalidated", "no_progress", "limit_reached",
                          "production_completed", "production_failed", "output_checked", "edit_saved"}
_EXPLICIT_RENDER_WAIT = "await_explicit_render_after_device_refusal"


# Compaction occupies a running turn for admission and billing, but is not a chat message.
_CHAT_TURN = "json_extract(t.result_json, '$.kind') IS NOT 'context_compaction'"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class ConversationTurnAlreadyRunning(RuntimeError):
    pass


class ConversationDraftVersionConflict(RuntimeError):
    def __init__(self, current: dict) -> None:
        self.current = current
        super().__init__("对话草稿已在其他位置更新，请重新读取后再编辑。")


class ConversationReferenceVersionConflict(RuntimeError):
    pass


class ConversationTurnRequestConflict(RuntimeError):
    pass


class ConversationTurnObjectRefsUnverifiable(ConversationTurnRequestConflict):
    """The receipt cannot establish the submitted object list."""


class ConversationRepository:
    """Persist app conversations and turns in the existing application SQLite DB."""

    def __init__(self, database_path: str | Path, *, initialize: bool = True, task_goal_input_authorized=None) -> None:
        self.database_path = Path(database_path).expanduser()
        self._goal_candidate_cursor = None
        self.task_goal_input_authorized=task_goal_input_authorized
        if initialize:
            self.initialize()

    @staticmethod
    def _validate_draft_request(client_request_id: str, expected_draft_version: int) -> None:
        if not client_request_id or len(client_request_id) > 128:
            raise ValueError("client_request_id must contain 1..128 characters")
        if expected_draft_version < 0:
            raise ValueError("expected_draft_version must be non-negative")

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS assistant_conversations (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    scope_kind TEXT NOT NULL CHECK(scope_kind IN ('home','material','task')),
                    scope_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    draft_text TEXT NOT NULL DEFAULT '',
                    draft_version INTEGER NOT NULL DEFAULT 0,
                    draft_write_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_assistant_conversations_scope
                    ON assistant_conversations(workspace_id, member_id, scope_kind, scope_id, updated_at DESC);
                CREATE TABLE IF NOT EXISTS assistant_conversation_current (
                    workspace_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    scope_kind TEXT NOT NULL CHECK(scope_kind IN ('home','material','task')),
                    scope_id TEXT NOT NULL,
                    conversation_id TEXT NOT NULL REFERENCES assistant_conversations(id) ON DELETE CASCADE,
                    selected_at TEXT NOT NULL,
                    PRIMARY KEY(workspace_id, member_id, scope_kind, scope_id)
                );
                CREATE TABLE IF NOT EXISTS assistant_conversation_turns (
                    id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES assistant_conversations(id) ON DELETE CASCADE,
                    sequence INTEGER NOT NULL,
                    user_message TEXT NOT NULL,
                    assistant_text TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL CHECK(status IN ('running','completed','failed','stopped')),
                    events_json TEXT NOT NULL DEFAULT '[]',
                    result_json TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(conversation_id, sequence)
                );
                CREATE INDEX IF NOT EXISTS idx_assistant_turns_conversation
                    ON assistant_conversation_turns(conversation_id, sequence ASC);
                CREATE INDEX IF NOT EXISTS idx_assistant_active_goals_created
                    ON assistant_conversation_turns(created_at, id)
                    WHERE json_extract(result_json,'$.goal_continuation.status') IN
                        ('running','waiting_result','waiting_adoption','waiting_identity','waiting_unknown');
                CREATE TABLE IF NOT EXISTS assistant_model_reservations (
                    attempt_id TEXT PRIMARY KEY,
                    goal_id TEXT NOT NULL REFERENCES assistant_conversation_turns(id) ON DELETE CASCADE,
                    turn_id TEXT NOT NULL REFERENCES assistant_conversation_turns(id) ON DELETE CASCADE,
                    currency TEXT NOT NULL,
                    limit_micros INTEGER NOT NULL,
                    reserved_micros INTEGER NOT NULL,
                    accounted_micros INTEGER,
                    reserved_tokens INTEGER,
                    accounted_tokens INTEGER,
                    limit_tokens INTEGER,
                    soft_warning INTEGER NOT NULL DEFAULT 0,
                    rate_in INTEGER NOT NULL,
                    rate_out INTEGER NOT NULL,
                    provider TEXT NOT NULL,
                    model TEXT NOT NULL,
                    connection TEXT NOT NULL,
                    inconsistent INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_assistant_reservations_turn
                    ON assistant_model_reservations(turn_id);
                CREATE INDEX IF NOT EXISTS idx_assistant_reservations_goal
                    ON assistant_model_reservations(goal_id);
                CREATE TABLE IF NOT EXISTS assistant_conversation_request_receipts (
                    client_request_id TEXT PRIMARY KEY,
                    conversation_id TEXT NOT NULL REFERENCES assistant_conversations(id) ON DELETE CASCADE,
                    workspace_id TEXT NOT NULL,
                    member_id TEXT NOT NULL,
                    scope_kind TEXT NOT NULL CHECK(scope_kind IN ('home','material','task')),
                    scope_id TEXT NOT NULL,
                    user_message TEXT NOT NULL,
                    expected_draft_version INTEGER NOT NULL,
                    request_context_json TEXT NOT NULL DEFAULT '{}',
                    outcome TEXT NOT NULL CHECK(outcome IN ('consumed','recovered')),
                    turn_id TEXT UNIQUE REFERENCES assistant_conversation_turns(id) ON DELETE CASCADE,
                    created_at TEXT NOT NULL,
                    CHECK((outcome='consumed' AND turn_id IS NOT NULL) OR (outcome='recovered' AND turn_id IS NULL))
                );
            """)
            conversation_columns = {row["name"] for row in conn.execute("PRAGMA table_info(assistant_conversations)")}
            if "draft_version" not in conversation_columns:
                conn.execute("ALTER TABLE assistant_conversations ADD COLUMN draft_version INTEGER NOT NULL DEFAULT 0")
            if "draft_write_id" not in conversation_columns:
                conn.execute("ALTER TABLE assistant_conversations ADD COLUMN draft_write_id TEXT")
            if "selected_reference_json" not in conversation_columns:
                conn.execute("ALTER TABLE assistant_conversations ADD COLUMN selected_reference_json TEXT")
            if "reference_version" not in conversation_columns:
                conn.execute("ALTER TABLE assistant_conversations ADD COLUMN reference_version INTEGER NOT NULL DEFAULT 0")
            receipt_columns = {row["name"] for row in conn.execute("PRAGMA table_info(assistant_conversation_request_receipts)")}
            if "request_context_json" not in receipt_columns:
                conn.execute("ALTER TABLE assistant_conversation_request_receipts ADD COLUMN request_context_json TEXT NOT NULL DEFAULT '{}'")
            reservation_columns = {row["name"] for row in conn.execute("PRAGMA table_info(assistant_model_reservations)")}
            for column in ("reserved_tokens", "accounted_tokens", "limit_tokens"):
                if column not in reservation_columns:
                    conn.execute(f"ALTER TABLE assistant_model_reservations ADD COLUMN {column} INTEGER")
            if "soft_warning" not in reservation_columns:
                conn.execute("ALTER TABLE assistant_model_reservations ADD COLUMN soft_warning INTEGER NOT NULL DEFAULT 0")

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @staticmethod
    def _conversation(row: sqlite3.Row) -> dict:
        value = dict(row)
        reference_json = value.pop("selected_reference_json", None)
        value["selected_reference"] = json.loads(reference_json) if reference_json else None
        return value

    def create(self, workspace_id: str, member_id: str, scope_kind: str, scope_id: str,
               title: str = "新对话") -> dict:
        with self._connect() as conn:
            return self._insert_current(conn, workspace_id, member_id, scope_kind, scope_id, title)

    def create_home_from(self, workspace_id: str, member_id: str, conversation_id: str,
                         last_turn_id: str) -> dict | None:
        """Switch only the exact idle home history seen by the paired member."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = self.get_current(workspace_id, member_id, "home", "home", connection=conn)
            if (not current or current["id"] != conversation_id or current["draft_text"]
                    or current["selected_reference"] is not None):
                return None
            last = conn.execute(
                f"SELECT id FROM assistant_conversation_turns t WHERE conversation_id=? AND {_CHAT_TURN} "
                "ORDER BY sequence DESC LIMIT 1",
                (conversation_id,),
            ).fetchone()
            if not last or last["id"] != last_turn_id:
                return None
            # An accepted follow-up can still be pending after the model turn ends.
            if conn.execute(
                "SELECT 1 FROM assistant_conversation_turns t WHERE t.conversation_id=? AND "
                "(t.status='running' OR EXISTS (SELECT 1 FROM json_each(t.events_json) e "
                "WHERE json_extract(e.value,'$.type')='assistant_input' "
                "AND json_extract(e.value,'$.status')='accepted')) LIMIT 1", (conversation_id,),
            ).fetchone():
                return None
            return self._insert_current(conn, workspace_id, member_id, "home", "home")

    def _insert_current(self, conn, workspace_id, member_id, scope_kind, scope_id, title="新对话"):
        conversation_id = str(uuid4())
        now = _now()
        conn.execute(
            "INSERT INTO assistant_conversations "
            "(id,workspace_id,member_id,scope_kind,scope_id,title,draft_text,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?, '',?,?)",
            (conversation_id, workspace_id, member_id, scope_kind, scope_id, title, now, now),
        )
        row = conn.execute("SELECT * FROM assistant_conversations WHERE id=?", (conversation_id,)).fetchone()
        conn.execute(
            "INSERT INTO assistant_conversation_current "
            "(workspace_id,member_id,scope_kind,scope_id,conversation_id,selected_at) VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(workspace_id,member_id,scope_kind,scope_id) DO UPDATE SET "
            "conversation_id=excluded.conversation_id,selected_at=excluded.selected_at",
            (workspace_id, member_id, scope_kind, scope_id, conversation_id, now),
        )
        assert row is not None
        return self._conversation(row)

    def current_or_create(self, workspace_id: str, member_id: str, scope_kind: str, scope_id: str,
                          *, connection: sqlite3.Connection | None = None) -> dict:
        if connection is not None:
            self._require_action_transaction(connection)
        with self._connect() if connection is None else nullcontext(connection) as conn:
            if connection is None:
                conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT c.* FROM assistant_conversation_current current "
                "JOIN assistant_conversations c ON c.id=current.conversation_id "
                "WHERE current.workspace_id=? AND current.member_id=? "
                "AND current.scope_kind=? AND current.scope_id=? "
                "AND c.workspace_id=current.workspace_id AND c.member_id=current.member_id "
                "AND c.scope_kind=current.scope_kind AND c.scope_id=current.scope_id",
                (workspace_id, member_id, scope_kind, scope_id),
            ).fetchone()
            if row is not None:
                return self._conversation(row)
            row = conn.execute(
                "SELECT * FROM assistant_conversations WHERE workspace_id=? AND member_id=? "
                "AND scope_kind=? AND scope_id=? ORDER BY updated_at DESC, created_at DESC LIMIT 1",
                (workspace_id, member_id, scope_kind, scope_id),
            ).fetchone()
            if row is not None:
                now = _now()
                conn.execute(
                    "INSERT INTO assistant_conversation_current "
                    "(workspace_id,member_id,scope_kind,scope_id,conversation_id,selected_at) VALUES(?,?,?,?,?,?) "
                    "ON CONFLICT(workspace_id,member_id,scope_kind,scope_id) DO UPDATE SET "
                    "conversation_id=excluded.conversation_id,selected_at=excluded.selected_at",
                    (workspace_id, member_id, scope_kind, scope_id, row["id"], now),
                )
                return self._conversation(row)
            return self._insert_current(conn, workspace_id, member_id, scope_kind, scope_id)

    def begin_context_compaction(self, *, workspace_id, member_id, conversation_id, request_id,
                                 session_id, before_entry_id, source_entry_id, binding):
        from app.assistant.context_compaction_repository import begin_context_compaction
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return begin_context_compaction(
                conn, workspace_id=workspace_id, member_id=member_id, conversation_id=conversation_id,
                request_id=request_id, session_id=session_id, before_entry_id=before_entry_id,
                source_entry_id=source_entry_id, binding=binding,
            )

    def read_context_compaction(self, *, workspace_id, member_id, conversation_id, request_id=None,
                                session_id=None, source_entry_id=None):
        from app.assistant.context_compaction_repository import read_context_compaction
        with self._connect() as conn:
            return read_context_compaction(conn, workspace_id=workspace_id, member_id=member_id,
                                           conversation_id=conversation_id, request_id=request_id,
                                           session_id=session_id, source_entry_id=source_entry_id)

    def finish_context_compaction(self, *, workspace_id, member_id, conversation_id, request_id,
                                  outcome, compaction_entry_id=None, reason=None):
        from app.assistant.context_compaction_repository import finish_context_compaction
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return finish_context_compaction(
                conn, workspace_id=workspace_id, member_id=member_id, conversation_id=conversation_id,
                request_id=request_id, outcome=outcome, compaction_entry_id=compaction_entry_id, reason=reason,
            )

    def reserve_model_attempt(self, workspace_id, member_id, conversation_id, turn_id, admission, event, *, detailed=False):
        # The transport cannot start until this transaction durably commits.
        if admission is None:
            if detailed:
                from app.assistant.model_budget import ModelReservationDecision
                return ModelReservationDecision(False)
            return False
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            decision = admission.reserve(conn, (workspace_id, member_id, conversation_id, turn_id), event)
        return decision if detailed else decision.allowed

    def record_model_attempt(self, workspace_id, member_id, conversation_id, turn_id, receipt):
        from app.assistant.model_budget import settle_attempt
        from app.assistant.model_usage import public_attempts
        incoming = public_attempts([receipt], keep_evidence=True)
        if not incoming:
            return
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("""SELECT t.result_json FROM assistant_conversation_turns t
                JOIN assistant_conversations c ON c.id=t.conversation_id
                WHERE c.id=? AND c.workspace_id=? AND c.member_id=? AND t.id=?""",
                (conversation_id, workspace_id, member_id, turn_id)).fetchone()
            if row is None:
                return
            result = json.loads(row['result_json'] or '{}')
            saved = result.get('model_attempts') or []
            previous = next((attempt for attempt in saved if attempt['id'] == incoming[0]['id']), None)
            settle_attempt(conn, turn_id, incoming[0], receipt.get("usage_source"), previous=previous)
            attempts = public_attempts([*saved, *incoming], keep_evidence=True)
            result['model_attempts'] = attempts
            if any(attempt.get('_usage_conflict') for attempt in attempts):
                result.update(provider_usage=None, usage_status='unknown', usage_details=None)
            conn.execute("UPDATE assistant_conversation_turns SET result_json=? WHERE id=?",
                         (json.dumps(result, ensure_ascii=False), turn_id))

    def usage_turns(self, workspace_id, member_id, start=None, end=None, include_without_usage=False, *, conversation_id=None):
        """Read a reporting period or one conversation's lifetime in a single snapshot."""
        from app.assistant.model_budget import LEDGER_MAX

        if conversation_id is not None:
            predicate, params = 'c.id=?', (conversation_id,)
        elif start is not None and end is not None:
            predicate, params = 't.created_at>=? AND t.created_at<?', (start, end)
        else:
            raise ValueError('A date range or a conversation is required')
        with self._connect() as conn:
            # Read the turn and any independently committed job locator in one snapshot.
            conn.execute("BEGIN")
            rows = conn.execute("""
                SELECT c.id conversation_id, c.scope_kind, c.scope_id, t.id turn_id,
                       t.sequence, t.created_at, json_extract(t.result_json,'$.provider') provider,
                       json_extract(t.result_json,'$.model') model, json_extract(t.result_json,'$.usage_status') usage_status,
                       json_extract(t.result_json,'$.provider_usage') provider_usage,
                       json_extract(t.result_json,'$.model_attempts') attempts,
                       (SELECT json_group_object(b.attempt_id,json_object(
                           'currency',b.currency,'limit_micros',b.limit_micros,
                           'reserved_micros',b.reserved_micros,'accounted_micros',b.accounted_micros,
                           'limit_tokens',b.limit_tokens,'reserved_tokens',b.reserved_tokens,'accounted_tokens',b.accounted_tokens,
                           'soft_warning',json(CASE WHEN b.soft_warning THEN 'true' ELSE 'false' END),
                           'inconsistent',json(CASE WHEN b.inconsistent THEN 'true' ELSE 'false' END)))
                        FROM assistant_model_reservations b WHERE b.turn_id=t.id
                          AND (b.limit_micros<>? OR b.limit_tokens<>?)) budgets,
                       t.status turn_status,
                       (c.scope_kind='task' AND t.status='completed'
                         AND json_extract(t.result_json,'$.kind')='task_turn'
                         AND json_type(t.result_json,'$.reply_only')='true') reply_only,
                       (c.scope_kind='task'
                         AND json_extract(t.result_json,'$.goal_continuation.workspace_id')=c.workspace_id
                         AND json_extract(t.result_json,'$.goal_continuation.task_id')=c.scope_id
                         AND json_extract(t.result_json,'$.goal_continuation.conversation_id')=c.id
                         AND json_type(t.result_json,'$.goal_continuation.production_result.job_id')='text') bound_production,
                       json_extract(t.result_json,'$.goal_continuation.waiting_reason') waiting_reason,
                       json_extract(t.result_json,'$.goal_continuation.production_result.status') production_status,
                       json_extract(t.result_json,'$.goal_continuation.production_result.video_ready') video_ready,
                       json_type(t.result_json,'$.goal_continuation.completed_output_checkpoint') checkpoint_type,
                       -- Require the binding written with initial job admission, then match
                       -- the same unit and permit in both execution and scheduler receipts.
                       CASE WHEN c.scope_kind='task' AND t.user_message<>''
                         AND NOT EXISTS(SELECT 1 FROM json_each(t.events_json) input
                           WHERE json_extract(input.value,'$.type')='assistant_input'
                             AND json_extract(input.value,'$.status') IN ('consumed','completed','interrupted'))
                       THEN (
                           -- Both renderers commit this outer checkpoint. A later render of
                           -- the same job must not stand in for its original delivery.
                           SELECT json_object('job_id',j.id,'version',(
                             SELECT v.sequence FROM task_events delivered
                             JOIN device_work_requests final ON final.id=json_extract(delivered.payload_json,'$.request_id')
                               AND final.workspace_id=j.workspace_id AND final.member_id=c.member_id
                               AND final.owner_type='creation_job' AND final.owner_id=j.id AND final.input_digest=j.input_digest
                               AND final.unit_key=json_extract(delivered.payload_json,'$.unit_key') AND final.state='done'
                             JOIN timeline_versions v ON v.workspace_id=j.workspace_id AND v.task_id=j.task_id
                               AND v.candidate_id IS NULL AND v.created_by_operation_id IS NULL
                               AND v.id=substr(json_extract(delivered.payload_json,'$.output'),1,
                                   instr(json_extract(delivered.payload_json,'$.output'),':')-1)
                             WHERE delivered.id='event_'||j.id||'_render_succeeded'
                               AND delivered.workspace_id=j.workspace_id AND delivered.task_id=j.task_id
                               AND delivered.job_id=j.id AND delivered.event_type='creation_execution_stage'
                               AND delivered.rowid>stage.rowid
                               AND json_extract(delivered.payload_json,'$.stage')='render'
                               AND json_extract(delivered.payload_json,'$.status')='completed'
                               AND json_extract(delivered.payload_json,'$.output')=v.id||':'||json_extract(v.snapshot_json,'$.output_refs[0]')
                               AND ((json_extract(v.snapshot_json,'$.audio_delivery.job_id')=j.id
                                   AND json_extract(v.snapshot_json,'$.audio_delivery.origin_timeline_version_id')=v.id
                                   AND json_extract(v.snapshot_json,'$.audio_delivery.request_id')=final.id
                                   AND json_extract(v.snapshot_json,'$.audio_delivery.render_generation_id') IS NULL)
                                 OR (json_extract(v.snapshot_json,'$.audio_delivery') IS NULL
                                   AND json_extract(v.snapshot_json,'$.creation_render_request_id')=final.id
                                   AND json_extract(v.snapshot_json,'$.render_input_timeline_version_id') IS v.parent_version_id))
                               AND NOT EXISTS(SELECT 1 FROM task_events rerender
                                 WHERE rerender.workspace_id=j.workspace_id AND rerender.task_id=j.task_id
                                   AND rerender.job_id=j.id AND rerender.rowid<delivered.rowid
                                   AND (rerender.event_type='creation_render_generation'
                                     OR rerender.event_type='creation_execution_stage'
                                       AND json_extract(rerender.payload_json,'$.execution_purpose')='render_current'
                                       -- A failed presenter can be resumed before its first output.
                                       -- Only this write binds both the failed and replacement requests.
                                       AND NOT EXISTS(
                                         SELECT 1 FROM device_work_requests prior
                                         JOIN device_work_requests retry
                                           ON retry.id=json_extract(rerender.payload_json,'$.new_request_id')
                                           AND retry.workspace_id=prior.workspace_id AND retry.member_id=prior.member_id
                                           AND retry.owner_type=prior.owner_type AND retry.owner_id=prior.owner_id
                                           AND retry.input_digest=prior.input_digest
                                           AND retry.unit_key=json_extract(rerender.payload_json,'$.unit_key')
                                           AND substr(retry.unit_key,-length(':retry:'||prior.id))=':retry:'||prior.id
                                           AND (retry.id=final.id OR (retry.state='failed' AND EXISTS(
                                             SELECT 1 FROM task_events successor
                                             WHERE successor.job_id=j.id AND successor.workspace_id=j.workspace_id
                                               AND successor.task_id=j.task_id AND successor.event_type='creation_execution_stage'
                                               AND successor.rowid BETWEEN rerender.rowid+1 AND delivered.rowid-1
                                               AND json_extract(successor.payload_json,'$.execution_purpose')='render_current'
                                               AND json_extract(successor.payload_json,'$.previous_request_id')=retry.id)))
                                         WHERE prior.id=json_extract(rerender.payload_json,'$.previous_request_id')
                                           AND prior.workspace_id=j.workspace_id AND prior.member_id=c.member_id
                                           AND prior.owner_type='creation_job' AND prior.owner_id=j.id
                                           AND prior.input_digest=j.input_digest AND prior.state='failed'
                                           AND prior.last_failure_reason='creation_render_failed' AND prior.checkpoint_ref IS NULL
                                           AND json_extract(prior.resources_json,'$.kind')='creation_presenter_render'
                                           AND json_extract(rerender.payload_json,'$.input_digest')=j.input_digest
                                           AND json_extract(rerender.payload_json,'$.input_timeline_version_id')=v.parent_version_id
                                           AND json_extract(v.snapshot_json,'$.creation_render_request_id')=final.id)))
                           )) FROM task_events located
                           JOIN job_runs j ON j.id=located.job_id AND j.workspace_id=c.workspace_id
                             AND j.task_id=c.scope_id AND j.kind='creation_task_execution'
                           JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.conversation_id=c.id
                             AND r.workspace_id=c.workspace_id AND r.member_id=c.member_id AND r.outcome='consumed'
                             AND r.scope_kind='task' AND r.scope_id=j.task_id
                           JOIN task_events opened ON opened.id='event_'||j.id||'_start'
                             AND opened.workspace_id=j.workspace_id AND opened.task_id=j.task_id AND opened.job_id=j.id
                             AND opened.event_type='creation_execution_started'
                           JOIN task_events unit ON unit.workspace_id=j.workspace_id AND unit.task_id=j.task_id
                             AND unit.job_id=j.id
                             AND unit.event_type IN ('task_execution_unit_started','creation_narration_unit_started')
                           JOIN device_work_requests work ON work.id=json_extract(unit.payload_json,'$.request_id')
                             AND work.workspace_id=j.workspace_id AND work.member_id=c.member_id
                             AND work.owner_type='creation_job' AND work.owner_id=j.id AND work.input_digest=j.input_digest
                             AND work.unit_key=json_extract(unit.payload_json,'$.unit_key')
                           JOIN device_request_events stopped ON stopped.request_id=work.id
                             AND stopped.permit_generation=json_extract(unit.payload_json,'$.permit_generation')
                             AND stopped.attempt_number BETWEEN 1 AND work.attempt_number
                             AND stopped.event_type='deferred' AND stopped.prior_state IN ('granted','yield_requested')
                             AND stopped.reason IN ('worker_interrupted','resource_pressure')
                           JOIN task_events stage ON stage.workspace_id=j.workspace_id AND stage.task_id=j.task_id
                             AND stage.job_id=j.id AND stage.event_type='creation_execution_stage'
                             AND json_extract(stage.payload_json,'$.status')='interrupted'
                             AND json_extract(stage.payload_json,'$.request_id')=work.id
                             AND json_extract(stage.payload_json,'$.permit_generation')=stopped.permit_generation
                           WHERE located.id='event_assistant_execution_locator_'||t.id
                             AND located.event_type='assistant_execution_located'
                             AND located.workspace_id=j.workspace_id AND located.task_id=j.task_id
                             AND json_extract(located.payload_json,'$.job_id')=j.id
                             AND json_extract(located.payload_json,'$.input_digest')=j.input_digest
                             AND json_extract(located.payload_json,'$.original_start_event_id')=opened.id
                             AND json_extract(located.payload_json,'$.source.workspace_id')=c.workspace_id
                             AND json_extract(located.payload_json,'$.source.task_id')=j.task_id
                             AND json_extract(located.payload_json,'$.source.member_id')=c.member_id
                             AND json_extract(located.payload_json,'$.source.conversation_id')=c.id
                             AND json_extract(located.payload_json,'$.source.assistant_turn_id')=t.id
                             AND json_extract(located.payload_json,'$.source.action')='start'
                             AND json_extract(located.payload_json,'$.source.input_id') IS NULL
                             AND json_extract(located.payload_json,'$.source.input_turn_id') IS NULL
                             AND json_extract(r.request_context_json,'$.kind')='task'
                             AND json_extract(r.request_context_json,'$.task_id')=j.task_id
                             AND json_extract(r.request_context_json,'$.source_input_id') IS NULL
                             AND json_extract(r.request_context_json,'$.source_input_turn_id') IS NULL
                             AND json_extract(opened.payload_json,'$.member_id')=c.member_id
                             AND json_extract(opened.payload_json,'$.input_digest')=j.input_digest
                             AND stopped.permit_generation BETWEEN 1 AND work.last_grant_generation
                             AND json_extract(unit.payload_json,'$.usage_id')=work.id||':'||stopped.permit_generation
                             AND NOT EXISTS(
                               SELECT 1 FROM task_events boundary
                               WHERE boundary.workspace_id=j.workspace_id AND boundary.task_id=j.task_id
                                 AND boundary.job_id=j.id AND boundary.rowid<stage.rowid AND (
                                   boundary.event_type='creation_render_generation'
                                   OR boundary.event_type='assistant_execution_located' AND boundary.id<>located.id
                                   OR boundary.event_type='creation_execution_stage'
                                     AND json_extract(boundary.payload_json,'$.execution_purpose')='render_current'))
                           ORDER BY stage.rowid LIMIT 1
                       ) END production_interruption,
                       (SELECT json_group_array(DISTINCT json_extract(e.value,'$.failure_class'))
                        FROM json_each(t.result_json,'$.trace_events') e
                        WHERE e.type='object' AND json_type(e.value,'$.failure_class')='text') runtime_failures,
                       EXISTS(SELECT 1 FROM json_each(t.events_json) e WHERE e.type='object'
                         AND json_extract(e.value,'$.type') IN ('tool_end','business_result')
                         AND json_extract(e.value,'$.failure.submission_effect')='rejected') tool_rejected,
                       EXISTS(SELECT 1 FROM json_each(t.events_json) e WHERE e.type='object'
                         AND json_extract(e.value,'$.type')='tool_end'
                         AND json_type(e.value,'$.ok')='false'
                         AND json_extract(e.value,'$.failure.submission_effect') IS NOT 'rejected') tool_failed,
                       COALESCE((SELECT r.scope_id FROM assistant_conversation_request_receipts r
                         WHERE r.turn_id=t.id AND r.workspace_id=c.workspace_id AND r.member_id=c.member_id
                           AND r.scope_kind='task' AND r.outcome='consumed' LIMIT 1),
                         (SELECT CASE WHEN count(DISTINCT json_extract(child.result_json,'$.goal_continuation.task_id'))=1
                           THEN max(json_extract(child.result_json,'$.goal_continuation.task_id')) END
                          FROM assistant_conversation_turns child WHERE child.conversation_id=c.id
                           AND json_extract(child.result_json,'$.kind')='creation_task_adopted'
                           AND json_extract(child.result_json,'$.goal_continuation.creation_adoption.turn_id')=t.id)) adopted_task
                FROM assistant_conversations c JOIN assistant_conversation_turns t ON t.conversation_id=c.id
                WHERE c.workspace_id=? AND c.member_id=? AND t.sequence>0
                  AND (json_type(t.result_json,'$.model_attempts')='array'
                       OR json_type(t.result_json,'$.usage_status')='text' OR ?)
                  AND """ + predicate + " ORDER BY t.created_at DESC, t.id",
                (LEDGER_MAX, LEDGER_MAX, workspace_id, member_id, include_without_usage, *params))
            turns = [dict(row) for row in rows]
            self._prefer_execution_locators(conn, {row["turn_id"]: row for row in turns if row["reply_only"]})
            return turns

    def list_for_scope(self, workspace_id: str, member_id: str, scope_kind: str, scope_id: str) -> list[dict]:
        with self._connect() as conn:
            if scope_kind == "home" and scope_id == "home":
                rows = conn.execute(
                    "SELECT * FROM assistant_conversations WHERE workspace_id=? AND member_id=? "
                    "ORDER BY updated_at DESC, created_at DESC", (workspace_id, member_id),
                ).fetchall()
            elif scope_kind == "material" and scope_id == "library":
                rows = conn.execute(
                    "SELECT * FROM assistant_conversations WHERE workspace_id=? AND member_id=? "
                    "AND scope_kind='material' ORDER BY updated_at DESC, created_at DESC",
                    (workspace_id, member_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM assistant_conversations WHERE workspace_id=? AND member_id=? "
                    "AND scope_kind=? AND scope_id=? ORDER BY updated_at DESC, created_at DESC",
                    (workspace_id, member_id, scope_kind, scope_id),
                ).fetchall()
        return [self._conversation(row) for row in rows]

    def get(self, conversation_id: str, workspace_id: str, member_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                (conversation_id, workspace_id, member_id),
            ).fetchone()
        return self._conversation(row) if row else None

    def get_current_task_draft(self, workspace_id: str, member_id: str, task_id: str, *, connection=None) -> dict | None:
        return self.get_current(workspace_id, member_id, "task", task_id, connection=connection)

    def get_current(self, workspace_id: str, member_id: str, scope_kind: str, scope_id: str,
                    *, connection: sqlite3.Connection | None = None) -> dict | None:
        with self._connect() if connection is None else nullcontext(connection) as conn:
            row = conn.execute(
                "SELECT c.* FROM assistant_conversation_current active "
                "JOIN assistant_conversations c ON c.id=active.conversation_id "
                "WHERE active.workspace_id=? AND active.member_id=? AND active.scope_kind=? AND active.scope_id=? "
                "AND c.workspace_id=active.workspace_id AND c.member_id=active.member_id "
                "AND c.scope_kind=active.scope_kind AND c.scope_id=active.scope_id",
                (workspace_id, member_id, scope_kind, scope_id),
            ).fetchone()
        return self._conversation(row) if row else None

    def select_current(self, conversation_id: str, workspace_id: str, member_id: str) -> dict | None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                (conversation_id, workspace_id, member_id),
            ).fetchone()
            if row is None:
                return None
            now = _now()
            conn.execute(
                "INSERT INTO assistant_conversation_current "
                "(workspace_id,member_id,scope_kind,scope_id,conversation_id,selected_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(workspace_id,member_id,scope_kind,scope_id) DO UPDATE SET "
                "conversation_id=excluded.conversation_id,selected_at=excluded.selected_at",
                (workspace_id, member_id, row["scope_kind"], row["scope_id"], conversation_id, now),
            )
        return self._conversation(row)

    def update_title(self, conversation_id: str, workspace_id: str, member_id: str, title: str) -> dict | None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE assistant_conversations SET title=?,updated_at=? WHERE id=? AND workspace_id=? AND member_id=?",
                (title, _now(), conversation_id, workspace_id, member_id),
            )
        return self.get(conversation_id, workspace_id, member_id)

    def save_draft(self, conversation_id: str, workspace_id: str, member_id: str,
                   draft_text: str, expected_draft_version: int, *, draft_write_id: str | None = None,
                   after_draft_write_id: str | None = None) -> dict | None:
        """Compare-and-save a draft under its trusted conversation owner."""
        if expected_draft_version < 0:
            raise ValueError("expected_draft_version must be non-negative")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                (conversation_id, workspace_id, member_id),
            ).fetchone()
            if row is None:
                return None
            current = self._conversation(row)
            current_version = current["draft_version"]
            follows_original_write = (after_draft_write_id is not None
                and current_version == expected_draft_version + 1
                and current["draft_write_id"] == after_draft_write_id)
            if current_version != expected_draft_version and not follows_original_write:
                raise ConversationDraftVersionConflict(current)
            cursor = conn.execute(
                "UPDATE assistant_conversations SET draft_text=?,draft_version=draft_version+1,draft_write_id=?,updated_at=? "
                "WHERE id=? AND workspace_id=? AND member_id=? AND draft_version=?",
                (draft_text, draft_write_id, _now(), conversation_id, workspace_id, member_id, current_version),
            )
            if cursor.rowcount != 1:
                row = conn.execute(
                    "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                    (conversation_id, workspace_id, member_id),
                ).fetchone()
                if row is None:
                    return None
                raise ConversationDraftVersionConflict(self._conversation(row))
            updated = conn.execute(
                "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                (conversation_id, workspace_id, member_id),
            ).fetchone()
        assert updated is not None
        return self._conversation(updated)

    def save_reference(self, conversation_id: str, workspace_id: str, member_id: str,
                       reference: dict | None, expected_reference_version: int, *,
                       new_turn_attachment: tuple[dict, bytes] | None = None,
                       connection: sqlite3.Connection | None = None) -> dict | None:
        from contextlib import nullcontext
        from app.assistant.references import normalize_selection
        from app.assistant.turn_attachments import PDF_KIND, attachment_items, reference_items, without_attachments
        from app.assistant.turn_pdf import TurnPdfStore
        from app.assistant.turn_video import AssistantTurnVideoReference, TurnVideoStore

        with (self._connect() if connection is None else nullcontext(connection)) as conn:
            if connection is None:
                conn.execute("BEGIN IMMEDIATE")
            elif not connection.in_transaction:
                raise ValueError("附件引用须在所属写入事务内保存")
            row = conn.execute("SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?", (conversation_id, workspace_id, member_id)).fetchone()
            if row is None:
                return None
            if row["reference_version"] != expected_reference_version:
                raise ConversationReferenceVersionConflict("引用已在其他位置更新，请重新读取这段对话后选择或取消；没有覆盖较新引用。")
            current = self._conversation(row)["selected_reference"]
            if new_turn_attachment is not None:
                if row["scope_kind"] != "home" or conn.execute(
                    "SELECT 1 FROM assistant_conversation_turns WHERE conversation_id=? LIMIT 1", (conversation_id,)
                ).fetchone():
                    raise ConversationReferenceVersionConflict("本地附件只能添加到新创作对话的第一轮。")
                attachment, data = new_turn_attachment
                items = reference_items(without_attachments(current, {attachment["kind"]}))
                if len(items) >= 32:
                    raise ConversationReferenceVersionConflict("本轮引用已满，请先移除一项引用。")
                if attachment["kind"] == PDF_KIND:
                    TurnPdfStore(self.database_path).put(workspace_id, member_id, conversation_id, attachment, data)
                else:
                    video = AssistantTurnVideoReference.model_validate(attachment)
                    TurnVideoStore(self.database_path).put(workspace_id, member_id, conversation_id, video, data)
                reference = {"kind": "selection", "items": [*items, attachment]}
            else:
                attachments = attachment_items(reference)
                if (len({item["kind"] for item in attachments}) != len(attachments)
                        or any(item not in attachment_items(current) for item in attachments)):
                    raise ConversationReferenceVersionConflict("本地附件及其范围必须通过当前草稿的附件入口添加。")
            reference = normalize_selection(reference)
            conn.execute("UPDATE assistant_conversations SET selected_reference_json=?, reference_version=reference_version+1, updated_at=? WHERE id=? AND workspace_id=? AND member_id=?",
                         (json.dumps(reference,ensure_ascii=False) if reference is not None else None,_now(),conversation_id,workspace_id,member_id))
            saved = conn.execute("SELECT * FROM assistant_conversations WHERE id=?", (conversation_id,)).fetchone()
        return self._conversation(saved)

    def enqueue_input(self, conversation_id, workspace_id, member_id, **input_fields):
        from app.assistant.inputs import enqueue_input
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return enqueue_input(conn, conversation_id=conversation_id, workspace_id=workspace_id,
                                 member_id=member_id, **input_fields)

    def list_inputs(self, conversation_id, workspace_id, member_id):
        from app.assistant.inputs import list_inputs
        with self._connect() as conn:
            return list_inputs(conn, conversation_id, workspace_id, member_id)

    def promote_input(self, conversation_id, workspace_id, member_id, input_id):
        from app.assistant.inputs import promote_input
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return promote_input(conn, conversation_id=conversation_id, workspace_id=workspace_id,
                                 member_id=member_id, input_id=input_id)

    def pending_input_candidates(self, *, limit=8):
        """Find eligible inputs on finished turns, preserving receive order within each priority."""
        with self._connect() as conn:
            rows=conn.execute("SELECT t.id,t.conversation_id,c.workspace_id,c.member_id,e.value "
                "FROM assistant_conversation_turns t JOIN assistant_conversations c ON c.id=t.conversation_id "
                "JOIN json_each(t.events_json) e WHERE t.status!='running' "
                "AND COALESCE(json_extract(t.result_json,'$.kind'),'')!='context_compaction' "
                "AND json_extract(e.value,'$.type')='assistant_input' "
                "AND ((t.status!='stopped' AND json_extract(e.value,'$.status')='accepted') "
                "OR (json_extract(e.value,'$.status')='consumed' AND json_extract(e.value,'$.reason')='read_original_input_request')) "
                "AND NOT EXISTS (SELECT 1 FROM assistant_conversation_turns active "
                "WHERE active.conversation_id=t.conversation_id AND active.status='running') "
                "ORDER BY t.created_at,t.sequence,CASE json_extract(e.value,'$.delivery_mode') WHEN 'steer' THEN 0 ELSE 1 END,e.key LIMIT ?",
                (limit,)).fetchall()
            candidates=[]
            for row in rows:
                root=self._goal_root(conn,row['id'])
                if root is not None:
                    item=json.loads(row['value'])
                    if item['status']=='consumed' and root['goal'].get('source_input_id')!=item['input_id']:
                        continue
                    if item['status']=='accepted' and root['goal'].get('waiting_reason')=='user_stopped':
                        continue
                    candidates.append({'root':root,'source_turn_id':row['id'],'input':item,
                        'reconcile_only':item['status']=='consumed',
                        'event':{'type':'assistant_input_ready','event_id':'input:'+item['input_id'],
                            'task_id':root['goal']['task_id'],'phase':'input','status':'received'}})
            return candidates

    def claim_pending_goal_input(self, candidate, *, validate, seal):
        """Claim a received input once in the existing goal/turn transaction."""
        from app.assistant.inputs import is_compaction_turn, mark_input_consumed
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            root=self._goal_root(conn,candidate['source_turn_id'])
            if root is None or not self._goal_revision_matches(root,candidate['root']['goal']):
                return None
            if not self._goal_origin_current(conn,root):
                return None
            if conn.execute("SELECT 1 FROM assistant_conversation_turns WHERE conversation_id=? AND status='running'",
                    (root['conversation_id'],)).fetchone():
                        return None
            row=conn.execute('SELECT status,result_json,events_json FROM assistant_conversation_turns WHERE id=?',
                (candidate['source_turn_id'],)).fetchone()
            if (row is None or row['status'] in {'running', 'stopped'} or is_compaction_turn(row)
                    or root['goal'].get('waiting_reason') == 'user_stopped'):
                return None
            events=json.loads(row['events_json'])
            item=next((e for e in events if e.get('type')=='assistant_input' and e['input_id']==candidate['input']['input_id']),None)
            if item is None or item['status']!='accepted':
                return None
            context=validate(conn,item,root['goal'])
            turn_id=str(uuid5(NAMESPACE_URL,'yaohe-input:'+root['conversation_id']+':'+item['input_id']))
            now=_now()
            mark_input_consumed(events, item, delivery_turn_id=turn_id)
            conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
                (json.dumps(events,ensure_ascii=False),now,candidate['source_turn_id']))
            goal={**root['goal'],'revision':root['goal'].get('revision',0)+1,'source_input_id':item['input_id'],
                'source_input_turn_id':candidate['source_turn_id'],'current_turn_id':turn_id,'status':'running',
                'waiting_reason':'input_understanding_pending','request_context':context,'target_snapshot':context['target_snapshot'],
                'input_resume':{key:root['goal'].get(key) for key in ('status','waiting_reason','unfinished_steps','next_checkpoint')},
                'retained_business_sources':[*root['goal'].get('retained_business_sources',[]),
                    {'input_id':root['goal'].get('source_input_id'),'input_turn_id':root['goal'].get('source_input_turn_id')}],
                'authorization_inputs':[*root['goal'].get('authorization_inputs',[]),
                    {'turn_id':candidate['source_turn_id'],'input_id':item['input_id']}], 'round_count':0}
            context={**context,'source_kind':'business_event','original_turn_id':root['id'],
                'source_turn_id':candidate['source_turn_id'],'business_event_id':candidate['event']['event_id'],
                'source_input_id':item['input_id'],'source_input_turn_id':candidate['source_turn_id'],
                'goal_revision':goal['revision'],'goal_instruction':goal['original_instruction'],'input_instruction':item['message']}
            sequence=conn.execute('SELECT COALESCE(MAX(sequence),0)+1 FROM assistant_conversation_turns WHERE conversation_id=?',
                (root['conversation_id'],)).fetchone()[0]
            event={'type':'goal_continuation_started','source_kind':'user_input','original_turn_id':root['id'],
                'source_turn_id':candidate['source_turn_id'],'event_id':candidate['event']['event_id']}
            conn.execute("INSERT INTO assistant_conversation_turns "
                "(id,conversation_id,sequence,user_message,assistant_text,status,events_json,result_json,created_at,updated_at) "
                "VALUES(?,?,?,'','','running',?,NULL,?,?)",(turn_id,root['conversation_id'],sequence,json.dumps([event]),now,now))
            conn.execute("INSERT INTO assistant_conversation_request_receipts "
                "(client_request_id,conversation_id,workspace_id,member_id,scope_kind,scope_id,user_message,"
                "expected_draft_version,request_context_json,outcome,turn_id,created_at) VALUES(?,?,?,?,?,?,'',0,?,'consumed',?,?)",
                (turn_id,root['conversation_id'],root['workspace_id'],root['member_id'],'task',goal['task_id'],
                    json.dumps(context,ensure_ascii=False),turn_id,now))
            self._write_goal(conn,root,goal)
            seal(conn,root['goal'],goal,context)
            return {'turn_id':turn_id,'conversation_id':root['conversation_id'],'goal':goal,'request_context':context,
                'event':{**candidate['event'],'input_id':item['input_id'],'message':item['message']},'source_turn_id':candidate['source_turn_id']}

    def settle_input_round(self, claim):
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            root=self._goal_root(conn,claim['turn_id'])
            if root is None or root['goal']['current_turn_id']!=claim['turn_id']:
                return None
            goal=dict(root['goal'])
            resume=goal.pop('input_resume',None)
            if resume is None:
                return goal
            from app.assistant.inputs import list_inputs
            current=next((item for item in list_inputs(conn,root['conversation_id'],root['workspace_id'],root['member_id'])
                if item['input_id']==goal.get('source_input_id')),None)
            if current and current.get('reason')=='read_original_input_request':
                goal.update(status='waiting_unknown',waiting_reason='read_original_input_request',input_resume=resume,
                    unfinished_steps=['read_original_request_result'])
            elif goal.get('requirement_revision',0)!=claim['goal'].get('requirement_revision',0):
                goal.update(status='waiting_result',waiting_reason='await_local_modification')
            else:
                goal.update(resume)
            self._write_goal(conn,root,goal)
            return goal

    def transition_input(self, conversation_id, workspace_id, member_id, input_id, status, *, reason=None):
        from app.assistant.inputs import transition_input
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            item = transition_input(conn, conversation_id=conversation_id, workspace_id=workspace_id,
                                    member_id=member_id, input_id=input_id, status=status, reason=reason)
            return item

    def record_input_understanding(self, conversation_id, workspace_id, member_id, turn_id, input_id, *,
                                   kind, summary, target_refs):
        """Persist Pi's interpretation; this is not a business change receipt."""
        from app.assistant.inputs import AssistantInputConflict
        kinds={"query","clarification","candidate","effective_modification","adoption","independent_goal"}
        if kind not in kinds or not isinstance(summary,str) or not summary.strip():
            raise ValueError("输入理解须有明确分类和依据")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row=conn.execute("SELECT t.* FROM assistant_conversation_turns t JOIN assistant_conversations c "
                "ON c.id=t.conversation_id WHERE t.id=? AND c.id=? AND c.workspace_id=? AND c.member_id=?",
                (turn_id,conversation_id,workspace_id,member_id)).fetchone()
            if row is None or row['status']!='running':
                raise AssistantInputConflict("输入理解不属于当前运行回合")
            events=json.loads(row['events_json'])
            receipt = conn.execute("SELECT request_context_json FROM assistant_conversation_request_receipts "
                                   "WHERE turn_id=? AND outcome='consumed'", (turn_id,)).fetchone()
            context = json.loads(receipt[0]) if receipt else {}
            understanding={'kind':kind,'summary':summary,'target_refs':target_refs}
            if input_id is None:
                previous=next((e for e in events if e.get('type')=='assistant_input_understanding'),None)
                event={'type':'assistant_input_understanding','input_id':None,**understanding}
                if previous is not None and previous!=event:
                    raise AssistantInputConflict("当前原输入已有不同理解，请先核对原回执")
                if previous is None:
                    events.append(event)
            else:
                origin=self._task_turn_source(conn,turn_id,workspace_id,member_id,context['task_id'])
                if origin.get('input_id')!=input_id:
                    raise AssistantInputConflict('输入理解不能改绑原输入')
                owner_turn=origin.get('input_turn_id',turn_id)
                if owner_turn!=turn_id:
                    events=json.loads(conn.execute('SELECT events_json FROM assistant_conversation_turns WHERE id=?',
                        (owner_turn,)).fetchone()[0])
                item=next((e for e in events if e.get('type')=='assistant_input' and e['input_id']==input_id),None)
                if item is None or item['status'] not in {'consumed','completed'}:
                    raise AssistantInputConflict("只记录当前已消费输入的理解")
                if item.get('understanding') is not None and item['understanding']!=understanding:
                    raise AssistantInputConflict("此输入已有不同理解，请先核对原回执")
                context = item["request_context"]
                item.update(understanding=understanding,updated_at=_now())
            if context.get("execution_mode") == "preview_only" and kind not in {"query", "clarification", "candidate"}:
                raise AssistantInputConflict("本次只允许预览，不能直接保存或采用。")
            conn.execute("UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?",
                (json.dumps(events,ensure_ascii=False),_now(),owner_turn if input_id else turn_id))
            return {'input_id':input_id,**understanding,'business_effect':None}

    def record_input_submission(self, turn_id, workspace_id, member_id, *, input_id, request_id, section_id):
        """Retain the original write identity before entering the revision owner."""
        if input_id==turn_id:
            return
        from app.assistant.inputs import AssistantInputConflict
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            context=json.loads(conn.execute("SELECT request_context_json FROM assistant_conversation_request_receipts "
                "WHERE turn_id=? AND workspace_id=? AND member_id=? AND outcome='consumed'",
                (turn_id,workspace_id,member_id)).fetchone()[0])
            origin=self._task_turn_source(conn,turn_id,workspace_id,member_id,context['task_id'])
            if origin.get('input_id')!=input_id:
                raise AssistantInputConflict('修改提交不能切换原输入')
            row=conn.execute('SELECT events_json FROM assistant_conversation_turns WHERE id=?',(origin['input_turn_id'],)).fetchone()
            events=json.loads(row[0])
            item=next(e for e in events if e.get('type')=='assistant_input' and e['input_id']==input_id)
            submission={'request_id':request_id,'section_id':section_id,'status':'result_unknown'}
            if item.get('submission') is not None:
                if any(item['submission'][key]!=submission[key] for key in ('request_id','section_id')):
                    raise AssistantInputConflict('原修改请求尚待核对，不能换身份提交')
                return
            item.update(submission=submission,delivery_turn_id=turn_id,updated_at=_now())
            conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
                (json.dumps(events,ensure_ascii=False),_now(),origin['input_turn_id']))

    def reconcile_input_submission(self, candidate, receipt):
        """Project only a read of the original request, never replay the input."""
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            root=self._goal_root(conn,candidate['source_turn_id'])
            if (not self._goal_revision_matches(root,candidate['root']['goal']) or not self._goal_origin_current(conn,root)
                    or root['goal'].get('source_input_id')!=candidate['input']['input_id']):
                        return False
            owner=conn.execute('SELECT events_json FROM assistant_conversation_turns WHERE id=?',(candidate['source_turn_id'],)).fetchone()
            events=json.loads(owner[0])
            item=next(e for e in events if e.get('type')=='assistant_input' and e['input_id']==candidate['input']['input_id'])
            if item['status']!='consumed' or item.get('reason')!='read_original_input_request':
                return False
            original=item.get('submission') or item['business_effect']
            if (receipt['request_id']!=original['request_id'] or receipt.get('input_id')!=item['input_id']
                    or receipt.get('task_id')!=root['goal']['task_id']):
                        raise ValueError('对账结果不属于原修改请求')
            if receipt['status']=='result_unknown':
                return False
            if not receipt.get('job_id'):
                raise ValueError('原修改回执没有真实作业身份')
            terminal=receipt['status'] in {'succeeded','failed','cancelled','interrupted'}
            item.update(status='completed' if terminal else 'consumed',reason=None if terminal else 'read_original_input_request',
                business_effect={'request_id':receipt['request_id'],'status':receipt['status']},updated_at=_now())
            conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
                (json.dumps(events,ensure_ascii=False),_now(),candidate['source_turn_id']))
            if terminal:
                delivery=conn.execute('SELECT events_json FROM assistant_conversation_turns WHERE id=?',(item['delivery_turn_id'],)).fetchone()
                delivered=json.loads(delivery[0])
                event_id='input-reconciled:'+item['input_id']+':'+receipt['job_id']
                if not any(e.get('event_id')==event_id for e in delivered):
                    delivered.append({'type':'business_result','event_id':event_id,'task_id':receipt['task_id'],
                        'input_id':item['input_id'],'request_id':receipt['request_id'],'job_id':receipt['job_id'],
                        'phase':'segment_revision','status':receipt['status'],'original_request':receipt})
                    conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
                        (json.dumps(delivered,ensure_ascii=False),_now(),item['delivery_turn_id']))
            self._write_goal(conn,root,{**root['goal'],'status':'waiting_result','waiting_reason':'read_original_request_result',
                'unfinished_steps':['evaluate_actual_result','complete_original_instruction']})
            return True

    def record_input_business_effect(self, turn_id, workspace_id, member_id, *, input_id,
                                     request_id, status, adoption_mode, connection):
        """Join a real modification commit in its owner's transaction."""
        from app.assistant.inputs import list_inputs, AssistantInputConflict
        conn=connection
        root=self._goal_root(conn,turn_id)
        row=conn.execute("SELECT t.conversation_id,r.request_context_json FROM assistant_conversation_turns t "
            "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id WHERE t.id=? "
            "AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",(turn_id,workspace_id,member_id)).fetchone()
        if row is None:
            raise AssistantInputConflict('修改回执不属于原成员与回合')
        if input_id==turn_id:
            input_id=None
        if input_id is not None:
            item=next((e for e in list_inputs(conn,row['conversation_id'],workspace_id,member_id) if e['input_id']==input_id),None)
            if item is None or item['status'] not in {'consumed','completed'}:
                raise AssistantInputConflict('修改未绑定已消费原输入')
            kind=(item.get('understanding') or {}).get('kind')
            if kind not in ({'candidate'} if adoption_mode=='candidate' else {'effective_modification','adoption'}):
                raise AssistantInputConflict('修改的采用方式与输入理解不一致')
            effect={'request_id':request_id,'status':status}
            if item.get('business_effect') is not None:
                if item['business_effect']!=effect:
                    raise AssistantInputConflict('原输入已有其他修改回执')
                return item
            owner=conn.execute('SELECT events_json FROM assistant_conversation_turns WHERE id=?',(item['target_turn_id'],)).fetchone()
            events=json.loads(owner[0])
            saved=next(e for e in events if e.get('type')=='assistant_input' and e['input_id']==input_id)
            saved.update(business_effect=effect,updated_at=_now())
            if saved.get('submission'):
                saved['submission']={**saved['submission'],'status':'submitted'}
            conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
                (json.dumps(events,ensure_ascii=False),_now(),item['target_turn_id']))
        if root is not None and adoption_mode=='apply':
            goal={**root['goal'],'requirement_revision':root['goal'].get('requirement_revision',0)+1,
                'retained_business_sources':[],'waiting_reason':'local_modification_submitted',
                'latest_modification_request_id':request_id,'unfinished_steps':['await_local_modification','complete_original_instruction']}
            if input_id is not None:
                goal['original_instruction']+='\n\n已提交的后续修改要求：\n'+item['message']
            for key in ('completed_output_checkpoint','production_result'):
                goal.pop(key,None)
            self._write_goal(conn,root,goal)
        return {'request_id':request_id,'status':status}

    def consume_task_goal_input(self, conversation_id, workspace_id, member_id, input_id, *,
                                expected_binding, validate, seal):
        """Consume a same-task refinement and inherit its finite scope atomically."""
        from app.assistant.inputs import list_inputs, transition_input, AssistantInputConflict
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            item=next((item for item in list_inputs(conn,conversation_id,workspace_id,member_id)
                if item['input_id']==input_id),None)
            if item is None or item['status']!='accepted' or item['target_turn_id']!=expected_binding['turn_id']:
                raise AssistantInputConflict('追加输入已撤回、处理或不属于当前后台回合。')
            root=self._goal_root(conn,item['target_turn_id'])
            if (root is None or (root['workspace_id'],root['member_id'],root['conversation_id']) != (workspace_id,member_id,conversation_id)
                    or root['goal']['status']!='running' or root['goal']['current_turn_id']!=item['target_turn_id']
                    or str(root['goal'].get('revision',0))!=str(expected_binding['goal_revision'])
                    or root['goal'].get('source_input_id')!=expected_binding.get('input_id')
                    or not self._goal_origin_current(conn,root)):
                raise AssistantInputConflict('原目标或已消费输入已变化，没有沿旧绑定消费。')
            old_goal=root['goal']
            context=validate(conn,item,old_goal)
            item=transition_input(conn,conversation_id=conversation_id,workspace_id=workspace_id,member_id=member_id,
                input_id=input_id,status='consumed')
            goal={**old_goal,'revision':old_goal.get('revision',0)+1,'source_input_id':input_id,
                'source_input_turn_id':item['target_turn_id'],
                'request_context':context,'target_snapshot':context['target_snapshot'],
                'status':'running','waiting_reason':'input_understanding_pending',
                'retained_business_sources':[*old_goal.get('retained_business_sources',[]),
                    {'input_id':old_goal.get('source_input_id'),'input_turn_id':old_goal.get('source_input_turn_id')}],
                'authorization_inputs':[*old_goal.get('authorization_inputs',[]),{'turn_id':item['target_turn_id'],'input_id':input_id}],
                'unfinished_steps':['evaluate_consumed_input','complete_original_instruction']}
            receipt=conn.execute("SELECT request_context_json FROM assistant_conversation_request_receipts "
                "WHERE turn_id=? AND workspace_id=? AND member_id=? AND outcome='consumed'",
                (item['target_turn_id'],workspace_id,member_id)).fetchone()
            protocol=json.loads(receipt['request_context_json'])
            protocol.update(goal_revision=goal['revision'],source_input_id=input_id,source_input_turn_id=item['target_turn_id'],
                goal_instruction=old_goal['original_instruction'],target_snapshot=context['target_snapshot'])
            conn.execute("UPDATE assistant_conversation_request_receipts SET request_context_json=? WHERE turn_id=? AND outcome='consumed'",
                (json.dumps(protocol,ensure_ascii=False),item['target_turn_id']))
            self._write_goal(conn,root,goal)
            sealed=seal(conn,old_goal,goal,context)
            return {'item':item,'goal':goal,'context':context,'scope':sealed}

    def _require_action_transaction(self, connection: sqlite3.Connection) -> None:
        database = next((row[2] for row in connection.execute("PRAGMA database_list")
                         if row[1] == "main"), None)
        if (not connection.in_transaction or not database
                or Path(database).resolve() != self.database_path.resolve()):
            raise ValueError("按钮请求必须与原业务对象在同一数据库事务中保存")

    def read_user_action_request(self, connection, workspace_id, task_id, request_id, member_id):
        """Read the original typed action, never infer it from a latest turn."""
        row = connection.execute(
            "SELECT r.*,t.status AS turn_status,t.result_json,t.events_json "
            "FROM assistant_conversation_request_receipts r "
            "JOIN assistant_conversations c ON c.id=r.conversation_id "
            "AND c.workspace_id=r.workspace_id AND c.member_id=r.member_id "
            "JOIN assistant_conversation_turns t ON t.id=r.turn_id AND t.conversation_id=r.conversation_id "
            "WHERE r.client_request_id=?", (request_id,),
        ).fetchone()
        if row is None:
            return None
        context = json.loads(row["request_context_json"])
        if ((row["workspace_id"], row["member_id"], row["scope_kind"], row["scope_id"], row["outcome"])
                != (workspace_id, member_id, "task", task_id, "consumed")
                or context.get("source_kind") != "user_action" or context.get("task_id") != task_id):
            raise ConversationTurnRequestConflict("此请求身份不属于当前任务的原按钮动作")
        return {**dict(row), "request_context": context,
                "result": json.loads(row["result_json"]) if row["result_json"] else None,
                "events": json.loads(row["events_json"])}

    def create_user_action_turn_idempotent(
        self, connection, *, conversation_id, workspace_id, member_id, task_id,
        client_request_id, request_context,
    ) -> tuple[dict, bool]:
        """Persist a typed action without sending or clearing the chat draft.

        The caller owns the transaction that also creates its business Run and
        source event. A replay returns the original turn and cannot dispatch it.
        """
        self._require_action_transaction(connection)
        self._validate_draft_request(client_request_id, 0)
        if (request_context.get("kind") != "script_generation" or request_context.get("source_kind") != "user_action"
                or request_context.get("task_id") != task_id or request_context.get("requested_effect") != "draft"):
            raise ValueError("按钮动作缺少原任务的类型化来源")
        existing = self.read_user_action_request(
            connection, workspace_id, task_id, client_request_id, member_id,
        )
        if existing is not None:
            if existing["conversation_id"] != conversation_id or existing["request_context"] != request_context:
                raise ConversationTurnRequestConflict("此按钮请求身份已绑定其他输入")
            row = connection.execute("SELECT * FROM assistant_conversation_turns WHERE id=?",
                                     (existing["turn_id"],)).fetchone()
            return dict(row), False
        conversation = connection.execute(
            "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=? "
            "AND scope_kind='task' AND scope_id=?",
            (conversation_id, workspace_id, member_id, task_id),
        ).fetchone()
        if conversation is None:
            raise KeyError(conversation_id)
        if connection.execute(
            "SELECT 1 FROM assistant_conversation_turns WHERE conversation_id=? AND status='running' LIMIT 1",
            (conversation_id,),
        ).fetchone() is not None:
            raise ConversationTurnAlreadyRunning("此对话已有正在运行的助手轮次")
        self._invalidate_conversation_goals(connection, conversation_id, "new_user_action")
        sequence = connection.execute(
            "SELECT COALESCE(MAX(sequence),0)+1 FROM assistant_conversation_turns WHERE conversation_id=?",
            (conversation_id,),
        ).fetchone()[0]
        turn_id, now = str(uuid4()), _now()
        connection.execute(
            "INSERT INTO assistant_conversation_turns "
            "(id,conversation_id,sequence,user_message,assistant_text,status,events_json,result_json,created_at,updated_at) "
            "VALUES(?,?,?,'','','running','[]',NULL,?,?)",
            (turn_id, conversation_id, sequence, now, now),
        )
        connection.execute(
            "INSERT INTO assistant_conversation_request_receipts "
            "(client_request_id,conversation_id,workspace_id,member_id,scope_kind,scope_id,user_message,"
            "expected_draft_version,request_context_json,outcome,turn_id,created_at) "
            "VALUES(?,?,?,?,'task',?,'',?,?,'consumed',?,?)",
            (client_request_id, conversation_id, workspace_id, member_id, task_id,
             conversation["draft_version"], json.dumps(request_context, ensure_ascii=False, allow_nan=False), turn_id, now),
        )
        row = connection.execute("SELECT * FROM assistant_conversation_turns WHERE id=?", (turn_id,)).fetchone()
        return dict(row), True

    def bind_user_action_result(self, connection, workspace_id, task_id, request_id, member_id, result):
        """Keep the action's actual result locator in its original request receipt."""
        self._require_action_transaction(connection)
        receipt = self.read_user_action_request(connection, workspace_id, task_id, request_id, member_id)
        if receipt is None or receipt["turn_status"] != "running":
            raise ValueError("原按钮回合已结束，不能替换生成结果")
        context = receipt["request_context"]
        previous = context.get("generation_result")
        if (context.get("kind") != "script_generation" or context.get("run_id") != result.get("run_id")
                or result.get("requested_effect") != "draft" or result.get("status") not in {"draft_partial", "draft_ready"}
                or not result.get("script_id") or not result.get("updated_at")):
            raise ValueError("文案结果定位与原按钮请求不匹配")
        if previous and (previous["script_id"] != result["script_id"]
                         or previous["status"] == "draft_ready" and previous != result):
            raise ValueError("原生成请求不能切换草稿或覆盖已就绪版本")
        connection.execute("UPDATE assistant_conversation_request_receipts SET request_context_json=? "
                           "WHERE client_request_id=? AND turn_id=? AND outcome='consumed'",
                           (json.dumps({**context, "generation_result": result}, ensure_ascii=False, allow_nan=False),
                            request_id, receipt["turn_id"]))

    def create_turn_idempotent(
        self, conversation_id: str, workspace_id: str, member_id: str, user_message: str,
        client_request_id: str, expected_draft_version: int, request_context: dict | None = None,
        *, expected_reference_version: int | None = None,
        empty_draft_guard: Callable[[sqlite3.Connection], None] | None = None,
    ) -> tuple[dict | None, bool]:
        """Atomically consume a draft version and create at most one turn per request ID.

        The boolean is true only for the call that inserted the durable turn; a replay
        must return the existing turn without launching its business tools again.
        """
        from app.assistant.turn_attachments import attachment_items, without_attachments

        self._validate_draft_request(client_request_id, expected_draft_version)
        context_json = json.dumps(request_context or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conversation = conn.execute(
                "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                (conversation_id, workspace_id, member_id),
            ).fetchone()
            if conversation is None:
                return None, False
            existing = conn.execute(
                "SELECT * FROM assistant_conversation_request_receipts WHERE client_request_id=?",
                (client_request_id,),
            ).fetchone()
            if existing is not None:
                same_envelope = (
                    existing["workspace_id"] == workspace_id
                    and existing["member_id"] == member_id
                    and existing["conversation_id"] == conversation_id
                    and existing["scope_kind"] == conversation["scope_kind"]
                    and existing["scope_id"] == conversation["scope_id"]
                    and existing["user_message"] == user_message
                    and existing["expected_draft_version"] == expected_draft_version
                )
                recorded_context = json.loads(existing["request_context_json"])
                submitted_context = dict(request_context or {})
                recorded_context.pop("target_snapshot", None)
                submitted_context.pop("target_snapshot", None)
                if not same_envelope or recorded_context != submitted_context:
                    if (same_envelope and existing["outcome"] == "consumed"
                            and recorded_context.get("kind") == "task"
                            and "submitted_object_refs" not in recorded_context
                            and submitted_context.get("submitted_object_refs")
                            and recorded_context == {key: value for key, value in submitted_context.items()
                                                     if key != "submitted_object_refs"}):
                        # The effective selection does not identify the raw list.
                        raise ConversationTurnObjectRefsUnverifiable("原回执未保存所提交的对象列表，无法确认重试内容。")
                    raise ConversationTurnRequestConflict("此请求身份已用于其他内容或对话范围。")
                if existing["outcome"] == "recovered":
                    raise ConversationTurnRequestConflict("此请求已恢复为草稿；如需重新发送，请创建新的请求身份。")
                turn = conn.execute(
                    "SELECT * FROM assistant_conversation_turns WHERE id=? AND conversation_id=?",
                    (existing["turn_id"], conversation_id),
                ).fetchone()
                assert turn is not None
                return dict(turn), False

            current = self._conversation(conversation)
            if expected_reference_version is not None:
                if current["reference_version"] != expected_reference_version:
                    raise ConversationReferenceVersionConflict("引用已变化，本轮没有发送，请检查后重新发送。")
                if (request_context or {}).get("selected_reference") != current["selected_reference"]:
                    raise ConversationReferenceVersionConflict("已核验引用与保存引用不一致，本轮没有发送。")
            elif ((request_context or {}).get("selected_reference") is not None
                  or attachment_items(current["selected_reference"])):
                raise ConversationReferenceVersionConflict("发送引用需要明确引用版本，本轮没有发送。")
            if current["draft_version"] != expected_draft_version:
                raise ConversationDraftVersionConflict(current)
            if current["draft_text"] != ("" if empty_draft_guard is not None else user_message):
                raise ConversationDraftVersionConflict(current)
            running = conn.execute(
                "SELECT 1 FROM assistant_conversation_turns WHERE conversation_id=? AND status='running' LIMIT 1",
                (conversation_id,),
            ).fetchone()
            if running is not None:
                raise ConversationTurnAlreadyRunning("此对话已有正在运行的助手轮次。")
            if empty_draft_guard is not None:
                active = self.get_current(workspace_id, member_id, current["scope_kind"], current["scope_id"],
                                          connection=conn)
                if active is None or active["id"] != conversation_id:
                    raise ConversationTurnRequestConflict("当前对话已切换。")
                empty_draft_guard(conn)
            attachments = attachment_items(current["selected_reference"])
            if attachments and (conversation["scope_kind"] != "home"
                    or (request_context or {}).get("kind") != "home"):
                raise ConversationReferenceVersionConflict("本地附件只能随新创作对话的第一轮发送。")
            self._invalidate_conversation_goals(conn, conversation_id, "new_user_instruction")
            sequence_row = conn.execute(
                "SELECT COALESCE(MAX(sequence),0)+1 AS sequence FROM assistant_conversation_turns WHERE conversation_id=?",
                (conversation_id,),
            ).fetchone()
            if attachments and int(sequence_row["sequence"]) != 1:
                raise ConversationReferenceVersionConflict("本地附件只能随新创作对话的第一轮发送。")
            turn_id = str(uuid4())
            now = _now()
            conn.execute(
                "INSERT INTO assistant_conversation_turns "
                "(id,conversation_id,sequence,user_message,assistant_text,status,events_json,result_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,'running','[]',NULL,?,?)",
                (turn_id, conversation_id, int(sequence_row["sequence"]), user_message, "", now, now),
            )
            consumed = conn.execute(
                "UPDATE assistant_conversations SET draft_text='',draft_version=draft_version+1,draft_write_id=NULL,updated_at=? "
                "WHERE id=? AND workspace_id=? AND member_id=? AND draft_version=?",
                (now, conversation_id, workspace_id, member_id, expected_draft_version),
            )
            if consumed.rowcount != 1:
                row = conn.execute(
                    "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                    (conversation_id, workspace_id, member_id),
                ).fetchone()
                if row is None:
                    return None, False
                raise ConversationDraftVersionConflict(self._conversation(row))
            if attachments:
                remaining = without_attachments(current["selected_reference"])
                conn.execute(
                    "UPDATE assistant_conversations SET selected_reference_json=?, reference_version=reference_version+1 "
                    "WHERE id=? AND workspace_id=? AND member_id=?",
                    (json.dumps(remaining, ensure_ascii=False) if remaining else None,
                     conversation_id, workspace_id, member_id),
                )
            conn.execute(
                "INSERT INTO assistant_conversation_request_receipts "
                "(client_request_id,conversation_id,workspace_id,member_id,scope_kind,scope_id,user_message,"
                "expected_draft_version,request_context_json,outcome,turn_id,created_at) VALUES(?,?,?,?,?,?,?,?,?, 'consumed',?,?)",
                (client_request_id, conversation_id, workspace_id, member_id, conversation["scope_kind"],
                 conversation["scope_id"], user_message, expected_draft_version, context_json, turn_id, now),
            )
            turn = conn.execute("SELECT * FROM assistant_conversation_turns WHERE id=?", (turn_id,)).fetchone()
        assert turn is not None
        return dict(turn), True

    def restore_unpersisted_turn_draft(
        self, conversation_id: str, workspace_id: str, member_id: str, client_request_id: str,
        user_message: str, expected_draft_version: int,
    ) -> tuple[dict | None, str]:
        """Restore only when the matching request has no durable turn and the draft is unchanged."""
        self._validate_draft_request(client_request_id, expected_draft_version)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conversation = conn.execute(
                "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                (conversation_id, workspace_id, member_id),
            ).fetchone()
            if conversation is None:
                return None, "not_found"
            existing = conn.execute(
                "SELECT * FROM assistant_conversation_request_receipts WHERE client_request_id=?",
                (client_request_id,),
            ).fetchone()
            if existing is not None:
                same_request = (
                    existing["workspace_id"] == workspace_id
                    and existing["member_id"] == member_id
                    and existing["conversation_id"] == conversation_id
                    and existing["scope_kind"] == conversation["scope_kind"]
                    and existing["scope_id"] == conversation["scope_id"]
                    and existing["user_message"] == user_message
                    and existing["expected_draft_version"] == expected_draft_version
                )
                if not same_request:
                    raise ConversationTurnRequestConflict("此请求身份已用于其他内容或对话范围。")
                outcome = "already_recovered" if existing["outcome"] == "recovered" else "already_persisted"
                return self._conversation(conversation), outcome

            current = self._conversation(conversation)
            if current["draft_version"] != expected_draft_version:
                raise ConversationDraftVersionConflict(current)
            cursor = conn.execute(
                "UPDATE assistant_conversations SET draft_text=?,draft_version=draft_version+1,draft_write_id=NULL,updated_at=? "
                "WHERE id=? AND workspace_id=? AND member_id=? AND draft_version=? "
                "AND NOT EXISTS (SELECT 1 FROM assistant_conversation_request_receipts WHERE client_request_id=?)",
                (user_message, _now(), conversation_id, workspace_id, member_id,
                 expected_draft_version, client_request_id),
            )
            if cursor.rowcount != 1:
                row = conn.execute(
                    "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                    (conversation_id, workspace_id, member_id),
                ).fetchone()
                if row is None:
                    return None, "not_found"
                raise ConversationDraftVersionConflict(self._conversation(row))
            conn.execute(
                "INSERT INTO assistant_conversation_request_receipts "
                "(client_request_id,conversation_id,workspace_id,member_id,scope_kind,scope_id,user_message,"
                "expected_draft_version,request_context_json,outcome,turn_id,created_at) VALUES(?,?,?,?,?,?,?,?, '{}','recovered',NULL,?)",
                (client_request_id, conversation_id, workspace_id, member_id, conversation["scope_kind"],
                 conversation["scope_id"], user_message, expected_draft_version, _now()),
            )
            restored = conn.execute(
                "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
                (conversation_id, workspace_id, member_id),
            ).fetchone()
        assert restored is not None
        return self._conversation(restored), "restored"

    def request_context(self, client_request_id: str, conversation_id: str, workspace_id: str, member_id: str) -> dict | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT request_context_json FROM assistant_conversation_request_receipts WHERE client_request_id=? AND conversation_id=? AND workspace_id=? AND member_id=? AND outcome='consumed'",
                (client_request_id, conversation_id, workspace_id, member_id),
            ).fetchone()
        context = json.loads(row["request_context_json"]) if row else None
        return None if context and context.get("kind") == "context_compaction" else context

    def get_request_receipt(self, client_request_id: str, conversation_id: str, workspace_id: str, member_id: str) -> dict | None:
        """Reconcile the original submitted request, independent of current draft/target."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT r.*,t.status AS turn_status FROM assistant_conversation_request_receipts r "
                "JOIN assistant_conversations c ON c.id=r.conversation_id AND c.workspace_id=r.workspace_id AND c.member_id=r.member_id "
                "LEFT JOIN assistant_conversation_turns t ON t.id=r.turn_id AND t.conversation_id=r.conversation_id "
                "WHERE r.client_request_id=? AND r.conversation_id=? AND r.workspace_id=? AND r.member_id=?",
                (client_request_id, conversation_id, workspace_id, member_id),
            ).fetchone()
        if row is None:
            return None
        context = json.loads(row["request_context_json"])
        if context.get("kind") == "context_compaction":
            return None
        return {"client_request_id": row["client_request_id"], "conversation_id": row["conversation_id"],
            "user_message": row["user_message"], "request_context": context,
            "expected_draft_version": row["expected_draft_version"],
            "expected_reference_version": context.get("expected_reference_version"),
            "outcome": row["outcome"], "turn_id": row["turn_id"], "turn_status": row["turn_status"]}

    def task_turn_source(self, turn_id: str, workspace_id: str, member_id: str, task_id: str) -> dict:
        """Read the consumed, trusted task snapshot for an active tool call."""
        with self._connect() as conn:
            return self._task_turn_source(conn, turn_id, workspace_id, member_id, task_id)

    def _task_turn_source(self, conn: sqlite3.Connection, turn_id: str, workspace_id: str, member_id: str, task_id: str) -> dict:
        row = conn.execute(
            "SELECT t.user_message,t.status,t.events_json,r.request_context_json,t.conversation_id "
            "FROM assistant_conversation_turns t JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
            "WHERE t.id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
            (turn_id, workspace_id, member_id),
        ).fetchone()
        context = json.loads(row["request_context_json"]) if row else {}
        if row is None or row["status"] != "running" or context.get("kind") != "task" or context.get("task_id") != task_id:
            raise ValueError("类型化编辑不属于当前有效助手轮次")
        events = json.loads(row["events_json"])
        latest = latest_consumed_input(events)
        if latest and latest["status"] == "interrupted":
            raise ValueError("最新已消费输入已中断，不能回退到先前要求写入")
        active = active_input(events)
        if active:
            context = active["request_context"]
            if context.get("kind") != "task" or context.get("task_id") != task_id:
                raise ValueError("追加输入不属于当前工具目标")
            understanding = active.get("understanding")
            return {"context": context, "raw_command": active["message"],
                    "conversation_id": row["conversation_id"], "input_id": active["input_id"], "input_turn_id":turn_id,
                    "understanding": understanding}
        def original_understanding(turn_events):
            return next(({"kind": event.get("kind"), "summary": event.get("summary"),
                          "target_refs": event.get("target_refs")}
                         for event in turn_events if event.get("type") == "assistant_input_understanding"
                         and event.get("input_id") is None), None)

        original = row["user_message"]
        understanding = original_understanding(events)
        input_id = context.get("source_input_id")
        input_turn_id = context.get("source_input_turn_id")
        if context.get("source_kind") == "business_event":
            root = self._goal_root(conn, turn_id)
            if (root is None or root["goal"].get("current_turn_id") != turn_id or root["goal"].get("status") != "running"
                    or (root["workspace_id"], root["member_id"], root["conversation_id"], root["goal"]["task_id"])
                    != (workspace_id, member_id, row["conversation_id"], task_id)
                    or context.get("goal_revision",0) != root["goal"].get("revision",0)
                    or input_id != root["goal"].get("source_input_id")
                    or (input_turn_id or root["id"]) != (root["goal"].get("source_input_turn_id") or root["id"])):
                raise ValueError("原创作目标已停止，不能沿后台回合提交修改")
            original = context.get('input_instruction') or root["goal"]["original_instruction"]
            input_turn_id = input_turn_id or root["id"]
            if understanding is None:
                # The goal may have been revised by an input on a previous child turn.
                owner = root if input_turn_id == root["id"] else conn.execute(
                    "SELECT t.events_json FROM assistant_conversation_turns t "
                    "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                    "WHERE t.id=? AND t.conversation_id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                    (input_turn_id, row["conversation_id"], workspace_id, member_id)).fetchone()
                if owner is None:
                    raise ValueError("找不到原制作要求，不能继续修改")
                source_events = json.loads(owner["events_json"])
                if input_id:
                    understanding = next((item.get("understanding") for item in source_events
                                          if item.get("type") == "assistant_input" and item.get("input_id") == input_id
                                          and item.get("status") in {"consumed", "completed"}), None)
                else:
                    understanding = original_understanding(source_events)
        return {"context": context, "raw_command": original, "conversation_id": row["conversation_id"],
                "understanding": understanding,
                **({"input_id": input_id, "input_turn_id": input_turn_id} if input_id else {})}

    def task_execution_source(self, turn_id: str, workspace_id: str, member_id: str, task_id: str,
                              *, input_id: str | None = None) -> dict:
        """Verify an execution's current human origin in one read snapshot."""
        with self._connect() as conn:
            conn.execute("BEGIN")
            origin = self._task_turn_source(conn, turn_id, workspace_id, member_id, task_id)
            if origin["context"].get("execution_mode") == "preview_only":
                raise ValueError("本次只允许预览，不能提交制作。")
            if origin.get("input_id") != input_id:
                raise ValueError("制作提交不属于当前已消费输入，不能沿旧输入执行。")
            context = json.loads(conn.execute("SELECT request_context_json FROM assistant_conversation_request_receipts "
                "WHERE turn_id=? AND outcome='consumed'", (turn_id,)).fetchone()["request_context_json"])
            if context.get("source_kind") == "business_event":
                root = self._goal_root(conn, turn_id)
                if (root is None or (root["workspace_id"], root["member_id"], root["goal"]["task_id"])
                        != (workspace_id, member_id, task_id)):
                    raise ValueError("制作提交不属于当前任务的原目标。")
            else:
                root = {"id": turn_id, "conversation_id": origin["conversation_id"], "goal": {}}
            if input_id is not None:
                root={**root,"goal":{**root["goal"],"workspace_id":workspace_id,"member_id":member_id,
                    "source_input_id":input_id,"source_input_turn_id":origin["input_turn_id"]}}
            if not self._goal_origin_current(conn, root):
                raise ValueError("原助手制作要求已被新的真人要求或追加输入替代。")
            return origin

    @staticmethod
    def _goal_origin_current(conn: sqlite3.Connection, root: dict) -> bool:
        latest = conn.execute(
            "SELECT id FROM assistant_conversation_turns WHERE conversation_id=? "
            "AND user_message!='' AND COALESCE(json_extract(result_json, '$.kind'), '') != 'task_progress' "
            "ORDER BY sequence DESC LIMIT 1",
            (root["conversation_id"],),
        ).fetchone()
        adoption = root["goal"].get("creation_adoption")
        if adoption and adoption.get('kind') == 'source_task' and not ConversationRepository._source_task_adoption_current(
                conn, adoption, root['goal']['workspace_id'], root['goal']['member_id'], root['goal']['task_id']):
            return False
        origin_id = adoption["turn_id"] if adoption else root["id"]
        resume=root['goal'].get('creation_resume')
        if resume:
            source=resume['source']
            current=conn.execute("SELECT t.*,r.request_context_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                "WHERE t.id=? AND t.conversation_id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                (source['turn_id'],root['conversation_id'],root['goal']['workspace_id'],root['goal']['member_id'])).fetchone()
            if (current is None or current['status']=='stopped' or latest is None or latest['id']!=source['turn_id']
                    or source['member_id']!=root['goal']['member_id'] or source['conversation_id']!=root['conversation_id']):
                return False
            current_events=json.loads(current['events_json'])
            consumed=latest_consumed_input(current_events)
            actual_context=consumed['request_context'] if consumed else json.loads(current['request_context_json'])
            instruction=consumed['message'] if consumed else current['user_message']
            if (actual_context.get('kind')!='home' or (consumed and consumed['status']=='interrupted')
                    or (consumed['input_id'] if consumed else None)!=source['input_id']
                    or hashlib.sha256(instruction.encode()).hexdigest()!=source['message_digest']
                    or not any(item.get('type')=='creation_request_resumed' and item['source']==source
                        and item['request_id']==resume['request_id']
                        and (item.get('source_task_event_id')==resume['source_task_event_id'] if resume.get('kind')=='source_task'
                            else item['window_id']==resume['window_id'])
                        and {'root_id':root['id'],'revision':resume['adopted_revision']} in item['goals'] for item in current_events)):
                return False
        elif latest is None or latest["id"] != origin_id:
            return False
        if adoption:
            origin = conn.execute("SELECT events_json,status FROM assistant_conversation_turns WHERE id=?",
                (origin_id,)).fetchone()
            consumed = latest_consumed_input(json.loads(origin["events_json"]))
            source_task = adoption.get('kind') == 'source_task'
            allowed = {'completed', 'failed'} if source_task else {'completed'}
            if (origin["status"] not in allowed or consumed and consumed["status"] == "interrupted"
                    or (consumed["input_id"] if consumed else None) != adoption["source"].get("input_id")):
                return False
            if source_task and resume is None and not any(item['event_id'] == adoption['event_id']
                    for item in ConversationRepository._committed_source_task_inputs(conn, origin_id)):
                return False
        goal=root["goal"]
        prior_resumed_input=(resume is not None and resume['prior_business_input']=={
            'input_id':goal.get('source_input_id'),'input_turn_id':goal.get('source_input_turn_id')})
        if goal.get("source_input_id") and not prior_resumed_input:
            owner=conn.execute("SELECT t.events_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                "WHERE t.id=? AND t.conversation_id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                (goal["source_input_turn_id"],root["conversation_id"],goal["workspace_id"],goal["member_id"])).fetchone()
            consumed=latest_consumed_input(json.loads(owner["events_json"])) if owner else None
            if consumed is None or consumed["input_id"] != goal["source_input_id"] or consumed["status"] == "interrupted":
                return False
        return True

    def task_result_source(self, turn_id: str, workspace_id: str, member_id: str, task_id: str, *,
                           input_id: str | None = None, input_turn_id: str | None = None) -> dict:
        """Restore a result's fixed receipt; this grants no permission to write."""
        with self._connect() as conn:
            row = conn.execute("SELECT t.*,r.request_context_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id WHERE t.id=? "
                "AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                (turn_id,workspace_id,member_id)).fetchone()
            if row is None:
                raise ValueError("结果不属于原助手轮次")
            context = json.loads(row["request_context_json"])
            original = row["user_message"]
            if input_id:
                inherited = (context.get("source_kind") == "business_event"
                    and (context.get("source_input_id"),context.get("source_input_turn_id")) == (input_id,input_turn_id))
                if input_turn_id != turn_id and not inherited:
                    raise ValueError("结果输入不属于该工具轮次")
                owner = conn.execute("SELECT t.events_json FROM assistant_conversation_turns t "
                    "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id WHERE t.id=? "
                    "AND t.conversation_id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                    (input_turn_id,row["conversation_id"],workspace_id,member_id)).fetchone()
                receipt = next((item for item in json.loads(owner["events_json"]) if item.get("type") == "assistant_input"
                    and item["input_id"] == input_id and item["status"] in {"consumed","completed","interrupted"}),None) if owner else None
                if receipt is None:
                    raise ValueError("结果输入没有实际消费回执")
                if inherited:
                    original = context["goal_instruction"]
                else:
                    context, original = receipt["request_context"], receipt["message"]
            elif input_turn_id or context.get("source_input_id"):
                raise ValueError("结果缺少原输入归属")
            elif context.get("source_kind") == "business_event":
                root = conn.execute("SELECT user_message FROM assistant_conversation_turns WHERE id=? AND conversation_id=?",
                    (context["original_turn_id"],row["conversation_id"])).fetchone()
                original = context.get("goal_instruction",root["user_message"])
            if context.get("kind") != "task" or context.get("task_id") != task_id:
                raise ValueError("结果不属于原任务快照")
            return {"context":context,"raw_command":original,"conversation_id":row["conversation_id"],
                **({"input_id":input_id,"input_turn_id":input_turn_id} if input_id else {})}

    @staticmethod
    def _write_goal(conn: sqlite3.Connection, root: dict, goal: dict) -> None:
        result = json.loads(conn.execute("SELECT result_json FROM assistant_conversation_turns WHERE id=?",
                                        (root["id"],)).fetchone()["result_json"] or "{}")
        result["goal_continuation"] = goal
        conn.execute("UPDATE assistant_conversation_turns SET result_json=?,updated_at=? WHERE id=?",
                     (json.dumps(result, ensure_ascii=False), _now(), root["id"]))

    @staticmethod
    def _goal_revision_matches(root: dict | None, expected: dict | None) -> bool:
        return bool(root and (expected is None or
            (root["goal"].get("revision", 0), root["goal"].get("source_input_id"), root["goal"].get("handled_event_ids")) ==
            (expected.get("revision", 0), expected.get("source_input_id"), expected.get("handled_event_ids"))))

    @staticmethod
    def _goal_root(conn: sqlite3.Connection, turn_id: str) -> dict | None:
        source = conn.execute("SELECT r.request_context_json FROM assistant_conversation_request_receipts r "
                              "WHERE r.turn_id=? AND r.outcome='consumed'", (turn_id,)).fetchone()
        if source is None:
            return None
        context = json.loads(source["request_context_json"])
        root_id = context.get("original_turn_id", turn_id) if context.get("source_kind") == "business_event" else turn_id
        row = conn.execute("SELECT t.*,r.workspace_id,r.member_id,r.request_context_json FROM assistant_conversation_turns t "
                           "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                           "WHERE t.id=? AND r.outcome='consumed'", (root_id,)).fetchone()
        if row is None:
            return None
        result = json.loads(row["result_json"] or "{}")
        goal = result.get("goal_continuation")
        if not goal:
            return None
        return {**dict(row), "context": goal["request_context"] if goal.get("source_input_id") else json.loads(row["request_context_json"]), "goal": goal}

    @classmethod
    def _invalidate_conversation_goals(cls, conn: sqlite3.Connection, conversation_id: str, reason: str) -> None:
        rows = conn.execute("SELECT id FROM assistant_conversation_turns WHERE conversation_id=? "
                            "AND json_extract(result_json,'$.goal_continuation.status') IN "
                            "('running','waiting_result','waiting_adoption','waiting_identity','waiting_unknown')",
                            (conversation_id,)).fetchall()
        for row in rows:
            root = cls._goal_root(conn, row["id"])
            if root:
                cls._write_goal(conn, root, {**root["goal"], "status": "invalidated", "waiting_reason": reason,
                                           "unfinished_steps": []})

    def record_script_window_request(self, turn_id: str, workspace_id: str, member_id: str,
                                     task_id: str, window: dict) -> bool:
        """Save a verified request locator before model completion, without adoption."""
        if window.get('task_id') != task_id or window.get('kind') != 'script_window_request':
            raise ValueError('文案窗口回执不属于原任务')
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            try:
                origin = self._task_turn_source(conn, turn_id, workspace_id, member_id, task_id)
            except ValueError:
                return False  # A late tool result cannot reopen or rebind its turn.
            if any(window.get(key) != origin.get(key) for key in ('input_id', 'input_turn_id')):
                return False
            row = conn.execute('SELECT events_json,result_json FROM assistant_conversation_turns WHERE id=?',
                               (turn_id,)).fetchone()
            events = json.loads(row['events_json'])
            event = {'type': 'script_window_request_recorded', 'request': window}
            if event not in events:
                events.append(event)
            result = json.loads(row['result_json'] or '{}')
            result['response'] = {**result.get('response', {}), 'script_window_request': window}
            conn.execute('UPDATE assistant_conversation_turns SET events_json=?,result_json=?,updated_at=? '
                         "WHERE id=? AND status='running'",
                         (json.dumps(events, ensure_ascii=False), json.dumps(result, ensure_ascii=False), _now(), turn_id))
        return True

    def record_task_execution(self, turn_id: str, workspace_id: str, member_id: str,
                              task_id: str, execution_status: dict, *, current_source: bool = True, input_id: str | None = None) -> bool:
        """Preserve a host-verified execution receipt before the model can finish."""
        job_id = execution_status["job"]["id"]
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT t.result_json,t.events_json,r.request_context_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id WHERE t.id=? "
                "AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                (turn_id, workspace_id, member_id)).fetchone()
            if row is None or json.loads(row["request_context_json"]).get("task_id") != task_id:
                raise ValueError("制作回执不属于原助手任务轮次")
            result = json.loads(row["result_json"] or "{}")
            actions = result.get("goal_business_actions", [])
            proof = {"kind": "execution_status", "id": job_id, **({"input_id":input_id} if input_id else {})}
            if proof not in actions:
                actions = [*actions, proof]
            result["goal_business_actions"] = actions
            # A verified acceptance can arrive after the text reply was committed.
            result.pop("reply_only", None)
            active = latest_consumed_input(json.loads(row["events_json"]))
            current_input_id = active["input_id"] if active else json.loads(row["request_context_json"]).get("source_input_id")
            if input_id == current_input_id:
                result["response"] = {**result.get("response", {}), "execution_status": execution_status}
            conn.execute("UPDATE assistant_conversation_turns SET result_json=?,updated_at=? WHERE id=?",
                (json.dumps(result, ensure_ascii=False), _now(), turn_id))
            if current_source:
                self._register_task_goal(conn, turn_id, running_execution=True)
            else:
                root = self._goal_root(conn, turn_id)
                if (root and root["goal"].get("source_input_id") == input_id
                        and root["goal"]["status"] not in GOAL_TERMINAL_STATUSES):
                    self._write_goal(conn, root, {**root["goal"], "status": "invalidated",
                        "waiting_reason": "unrelated_timeline_change", "unfinished_steps": []})
        return True

    def resume_creation_request(self, workspace_id, member_id, turn_id, input_id, request_id, *,
                                validate_instruction, validate, seal):
        """The adopted roots and the new human origin commit in one owner writer."""
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            row=conn.execute("SELECT t.*,r.request_context_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                "JOIN assistant_conversations c ON c.id=t.conversation_id "
                "WHERE t.id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed' "
                "AND c.workspace_id=r.workspace_id AND c.member_id=r.member_id",(turn_id,workspace_id,member_id)).fetchone()
            if row is None or row['status']!='running' or not row['user_message']:
                raise ValueError('继续任务组必须来自当前真人首页回合')
            events=json.loads(row['events_json'])
            latest=latest_consumed_input(events)
            current=active_input(events)
            context=current['request_context'] if current else json.loads(row['request_context_json'])
            if (context.get('kind')!='home' or (latest and latest['status']=='interrupted')
                    or (current['input_id'] if current else None)!=input_id):
                raise ValueError('当前输入或home身份已变化，没有沿旧输入恢复任务')
            latest_turn=conn.execute("SELECT id FROM assistant_conversation_turns WHERE conversation_id=? "
                "AND user_message!='' ORDER BY sequence DESC LIMIT 1",(row['conversation_id'],)).fetchone()
            if latest_turn['id']!=turn_id:
                raise ValueError('当前真人要求已变化，没有恢复旧请求')
            message=current['message'] if current else row['user_message']
            validate_instruction(message)
            source={'kind':'conversation_input','turn_id':turn_id,'conversation_id':row['conversation_id'],
                'member_id':member_id,'input_id':input_id,'message_digest':hashlib.sha256(message.encode()).hexdigest()}
            query="""SELECT r.id,r.goal,w.id AS window_id,w.input_fingerprint,COUNT(t.id) AS task_count
                FROM assistant_conversation_turns t JOIN assistant_conversation_request_receipts a ON a.turn_id=t.id
                JOIN creation_requests r ON r.id=json_extract(t.result_json,'$.goal_continuation.creation_adoption.request_id')
                JOIN creation_request_windows w ON w.id=json_extract(t.result_json,'$.goal_continuation.creation_adoption.window_id')
                AND w.request_id=r.id AND w.status='confirmed' AND r.current_window_id=w.id
                WHERE t.conversation_id=? AND a.workspace_id=? AND a.member_id=?
                AND r.workspace_id=a.workspace_id AND r.owner_user_id=a.member_id """
            parameters=[row['conversation_id'],workspace_id,member_id]
            if request_id is not None:
                query+=' AND r.id=?'
                parameters.append(request_id)
            groups=[dict(item) for item in conn.execute(query+' GROUP BY r.id,w.id ORDER BY r.id LIMIT 21',parameters)]
            source_query="""SELECT t.id FROM assistant_conversation_turns t
                JOIN assistant_conversation_request_receipts a ON a.turn_id=t.id
                WHERE t.conversation_id=? AND a.workspace_id=? AND a.member_id=?
                AND json_extract(t.result_json,'$.goal_continuation.creation_adoption.kind')='source_task'"""
            source_parameters=[row['conversation_id'],workspace_id,member_id]
            if request_id is not None:
                source_query+=" AND json_extract(t.result_json,'$.goal_continuation.creation_adoption.request_id')=?"
                source_parameters.append(request_id)
            source_groups={}
            for candidate in conn.execute(source_query+' ORDER BY t.id LIMIT 21',source_parameters):
                root=self._goal_root(conn,candidate['id'])
                goal=root['goal']
                adoption=goal['creation_adoption']
                if self._source_task_adoption_current(conn,adoption,workspace_id,member_id,goal['task_id']):
                    source_groups[adoption['event_id']]={'kind':'source_task','id':adoption['request_id'],
                        'event_id':adoption['event_id'],'task_id':goal['task_id'],'goal':goal['original_instruction'],
                        'input_fingerprint':adoption['input_fingerprint'],'task_count':1}
            groups.extend(source_groups.values())
            if not groups:
                return {'status':'blocked','request_id':None,'tasks':[],'reason':'本对话没有可核实的已采用任务组'}
            if len(groups)!=1:
                return {'status':'needs_selection','request_id':None,'tasks':[],
                    'candidates':[{'request_id':item['id'],'title':item['goal'][:80],'task_count':item['task_count']} for item in groups[:20]],
                    'reason':'同一对话存在多个已采用任务组，请明确选择；没有按最近或名称猜测'}
            group=groups[0]
            request_id=group['id']
            source_task=group.get('kind')=='source_task'
            if source_task:
                root_rows=conn.execute("SELECT t.id FROM assistant_conversation_turns t "
                    "JOIN assistant_conversation_request_receipts a ON a.turn_id=t.id "
                    "WHERE t.conversation_id=? AND a.workspace_id=? AND a.member_id=? "
                    "AND json_extract(t.result_json,'$.goal_continuation.creation_adoption.kind')='source_task' "
                    "AND json_extract(t.result_json,'$.goal_continuation.creation_adoption.event_id')=? ORDER BY t.id LIMIT 2",
                    (row['conversation_id'],workspace_id,member_id,group['event_id'])).fetchall()
                task_ids={group['task_id']}
                resume_binding={'kind':'source_task','source_task_event_id':group['event_id']}
            else:
                root_rows=conn.execute("SELECT t.id FROM assistant_conversation_turns t WHERE t.conversation_id=? "
                    "AND json_extract(t.result_json,'$.goal_continuation.creation_adoption.request_id')=? "
                    "AND json_extract(t.result_json,'$.goal_continuation.creation_adoption.window_id')=? ORDER BY t.id LIMIT 9",
                    (row['conversation_id'],request_id,group['window_id'])).fetchall()
                task_ids={item['task_id'] for item in conn.execute('SELECT task_id FROM creation_request_items WHERE window_id=?',(group['window_id'],))}
                resume_binding={'window_id':group['window_id']}
            roots=[self._goal_root(conn,item['id']) for item in root_rows]
            if not 1<=len(roots)<=8 or (source_task and len(roots)!=1) or {root['goal']['task_id'] for root in roots}!=task_ids:
                return {'status':'blocked','request_id':request_id,'tasks':[],'reason':'已采用窗口与持久目标集合不完整，未重建任务'}
            outcomes=[]
            proofs=[]
            changed=False
            for root in roots:
                goal=root['goal']
                task_id=goal['task_id']
                if goal['creation_adoption'].get('input_fingerprint')!=group['input_fingerprint']:
                    outcomes.append({'task_id':task_id,'status':'blocked','reason':'原窗口采用摘要已变化'})
                    continue
                checked=validate(conn,goal,context)
                if checked['status']!='ready':
                    outcomes.append({'task_id':task_id,**{key:checked[key] for key in ('status','reason') if key in checked}})
                    continue
                previous=goal.get('creation_resume')
                if previous and previous['source']==source:
                    outcomes.append({'task_id':task_id,'status':'already_running'})
                    continue
                task_context=checked['context']
                revision=goal.get('revision',0)+1
                resumed={**goal,'revision':revision,'status':'waiting_result','waiting_reason':'reconcile_original_business_before_resume',
                    'original_instruction':goal['original_instruction']+'\n\n当前真人继续要求：\n'+message,
                    'request_context':task_context,'target_snapshot':task_context['target_snapshot'],
                    'creation_resume':{'request_id':request_id,**resume_binding,'source':source,
                        'adopted_revision':revision,'previous_turn_id':goal['current_turn_id'],
                        'prior_business_input':{'input_id':goal.get('source_input_id'),'input_turn_id':goal.get('source_input_turn_id')}},
                    'unfinished_steps':['read_original_request_result','complete_original_instruction'],
                    'next_checkpoint':'read_original_request_result'}
                self._write_goal(conn,root,resumed)
                seal(conn,goal,resumed,task_context)
                group_id=group['event_id'] if source_task else group['window_id']
                event_id='creation-resumed:'+hashlib.sha256(json.dumps([root['id'],source,request_id,group_id],sort_keys=True).encode()).hexdigest()
                root_events=json.loads(root['events_json'])
                root_events.append({'type':'business_result','event_id':event_id,'phase':'creation_resume','status':'confirmed',
                    'task_id':task_id,'request_id':request_id,**resume_binding,
                    'base_version_id':resumed['target_snapshot']['timeline_version_id'],
                    'result_version_id':resumed['target_snapshot']['timeline_version_id'],
                    **({'input_id':goal['source_input_id']} if goal.get('source_input_id') else {})})
                conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
                    (json.dumps(root_events,ensure_ascii=False),_now(),root['id']))
                proofs.append({'root_id':root['id'],'revision':revision})
                outcomes.append({'task_id':task_id,'status':'resumed',**({'reason':checked['reason']} if checked.get('reason') else {})})
                changed=True
            if proofs:
                events.append({'type':'creation_request_resumed','request_id':request_id,**resume_binding,
                    'source':source,'goals':proofs})
                conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
                    (json.dumps(events,ensure_ascii=False),_now(),turn_id))
            status=('resumed' if changed else 'completed' if all(item['status']=='completed' for item in outcomes)
                else 'already_running' if any(item['status']=='already_running' for item in outcomes) else 'blocked')
            return {'status':status,'request_id':request_id,'tasks':outcomes}

    def register_task_goal(self, turn_id: str, *, running_execution: bool = False) -> dict | None:
        """Attach execution checkpoints to a real user's existing task turn.

        This is neither another task nor a model-authored authorization. The
        immutable request receipt continues to own the original instruction.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            return self._register_task_goal(conn, turn_id, running_execution=running_execution)

    def record_task_script_adoption(self, turn_id: str, workspace_id: str, member_id: str, task_id: str, *,
                                    script_id: str, script_version: str, source: dict) -> bool:
        """Record the host-verified adoption, never a model claim of progress."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT t.*,r.request_context_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id WHERE t.id=? "
                "AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                (turn_id, workspace_id, member_id)).fetchone()
            if row is None or row["status"] != "running" or source["conversation_id"] != row["conversation_id"]:
                return False
            context = json.loads(row["request_context_json"])
            events = json.loads(row["events_json"])
            active = active_input(events)
            actual_context = active["request_context"] if active else context
            input_id = active["input_id"] if active else context.get("source_input_id")
            if (actual_context.get("kind"), actual_context.get("task_id"), input_id) != (
                    "task", task_id, source.get("input_id")):
                return False
            proof = {"kind": "script_adoption", "id": script_id, "version": script_version,
                     **({"input_id": input_id} if input_id else {})}
            result = json.loads(row["result_json"] or "{}")
            proofs = result.get("goal_business_actions", [])
            if proof not in proofs:
                result["goal_business_actions"] = [*proofs, proof]
            snapshot = actual_context.get("target_snapshot", {})
            event = {"type": "business_result", "event_id": f"script-adopted:{task_id}:{script_id}:{script_version}",
                "phase": "script_adoption", "status": "confirmed", "task_id": task_id,
                "script_id": script_id, "script_version": script_version,
                "base_version_id": snapshot.get("timeline_version_id"), "result_version_id": snapshot.get("timeline_version_id"),
                **({"input_id": input_id} if input_id else {})}
            if event not in events:
                events.append(event)
            conn.execute("UPDATE assistant_conversation_turns SET events_json=?,result_json=?,updated_at=? WHERE id=?",
                (json.dumps(events, ensure_ascii=False), json.dumps(result, ensure_ascii=False), _now(), turn_id))
            return True

    def bind_source_task_input(self, source, payload, *, verify_source):
        """Freeze one consumed source request before filesystem or identity work."""
        if source['kind'] != 'conversation_input' or source['request_id'] != payload['request_id']:
            raise ValueError('原片请求身份与原输入不一致')
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if verify_source(conn) != source:
                raise ValueError('原片请求的当前输入已变化')
            original = self.read_source_task_input(source['workspace_id'], source['member_id'],
                source['request_id'], connection=conn)
            value = {'source': source, 'payload': payload}
            if original is not None:
                if original != value:
                    raise ValueError('原片请求 UUID 已绑定不同的输入或完整参数')
                return original
            row = conn.execute("SELECT t.events_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                "JOIN assistant_conversations c ON c.id=t.conversation_id "
                "WHERE t.id=? AND t.conversation_id=? AND r.workspace_id=? AND r.member_id=? "
                "AND c.workspace_id=r.workspace_id AND c.member_id=r.member_id AND r.outcome='consumed'",
                (source['turn_id'], source['conversation_id'], source['workspace_id'], source['member_id'])).fetchone()
            if row is None:
                raise ValueError('原片请求没有真实成员已消费的对话出处')
            events = json.loads(row['events_json'])
            events.append({'type': 'source_task_input', **value})
            conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
                (json.dumps(events, ensure_ascii=False, allow_nan=False), _now(), source['turn_id']))
            return value

    def read_source_task_input(self, workspace_id, member_id, request_id, *, connection=None):
        """Read the original body even after its turn stopped or the app restarted."""
        with (self._connect() if connection is None else nullcontext(connection)) as conn:
            rows = conn.execute("SELECT e.value FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                "JOIN assistant_conversations c ON c.id=t.conversation_id, json_each(t.events_json) e "
                "WHERE r.workspace_id=? AND r.member_id=? AND r.outcome='consumed' "
                "AND c.workspace_id=r.workspace_id AND c.member_id=r.member_id "
                "AND json_extract(e.value,'$.type')='source_task_input' "
                "AND json_extract(e.value,'$.source.workspace_id')=r.workspace_id "
                "AND json_extract(e.value,'$.source.member_id')=r.member_id "
                "AND json_extract(e.value,'$.source.turn_id')=t.id "
                "AND json_extract(e.value,'$.source.conversation_id')=t.conversation_id "
                "AND json_extract(e.value,'$.source.request_id')=?", (workspace_id, member_id, request_id)).fetchall()
        if not rows:
            return None
        if len(rows) != 1:
            raise ValueError('原片请求存在多个输入锚点，不能猜测原参数')
        event = json.loads(rows[0][0])
        return {'source': event['source'], 'payload': event['payload']}

    @staticmethod
    def _source_task_adoption_current(conn, adoption, workspace_id, member_id, task_id):
        """Check the original source receipt and adopted Plan on this connection."""
        from app.creation.source_task_use_case import source_task_binding_matches

        event = conn.execute("SELECT payload_json FROM task_events WHERE workspace_id=? AND task_id=? "
            "AND id=? AND event_type='source_task_created'", (workspace_id, task_id, adoption['event_id'])).fetchone()
        task_row = conn.execute('SELECT payload FROM creation_tasks WHERE workspace_id=? AND id=?',
            (workspace_id, task_id)).fetchone()
        if event is None or task_row is None:
            return False
        payload, task = json.loads(event[0]), json.loads(task_row[0])
        receipt, source = payload['receipt'], payload['source']
        plan_row = conn.execute('SELECT payload FROM creation_plans WHERE workspace_id=? AND id=?',
            (workspace_id, task['plan_id'])).fetchone()
        if plan_row is None:
            return False
        plan = json.loads(plan_row[0])
        adopted = plan.get('adoption') or {}
        digest = hashlib.sha256(json.dumps({'inputs': payload['inputs'], 'source': source},
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        return (adoption['kind'] == 'source_task'
            and source.get('kind') == 'conversation_input' and source['member_id'] == member_id
            and source == adoption['source'] and source['request_id'] == adoption['request_id']
            and receipt['request_id'] == payload['inputs']['request_id'] == adoption['request_id']
            and receipt['task_id'] == task['id'] == task_id and task['workspace_id'] == workspace_id
            and receipt['plan_id'] == task['plan_id'] == plan['id'] == adoption['plan_id']
            and plan['workspace_id'] == workspace_id and plan['creation_task_id'] == task_id
            and task['owner_user_id'] == plan['owner_user_id'] == member_id and plan['status'] == 'confirmed'
            and task['confirmed_script_id'] is None and task['narration_cache_key'] is None
            and payload['input_digest'] == digest == adoption['input_fingerprint']
            and adopted.get('kind') == 'delegated_system' and adopted.get('member_id') == member_id
            and adopted.get('version') == digest and adopted.get('authorization_source') == source
            and source_task_binding_matches(conn, workspace_id=workspace_id, task_id=task_id, plan_id=plan['id'],
                member_id=member_id, source_event_id=adoption['event_id'],
                original=receipt['source_media'], current=plan.get('source_media')))

    def register_creation_task_goals(self, source_turn_id: str, workspace_id: str, member_id: str,
                                     adoption: dict, task_contexts: list[dict]) -> list[str]:
        """Persist host-verified adopted tasks without inventing a user message.

        Production owns adoption; this repository owns only the originating
        consumed conversation receipt and its derived business checkpoints.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT t.*,r.request_context_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id WHERE t.id=? "
                "AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                (source_turn_id, workspace_id, member_id)).fetchone()
            source_task = adoption.get('kind') == 'source_task'
            allowed = {'completed', 'failed'} if source_task else {'completed'}
            if row is None or row["status"] not in allowed:
                return []
            source = adoption["source"]
            if (source["turn_id"] != source_turn_id or source["conversation_id"] != row["conversation_id"]
                    or source["member_id"] != member_id):
                raise ValueError("接续必须来自同一成员已消费的首页输入")
            events = json.loads(row["events_json"])
            consumed = latest_consumed_input(events)
            input_id = source.get("input_id")
            if (consumed["input_id"] if consumed else None) != input_id:
                return []
            if source_task and not any(item['event_id'] == adoption['event_id']
                    for item in self._committed_source_task_inputs(conn, source_turn_id)):
                return []
            context = consumed["request_context"] if consumed else json.loads(row["request_context_json"])
            instruction = consumed["message"] if consumed else row["user_message"]
            if context.get("kind") != "home" or source["message_digest"] != hashlib.sha256(instruction.encode()).hexdigest():
                raise ValueError("接续不能更改已保存首页输入的正文或作用域")
            latest = conn.execute("SELECT id FROM assistant_conversation_turns WHERE conversation_id=? "
                "AND user_message!='' ORDER BY sequence DESC LIMIT 1", (row["conversation_id"],)).fetchone()
            if latest is None or latest["id"] != source_turn_id:
                return []
            inherited_model_context = {}
            for key in ('llm_connection', 'implicit_llm_connection'):
                if key in context:
                    inherited_model_context[key] = context[key]
                    break
            registered = []
            for task_context in task_contexts:
                task_id = task_context["task_id"]
                task_context = {**task_context, **inherited_model_context}
                if source_task:
                    if not self._source_task_adoption_current(conn, adoption, workspace_id, member_id, task_id):
                        raise ValueError('原片任务采用回执与持久来源不一致')
                    current = conn.execute("SELECT json_extract(t.payload,'$.current_timeline_version_id'),v.sequence,"
                        "json_extract(t.payload,'$.stage') "
                        "FROM creation_tasks t LEFT JOIN timeline_versions v ON v.workspace_id=t.workspace_id "
                        "AND v.task_id=t.id AND v.id=json_extract(t.payload,'$.current_timeline_version_id') "
                        "WHERE t.workspace_id=? AND t.id=?", (workspace_id, task_id)).fetchone()
                    target = task_context['target_snapshot']
                    if tuple(current) != (target['timeline_version_id'], target['timeline_sequence'], task_context['stage']):
                        return []
                    identity = f"{source_turn_id}:{adoption['event_id']}:{input_id}:{task_id}"
                    root_id = str(uuid5(NAMESPACE_URL, 'yaohe-source-task-goal:' + identity))
                else:
                    identity = f"{source_turn_id}:{adoption['request_id']}:{adoption['window_id']}:{input_id}:{task_id}"
                    root_id = str(uuid5(NAMESPACE_URL, "yaohe-creation-goal:" + identity))
                existing = conn.execute("SELECT id FROM assistant_conversation_turns WHERE id=?", (root_id,)).fetchone()
                if existing is not None:
                    registered.append(root_id)
                    continue
                receipt = {**adoption, "turn_id": source_turn_id}
                reference_kinds = {'material', 'knowledge'} if source_task else {'material'}
                snapshot = {**task_context["target_snapshot"], "selected_references": [
                    item for item in context.get('target_snapshot', {}).get('selected_references', [])
                    if item['kind'] in reference_kinds]}
                task_context = {**task_context, "target_snapshot": snapshot}
                if source_task and context.get("knowledge_reference"):
                    task_context["knowledge_reference"] = context["knowledge_reference"]
                event_id = "creation-adopted:" + root_id
                event = {"type": "business_result", "event_id": event_id, "phase": "creation",
                    "status": "confirmed", "task_id": task_id, "request_id": adoption["request_id"],
                    **({'source_task_event_id': adoption['event_id']} if source_task else {'window_id': adoption['window_id']}),
                    "base_version_id": snapshot["timeline_version_id"],
                    "result_version_id": snapshot["timeline_version_id"]}
                goal = {"original_turn_id": root_id, "workspace_id": workspace_id, "member_id": member_id,
                    "task_id": task_id, "conversation_id": row["conversation_id"], "original_instruction": instruction,
                    "request_context": task_context, "target_snapshot": snapshot, "creation_adoption": receipt,
                    "status": "waiting_result", "waiting_reason": "continue_adopted_creation_task", "revision": 0,
                    "round_count": 0, "current_turn_id": root_id, "handled_event_ids": [],
                    "unfinished_steps": ["continue_adopted_creation_task", "complete_original_instruction"],
                    "next_checkpoint": "continue_adopted_creation_task"}
                sequence = conn.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM assistant_conversation_turns "
                    "WHERE conversation_id=?", (row["conversation_id"],)).fetchone()[0]
                now = _now()
                conn.execute("INSERT INTO assistant_conversation_turns "
                    "(id,conversation_id,sequence,user_message,assistant_text,status,events_json,result_json,created_at,updated_at) "
                    "VALUES(?,?,?,'',?,'completed',?,?,?,?)", (root_id, row["conversation_id"], sequence,
                    "任务已采用，等待接续制作。", json.dumps([event]),
                    json.dumps({"kind": "creation_task_adopted", "goal_continuation": goal}, ensure_ascii=False), now, now))
                conn.execute("INSERT INTO assistant_conversation_request_receipts "
                    "(client_request_id,conversation_id,workspace_id,member_id,scope_kind,scope_id,user_message,"
                    "expected_draft_version,request_context_json,outcome,turn_id,created_at) VALUES(?,?,?,?,?,?,'',0,?,'consumed',?,?)",
                    (root_id, row["conversation_id"], workspace_id, member_id, "task", task_id,
                    json.dumps(task_context, ensure_ascii=False), root_id, now))
                registered.append(root_id)
            return registered

    def _register_task_goal(self, conn: sqlite3.Connection, turn_id: str, *, running_execution: bool = False) -> dict | None:
        row = conn.execute("SELECT t.*,r.workspace_id,r.member_id,r.request_context_json "
                           "FROM assistant_conversation_turns t JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                           "WHERE t.id=? AND r.outcome='consumed'", (turn_id,)).fetchone()
        if row is None or row["status"] not in ({"running", "completed", "failed"} if running_execution else {"completed"}):
            return None
        original_context=json.loads(row["request_context_json"])
        root_id=original_context.get("original_turn_id",turn_id) if original_context.get("source_kind") == "business_event" else turn_id
        root_row=conn.execute("SELECT * FROM assistant_conversation_turns WHERE id=? AND conversation_id=?",
                              (root_id,row["conversation_id"])).fetchone()
        if root_row is None:
            return None
        previous=json.loads(root_row["result_json"] or "{}").get("goal_continuation")
        adoption=(previous or {}).get("creation_adoption")
        authorization_root=root_row
        if adoption and original_context.get("source_kind") == "business_event":
            if (previous["current_turn_id"] != turn_id
                    or (previous["workspace_id"],previous["member_id"],previous["task_id"])
                        != (row["workspace_id"],row["member_id"],original_context.get("task_id"))
                    or original_context.get("goal_revision",0) != previous.get("revision",0)
                        and previous.get("source_input_turn_id") != turn_id):
                return None
            # The claim freezes this task's prior instruction. Merge only this
            # child's consumed inputs, never intervening sibling-task inputs.
            authorization_root={**dict(root_row),"sequence":row["sequence"],
                "user_message":original_context["goal_instruction"]}
        authorization=input_goal_authorization(conn,authorization_root,row)
        if authorization and adoption and authorization["includes_root_instruction"]:
            authorization["authorization_inputs"]=[
                *[item for item in previous.get("authorization_inputs",[]) if item["turn_id"] != turn_id],
                *authorization["authorization_inputs"]]
            authorization["includes_root_instruction"]=previous.get("includes_root_instruction",True)
        if latest_consumed_input(json.loads(row["events_json"])) and authorization is None:
            return None
        context=authorization["request_context"] if authorization else original_context
        if (context.get("kind") != "task" or not context.get("task_id")
                or context["task_id"] != original_context.get("task_id")
                or (not authorization and (not row["user_message"] or context.get("source_kind")))):
            return None
        origin_goal={**(previous or {}),"workspace_id":row["workspace_id"],"member_id":row["member_id"],
            **({"source_input_id":authorization["source_input_id"],"source_input_turn_id":authorization["source_input_turn_id"]}
               if authorization else {})}
        if not self._goal_origin_current(conn,{"id":root_id,"conversation_id":row["conversation_id"],"goal":origin_goal}):
            return None
        result=json.loads(row["result_json"] or "{}")
        input_id=authorization["source_input_id"] if authorization else None
        if previous and previous.get("source_input_id") == input_id:
            return previous
        response=result.get("response",{})
        proofs=[proof for proof in result.get("goal_business_actions",[]) if proof.get("input_id") == input_id]
        execution=((response.get("execution_status") or {}).get("job") or {}).get("id")
        submitted_execution=any(proof["kind"] == "execution_status" and proof["id"] == execution for proof in proofs)
        submitted_script=any(proof["kind"] == "script_adoption" for proof in proofs)
        if running_execution and not submitted_execution:
            return None
        if authorization and not proofs:
            return None
        if not any(response.get(key) for key in ("media_job","edit_preview","edit_request")) and not submitted_execution and not submitted_script:
            return None
        waiting="waiting_adoption" if response.get("edit_preview") else "waiting_unknown" if (response.get("edit_request") or {}).get("status") in {"result_unknown","unknown"} else "waiting_result"
        if root_id == turn_id and not previous and not running_execution and self._verified_save_only(conn, turn_id, result):
            return None
        goal={"original_turn_id":root_id,"original_instruction":authorization["original_instruction"] if authorization else root_row["user_message"],
            "workspace_id":row["workspace_id"],"member_id":row["member_id"],"task_id":context["task_id"],
            "conversation_id":row["conversation_id"],"request_context":context,"target_snapshot":context.get("target_snapshot",{}),
            "status":waiting,"unfinished_steps":["await_real_adoption" if waiting == "waiting_adoption" else "observe_actual_result","complete_original_instruction"],
            "round_count":0,"handled_event_ids":[],"current_turn_id":turn_id,
            "revision":max((previous or {}).get("revision",0)+1,authorization["input_sequence"]) if authorization else 0,
            **({"creation_adoption":adoption} if adoption else {}),
            **({key:value for key,value in authorization.items() if key not in {"input_sequence","original_instruction","request_context"}} if authorization else {})}
        if (result.get("awaiting_device_for_edit") and not running_execution and not submitted_execution
                and not authorization and not previous and not response.get("media_job")
                and any(item["kind"] == "edit_request" for item in proofs)):
            goal["awaiting_device_for_edit"] = result["awaiting_device_for_edit"]
            goal["waiting_reason"] = "await_render_device_preparation"
        self._write_goal(conn,{"id":root_id},goal)
        return goal

    @staticmethod
    def _verified_save_only(conn, turn_id, result):
        response = result.get('response') or {}
        if result.get('awaiting_device_for_edit') or any(response.get(key) for key in (
                'media_job', 'edit_preview', 'execution_status', 'script_draft', 'timeline_restore',
                'quality_continuation', 'script_window_request', 'segment_revision',
                'storyboard_regeneration', 'script_tool', 'topic_candidates')):
            return False
        # A complete local edit was already verified when the turn was written.
        # Only the persisted field remains authoritative for historical turns.
        return bool(result.get('completed_local_edit'))

    def get_task_goal(self, turn_id: str) -> dict | None:
        with self._connect() as conn:
            root = self._goal_root(conn, turn_id)
        return root["goal"] if root else None

    def record_goal_output_checkpoint(self, turn_id: str, checkpoint: dict | None, *,
                                     production_result: dict | None = None, expected_goal: dict | None = None) -> bool:
        """A bounded host observation projection; never certifies the whole instruction."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = self._goal_root(conn, turn_id)
            if not self._goal_revision_matches(root, expected_goal) or root["goal"]["status"] in GOAL_TERMINAL_STATUSES:
                return False
            goal = dict(root["goal"])
            if checkpoint:
                goal["completed_output_checkpoint"] = checkpoint
            else:
                goal.pop("completed_output_checkpoint", None)
            if production_result is not None:
                goal["production_result"] = production_result
            if goal != root["goal"]:
                self._write_goal(conn, root, goal)
        return True

    @staticmethod
    def _source_slot_key(name: str, input_refs: list[dict]) -> str:
        # Source identity is its named output and fixed input revisions. Code
        # formatting, call IDs and job digests do not create a new output slot.
        inputs = sorted(input_refs, key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":")))
        return hashlib.sha256(json.dumps([name, inputs], sort_keys=True, separators=(",", ":"),
            ensure_ascii=False).encode()).hexdigest()

    def record_goal_completed_sources(self, turn_id: str, slots: list[dict], *, expected_goal: dict | None = None) -> bool:
        """Store only source facts verified by the host's actual job/artifact reader."""
        completed = {}
        required = {"name", "requested_output", "input_refs", "job_id", "source_ref", "artifact_id", "sha256",
                    "size_bytes", "width", "height", "base_version_id"}
        for slot in slots:
            if not required.issubset(slot) or slot["name"] != slot["requested_output"]["name"]:
                raise ValueError("已完成来源缺少实际输出声明与登记事实")
            key = self._source_slot_key(slot["name"], slot["input_refs"])
            # The earliest actual success remains the canonical result of a
            # fulfilled slot; duplicate later programs cannot replace it.
            completed.setdefault(key, {**slot, "slot_key": key})
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = self._goal_root(conn, turn_id)
            if not self._goal_revision_matches(root, expected_goal) or root["goal"]["status"] in GOAL_TERMINAL_STATUSES:
                return False
            completed_slots = list(completed.values())
            if root["goal"].get("completed_source_slots") != completed_slots:
                self._write_goal(conn, root, {**root["goal"], "completed_source_slots": completed_slots})
        return True

    def completed_goal_source(self, turn_id: str, *, requested_outputs: list[dict], input_refs: list[dict]) -> dict | None:
        """Find an already fulfilled slot for this bound automatic child only.

        The API must still verify current source access and actual artifact hash
        before returning the original receipt. This is not a synthetic success.
        """
        if len(requested_outputs) != 1:
            return None  # Existing media-script contract produces one PNG.
        with self._connect() as conn:
            root = self._goal_root(conn, turn_id)
            receipt = conn.execute("SELECT request_context_json FROM assistant_conversation_request_receipts WHERE turn_id=?",
                                   (turn_id,)).fetchone()
            turn = conn.execute("SELECT status FROM assistant_conversation_turns WHERE id=?", (turn_id,)).fetchone()
            if (root is None or receipt is None or turn["status"] != "running"
                    or json.loads(receipt["request_context_json"]).get("source_kind") != "business_event"
                    or root["goal"]["status"] != "running" or root["goal"]["current_turn_id"] != turn_id):
                return None
            key = self._source_slot_key(requested_outputs[0]["name"], input_refs)
            return next((slot for slot in root["goal"].get("completed_source_slots", []) if slot["slot_key"] == key), None)

    def goal_event_candidates(self, *, limit: int = 8) -> list[dict]:
        """Round-robin a bounded page of active goals, including empty waiters."""
        candidates = []
        with self._connect() as conn:
            active = ("SELECT id,created_at FROM assistant_conversation_turns WHERE "
                      "json_extract(result_json,'$.goal_continuation.status') IN "
                      "('running','waiting_result','waiting_adoption','waiting_identity','waiting_unknown') "
                      "AND json_extract(result_json,'$.goal_continuation.waiting_reason') IS NOT ? ")
            cursor = self._goal_candidate_cursor
            roots = conn.execute(active + ("AND (created_at,id) > (?,?) " if cursor else "")
                + "ORDER BY created_at,id LIMIT ?", (_EXPLICIT_RENDER_WAIT, *cursor, limit)
                if cursor else (_EXPLICIT_RENDER_WAIT, limit)).fetchall()
            if cursor and len(roots) < limit:
                roots += conn.execute(active + "AND (created_at,id) <= (?,?) ORDER BY created_at,id LIMIT ?",
                                      (_EXPLICIT_RENDER_WAIT, *cursor, limit - len(roots))).fetchall()
            self._goal_candidate_cursor = (roots[-1]["created_at"], roots[-1]["id"]) if roots else None
            for root_row in roots:
                root = self._goal_root(conn, root_row["id"])
                if root is None:
                    continue
                if conn.execute("SELECT 1 FROM assistant_conversation_turns WHERE id=? AND status='running'",
                        (root['goal']['current_turn_id'],)).fetchone():
                    # Keep receipts durable, but let the current model turn
                    # retain its running authority until its safe boundary.
                    continue
                turns = conn.execute("SELECT t.id,t.status,t.events_json,t.result_json,r.request_context_json "
                                     "FROM assistant_conversation_turns t JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                                     "WHERE t.conversation_id=? AND t.sequence>=? ORDER BY t.sequence",
                                     (root["conversation_id"], root["sequence"])).fetchall()
                handled = {self._business_effect_key(event) for turn in turns for event in json.loads(turn["events_json"])
                           if event.get("event_id") in root["goal"]["handled_event_ids"]}
                handled.discard(None)
                for turn in turns:
                    context = json.loads(turn["request_context_json"])
                    if turn["id"] != root["id"] and context.get("original_turn_id") != root["id"]:
                        continue
                    if turn["status"] == "running":
                        continue
                    # One model turn can finish editing, rendering and observing
                    # before the projector runs. Consume those facts in causal
                    # order, independent of asynchronous receipt arrival.
                    events = sorted(json.loads(turn["events_json"]), key=lambda item:
                        {'execution': 1, 'observation': 2}.get(item.get('phase'), 0))
                    for event in events:
                        if event.get("phase") == "script_adoption":
                            # Once this input submitted execution, its real
                            # execution result owns the next wakeup.
                            actions = json.loads(turn["result_json"] or "{}").get("goal_business_actions", [])
                            if any(item["kind"] == "execution_status" and item.get("input_id") == event.get("input_id") for item in actions):
                                continue
                        if (event.get("type") == "business_result" and event.get("event_id")
                                and event["event_id"] not in root["goal"]["handled_event_ids"]
                                and self._business_effect_key(event) not in handled
                                and (event.get("input_id") == root["goal"].get("source_input_id")
                                    or any(event.get('input_id')==source['input_id']
                                        for source in root['goal'].get('retained_business_sources',[])))):
                            candidates.append({"root": root, "source_turn_id": turn["id"], "event": event})
                            break
                    if candidates and candidates[-1]["root"]["id"] == root["id"]:
                        break
        return candidates

    def update_goal_checkpoint(self, root_id: str, *, status: str, waiting_reason: str,
                               event_id: str | None = None, next_checkpoint: str | None = None,
                               expected_goal: dict | None = None, task_version: dict | None = None) -> bool:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = self._goal_root(conn, root_id)
            if not self._goal_revision_matches(root, expected_goal) or root["goal"]["status"] in GOAL_TERMINAL_STATUSES:
                return False
            if root["goal"].get("waiting_reason") == _EXPLICIT_RENDER_WAIT:
                return False
            goal = {**root["goal"], "status": status, "waiting_reason": waiting_reason}
            if task_version is not None:
                goal["target_snapshot"] = {**goal["target_snapshot"], **task_version}
            if event_id and event_id not in goal["handled_event_ids"]:
                goal["handled_event_ids"] = [*goal["handled_event_ids"], event_id]
            if status == "waiting_adoption":
                goal["unfinished_steps"] = ["await_real_adoption", "complete_original_instruction"]
                goal["next_checkpoint"] = "await_real_adoption"
            elif next_checkpoint is not None:
                goal["next_checkpoint"] = next_checkpoint
                goal["unfinished_steps"] = [next_checkpoint, "complete_original_instruction"]
            self._write_goal(conn, root, goal)
        return True

    def record_edit_goal_scope_denial(self, turn_id: str, *, expected_goal: dict,
                                      expected_reply: str, reply: str) -> bool:
        """Correct the device reply after its original authorization could not be bound."""
        version = expected_goal.get("awaiting_device_for_edit")
        if (expected_goal["current_turn_id"] != turn_id or expected_goal["status"] != "waiting_result"
                or expected_goal.get("waiting_reason") != "await_render_device_preparation" or not version):
            return False
        permission_wait = {**expected_goal, "status": "waiting_identity",
                           "waiting_reason": "interactive_identity_not_available"}
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = self._goal_root(conn, turn_id)
            if (root is None or root["id"] != turn_id or root["status"] != "completed"
                    or root["assistant_text"] != expected_reply or root["goal"] not in (expected_goal, permission_wait)
                    or not self._goal_origin_current(conn, root)):
                return False
            result = json.loads(root["result_json"])
            response = result.get("response") or {}
            if result.get("awaiting_device_for_edit") != version or response.get("reply") != expected_reply:
                return False
            if root["goal"] == expected_goal:
                result["goal_continuation"] = permission_wait
            result["response"] = {**response, "reply": reply}
            conn.execute("UPDATE assistant_conversation_turns SET result_json=?,assistant_text=?,updated_at=? WHERE id=?",
                (json.dumps(result, ensure_ascii=False), reply, _now(), turn_id))
        return True

    def stop_edit_device_wait(self, turn_id: str, conversation_id: str, workspace_id: str, member_id: str) -> bool:
        """Compete with the event claim in its transaction, never cancel a later job."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = self._goal_root(conn, turn_id)
            if not root or (root["id"], root["conversation_id"], root["workspace_id"], root["member_id"]) != (
                    turn_id, conversation_id, workspace_id, member_id):
                return False
            goal = root["goal"]
            if (root["status"] != "completed" or goal["current_turn_id"] != turn_id
                    or goal["status"] != "waiting_result" or not goal.get("awaiting_device_for_edit")
                    # The ready checkpoint precedes the atomic claim. The
                    # original turn still owns this wait until the claim wins.
                    or goal.get("waiting_reason") not in {"await_render_device_preparation", "continue_after_real_adoption",
                                                          _EXPLICIT_RENDER_WAIT}):
                return False
            self._write_goal(conn, root, {**goal, "status": "invalidated", "waiting_reason": "user_stopped",
                "unfinished_steps": [], "revision": goal["revision"] + 1})
            return True

    def invalidate_task_goal(self, turn_id: str, reason: str, *, expected_goal: dict | None = None) -> bool:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = self._goal_root(conn, turn_id)
            if not self._goal_revision_matches(root, expected_goal):
                return False
            self._write_goal(conn, root, {**root["goal"], "status": "invalidated", "waiting_reason": reason,
                                        "unfinished_steps": []})
        return True

    def claim_goal_event(self, candidate: dict, task_version: dict, *, max_rounds: int,
                         selection_context: dict | None = None, output_review: dict | None = None) -> dict | None:
        """Settle a bounded source delivery or claim one continuation turn.

        The event is consumed before any model/HTTP side effect. An interrupted
        claim is not replayed; only a new actual business result can advance it.
        """
        root_id, event = candidate["root"]["id"], candidate["event"]
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = self._goal_root(conn, root_id)
            if root is None or root["goal"]["status"] not in {"running", "waiting_result", "waiting_adoption", "waiting_identity", "waiting_unknown"}:
                return None
            goal = root["goal"]
            if goal.get("waiting_reason") == _EXPLICIT_RENDER_WAIT:
                return None
            expected=candidate["root"]["goal"]
            # A second worker may have consumed another projection of this
            # result since the candidate scan. Re-scan before scheduling AI.
            if not self._goal_revision_matches(root, expected) or event["event_id"] in goal["handled_event_ids"]:
                return None
            if (not goal.get("source_input_id") and not goal.get("creation_adoption") and root["status"] == "completed"
                    and self._verified_save_only(conn, root_id, json.loads(root["result_json"] or "{}"))):
                self._write_goal(conn, root, {**goal, "status": "edit_saved", "unfinished_steps": [], "next_checkpoint": None,
                                             "waiting_reason": None})
                return None
            if event.get("input_id") != goal.get("source_input_id") and not any(
                    event.get("input_id") == source["input_id"] for source in goal.get("retained_business_sources", [])):
                return None
            if not self._goal_origin_current(conn, root):
                self._write_goal(conn, root, {**goal, "status": "invalidated", "waiting_reason": "new_user_instruction"})
                return None
            if conn.execute("SELECT 1 FROM assistant_conversation_turns WHERE conversation_id=? AND status='running'",
                            (root["conversation_id"],)).fetchone():
                return None
            event_source = conn.execute("SELECT events_json,result_json FROM assistant_conversation_turns WHERE id=? AND conversation_id=?",
                                        (candidate["source_turn_id"], root["conversation_id"])).fetchone()
            source_root = self._goal_root(conn, candidate["source_turn_id"])
            if (event_source is None or source_root is None or source_root["id"] != root_id
                    or (source_root["workspace_id"], source_root["member_id"]) != (root["workspace_id"], root["member_id"])
                    or event not in json.loads(event_source["events_json"])):
                raise ValueError("接续只能消费已经核实并持久化的业务事件")
            source_delivery = self._source_delivery_settlement(conn, root, event, event_source, task_version, output_review)
            if source_delivery is False:
                return None
            if source_delivery is None and goal["round_count"] >= max_rounds:
                self._write_goal(conn, root, {**goal, "status": "limit_reached", "waiting_reason": "bounded_model_rounds"})
                return None
            turn_id = str(uuid5(NAMESPACE_URL, f"yaohe-goal:{root_id}:{goal['revision']}:{event['event_id']}" if goal.get("source_input_id") else f"yaohe-goal:{root_id}:{event['event_id']}"))
            bound_context=goal['request_context'] if goal.get('creation_resume') else root['context']
            context = {**bound_context, **(selection_context or {}),
                       "expected_timeline_version_id": task_version["timeline_version_id"],
                       "expected_timeline_sequence": task_version["timeline_sequence"],
                       "source_kind": "business_event", "original_turn_id": root_id,
                       "source_turn_id": candidate["source_turn_id"], "business_event_id": event["event_id"],
                       "goal_revision":goal.get("revision",0), "goal_instruction":goal["original_instruction"],
                       **({"source_input_id":goal["source_input_id"],"source_input_turn_id":goal["source_input_turn_id"]} if goal.get("source_input_id") else {}),
                       "target_snapshot": {**bound_context.get("target_snapshot", {}), **task_version}}
            sequence = conn.execute("SELECT COALESCE(MAX(sequence),0)+1 FROM assistant_conversation_turns WHERE conversation_id=?",
                                    (root["conversation_id"],)).fetchone()[0]
            now = _now()
            source_event = {"type": "goal_continuation_started", "source_kind": "business_event",
                            "original_turn_id": root_id, "source_turn_id": candidate["source_turn_id"], "event_id": event["event_id"]}
            reply, turn_status, result = "", "running", None
            if source_delivery is not None:
                reply, turn_status = source_delivery["reply"], "completed"
                response = {"reply": reply, "turn_id": turn_id, "provider": "local", "model": "本机处理"}
                result = {"kind": "task_turn", "response": response, "goal_business_actions": []}
                if source_delivery["execution"] is not None:
                    response["execution_status"] = source_delivery["execution"]
                if source_delivery["status"] == "production_completed" and source_delivery["execution"] is not None:
                    result["source_delivery_quality_ref"] = {"workspace_id": goal["workspace_id"], "task_id": goal["task_id"],
                        "result_version_id": event["result_version_id"]}
            conn.execute("INSERT INTO assistant_conversation_turns "
                         "(id,conversation_id,sequence,user_message,assistant_text,status,events_json,result_json,created_at,updated_at) "
                         "VALUES(?,?,?,'',?,?,?,?,?,?)",
                         (turn_id, root["conversation_id"], sequence, reply, turn_status, json.dumps([source_event]),
                          json.dumps(result, ensure_ascii=False) if result is not None else None, now, now))
            conn.execute("INSERT INTO assistant_conversation_request_receipts "
                         "(client_request_id,conversation_id,workspace_id,member_id,scope_kind,scope_id,user_message,"
                         "expected_draft_version,request_context_json,outcome,turn_id,created_at) VALUES(?,?,?,?,?,?,'',0,?,'consumed',?,?)",
                         (turn_id, root["conversation_id"], root["workspace_id"], root["member_id"], "task", root["context"]["task_id"],
                          json.dumps(context, ensure_ascii=False), turn_id, now))
            goal = {**goal, "status": "running", "round_count": goal["round_count"] + (source_delivery is None),
                    "target_snapshot": {**goal["target_snapshot"], **task_version}, "current_turn_id": turn_id,
                    "handled_event_ids": [*goal["handled_event_ids"], event["event_id"]],
                    "unfinished_steps": [goal.get("next_checkpoint", "evaluate_actual_result"), "complete_original_instruction"]}
            if source_delivery is not None:
                goal.update(status=source_delivery["status"], waiting_reason=source_delivery["reason"],
                    unfinished_steps=source_delivery["steps"],
                    next_checkpoint=next(iter(source_delivery["steps"]), None))
            checkpoint = goal.get("completed_output_checkpoint")
            if checkpoint and checkpoint.get("timeline_version_id") != goal["target_snapshot"].get("timeline_version_id"):
                goal.pop("completed_output_checkpoint")
            production = goal.get("production_result")
            if production and production.get("timeline_version_id") != goal["target_snapshot"].get("timeline_version_id"):
                goal.pop("production_result")
            self._write_goal(conn, root, goal)
        if source_delivery is not None:
            return {"turn_id": turn_id, "source_delivery_settled": True}
        return {"turn_id": turn_id, "conversation_id": root["conversation_id"], "goal": goal,
                "request_context": context, "event": event, "source_turn_id": candidate["source_turn_id"]}

    def _source_delivery_settlement(self, conn, root, event, event_source, task_version, output_review):
        from app.assistant.final_output_review import verified_output_report
        from app.assistant.adopted_source_delivery import (has_pending_source_delivery_input,
            source_delivery_action_in_transaction, source_delivery_execution_matches, source_delivery_quality,
            source_delivery_reply)

        goal = root["goal"]
        action = source_delivery_action_in_transaction(self, goal, event, connection=conn)
        report = verified_output_report(goal, event, task_version, output_review)
        if report is None and action not in {"save_only", "render_adopted"}:
            return None
        creation = event["phase"] == "creation"
        if action == "save_only" and not creation:
            return None

        def wait(status, reason):
            if (goal["status"], goal.get("waiting_reason")) != (status, reason):
                self._write_goal(conn, root, {**goal, "status": status, "waiting_reason": reason})
            return False

        if has_pending_source_delivery_input(self, goal, connection=conn):
            return wait("waiting_result", "await_source_delivery_input")
        if creation and action == "render_adopted":
            return None  # Submission still uses the guarded creation owner.
        if self.task_goal_input_authorized is None or not self.task_goal_input_authorized(goal, connection=conn):
            return wait("waiting_identity", "interactive_identity_not_available")
        version = conn.execute("""SELECT v.id,v.sequence FROM creation_tasks t JOIN timeline_versions v
            ON v.id=json_extract(t.payload,'$.current_timeline_version_id') AND v.workspace_id=t.workspace_id AND v.task_id=t.id
            WHERE t.workspace_id=? AND t.id=?""", (goal["workspace_id"], goal["task_id"])).fetchone()
        if (version is None or tuple(version) != (task_version["timeline_version_id"], task_version["timeline_sequence"])
                or report is None and version["id"] != event.get("result_version_id")):
            return wait("invalidated", "unrelated_timeline_change")
        if report is not None:
            return report
        result = json.loads(event_source["result_json"] or "{}")
        response = result.get("response") or {}
        steps = []
        execution = None
        if creation:
            reply, status, reason = "选段已采用，可以在作品中继续编辑。", "no_progress", "no_new_business_action"
        else:
            job = conn.execute("""SELECT id,status,input_digest,output_refs_json FROM job_runs WHERE workspace_id=? AND task_id=?
                AND kind='creation_task_execution' ORDER BY created_at DESC,id DESC LIMIT 1""",
                (goal["workspace_id"], goal["task_id"])).fetchone()
            execution = response.get("execution_status") or {}
            if (job is None or (job["id"], job["status"]) != (event["job_id"], event["status"])
                    or not source_delivery_execution_matches(event, execution, current_version_id=version["id"])
                    or execution["job"].get("input_digest") != job["input_digest"]):
                return wait("waiting_unknown", "read_original_request_result")
            if job["status"] == "succeeded":
                artifact = conn.execute("""SELECT 1 FROM timeline_versions v JOIN artifact_records a
                    ON a.workspace_id=v.workspace_id AND a.task_id=v.task_id AND a.kind='rendered_video'
                    AND a.logical_ref=json_extract(v.snapshot_json,'$.montage.output_path')
                    WHERE v.workspace_id=? AND v.task_id=? AND v.id=? AND v.parent_version_id=?
                    AND a.logical_ref IN (SELECT value FROM json_each(v.snapshot_json,'$.output_refs'))
                    AND a.logical_ref IN (SELECT value FROM json_each(?))""",
                    (goal["workspace_id"], goal["task_id"], version["id"], event["base_version_id"], job["output_refs_json"])).fetchone()
                if artifact is None:
                    return wait("waiting_unknown", "read_original_request_result")
                quality = source_delivery_quality(conn, goal["workspace_id"], goal["task_id"], event["result_version_id"])
                if quality == "checking":
                    return wait("waiting_result", "await_source_delivery_quality")
                reply = source_delivery_reply(quality)
                status, reason = "production_completed", "output_not_checked"
            else:
                reply = "原制作未完成，请在作品中查看原因。"
                status, reason = "production_failed", "production_failed"
                steps = ["resolve_production_failure", "complete_original_instruction"]

        return {"reply": reply, "status": status, "reason": reason, "steps": steps, "execution": execution}

    def _should_wait_for_explicit_render(self, conn, root, claim, turn, result) -> bool:
        failure = result.get("business_failure") or {}
        goal, event = root["goal"], claim["event"]
        version = goal.get("awaiting_device_for_edit")
        if (turn["status"] != "failed" or result.get("settled_device_refusal") is not True
                or result.get("kind") != "failure" or result.get("goal_business_actions") or result.get("response")
                or failure.get("task_id") != goal["task_id"] or failure.get("job_id")
                or failure.get("stage") != "execution_preflight" or failure.get("submission_effect") != "not_submitted"
                or failure.get("error") not in {"host_budget_unavailable", "device_profile_unprepared"}
                or not version or root["status"] != "completed" or claim["source_turn_id"] != root["id"]
                or event.get("phase") != "apply" or event.get("status") != "confirmed"
                or event.get("task_id") != goal["task_id"] or event.get("input_id") != goal.get("source_input_id")
                or event.get("result_version_id") != version or event.get("event_id") not in goal["handled_event_ids"]):
            return False

        root_result = json.loads(root["result_json"] or "{}")
        edit = (root_result.get("response") or {}).get("edit_request") or {}
        operation = (edit.get("result") or {}).get("operation") or {}
        request_id = edit.get("request_id")
        if (root_result.get("awaiting_device_for_edit") != version
                or not request_id or event.get("request_id", request_id) != request_id
                or edit.get("task_id") != goal["task_id"] or edit.get("phase") != "apply" or edit.get("status") != "recorded"
                or not any(proof.get("kind") == "edit_request" and proof.get("id") == request_id
                           and proof.get("input_id") == goal.get("source_input_id")
                           for proof in root_result.get("goal_business_actions", []))
                or not event.get("operation_id") or operation.get("id") != event["operation_id"]
                or operation.get("proposal_id") != event.get("proposal_id")
                or operation.get("base_version_id") != event.get("base_version_id")
                or operation.get("status") != "applied" or operation.get("result_version_id") != version
                or event not in json.loads(root["events_json"]) or not self._goal_origin_current(conn, root)):
            return False

        events = json.loads(turn["events_json"])
        if (latest_consumed_input(events) is not None
                or any(item.get("type") == "business_result" for item in events)):
            return False
        receipt = conn.execute(
            "SELECT request_context_json FROM assistant_conversation_request_receipts "
            "WHERE turn_id=? AND conversation_id=? AND workspace_id=? AND member_id=? "
            "AND scope_kind='task' AND scope_id=? AND outcome='consumed'",
            (claim["turn_id"], root["conversation_id"], root["workspace_id"], root["member_id"], goal["task_id"]),
        ).fetchone()
        context = json.loads(receipt[0]) if receipt else {}
        if (context.get("source_kind") != "business_event" or context.get("original_turn_id") != root["id"]
                or context.get("source_turn_id") != root["id"] or context.get("business_event_id") != event["event_id"]
                or context.get("goal_revision") != goal["revision"]
                or context.get("source_input_id") != goal.get("source_input_id")
                or context.get("expected_timeline_version_id") != version
                or goal["target_snapshot"].get("timeline_version_id") != version):
            return False

        from app.assistant.execution_binding import execution_locator_id
        from app.creation.task_records import TaskRecordStore

        # A job locator can commit before its response reaches the conversation.
        if conn.execute("SELECT 1 FROM task_events WHERE id IN (?, ?) AND event_type='assistant_execution_located'",
                tuple(execution_locator_id(turn_id, goal.get("source_input_id"))
                      for turn_id in (root["id"], claim["turn_id"]))).fetchone():
            return False
        workspace_id = root["workspace_id"]
        try:
            task = TaskRecordStore(self._connect).get_creation_task(workspace_id, goal["task_id"], connection=conn)
        except KeyError:
            return False
        current = conn.execute("SELECT sequence FROM timeline_versions WHERE workspace_id=? AND task_id=? "
                               "AND id=? AND candidate_id IS NULL", (workspace_id, goal["task_id"], version)).fetchone()
        return (task.current_timeline_version_id == version and current is not None
                and current["sequence"] == context.get("expected_timeline_sequence") == goal["target_snapshot"].get("timeline_sequence")
                and self.task_goal_input_authorized is not None
                and self.task_goal_input_authorized(goal, connection=conn))

    def settle_goal_round(self, claim: dict) -> dict | None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            root = self._goal_root(conn, claim["turn_id"])
            if (root is None or root["goal"]["status"] != "running" or root["goal"]["current_turn_id"] != claim["turn_id"]):
                return None
            turn = conn.execute("SELECT status,result_json,events_json FROM assistant_conversation_turns WHERE id=?", (claim["turn_id"],)).fetchone()
            if root['goal'].get('revision',0)!=claim['goal'].get('revision',0):
                if (turn['status'] not in {'failed','stopped'}
                        or not self.recoverable_business_failure(json.loads(turn['result_json'] or '{}'))
                        or self._adopted_goal_input_id(conn,claim['turn_id'],json.loads(turn['events_json'])) is None):
                    return None
                claim={**claim,'goal':root['goal'],'request_context':root['goal']['request_context']}
            if turn["status"] == "running":
                raise ValueError("接续回合尚未持久结束")
            result = json.loads(turn["result_json"] or "{}")
            if self._should_wait_for_explicit_render(conn, root, claim, turn, result):
                # Keep the consumed edit and child refusal. Only a new explicit
                # request can start production; a device readiness poll cannot.
                goal = {**root["goal"], "status": "waiting_result", "current_turn_id": root["id"],
                        "waiting_reason": _EXPLICIT_RENDER_WAIT, "next_checkpoint": "await_explicit_render_request",
                        "unfinished_steps": ["await_explicit_render_request"]}
                self._write_goal(conn, root, goal)
                return goal
            response = result.get("response", {})
            source = conn.execute("SELECT result_json FROM assistant_conversation_turns WHERE id=?",
                                  (claim["source_turn_id"],)).fetchone()

            def receipt_ids(item):
                return {"media_job": (item.get("media_job") or {}).get("job_id"),
                        "edit_preview": ((item.get("edit_preview") or {}).get("proposal") or {}).get("id"),
                        "edit_request": (item.get("edit_request") or {}).get("request_id"),
                        "execution_status": ((item.get("execution_status") or {}).get("job") or {}).get("id"),
                        "script_adoption": (item.get("script_draft") or {}).get("id")}

            ids = receipt_ids(response)
            original_ids = receipt_ids(json.loads(root["result_json"] or "{}").get("response", {}))
            source_ids = receipt_ids(json.loads(source["result_json"] or "{}").get("response", {}))
            trigger_ids = {"media_job": claim["event"].get("job_id"),
                           "edit_preview": claim["event"].get("proposal_id"),
                           "edit_request": claim["event"].get("request_id"),
                           "execution_status": claim["event"].get("job_id"), "script_adoption": claim["event"].get("script_id")}
            # Only the host writes this proof after reading the actual job /
            # intent / request source and checking that it belongs to this
            # child. A model result or another terminal read is not progress.
            owned = {(item["kind"], item["id"]) for item in result.get("goal_business_actions", [])}
            linked = {kind: bool(identifier and ((kind, identifier) in owned or identifier in {
                original_ids[kind], source_ids[kind], trigger_ids[kind]})) for kind, identifier in ids.items()}
            new_action = any(identifier and (kind, identifier) in owned and identifier != trigger_ids[kind]
                             for kind, identifier in ids.items())
            # A real adoption may have completed before the model returned an
            # unrelated/empty preview. Its persisted host proof still counts.
            new_action = new_action or any(item["kind"] == "script_adoption"
                and (item["id"], item.get("version")) != (trigger_ids["script_adoption"], claim["event"].get("script_version"))
                and item.get("input_id") == claim["goal"].get("source_input_id")
                for item in result.get("goal_business_actions", []))
            proposal = (response.get("edit_preview") or {}).get("proposal") or {}
            media = response.get("media_job") or {}
            execution = (response.get("execution_status") or {}).get("job") or {}
            request = response.get("edit_request") or {}
            pending = {"queued", "running", "interrupted"}
            if proposal.get("status") == "proposed" and linked["edit_preview"]:
                status, steps = "waiting_adoption", ["await_real_adoption", "complete_original_instruction"]
            elif request.get("status") in {"unknown", "result_unknown"} and linked["edit_request"]:
                status, steps = "waiting_unknown", ["read_original_request_result"]
            elif (new_action or media.get("status") in pending and linked["media_job"]
                    or execution.get("status") in pending and linked["execution_status"]):
                status, steps = "waiting_result", ["observe_actual_result", "complete_original_instruction"]
            elif turn["status"] in {"failed", "stopped"}:
                status, steps = "waiting_unknown", ["read_original_request_result"]
            else:
                status, steps = "no_progress", root["goal"].get("unfinished_steps", [])
            current_goal = dict(root["goal"])
            checkpoint = current_goal.get("completed_output_checkpoint")
            if new_action or checkpoint and checkpoint.get("timeline_version_id") != current_goal["target_snapshot"].get("timeline_version_id"):
                current_goal.pop("completed_output_checkpoint", None)
            production = current_goal.get("production_result")
            if new_action or production and production.get("timeline_version_id") != current_goal["target_snapshot"].get("timeline_version_id"):
                current_goal.pop("production_result", None)
            reason = status
            if status == "no_progress":
                if current_goal.get("completed_output_checkpoint"):
                    status, reason = "output_checked", "bounded_output_checkpoint_completed"
                elif current_goal.get("production_result"):
                    succeeded = current_goal["production_result"]["status"] == "succeeded"
                    status = "production_completed" if succeeded else "production_failed"
                    reason = "output_not_checked" if succeeded else "production_failed"
                    steps = ["check_actual_output" if succeeded else "resolve_production_failure", "complete_original_instruction"]
                else:
                    reason = "no_new_business_action"
            goal = {**current_goal, "status": status, "unfinished_steps": steps,
                    "next_checkpoint": steps[0] if steps else None,
                    "waiting_reason": reason}
            self._write_goal(conn, root, goal)
        return goal

    def business_turn_context(self, turn_id: str, workspace_id: str, member_id: str, task_id: str, *, source: dict | None = None) -> dict | None:
        if source is not None:
            try:
                original = self.task_result_source(turn_id,workspace_id,member_id,task_id,
                    input_id=source.get("input_id"),input_turn_id=source.get("input_turn_id"))
            except ValueError:
                return None
            turn = self.get_turn(turn_id)
            return {"status":turn["status"],"conversation_id":original["conversation_id"],"context":original["context"]}
        with self._connect() as conn:
            row = conn.execute(
                "SELECT t.status,t.conversation_id,t.events_json,r.request_context_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversations c ON c.id=t.conversation_id "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.conversation_id=c.id "
                "WHERE t.id=? AND c.workspace_id=? AND c.member_id=? AND r.workspace_id=c.workspace_id "
                "AND r.member_id=c.member_id AND r.outcome='consumed'", (turn_id, workspace_id, member_id),
            ).fetchone()
        context = json.loads(row["request_context_json"]) if row else {}
        events = json.loads(row["events_json"]) if row else []
        active = active_input(events)
        if active:
            context = active["request_context"]
        if row is None or context.get("kind") != "task" or context.get("task_id") != task_id:
            return None
        return {"status": row["status"], "conversation_id": row["conversation_id"], "context": context}

    @staticmethod
    def _prefer_execution_locators(conn: sqlite3.Connection, results: dict[str, dict]) -> None:
        """Job admission and its locator can commit without the conversation receipt.

        Only original inputs can be marked. Check all marked turns in one indexed
        lookup, both at completion and when reading after a late admission.
        """
        from app.assistant.execution_binding import execution_locator_id
        marked = {execution_locator_id(turn_id): result for turn_id, result in results.items()
                  if result and result.get("reply_only")}
        if not marked:
            return
        for row in conn.execute("SELECT id FROM task_events WHERE id IN (SELECT value FROM json_each(?)) "
                                "AND event_type='assistant_execution_located'", (json.dumps(list(marked)),)):
            marked[row["id"]].pop("reply_only", None)

    @classmethod
    def _read_turns(cls, conn, rows):
        turns = [{**dict(row), "events": json.loads(row["events_json"]),
                  "result": json.loads(row["result_json"]) if row["result_json"] else None}
                 for row in rows]
        if turns:
            receipts = conn.execute("""
                SELECT turn_id, json_extract(request_context_json,'$.execution_mode') mode,
                       json_extract(request_context_json,'$.content_parts') parts
                FROM assistant_conversation_request_receipts
                WHERE outcome='consumed' AND turn_id IN (SELECT value FROM json_each(?))
            """, (json.dumps([turn["id"] for turn in turns]),))
            options = {row["turn_id"]: {"execution_mode": row["mode"] or "normal",
                       "content_parts": json.loads(row["parts"]) if row["parts"] else None} for row in receipts}
            for turn in turns:
                turn.update(options.get(turn["id"], {}))
        cls._prefer_execution_locators(conn, {turn["id"]: turn["result"] for turn in turns})
        for turn in turns:
            result = turn["result"] or {}
            reference = result.pop("source_delivery_quality_ref", None)
            if reference is not None:
                from app.assistant.adopted_source_delivery import source_delivery_quality, source_delivery_reply
                reply = source_delivery_reply(source_delivery_quality(conn, **reference))
                turn["assistant_text"] = result["response"]["reply"] = reply
        return turns

    def get_turn(self, turn_id: str) -> dict | None:
        with self._connect() as conn:
            rows = conn.execute(f"SELECT t.* FROM assistant_conversation_turns t WHERE id=? AND {_CHAT_TURN}", (turn_id,))
            return next(iter(self._read_turns(conn, rows)), None)

    def update_completed_plan_preview(self, turn_id: str, plan_preview: dict) -> bool:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT result_json,status FROM assistant_conversation_turns WHERE id=?",
                (turn_id,),
            ).fetchone()
            if row is None or row["status"] != "completed":
                return False
            existing = json.loads(row["result_json"]) if row["result_json"] else None
            if not isinstance(existing, dict) or existing.get("kind") != "plan_preview":
                return False
            result = {**existing, "kind": "plan_preview", "plan_preview": plan_preview}
            response = result.get("response")
            if isinstance(response, dict):
                result["response"] = {**response, "plan_preview": plan_preview}
            conn.execute(
                "UPDATE assistant_conversation_turns SET result_json=?,updated_at=? "
                "WHERE id=? AND status='completed'",
                (json.dumps(result, ensure_ascii=False), _now(), turn_id),
            )
        return True

    def append_event(self, turn_id: str, event: dict) -> None:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT events_json,assistant_text FROM assistant_conversation_turns WHERE id=? AND status='running'",
                (turn_id,),
            ).fetchone()
            if row is None:
                return
            events = json.loads(row["events_json"])
            events.append(event)
            assistant_text = row["assistant_text"]
            if event.get("type") == "text_delta":
                assistant_text += event["delta"]
            elif event.get("type") == "assistant_text":
                assistant_text += event["text"]
            conn.execute(
                "UPDATE assistant_conversation_turns SET events_json=?,assistant_text=?,updated_at=? WHERE id=? AND status='running'",
                (json.dumps(events, ensure_ascii=False), assistant_text, _now(), turn_id),
            )

    @staticmethod
    def _business_effect_key(event: dict):
        if event.get("type") != "business_result":
            return None
        if (event.get("phase") in {"preview", "observation", "execution"}
                and event.get("status") == "succeeded" and event.get("job_id")
                and event.get("task_id") and event.get("base_version_id")):
            # Delivery ids and explanatory copy can differ across publishers.
            # Preserve every fact including input, output version and attempt.
            facts = {k: v for k, v in event.items() if k not in {"event_id", "waiting_reason"}}
            return ("job_result", json.dumps(facts, sort_keys=True, separators=(",", ":")))
        identity = event.get("operation_id") if event.get("phase") == "apply" else event.get("request_id") if event.get("phase") == "request" else None
        if not identity:
            return None
        status = "applied" if event["phase"] == "apply" and event.get("status") in {"confirmed", "stale"} else event.get("status")
        return (event.get("task_id"), event.get("input_id"), event["phase"], identity,
                status, event.get("base_version_id"), event.get("result_version_id"))

    @staticmethod
    def _edit_save_reported(result: dict, text: str, event: dict, input_id: str | None) -> bool:
        completed = result.get("completed_local_edit") or {}
        receipt = (result.get("response") or {}).get("edit_request") or {}
        request_id = receipt.get("request_id")
        operation = (receipt.get("result") or {}).get("operation") or {}
        version = operation.get("result_version_id")
        # Older completed turns recorded the notification only through the
        # device wait. The notification and the ability to continue are separate.
        same_report = request_id and (
            result.get("reported_edit_request_id") == request_id
            or (version and result.get("awaiting_device_for_edit") == version))
        reported = completed if completed.get("summary") == text else {}
        if (same_report and event.get("request_id", request_id) == request_id and receipt.get("phase") == "apply"
                and receipt.get("status") == "recorded" and receipt.get("result_status_code") == 200
                and operation.get("status") == "applied"
                and any(proof.get("kind") == "edit_request" and proof.get("id") == request_id
                        and proof.get("input_id") == input_id for proof in result.get("goal_business_actions", []))):
            reported = {**operation, "operation_id": operation.get("id")}
        return all(event.get(key) and event[key] == reported.get(key)
                   for key in ("task_id", "operation_id", "base_version_id", "result_version_id"))

    def project_business_result(self, turn_id: str, workspace_id: str, member_id: str,
                                event: dict, *, response_patch: dict, message: str) -> bool:
        """Project one real business receipt into its existing settled turn.

        The event identity fences replay across API restarts. This neither
        creates a user message nor resumes a stopped/failed model turn.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT t.*,r.request_context_json FROM assistant_conversation_turns t JOIN assistant_conversations c ON c.id=t.conversation_id "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.outcome='consumed' "
                "WHERE t.id=? AND c.workspace_id=? AND c.member_id=?",
                (turn_id, workspace_id, member_id),
            ).fetchone()
            if row is None or row["status"] == "running":
                return False
            events = json.loads(row["events_json"])
            if any(item.get("event_id") == event["event_id"] for item in events):
                return True
            effect = self._business_effect_key(event)
            duplicate = effect is not None and any(self._business_effect_key(item) == effect for item in events)
            if duplicate and event["phase"] in {"preview", "observation", "execution"}:
                return True  # A late duplicate must not overwrite a newer response.
            if not duplicate:
                events.append(event)
            result = json.loads(row["result_json"]) if row["result_json"] else {}
            active = latest_consumed_input(events)
            current_input_id = active["input_id"] if active else json.loads(row["request_context_json"]).get("source_input_id")
            current_input = event.get("input_id") == current_input_id
            already_reported = (current_input and row["status"] == "completed"
                and event.get("phase") == "apply" and event.get("status") == "confirmed"
                and self._edit_save_reported(result, row["assistant_text"], event, current_input_id))
            if current_input and not duplicate and not already_reported:
                result["continuation"] = event
            text = row["assistant_text"]
            shutdown_goal = self._goal_root(conn, turn_id) if row["status"] == "failed" and self.recoverable_business_failure(result) else None
            shutdown_result = bool(shutdown_goal
                and shutdown_goal["goal"]["status"] in {"running", "waiting_result", "waiting_adoption", "waiting_unknown"}
                and shutdown_goal["goal"]["current_turn_id"] == turn_id
                and (shutdown_goal["goal"]["workspace_id"], shutdown_goal["goal"]["member_id"], shutdown_goal["goal"]["task_id"]) == (
                    workspace_id, member_id, event.get("task_id")))
            if current_input and (row["status"] == "completed" or shutdown_result):
                response = {**result.get("response", {}), **response_patch}
                if event.get("phase") == "execution" and event.get("status") == "succeeded" and event.get("video_ready"):
                    text = "成片已生成，可以查看或保存。"
                elif not duplicate and not already_reported:
                    text = self._merge_continuation_message(text, message)
                response["reply"] = text
                result.update(kind="task_turn", response=response,
                              edit_preview=bool(response.get("edit_preview")))
            elif (current_input and row['status'] in {'failed','stopped'}
                    and event.get('recovered_receipt') is True and event.get('phase') == 'apply'
                    and (response_patch.get('edit_request') or {}).get('status') == 'recorded'
                    and (response_patch.get('edit_request') or {}).get('result_status_code') == 200):
                # A verified saved result remains readable after interruption.
                # Keep failure/stop and all goal authority unchanged. An earlier
                # proposal event may already describe this same applied effect.
                response = dict(result.get('response') or {})
                previous_request = response.get('edit_request') or {}
                recovered = response_patch['edit_request']
                if (not previous_request or previous_request.get('request_id') == recovered['request_id']
                        or event.get('status') == 'confirmed'):
                    response.update(response_patch)
                    if not duplicate:
                        text = text + ('\n\n' if text else '') + message
                    response['reply'] = text
                    result['response'] = response
            now = _now()
            conn.execute("UPDATE assistant_conversation_turns SET events_json=?,result_json=?,assistant_text=?,updated_at=? WHERE id=?",
                (json.dumps(events, ensure_ascii=False), json.dumps(result, ensure_ascii=False), text, now, turn_id))
            conn.execute("UPDATE assistant_conversations SET updated_at=? WHERE id=?", (now, row["conversation_id"]))
        return True

    @staticmethod
    def _merge_continuation_message(text: str, message: str) -> str:
        """Replace a superseded preview/save closing line instead of stacking contradictory statuses."""
        superseded_closings = (
            "修改预览已完成，可以查看并决定是否采用；当前草稿尚未改变。",
            "修改方案已准备好，可以查看并决定是否采用。",
            "修改已应用并保存到草稿，可撤销；成片尚未重新生成。",
            "修改已保存到草稿，可撤销。",
        )
        cleaned = text.rstrip()
        changed = True
        while changed and cleaned:
            changed = False
            for closing in superseded_closings:
                if cleaned == closing:
                    cleaned = ""
                    changed = True
                    break
                if cleaned.endswith("\n\n" + closing):
                    cleaned = cleaned[: -(len(closing) + 2)].rstrip()
                    changed = True
                    break
                if cleaned.endswith("\n" + closing):
                    cleaned = cleaned[: -(len(closing) + 1)].rstrip()
                    changed = True
                    break
        if not message:
            return cleaned
        if cleaned == message or cleaned.endswith("\n\n" + message) or cleaned.endswith("\n" + message):
            return cleaned
        return cleaned + ("\n\n" if cleaned else "") + message

    @staticmethod
    def recoverable_business_failure(result: dict) -> bool:
        """Host interruption or a verified execution receipt, never an arbitrary tool failure."""
        execution = ((result.get("response") or {}).get("execution_status") or {}).get("job") or {}
        return (result.get("kind") == "failure"
            or result.get("reason") in {"api_shutdown", "api_restarted", "goal_runner_interrupted"}
            or any(item.get("kind") == "execution_status" and item.get("id") == execution.get("id")
                for item in result.get("goal_business_actions", [])))

    @staticmethod
    def _preserve_execution_result(previous: dict, incoming: dict, *, input_id: str | None = None) -> dict:
        result = dict(incoming)
        if previous.get('model_attempts') or 'model_attempts' in result:
            from app.assistant.model_usage import public_attempts
            attempts = public_attempts([*(previous.get('model_attempts') or []), *(result.get('model_attempts') or [])],
                                       keep_evidence=True)
            result['model_attempts'] = attempts
            if any(attempt.get('_usage_conflict') for attempt in attempts):
                result.update(provider_usage=None, usage_status='unknown', usage_details=None)
        window = previous.get('response', {}).get('script_window_request')
        if window and window.get('input_id') == input_id:
            response = result.get('response', {})
            if not response.get('script_window_request'):
                result['response'] = {**response, 'script_window_request': window}
        if previous.get("goal_continuation"):
            result["goal_continuation"] = previous["goal_continuation"]
        proofs = [item for item in previous.get("goal_business_actions", []) if item.get("kind") in {"execution_status", "script_adoption"}]
        if proofs:
            result["goal_business_actions"] = [*proofs, *[item for item in result.get("goal_business_actions", []) if item not in proofs]]
            execution = previous.get("response", {}).get("execution_status")
            response = result.get("response", {})
            current_execution = any(item["id"] == (execution or {}).get("job",{}).get("id")
                and item.get("input_id") == input_id for item in proofs)
            if current_execution and not response.get("execution_status"):
                result["response"] = {**response, "execution_status": execution}
        # Reconcile against the latest receipts inside the turn's write transaction.
        if input_id is not None or result.get("goal_business_actions") or window or previous.get("goal_continuation"):
            result.pop("reply_only", None)
        return result

    def _adopted_goal_input_id(self, conn, turn_id, events):
        """Only a current, atomically sealed and still authorized goal survives."""
        latest=latest_consumed_input(events)
        root=self._goal_root(conn,turn_id)
        if latest and latest['status']=='consumed' and self.task_goal_input_authorized is not None:
            for receipt in events:
                if (receipt.get('type')!='creation_request_resumed' or receipt['source']['turn_id']!=turn_id
                        or receipt['source']['input_id']!=latest['input_id']):
                    continue
                for adopted in receipt['goals']:
                    bound=self._goal_root(conn,adopted['root_id'])
                    if (bound and bound['goal'].get('creation_resume',{}).get('source')==receipt['source']
                            and bound['goal']['status'] not in GOAL_TERMINAL_STATUSES
                            and self._goal_origin_current(conn,bound)
                            and self.task_goal_input_authorized(bound['goal'],connection=conn)):
                        return latest['input_id']
        if (root is None or latest is None or latest['status']!='consumed'
                or root['goal']['status']!='running' or root['goal']['current_turn_id']!=turn_id
                or root['goal'].get('source_input_turn_id')!=turn_id
                or root['goal'].get('source_input_id')!=latest['input_id']
                or not self._goal_origin_current(conn,root) or self.task_goal_input_authorized is None
                or not self.task_goal_input_authorized(root['goal'],connection=conn)):
            return None
        return latest['input_id']

    @staticmethod
    def _committed_source_task_inputs(conn, turn_id):
        """Read actual source adoptions for this still-current consumed input.

        An input anchor proves only an attempt. The persisted Task, Plan and
        creation receipt must agree before model failure can preserve an effect.
        This does not issue or reconstruct a task authorization.
        """
        row = conn.execute("SELECT t.*,r.workspace_id,r.member_id,r.request_context_json "
            "FROM assistant_conversation_turns t JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
            "JOIN assistant_conversations c ON c.id=t.conversation_id AND c.workspace_id=r.workspace_id "
            "AND c.member_id=r.member_id WHERE t.id=? AND r.outcome='consumed'", (turn_id,)).fetchone()
        if row is None or row['status'] == 'stopped':
            return []
        latest = conn.execute("SELECT id FROM assistant_conversation_turns WHERE conversation_id=? "
            "AND user_message!='' ORDER BY sequence DESC LIMIT 1", (row['conversation_id'],)).fetchone()
        if latest is None or latest['id'] != turn_id:
            return []
        events = json.loads(row['events_json'])
        if not any(event.get('type') == 'source_task_input' for event in events):
            return []
        consumed = latest_consumed_input(events)
        if consumed and consumed['status'] == 'interrupted':
            return []
        context = consumed['request_context'] if consumed else json.loads(row['request_context_json'])
        if context.get('kind') != 'home':
            return []
        instruction = consumed['message'] if consumed else row['user_message']
        message_digest = hashlib.sha256(instruction.encode()).hexdigest()
        rows = conn.execute("SELECT id,task_id,payload_json FROM task_events WHERE workspace_id=? "
            "AND event_type='source_task_created' AND json_extract(payload_json,'$.source.turn_id')=? "
            "AND json_extract(payload_json,'$.source.member_id')=? "
            "AND json_extract(payload_json,'$.source.input_id') IS ?",
            (row['workspace_id'], turn_id, row['member_id'], consumed['input_id'] if consumed else None)).fetchall()
        committed = []
        for event in rows:
            payload = json.loads(event['payload_json'])
            source, receipt = payload['source'], payload['receipt']
            if (source['workspace_id'] != row['workspace_id'] or source['conversation_id'] != row['conversation_id']
                    or source['message_digest'] != message_digest):
                continue
            adoption = {'kind': 'source_task', 'event_id': event['id'], 'request_id': receipt['request_id'],
                'plan_id': receipt['plan_id'], 'input_fingerprint': payload['input_digest'], 'source': source}
            if ConversationRepository._source_task_adoption_current(conn, adoption,
                    row['workspace_id'], row['member_id'], event['task_id']):
                committed.append(adoption)
        return committed

    def fail_unadopted_source_turn(self, turn_id, input_id, result):
        """Serialize this terminal failure with the source owner's guarded adoption."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            request_id = result.get("request_id")
            if any((item["source"]["input_id"] or turn_id) == input_id
                   and (request_id is None or item["request_id"] == request_id)
                   for item in self._committed_source_task_inputs(conn, turn_id)):
                return False
            self.finish_turn(turn_id, "failed", result["message"], result, connection=conn)
            return True

    def _preserve_committed_source_input(self, conn, turn_id):
        committed = self._committed_source_task_inputs(conn, turn_id)
        if not committed:
            return
        row = conn.execute('SELECT events_json FROM assistant_conversation_turns WHERE id=?', (turn_id,)).fetchone()
        events = json.loads(row['events_json'])
        consumed = latest_consumed_input(events)
        if consumed is None or consumed.get('business_effect') is not None:
            return
        if len(committed) != 1:
            raise ValueError('同一原输入存在多个原片采用回执，不能猜测业务效果')
        original, = committed
        consumed['business_effect'] = {'request_id': original['request_id'], 'status': 'created',
            'source_task_event_id': original['event_id']}
        conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
            (json.dumps(events, ensure_ascii=False), _now(), turn_id))

    def finish_turn(self, turn_id: str, status: str, assistant_text: str | None = None,
                    result: dict | None = None, *, write_guard=None, completed_input_id=None,
                    connection: sqlite3.Connection | None = None) -> dict | None:
        if status not in {"completed", "failed", "stopped"}:
            raise ValueError("invalid assistant turn terminal status")
        if connection is not None:
            self._require_action_transaction(connection)
        with self._connect() if connection is None else nullcontext(connection) as conn:
            if connection is None:
                conn.execute("BEGIN IMMEDIATE")
            if write_guard is not None:
                write_guard(conn)
            from app.assistant.inputs import settle_delivered_input
            if status == 'failed':
                self._preserve_committed_source_input(conn, turn_id)
            settle_delivered_input(conn,turn_id,status)
            if completed_input_id is not None:
                from app.assistant.inputs import transition_input
                root=self._goal_root(conn,turn_id)
                transition_input(conn,conversation_id=root['conversation_id'],workspace_id=root['workspace_id'],
                    member_id=root['member_id'],input_id=completed_input_id,status='completed')
            fields = ["status=?", "updated_at=?"]
            values: list[str] = [status, _now()]
            previous_events = conn.execute("SELECT t.events_json,r.request_context_json FROM assistant_conversation_turns t "
                "LEFT JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.outcome='consumed' WHERE t.id=?", (turn_id,)).fetchone()
            if previous_events is not None:
                from app.assistant.inputs import settle_inputs
                fields.append("events_json=?")
                events=json.loads(previous_events['events_json'])
                adopted=self._adopted_goal_input_id(conn,turn_id,events) if status in {'failed','stopped'} else None
                values.append(json.dumps(settle_inputs(events,"turn_ended_before_input_receipt",
                    adopted_input_id=adopted), ensure_ascii=False))
            if assistant_text is not None:
                fields.append("assistant_text=?")
                values.append(assistant_text)
            if result is not None:
                fields.append("result_json=?")
                previous = conn.execute("SELECT result_json FROM assistant_conversation_turns WHERE id=?", (turn_id,)).fetchone()
                latest = latest_consumed_input(json.loads(previous_events["events_json"])) if previous_events else None
                source_input = latest["input_id"] if latest else json.loads((previous_events["request_context_json"] if previous_events else None) or "{}").get("source_input_id")
                merged = self._preserve_execution_result(json.loads(previous["result_json"] or "{}") if previous else {}, result, input_id=source_input)
                self._prefer_execution_locators(conn, {turn_id: merged})
                values.append(json.dumps(merged, ensure_ascii=False))
            values.append(turn_id)
            conn.execute(
                f"UPDATE assistant_conversation_turns SET {','.join(fields)} WHERE id=? AND status='running'",
                values,
            )
            row = conn.execute("SELECT * FROM assistant_conversation_turns WHERE id=?", (turn_id,)).fetchone()
        return dict(row) if row else None

    def fail_interrupted_turns(self, *, recover_user_action=None) -> int:
        """Do not replay a running assistant turn after the API process restarts."""
        now = _now()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute("SELECT t.id,t.status,t.result_json,t.events_json,r.request_context_json,"
                "r.workspace_id,r.member_id,r.scope_id,r.client_request_id FROM assistant_conversation_turns t "
                "LEFT JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.outcome='consumed' "
                "WHERE t.status='running' OR (t.status='failed' AND json_extract(t.result_json,'$.reason')='api_restarted' "
                "AND json_extract(r.request_context_json,'$.kind')='script_generation')").fetchall()
            for row in rows:
                context = json.loads(row["request_context_json"] or "{}")
                if context.get("kind") == "context_compaction":
                    from app.assistant.context_compaction_repository import recover_interrupted_context_compaction
                    recover_interrupted_context_compaction(conn, turn_id=row["id"])
                    continue
                if context.get("kind") == "script_generation":
                    if recover_user_action is None:
                        raise RuntimeError("原按钮请求恢复需要业务 owner 同事务收口")
                    recover_user_action(conn, row["workspace_id"], row["scope_id"],
                        row["client_request_id"], row["member_id"])
                    continue
                from app.assistant.inputs import settle_inputs, settle_delivered_input
                self._preserve_committed_source_input(conn, row['id'])
                settle_delivered_input(conn,row['id'],'failed')
                current_events = conn.execute('SELECT events_json FROM assistant_conversation_turns WHERE id=?', (row['id'],)).fetchone()[0]
                latest = latest_consumed_input(json.loads(row["events_json"]))
                source_input = latest["input_id"] if latest else json.loads(row["request_context_json"] or "{}").get("source_input_id")
                result = self._preserve_execution_result(json.loads(row["result_json"] or "{}"), {"reason": "api_restarted"}, input_id=source_input)
                conn.execute("UPDATE assistant_conversation_turns SET status='failed',result_json=?,events_json=?,updated_at=? WHERE id=?",
                    (json.dumps(result, ensure_ascii=False), json.dumps(settle_inputs(json.loads(current_events), "api_restarted",
                        adopted_input_id=self._adopted_goal_input_id(conn,row['id'],json.loads(current_events))), ensure_ascii=False), now, row["id"]))
            conn.execute(
                "UPDATE assistant_conversations SET updated_at=? WHERE id IN "
                "(SELECT DISTINCT conversation_id FROM assistant_conversation_turns t "
                f"WHERE updated_at=? AND status='failed' AND {_CHAT_TURN})",
                (now, now),
            )
        return len(rows)

    def list_turns(self, conversation_id: str, *, include_request_ids: bool = False) -> list[dict]:
        query = "SELECT t.* FROM assistant_conversation_turns t "
        if include_request_ids:
            query = (
                "SELECT t.*,r.client_request_id FROM assistant_conversation_turns t "
                "JOIN assistant_conversations c ON c.id=t.conversation_id "
                "LEFT JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
                "AND r.conversation_id=c.id AND r.workspace_id=c.workspace_id AND r.member_id=c.member_id "
                "AND r.outcome='consumed' "
            )
        query += f"WHERE t.conversation_id=? AND {_CHAT_TURN} ORDER BY t.sequence ASC"
        with self._connect() as conn:
            return self._read_turns(conn, conn.execute(query, (conversation_id,)))

    def has_turns(self, conversation_id: str) -> bool:
        with self._connect() as conn:
            return conn.execute(
                f"SELECT 1 FROM assistant_conversation_turns t WHERE conversation_id=? AND {_CHAT_TURN} LIMIT 1",
                (conversation_id,),
            ).fetchone() is not None

    def has_running_turn(self, conversation_id: str) -> bool:
        with self._connect() as conn:
            return conn.execute(
                "SELECT 1 FROM assistant_conversation_turns WHERE conversation_id=? AND status='running' LIMIT 1",
                (conversation_id,),
            ).fetchone() is not None

    def turn_attachment_sources(self, conversation_id: str, workspace_id: str, member_id: str) -> dict:
        from app.assistant.turn_attachments import attachment_items

        with self._connect() as conn:
            row = conn.execute(
                "SELECT t.id, r.request_context_json FROM assistant_conversation_turns t "
                "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.conversation_id=t.conversation_id "
                "WHERE t.conversation_id=? AND t.sequence=1 AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                (conversation_id, workspace_id, member_id),
            ).fetchone()
        if row is None:
            return {}
        attachments = attachment_items(json.loads(row["request_context_json"]).get("selected_reference"))
        return {row["id"]: {item["kind"]: item for item in attachments}} if attachments else {}


    def consumed_turn_request_context(self, turn_id, conversation_id, workspace_id, member_id, *, original=False):
        with self._connect() as conn:
            receipt = conn.execute("SELECT r.request_context_json,t.events_json FROM assistant_conversation_request_receipts r "
                "JOIN assistant_conversation_turns t ON t.id=r.turn_id AND t.conversation_id=r.conversation_id "
                "WHERE r.turn_id=? AND r.conversation_id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
                (turn_id, conversation_id, workspace_id, member_id)).fetchone()
        context = json.loads(receipt['request_context_json']) if receipt else {}
        if context.get("kind") == "context_compaction":
            return {}
        if original:
            return context
        active = active_input(json.loads(receipt["events_json"])) if receipt else None
        return active["request_context"] if active else context

    def turn_request_references(self, conversation_id: str, workspace_id: str, member_id: str) -> dict:
        from app.assistant.turn_attachments import reference_items

        with self._connect() as conn:
            rows = conn.execute(
                "SELECT turn_id, request_context_json FROM assistant_conversation_request_receipts "
                "WHERE conversation_id=? AND workspace_id=? AND member_id=? AND outcome='consumed' "
                "AND turn_id IS NOT NULL",
                (conversation_id, workspace_id, member_id),
            ).fetchall()
        return {row["turn_id"]: refs for row in rows
                if (refs := reference_items(json.loads(row["request_context_json"]).get("selected_reference")))}
