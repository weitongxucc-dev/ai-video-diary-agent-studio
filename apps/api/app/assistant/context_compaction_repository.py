"""Transactions for a capacity action in the existing conversation ledger."""
from __future__ import annotations

import json
import sqlite3
from uuid import uuid4

KIND = 'context_compaction'


class ContextCompactionSourceUnavailable(ValueError):
    pass


def read_context_compaction(conn: sqlite3.Connection, *, workspace_id, member_id, conversation_id, request_id=None,
                            session_id=None, source_entry_id=None):
    """Look up a receipt, or the unresolved operation on an exact native source."""
    if (session_id is None) != (source_entry_id is None):
        raise ValueError('Compaction source requires both a session and an entry')
    row = conn.execute("""
        SELECT r.client_request_id AS request_id, t.id AS turn_id, t.conversation_id,
               t.status, t.sequence, t.created_at, t.result_json, r.request_context_json,
               (SELECT later.created_at FROM assistant_conversation_turns later
                WHERE later.conversation_id=t.conversation_id AND later.sequence>t.sequence
                ORDER BY later.sequence LIMIT 1) AS next_turn_at
        FROM assistant_conversation_request_receipts r
        JOIN assistant_conversation_turns t ON t.id=r.turn_id AND t.conversation_id=r.conversation_id
        JOIN assistant_conversations c ON c.id=t.conversation_id
            AND c.workspace_id=r.workspace_id AND c.member_id=r.member_id
            AND c.scope_kind=r.scope_kind AND c.scope_id=r.scope_id
        WHERE r.workspace_id=? AND r.member_id=? AND r.conversation_id=?
            AND r.outcome='consumed' AND json_extract(r.request_context_json,'$.kind')=?
            AND (? IS NULL OR r.client_request_id=?)
            AND (? IS NULL OR (
                json_extract(r.request_context_json,'$.session_id')=?
                AND json_extract(r.request_context_json,'$.source_entry_id')=?
                AND json_extract(t.result_json,'$.outcome')='unknown'
            ))
        ORDER BY t.sequence DESC LIMIT 1
    """, (workspace_id, member_id, conversation_id, KIND, request_id, request_id,
          session_id, session_id, source_entry_id)).fetchone()
    if row is None:
        return None
    receipt = dict(row)
    receipt['result'] = json.loads(receipt.pop('result_json'))
    receipt['request_context'] = json.loads(receipt.pop('request_context_json'))
    attempts = receipt['result'].get('model_attempts', [])
    attempts_accounted = bool(attempts and attempts[-1].get('status') == 'succeeded')
    if attempts_accounted and receipt['request_context']['binding'].get('requires_reservation'):
        holds = conn.execute('SELECT attempt_id FROM assistant_model_reservations WHERE turn_id=? AND inconsistent=0',
                             (receipt['turn_id'],)).fetchall()
        attempts_accounted = {attempt['id'] for attempt in attempts} <= {hold['attempt_id'] for hold in holds}
    receipt['attempts_accounted'] = attempts_accounted
    return receipt


