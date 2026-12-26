"""Bind source adoption to a real consumed home input, rechecked in its writer."""
from datetime import datetime
import hashlib
from itertools import groupby
import json
from pathlib import Path

from app.materials.source_files import MaterialSourceFileAccess
from app.creation.intent_use_case import CreationIntentUseCase, read_current_request_intent
from app.creation.source_task_use_case import SourceTaskConflict
from app.creation.request_workflow_use_case import current_input, require_running_turn


class SourceTaskBinding:
    def __init__(self, conversations, *, read_asset=None):
        self.conversations = conversations
        self.read_asset = read_asset

    def _source(self, conn, turn_id, input_id, actor, request_id, *, payload):
        member_id = actor.user_id or actor.member_id
        row = conn.execute(
            "SELECT t.*,r.request_context_json FROM assistant_conversation_turns t "
            "JOIN assistant_conversation_request_receipts r ON r.turn_id=t.id "
            "WHERE t.id=? AND r.workspace_id=? AND r.member_id=? AND r.outcome='consumed'",
            (turn_id, actor.workspace_id, member_id)).fetchone()
        if row is None:
            raise SourceTaskConflict("没有当前成员已消费的原片创作输入")
        turn = dict(row)
        turn["events"] = json.loads(turn["events_json"])
        require_running_turn(turn)
        _, message, active = current_input(turn, input_id)
        context = active["request_context"] if active else json.loads(row["request_context_json"])
        if context.get("kind") != "home":
            raise SourceTaskConflict("已有任务的修改必须沿原任务执行，不能另建原片任务")
        latest = conn.execute("SELECT id FROM assistant_conversation_turns WHERE conversation_id=? "
            "AND user_message!='' ORDER BY sequence DESC LIMIT 1", (row["conversation_id"],)).fetchone()
        if latest is None or latest["id"] != turn_id:
            raise SourceTaskConflict("用户输入已经变化，没有沿旧输入创建作品")
        current_request_intent = read_current_request_intent(conn, workspace_id=actor.workspace_id,
            member_id=member_id, turn_id=turn_id, input_id=input_id)
        # Direct home creation has no task-scoped understanding tool or inherited plan.
        understanding = active.get("understanding") if active is not None else next(
            (event for event in turn["events"]
             if event.get("type") == "assistant_input_understanding" and event.get("input_id") is None), None)
        if ((current_request_intent is not None and not CreationIntentUseCase.production_delegation(current_request_intent))
                or (understanding or {}).get("kind") in {"query", "clarification", "candidate"}):
            raise SourceTaskConflict("本轮没有制作委托，不能创建原片任务")
        material_refs = [
            item for item in context.get("target_snapshot", {}).get("selected_references", [])
            if item.get("kind") == "material"
        ]
        if context.get("transfer_request_ids"):
            expected = [(ref["selection"]["asset_id"], datetime.fromisoformat(ref["selection"]["expected_updated_at"]))
                        for ref in material_refs]
            cuts = payload.get("cuts", [payload])
            actual = [(cut["asset_id"], datetime.fromisoformat(cut["expected_asset_updated_at"])) for cut in cuts]
            if (not context.get("companion_device_id") or len(expected) != len(context["transfer_request_ids"])
                    or [key for key, _ in groupby(actual)] != expected):
                raise SourceTaskConflict("请按手机选择顺序使用本轮全部视频和原版本。")
            if self.read_asset is None:
                raise SourceTaskConflict("无法核对手机选片来源。")
            for asset_id, version in expected:
                try:
                    asset = self.read_asset(actor.workspace_id, asset_id, connection=conn)
                    path = Path(asset.path)
                    revision = MaterialSourceFileAccess.material_copy_revision(path.stat())
                except (KeyError, OSError) as exc:
                    raise SourceTaskConflict("手机选片已不可用。") from exc
                if (asset.owner_user_id != member_id or asset.updated_at != version or path.is_symlink()
                        or revision != context.get("transfer_revisions", {}).get(asset_id)):
                    raise SourceTaskConflict("手机选片来源已变化，请重新选择。")
        elif "cuts" in payload and material_refs:
            raise SourceTaskConflict("自主选片不能覆盖用户已固定的原片选择")
        windows = [
            {**item["source_window"], "asset_id": item["selection"]["asset_id"],
             "asset_updated_at": item["selection"]["expected_updated_at"]}
            for item in material_refs if item.get("source_window")
        ]
        if len(windows) > 1:
            if len({(item["asset_id"], item["asset_updated_at"], item["preserve_audio"]) for item in windows}) != 1:
                raise SourceTaskConflict("一次原片区间剪辑只能使用同一版本的原片和同一种原声设置")
            frozen = {"selected_windows": windows}
        else:
            frozen = {"selected_window": windows[0]} if windows else {}
        return {**frozen, "kind": "conversation_input", "workspace_id": actor.workspace_id, "member_id": member_id,
            "conversation_id": row["conversation_id"], "turn_id": turn_id,
            "input_id": input_id, "request_id": request_id,
            "selected_asset_id": (context.get("target_snapshot", {}).get("material_selection") or {}).get("asset_id"),
            "message_digest": hashlib.sha256(message.encode()).hexdigest()}

    def prepare(self, turn_id, input_id, actor, request_id, payload):
        def read_source(conn):
            return self._source(conn, turn_id, input_id, actor, request_id, payload=payload)
        with self.conversations._connect() as conn:
            source = read_source(conn)
        try:
            self.conversations.bind_source_task_input(source, payload, verify_source=read_source)
        except ValueError as exc:
            raise SourceTaskConflict(str(exc)) from exc
        def guard(conn):
            if read_source(conn) != source:
                raise SourceTaskConflict("原片创作输入在采用前已变化")
            original = self.conversations.read_source_task_input(actor.workspace_id, actor.user_id or actor.member_id,
                request_id, connection=conn)
            if original != {"source": source, "payload": payload}:
                raise SourceTaskConflict("原片请求的固定输入已经变化")
        return source, guard
