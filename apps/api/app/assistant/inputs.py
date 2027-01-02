"""User input receipts and read-only progress replies in conversation storage."""
from __future__ import annotations
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from uuid import uuid4


def message_options(execution_mode, content_parts):
    # Omitted defaults keep historical request identities replayable.
    return {**({"execution_mode": execution_mode} if execution_mode != "normal" else {}),
            **({"content_parts": content_parts} if content_parts is not None else {})}


def validate_content_parts(parts, reference, clean_text):
    from app.assistant.turn_attachments import reference_items

    count = len(reference_items(reference))
    texts = []
    for part in parts or ():
        if part["type"] == "reference":
            if not 0 <= part["ref_index"] < count:
                raise ValueError("句中的引用已失效，请重新选择后发送。")
        else:
            texts.append(part["text"])
    if texts and clean_text("".join(texts)) != "".join(texts):
        raise ValueError("请勿在对话中粘贴密钥或口令。")


class AssistantInputConflict(ValueError):
    pass


class AssistantInputTurnEnded(AssistantInputConflict):
    pass


@dataclass(frozen=True)
class TaskProgress:
    """Facts from the authorized TaskRun and its current work version."""

    state: str
    current_version_id: str | None
    result_version_id: str | None = None
    verified_result: Literal['draft', 'video'] | None = None


def is_progress_question(message: str) -> bool:
    text = message.strip().rstrip('。！？.!?').rstrip()
    if text.endswith(('啊', '呀', '呢')):
        text = text[:-1]
    return text in {
        '进展是什么', '进度怎么样', '现在进展如何', '现在怎么样了',
        '做好了吗', '做完了吗', '处理好了吗', '完成了吗',
        '现在做到哪里了', '现在做到哪一步了', '做到哪一步了', '进展如何',
        '怎么还没好', '有进展吗', '只查进度', '目前进度如何',
    }


def progress_reply(progress: TaskProgress | None) -> str:
    if progress is None:
        return '暂时查不到这次制作的进展。可以打开作品查看当前保存的内容。'
    if progress.state == 'running':
        return '这次制作还在处理。可以在作品里查看已经保存的内容。'
    if progress.state == 'needs_confirmation':
        return '这次制作在等你确认。请先查看这次修改，再决定是否采用。'
    if progress.state == 'failed':
        return '这次制作未完成。请打开作品查看当前保存的内容，再决定下一步。'
    if progress.state == 'cancelled':
        return '这次制作已取消。可以打开作品查看已经保存的内容。'
    if progress.state == 'succeeded' and progress.result_version_id:
        if progress.result_version_id != progress.current_version_id:
            return '这次制作的结果属于较早的版本。请打开作品查看当前版本。'
        if progress.verified_result == 'draft':
            return '这次修改已保存到当前草稿。可以打开作品查看。'
        if progress.verified_result == 'video':
            return '当前版本的成片已更新。可以打开作品播放。'
    return '暂时无法核实这次制作的结果。可以打开作品查看当前保存的内容。'


def _now():
    return datetime.now(timezone.utc).isoformat()


def settle_inputs(events, reason, *, adopted_input_id=None):
    for item in events:
        if item.get("type") == "assistant_input" and item["status"] in {"accepted", "consumed"}:
            if item["status"] == "accepted":
                # Receipt belongs to the conversation, not the lifetime of a
                # model turn. It remains withdrawable until a safe point claims it.
                item.update(reason="waiting_agent", updated_at=_now())
                continue
            if item.get('business_effect') or (item.get('submission') or {}).get('status') in {'submitted','result_unknown'}:
                item.update(reason='read_original_input_request',updated_at=_now())
                continue
            if item['status']=='consumed' and item['input_id']==adopted_input_id:
                # The owner already adopted/sealed this goal in its writer.
                # Ending its model turn does not withdraw that authority.
                item.update(reason='adopted_goal_turn_interrupted',updated_at=_now())
                continue
            item.update(status="interrupted", reason=reason, updated_at=_now())
    return events


def list_inputs(conn, conversation_id, workspace_id, member_id):
    rows = conn.execute("SELECT t.events_json FROM assistant_conversation_turns t JOIN assistant_conversations c ON c.id=t.conversation_id WHERE c.id=? AND c.workspace_id=? AND c.member_id=? ORDER BY t.sequence", (conversation_id, workspace_id, member_id)).fetchall()
    inputs = [event for row in rows for event in json.loads(row["events_json"]) if event.get("type") == "assistant_input"]
    inputs.extend(_routed_inputs(conn, conversation_id, workspace_id, member_id))
    return sorted(inputs, key=lambda item: item['created_at'])