def begin_context_compaction(conn: sqlite3.Connection, *, workspace_id, member_id, conversation_id,
                             request_id, session_id, before_entry_id, source_entry_id, binding):
    from app.assistant.model_budget import _goal
    from app.conversation_repository import ConversationTurnAlreadyRunning, ConversationTurnRequestConflict, _now

    if not conn.in_transaction:
        raise RuntimeError('Context compaction requires an existing write transaction')
    scope = dict(workspace_id=workspace_id, member_id=member_id, conversation_id=conversation_id)
    previous = read_context_compaction(conn, **scope, request_id=request_id)
    if previous is not None:
        if previous['request_context']['binding'] != binding:
            raise ConversationTurnRequestConflict('这次压缩已绑定原来选择的文字服务。')
        return previous, False
    if conn.execute('SELECT 1 FROM assistant_conversation_request_receipts WHERE client_request_id=?',
                    (request_id,)).fetchone():
        raise ConversationTurnRequestConflict('这次操作已绑定其他请求。')
    conversation = conn.execute("""
        SELECT scope_kind,scope_id,draft_version FROM assistant_conversations
        WHERE id=? AND workspace_id=? AND member_id=?
    """, (conversation_id, workspace_id, member_id)).fetchone()
    if conversation is None:
        raise KeyError(conversation_id)
    if conn.execute("SELECT 1 FROM assistant_conversation_turns WHERE conversation_id=? AND status='running'",
                    (conversation_id,)).fetchone():
        raise ConversationTurnAlreadyRunning('这段对话正在处理，稍后可再压缩。')
    if read_context_compaction(conn, **scope, session_id=session_id, source_entry_id=source_entry_id):
        raise ConversationTurnAlreadyRunning('请先查看上次压缩的结果。')
    sources = conn.execute("""
        SELECT t.id FROM assistant_conversation_turns t
        JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id AND r.conversation_id=t.conversation_id
        WHERE t.conversation_id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'
          AND r.scope_kind=? AND r.scope_id=? AND t.status='completed'
          AND json_extract(t.result_json,'$.session_id')=?
          AND json_extract(t.result_json,'$.context_source_entry_id')=?
          AND COALESCE(json_extract(r.request_context_json,'$.kind'),'')!=?
        LIMIT 2
    """, (conversation_id, workspace_id, member_id, conversation['scope_kind'], conversation['scope_id'],
          session_id, source_entry_id, KIND)).fetchall()
    if len(sources) != 1:
        raise ContextCompactionSourceUnavailable('暂时无法核实这段对话的压缩费用。')
    source_turn_id = sources[0]['id']
    if _goal(conn, (workspace_id, member_id, conversation_id, source_turn_id), require_running=False) is None:
        raise ContextCompactionSourceUnavailable('暂时无法核实这段对话的压缩费用。')

    context = dict(kind=KIND, session_id=session_id, before_entry_id=before_entry_id,
                   source_entry_id=source_entry_id, source_turn_id=source_turn_id, binding=binding)
    turn_id, now = str(uuid4()), _now()
    conn.execute("""
        INSERT INTO assistant_conversation_turns
        (id,conversation_id,sequence,user_message,assistant_text,status,events_json,result_json,created_at,updated_at)
        VALUES(?,?,(SELECT COALESCE(MAX(sequence),0)+1 FROM assistant_conversation_turns WHERE conversation_id=?),
               '','','running','[]',?,?,?)
    """, (turn_id, conversation_id, conversation_id, json.dumps(dict(kind=KIND, outcome='running')), now, now))
    conn.execute("""
        INSERT INTO assistant_conversation_request_receipts
        (client_request_id,conversation_id,workspace_id,member_id,scope_kind,scope_id,user_message,
         expected_draft_version,request_context_json,outcome,turn_id,created_at)
        VALUES(?,?,?,?,?,?,'',?,?,'consumed',?,?)
    """, (request_id, conversation_id, workspace_id, member_id, conversation['scope_kind'], conversation['scope_id'],
          conversation['draft_version'], json.dumps(context, ensure_ascii=False, allow_nan=False), turn_id, now))
    return read_context_compaction(conn, **scope, request_id=request_id), True


def finish_context_compaction(conn: sqlite3.Connection, *, workspace_id, member_id, conversation_id, request_id,
                              outcome, compaction_entry_id=None, reason=None):
    from app.conversation_repository import _now

    if not conn.in_transaction:
        raise RuntimeError('Context compaction requires an existing write transaction')
    if outcome not in {'completed', 'failed', 'unknown'} or (outcome == 'completed') != bool(compaction_entry_id):
        raise ValueError('Invalid context compaction outcome')
    scope = dict(workspace_id=workspace_id, member_id=member_id, conversation_id=conversation_id, request_id=request_id)
    receipt = read_context_compaction(conn, **scope)
    if receipt is None:
        return None
    current = receipt['result']['outcome']
    if current != 'running' and (current != 'unknown' or outcome != 'completed'):
        return receipt
    if outcome == 'completed' and not receipt['attempts_accounted']:
        outcome, reason, compaction_entry_id = 'unknown', 'interrupted', None
    if current == 'unknown' and conn.execute("""
        SELECT 1 FROM assistant_conversation_turns later
        JOIN assistant_conversation_turns original ON original.id=?
        WHERE later.conversation_id=original.conversation_id AND later.sequence>original.sequence
        LIMIT 1
    """, (receipt['turn_id'],)).fetchone():
        # A later prompt can automatically compact before appending its user message.
        return receipt
    result = {**receipt['result'], 'outcome': outcome, 'reason': reason, 'compaction_entry_id': compaction_entry_id}
    conn.execute('UPDATE assistant_conversation_turns SET status=?,result_json=?,updated_at=? WHERE id=?',
                 ('completed' if outcome == 'completed' else 'failed', json.dumps(result), _now(), receipt['turn_id']))
    return read_context_compaction(conn, **scope)


def recover_interrupted_context_compaction(conn: sqlite3.Connection, *, turn_id):
    from app.conversation_repository import _now

    if not conn.in_transaction:
        raise RuntimeError('Context compaction recovery requires an existing write transaction')
    conn.execute("""
        UPDATE assistant_conversation_turns
        SET status='failed',result_json=json_set(result_json,'$.outcome','unknown','$.reason','interrupted'),updated_at=?
        WHERE id=? AND status='running' AND json_extract(result_json,'$.kind')=?
    """, (_now(), turn_id, KIND))