def _routed_inputs(conn, conversation_id, workspace_id, member_id):
    turns = conn.execute(
        "SELECT r.request_context_json,t.id,t.status,t.updated_at,r.created_at "
        "FROM assistant_conversation_request_receipts r JOIN assistant_conversation_turns t "
        "ON t.id=r.turn_id AND t.conversation_id=r.conversation_id "
        "WHERE r.conversation_id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed' "
        "AND json_type(r.request_context_json,'$.conversation_input')='object'",
        (conversation_id, workspace_id, member_id),
    )
    for turn in turns:
        binding = json.loads(turn['request_context_json'])['conversation_input']
        status = {'running': 'consumed', 'completed': 'completed'}.get(turn['status'], 'interrupted')
        yield {**binding, 'type': 'assistant_input', 'delivery_turn_id': turn['id'],
               'status': status, 'reason': None, 'understanding': None, 'business_effect': None,
               'created_at': turn['created_at'], 'updated_at': turn['updated_at']}


def routed_input_locations(conversations, conversation_id, workspace_id, member_id):
    with conversations._connect() as conn:
        return {
            item['delivery_turn_id']: {'input_id': item['input_id'], 'target_turn_id': item['target_turn_id']}
            for item in _routed_inputs(conn, conversation_id, workspace_id, member_id)
        }


def record_progress_answer(conn, *, conversation_id, workspace_id, member_id, task_id,
                           request_id, message, stage, draft_version, reference_version, reference,
                           read_reply, input_binding=None, options=None):
    """Consume the question and save its answer without touching the original run."""
    chat = conn.execute(
        "SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?",
        (conversation_id, workspace_id, member_id),
    ).fetchone()
    if chat is None or chat['scope_kind'] != 'task' or chat['scope_id'] != task_id:
        raise KeyError(conversation_id)
    context = {'kind': 'task_progress', 'task_id': task_id, 'stage': stage,
               'expected_reference_version': reference_version}
    if options:
        context.update(options)
        if "content_parts" in options:
            context["selected_reference"] = reference
    if input_binding is not None:
        context['conversation_input'] = input_binding
    prior = conn.execute(
        "SELECT r.*,t.assistant_text FROM assistant_conversation_request_receipts r "
        "LEFT JOIN assistant_conversation_turns t ON t.id=r.turn_id WHERE r.client_request_id=?",
        (request_id,),
    ).fetchone()
    if prior is not None:
        saved = json.loads(prior["request_context_json"])
        if "content_parts" in context:
            # A replay uses the original selection, even after a later draft changed it.
            context["selected_reference"] = saved.get("selected_reference")
        if (prior['conversation_id'], prior['workspace_id'], prior['member_id'], prior['user_message'],
                prior['expected_draft_version'], prior['outcome']) != (
                conversation_id, workspace_id, member_id, message, draft_version, 'consumed'
        ) or saved != context:
            raise AssistantInputConflict('这条消息的发送记录已用于其他内容。草稿已保留。')
        return prior['turn_id'], prior['assistant_text']
    if any(item['input_id'] == request_id for item in list_inputs(conn, conversation_id, workspace_id, member_id)):
        raise AssistantInputConflict('这条消息已经发送。请查看对话。')
    selected = json.loads(chat['selected_reference_json']) if chat['selected_reference_json'] else None
    if reference_version != chat['reference_version'] or reference != selected:
        raise AssistantInputConflict('选中的引用已变化。请重新查看后发送。草稿已保留。')
    if chat['draft_version'] != draft_version or chat['draft_text'] != message:
        raise AssistantInputConflict('草稿已更新。请重新查看后发送。')
    if input_binding is not None and conn.execute(
        "SELECT 1 FROM assistant_conversation_turns WHERE id=? AND conversation_id=?",
        (input_binding['target_turn_id'], conversation_id),
    ).fetchone() is None:
        raise KeyError(input_binding['target_turn_id'])
    reply = read_reply()
    turn_id, now = str(uuid4()), _now()
    sequence = conn.execute(
        "SELECT COALESCE(MAX(sequence),0)+1 FROM assistant_conversation_turns WHERE conversation_id=?",
        (conversation_id,),
    ).fetchone()[0]
    conn.execute(
        "INSERT INTO assistant_conversation_turns "
        "(id,conversation_id,sequence,user_message,assistant_text,status,events_json,result_json,created_at,updated_at) "
        "VALUES(?,?,?,?,?,'completed','[]','{\"kind\":\"task_progress\"}',?,?)",
        (turn_id, conversation_id, sequence, message, reply, now, now),
    )
    conn.execute(
        "INSERT INTO assistant_conversation_request_receipts "
        "(client_request_id,conversation_id,workspace_id,member_id,scope_kind,scope_id,user_message,"
        "expected_draft_version,request_context_json,outcome,turn_id,created_at) "
        "VALUES(?,?,?,?,'task',?,?,?,?,'consumed',?,?)",
        (request_id, conversation_id, workspace_id, member_id, task_id, message, draft_version,
         json.dumps(context, ensure_ascii=False), turn_id, now),
    )
    conn.execute(
        "UPDATE assistant_conversations SET draft_text='',draft_version=draft_version+1,"
        "draft_write_id=NULL,updated_at=? WHERE id=?",
        (now, conversation_id),
    )
    return turn_id, reply


def answer_progress(conversations, reader, request, *, conversation, task_id, request_id, message, stage,
                    draft_version, reference_version, reference, input_binding=None, options=None):
    workspace_id, member_id = conversation['workspace_id'], conversation['member_id']
    target = input_binding['target_turn_id'] if input_binding else None
    def read_reply():
        facts = reader(request, workspace_id, member_id, conversation['id'], task_id, target) if reader else None
        return progress_reply(facts)

    with conversations._connect() as conn:
        conn.execute('BEGIN IMMEDIATE')
        return record_progress_answer(conn, conversation_id=conversation['id'], workspace_id=workspace_id,
            member_id=member_id, task_id=task_id, request_id=request_id, message=message, stage=stage,
            draft_version=draft_version, reference_version=reference_version, reference=reference,
            read_reply=read_reply, input_binding=input_binding, options=options)


def enqueue_input(conn, *, conversation_id, workspace_id, member_id, target_turn_id,
                  client_request_id, message, mode, expected_draft_version,
                  expected_reference_version, request_context):
    if mode not in {"steer", "follow_up"} or not message.strip() or not client_request_id:
        raise AssistantInputConflict("追加输入缺少文字、请求身份或有效模式。")
    chat = conn.execute("SELECT * FROM assistant_conversations WHERE id=? AND workspace_id=? AND member_id=?", (conversation_id, workspace_id, member_id)).fetchone()
    if chat is None:
        raise KeyError("对话不可用")
    binding = {"target_turn_id": target_turn_id, "message": message, "mode": mode,
               "expected_draft_version": expected_draft_version, "expected_reference_version": expected_reference_version,
               "request_context": request_context,
               **message_options(request_context.get("execution_mode", "normal"), request_context.get("content_parts"))}
    for previous in list_inputs(conn, conversation_id, workspace_id, member_id):
        if previous["input_id"] == client_request_id:
            if any(previous.get(key) != value for key, value in binding.items()):
                raise AssistantInputConflict("此追加请求身份已用于不同文字、目标或版本。")
            return previous, False
    turn = conn.execute("SELECT * FROM assistant_conversation_turns WHERE id=? AND conversation_id=?", (target_turn_id, conversation_id)).fetchone()
    if turn is None:
        raise AssistantInputConflict("目标轮次不可用；草稿仍保留。")
    if turn["status"] == "stopped":
        raise AssistantInputConflict("这一轮已停止。草稿已保留，可以重新发送。")
    if is_compaction_turn(turn):
        raise AssistantInputConflict("正在整理对话。草稿已保留，可以稍后发送。")
    if turn["status"] != "running":
        raise AssistantInputTurnEnded("上一轮已结束。可在同一作品发送新的要求。草稿已保留。")
    if chat["draft_version"] != expected_draft_version or chat["draft_text"] != message:
        raise AssistantInputConflict("追加输入草稿已变化，请重新读取后发送。")
    selected = json.loads(chat["selected_reference_json"]) if chat["selected_reference_json"] else None
    if expected_reference_version != chat["reference_version"] or request_context.get("selected_reference") != selected:
        raise AssistantInputConflict("追加输入引用已变化，请重新选择；没有改绑目标。")
    now = _now()
    item = {"type": "assistant_input", "input_id": client_request_id, **binding,
            "status": "accepted", "understanding": None, "business_effect": None,
            "created_at": now, "updated_at": now, "reason": "waiting_agent"}
    events = json.loads(turn["events_json"])
    events.append(item)
    conn.execute("UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?", (json.dumps(events, ensure_ascii=False), now, target_turn_id))
    conn.execute("UPDATE assistant_conversations SET draft_text='',draft_version=draft_version+1,draft_write_id=NULL,updated_at=? WHERE id=?", (now, conversation_id))
    return item, True


def is_compaction_turn(turn):
    return json.loads(turn["result_json"] or "{}").get("kind") == "context_compaction"


def mark_input_consumed(events, item, *, delivery_turn_id=None):
    order = max((event.get("consumption_order", 0) for event in events
                 if event.get("type") == "assistant_input"), default=0)
    item.update(status="consumed", reason=None, updated_at=_now(), consumption_order=order + 1)
    if delivery_turn_id is not None:
        item["delivery_turn_id"] = delivery_turn_id


def consumed_inputs(events: list[dict]) -> list[dict]:
    """Use consumption order, preserving event order for older receipts."""
    return sorted((item for item in events if item.get("type") == "assistant_input"
                   and item["status"] in {"consumed", "completed", "interrupted"}),
                  key=lambda item: item.get("consumption_order", 0))


def latest_consumed_input(events: list[dict]) -> dict | None:
    items = consumed_inputs(events)
    return items[-1] if items else None


def active_input(events: list[dict]) -> dict | None:
    """Interrupted input cannot restore a preceding input's write permission."""
    latest = latest_consumed_input(events)
    if latest and latest["status"] != "interrupted":
        return latest
    return None


def settle_delivered_input(conn, turn_id, status):
    """The receipt stays on its original turn when Pi runs a later safe point."""
    rows=conn.execute("SELECT DISTINCT t.id,t.events_json FROM assistant_conversation_turns t "
        "JOIN json_each(t.events_json) e WHERE json_extract(e.value,'$.type')='assistant_input' "
        "AND json_extract(e.value,'$.delivery_turn_id')=? AND json_extract(e.value,'$.status')='consumed'",(turn_id,)).fetchall()
    for row in rows:
        events=json.loads(row['events_json'])
        for item in events:
            if item.get('type')=='assistant_input' and item.get('delivery_turn_id')==turn_id and item['status']=='consumed':
                if status!='completed' and (item.get('business_effect') or
                        (item.get('submission') or {}).get('status') in {'submitted','result_unknown'}):
                    item.update(reason='read_original_input_request',updated_at=_now())
                    continue
                item.update(status='completed' if status=='completed' else 'interrupted',updated_at=_now(),
                    reason=None if status=='completed' else 'input_runner_interrupted')
        conn.execute('UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?',
            (json.dumps(events,ensure_ascii=False),_now(),row['id']))


def _stored_input(conn, conversation_id, workspace_id, member_id, input_id):
    rows = conn.execute(
        "SELECT t.* FROM assistant_conversation_turns t JOIN assistant_conversations c ON c.id=t.conversation_id "
        "WHERE c.id=? AND c.workspace_id=? AND c.member_id=? ORDER BY t.sequence",
        (conversation_id, workspace_id, member_id),
    )
    for row in rows:
        events = json.loads(row["events_json"])
        for item in events:
            if item.get("type") == "assistant_input" and item["input_id"] == input_id:
                return row, events, item
    raise KeyError("追加输入不可用")


def _save_input(conn, row, events, item):
    conn.execute("UPDATE assistant_conversation_turns SET events_json=?,updated_at=? WHERE id=?",
                 (json.dumps(events, ensure_ascii=False), item["updated_at"], row["id"]))


def promote_input(conn, *, conversation_id, workspace_id, member_id, input_id):
    row, events, item = _stored_input(conn, conversation_id, workspace_id, member_id, input_id)
    if row["status"] != "running" or is_compaction_turn(row) or item["status"] != "accepted" or item["mode"] != "follow_up":
        raise AssistantInputConflict("这条消息目前不能提前发送。请查看它的最新状态。")
    if item.get("delivery_mode") != "steer":
        item.update(delivery_mode="steer", updated_at=_now())
        _save_input(conn, row, events, item)
    return item


def transition_input(conn, *, conversation_id, workspace_id, member_id, input_id, status, reason=None):
    allowed = {"withdrawn": {"accepted"}, "consumed": {"accepted"}, "rejected": {"accepted"},
               "completed": {"consumed"}, "interrupted": {"consumed"}}
    if status not in allowed:
        raise AssistantInputConflict("无效的追加输入状态")
    row, events, item = _stored_input(conn, conversation_id, workspace_id, member_id, input_id)
    if status == "consumed":
        if item["status"] != "accepted" or row["status"] != "running" or is_compaction_turn(row):
            raise AssistantInputConflict("追加输入已处理，不能撤回或重复消费。")
        mark_input_consumed(events, item)
    elif item["status"] == status:
        return item
    elif item["status"] in allowed[status]:
        item.update(status=status, reason=reason, updated_at=_now())
    else:
        raise AssistantInputConflict("追加输入已处理，不能撤回或重复消费。")
    _save_input(conn, row, events, item)
    return item
