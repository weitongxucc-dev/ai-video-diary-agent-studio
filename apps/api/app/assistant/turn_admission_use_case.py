"""Conversation turn admission, frozen inputs and original-request replay.

Named checkpoints leave identity and transport reads to the caller. Conversation
CAS, receipts and input transitions remain with the existing durable owner.
"""
from __future__ import annotations

from app.assistant.projection import public_assistant_text

from collections.abc import Callable
from dataclasses import dataclass
import json
from sqlite3 import Connection
from types import SimpleNamespace

from app.assistant.material_tool_selection import material_tool_selection
from app.assistant.references import AssistantReferenceConflict, timeline_object_refs
from app.assistant.turn_attachments import PDF_KIND, attachment_items, without_attachments
from app.assistant.turn_pdf import TurnPdfError, TurnPdfStore
from app.assistant.turn_video import AssistantTurnVideoReference, TurnVideoError, TurnVideoStore
from app.conversation_repository import (
    ConversationDraftVersionConflict, ConversationReferenceVersionConflict,
    ConversationTurnAlreadyRunning, ConversationTurnObjectRefsUnverifiable, ConversationTurnRequestConflict,
)


class TurnRejected(Exception):
    def __init__(self, status_code, detail):
        super().__init__(str(detail))
        self.status_code, self.detail = status_code, detail


@dataclass(frozen=True)
class TransferredVideo:
    request_id: str
    asset_id: str
    updated_at: str
    file_revision: dict[str, str]


@dataclass(frozen=True)
class DirectTurnAdmission:
    """Trusted host capability for a submission with an empty desktop draft."""

    companion_device_id: str
    verify_target: Callable[[Connection], None]
    transferred_videos: tuple[TransferredVideo, ...] = ()


@dataclass(frozen=True)
class ReadWorkspace:
    pass


@dataclass(frozen=True)
class ReadConversationOwner:
    conversation_id: str


@dataclass(frozen=True)
class CleanText:
    value: str
    workspace_id: str


@dataclass(frozen=True)
class ValidateReference:
    reference: dict | None


@dataclass(frozen=True)
class ProfileSnapshot:
    kind: str
    profile_id: str
    version: str


@dataclass(frozen=True)
class KnowledgeSnapshot:
    knowledge_item_id: str
    version: str
    locator: str | None


@dataclass(frozen=True)
class AccessTask:
    task_id: str
    write: bool = False


@dataclass(frozen=True)
class ReadSubtitleTracks:
    workspace_id: str
    task_id: str


@dataclass(frozen=True)
class ResolveTurnScope:
    workspace_id: str
    task: object
    selection: object


@dataclass(frozen=True)
class ReadTimelineForTask:
    workspace_id: str
    task_id: str
    version_id: str


@dataclass(frozen=True)
class ReadTaskClipMaterial:
    task: object
    selected_refs: list[str]


@dataclass(frozen=True)
class ReadMaterialSnapshot:
    selection: dict


@dataclass(frozen=True)
class RegisterControl:
    turn_id: str


@dataclass(frozen=True)
class EmitTurnEvent:
    event: dict


@dataclass(frozen=True)
class RenderReplay:
    value: dict


@dataclass(frozen=True)
class RenderRunningTurn:
    reply: str
    provider: str
    model: str
    turn_id: str
    draft_version: int


@dataclass(frozen=True)
class RequestGenerationStop:
    workspace_id: str
    task_id: str
    request_id: str
    member_id: str


@dataclass(frozen=True)
class StopControl:
    turn_id: str


@dataclass(frozen=True)
class InvalidateGoal:
    turn_id: str
    reason: str


class TurnAdmissionUseCase:
    def __init__(self, *, conversations_for):
        self._conversations_for = conversations_for

    def begin(self, conversation_id, scope_kind, scope_id, message,
              client_request_id, expected_draft_version, request_context,
              *, expected_reference_version=None, authorize_replay=None,
              direct_admission: DirectTurnAdmission | None = None):
        workspace_id, member_id, conversation = yield ReadConversationOwner(conversation_id)
        if (scope_kind != "home" and conversation["scope_kind"] == "home"
                and conversation["scope_id"].startswith("draft:")):
            raise TurnRejected(409, "这条对话属于新视频草稿，请在草稿里继续。")
        if scope_kind == "task" and (
            (conversation["scope_kind"] == "task" and conversation["scope_id"] != scope_id)
            or (request_context.get("use_current_editor_selection") and conversation["scope_kind"] != "task")
        ):
            raise TurnRejected(409, "这条对话不属于当前作品，请切回该作品的对话后发送。")
        if (yield CleanText(message, workspace_id)) != message:
            raise TurnRejected(422, "请勿在对话中粘贴密钥或口令。")
        previous = self._conversations_for().request_context(
            str(client_request_id), conversation_id, workspace_id, member_id)
        if direct_admission is not None:
            if ((conversation["scope_kind"], conversation["scope_id"]) != (scope_kind, scope_id)
                    or expected_reference_version is None
                    or (previous or conversation).get("selected_reference") is not None):
                raise TurnRejected(409, "当前对话或引用已变更。")
            request_context = {**request_context, "companion_device_id": direct_admission.companion_device_id}
            if direct_admission.transferred_videos:
                if scope_kind != "home":
                    raise TurnRejected(409, "本批视频只能用于新创作。")
                request_context["transfer_request_ids"] = [item.request_id for item in direct_admission.transferred_videos]
                request_context["transfer_revisions"] = {
                    item.asset_id: item.file_revision for item in direct_admission.transferred_videos
                }
        pdf_evidence = None
        if expected_reference_version is None:
            if any(request_context.get(key) for key in (
                    "selection", "profile_reference", "knowledge_reference", "selected_object_refs")):
                raise TurnRejected(409, "请重新读取当前选中引用后再发送。")
            reference = None
        elif previous is not None:
            reference = previous.get("selected_reference")
        else:
            if conversation["reference_version"] != expected_reference_version:
                raise TurnRejected(409, "选中引用已变化，请重新读取后再发送。")
            saved = conversation["selected_reference"]
            other = without_attachments(saved)
            reference = yield ValidateReference(other)
            if attachments := attachment_items(saved):
                if scope_kind != "home" or request_context.get("kind") != "home":
                    raise TurnRejected(409, "本地附件只能随新创作对话的第一轮发送。")
                if reference != other:
                    raise TurnRejected(409, "选中引用已变化，请重新核对后再发送。")
                database = self._conversations_for().database_path
                for attachment in attachments:
                    if (yield CleanText(attachment["label"], workspace_id)) != attachment["label"]:
                        raise TurnRejected(422, "附件名称包含密钥或口令，请处理后重新选择。")
                    try:
                        if attachment["kind"] == PDF_KIND:
                            pages = TurnPdfStore(database).pages(workspace_id, member_id, conversation_id, attachment)
                            text = "\n\n".join(page["text"] for page in pages)
                            if (yield CleanText(text, workspace_id)) != text:
                                raise TurnRejected(422, "PDF 正文包含密钥或口令，请处理后重新选择。")
                            pdf_evidence = {**attachment, "pages": pages}
                        else:
                            video = AssistantTurnVideoReference.model_validate(attachment)
                            TurnVideoStore(database).read(workspace_id, member_id, conversation_id, video)
                    except (TurnPdfError, TurnVideoError) as exc:
                        raise TurnRejected(exc.status_code, str(exc)) from exc
                reference = saved
        if expected_reference_version is not None:
            request_context = {**request_context, "selected_reference": reference,
                               "expected_reference_version": expected_reference_version}
            target = dict(request_context.get("target_snapshot") or {})
            target["selected_references"] = (reference["items"] if reference and reference["kind"] == "selection"
                                              else [reference] if reference else [])
            request_context["target_snapshot"] = target
            if previous is not None:
                request_context["target_snapshot"] = previous.get("target_snapshot")
                if request_context.get("kind") == "task":
                    request_context["selected_object_refs"] = previous.get("selected_object_refs", [])
            elif direct_admission and direct_admission.transferred_videos:
                # selected_reference is the desktop draft CAS. The phone's
                # selection belongs exclusively to this consumed input.
                batch = {"kind": "selection", "items": [
                    {"kind": "material", "label": f"手机视频 {index}",
                     "selection": {"scope": "asset", "asset_id": video.asset_id, "expected_updated_at": video.updated_at}}
                    for index, video in enumerate(direct_admission.transferred_videos, 1)
                ]}
                target["selected_references"] = (yield ValidateReference(batch))["items"]
            elif request_context.get("use_current_editor_selection"):
                if reference is not None:
                    raise TurnRejected(409, "对话已有固定引用，请重新读取发送范围。")
                # The task turn has already validated this selection against the requested
                # timeline. Keep it on the consumed input only, under the same reference CAS.
            elif request_context.get("kind") == "task":
                frozen = yield from self.freeze_input(request_context, reference)
                request_context["selected_object_refs"] = frozen["selected_object_refs"]
                request_context["target_snapshot"] = {**target,
                    "material_selection": frozen["target_snapshot"].get("material_selection")}
        try:
            turn, created = self._conversations_for().create_turn_idempotent(
                conversation_id, workspace_id, member_id, message, str(client_request_id),
                expected_draft_version, request_context,
                expected_reference_version=expected_reference_version,
                empty_draft_guard=direct_admission.verify_target if direct_admission else None)
        except ConversationTurnObjectRefsUnverifiable as exc:
            if authorize_replay is None:
                raise TurnRejected(409, str(exc)) from exc
            yield from self.verify_original_request_access(
                client_request_id, conversation_id, workspace_id, member_id, authorize_replay)
            locator = f"/api/assistant/conversations/{conversation_id}/requests/{client_request_id}"
            raise TurnRejected(409, f"{exc} 请用 GET {locator} 回查原请求。") from exc
        except (ConversationReferenceVersionConflict, ConversationTurnAlreadyRunning,
                ConversationTurnRequestConflict) as exc:
            raise TurnRejected(409, str(exc)) from exc
        except ConversationDraftVersionConflict as exc:
            raise TurnRejected(409, {"error": "assistant_draft_conflict",
                "message": "发送前草稿版本或正文已变化；较新的草稿已保留，请重新读取后再发送。",
                "current_draft_version": exc.current["draft_version"]}) from exc
        if turn is None:
            raise TurnRejected(404, "对话不存在或当前成员无权访问。")
        if created:
            yield RegisterControl(turn["id"])
            if conversation["title"] == "新对话":
                self._conversations_for().update_title(conversation_id, workspace_id, member_id, message[:36])
        elif authorize_replay is not None:
            # A concurrent send can commit the receipt after the initial read.
            # Verify access to the committed request before announcing its turn.
            yield from self.verify_original_request_access(
                client_request_id, conversation_id, workspace_id, member_id, authorize_replay)
        # Task replay announces the turn only after its stored response is read.
        # Otherwise the stream's failure handler could write to the original turn.
        if created or scope_kind != "task":
            yield EmitTurnEvent({"type": "turn_started", "turn_id": turn["id"], "turn_state": turn["status"],
                                "draft_version": expected_draft_version + 1})
            if not created and turn["status"] != "running":
                yield EmitTurnEvent({"type": "turn_status", "turn_id": turn["id"], "turn_state": turn["status"]})
        return turn["id"], created, {**turn, "turn_pdf_evidence": pdf_evidence} if created and pdf_evidence else turn

    def verify_original_request_access(self, client_request_id, conversation_id, workspace_id, member_id, authorize_replay):
        original_context = self._conversations_for().request_context(
            str(client_request_id), conversation_id, workspace_id, member_id)
        if original_context is None:
            raise TurnRejected(404, "原请求不存在或当前成员无权访问。")
        yield from authorize_replay(workspace_id, member_id, original_context)

    def freeze_input(self, context, reference):
        items = reference["items"] if reference and reference["kind"] == "selection" else [reference] if reference else []
        workspace_id = yield ReadWorkspace()
        snapshot = {"selected_references": items}
        context = {**context, "selected_reference": reference}
        profiles = [item for item in items if item["kind"] in {"person", "voice"}]
        knowledge = [item for item in items if item["kind"] == "knowledge"]
        profile = profiles[0] if len(profiles) == 1 else None
        knowledge_item = knowledge[0] if len(knowledge) == 1 else None
        context["profile_reference"] = ({key: profile[key] for key in ("kind", "profile_id", "version")} if profile else None)
        context["knowledge_reference"] = ({key: knowledge_item[key] for key in ("knowledge_item_id", "version", "locator")
                                           if key in knowledge_item} if knowledge_item else None)
        snapshot["profile_reference"] = ((yield ProfileSnapshot(profile["kind"], profile["profile_id"], profile["version"])) if profile else None)
        snapshot["knowledge_reference"] = ((yield KnowledgeSnapshot(knowledge_item["knowledge_item_id"], knowledge_item["version"], knowledge_item.get("locator"))) if knowledge_item else None)
        if context["kind"] == "task":
            task, _member_id = yield AccessTask(context["task_id"])
            tracks = yield ReadSubtitleTracks(workspace_id, task.id)
            try:
                refs = timeline_object_refs(items, task.id, subtitle_tracks=tracks)
            except AssistantReferenceConflict as exc:
                raise TurnRejected(409, str(exc)) from exc
            stage, refs = yield ResolveTurnScope(workspace_id, task, SimpleNamespace(
                context_stage=context["stage"], selected_object_refs=refs, playhead_ms=None))
            version = ((yield ReadTimelineForTask(workspace_id, task.id, task.current_timeline_version_id))
                       if task.current_timeline_version_id else None)
            context.update(stage=stage, selected_object_refs=refs, playhead_ms=None,
                           expected_timeline_version_id=task.current_timeline_version_id,
                           expected_timeline_sequence=version.sequence if version else 0)
            snapshot.update(timeline_version_id=task.current_timeline_version_id,
                            timeline_sequence=version.sequence if version else 0,
                            material_selection=(yield ReadTaskClipMaterial(task, refs)))
        elif context["kind"] == "material":
            materials = [item for item in items if item["kind"] == "material"]
            selection = materials[0]["selection"] if len(materials) == 1 else None
            context["selection"] = selection
            if selection:
                selection, _asset = yield ReadMaterialSnapshot(selection)
                snapshot.update(selection)
        context["target_snapshot"] = snapshot
        return context

    def verify_input(self, item, *, conversation_id, owner, turn_id):
        try:
            current_workspace, current_member, _current = yield ReadConversationOwner(conversation_id)
            if (current_workspace, current_member) != owner:
                raise PermissionError("当前成员或工作区已变化，请重新发送。")
            frozen = item["request_context"]
            reference = yield ValidateReference(frozen.get("selected_reference"))
            fresh = yield from self.freeze_input(frozen, reference)
            snapshot = fresh["target_snapshot"]
            if frozen["kind"] == "task" and any(snapshot.get(key) != frozen["target_snapshot"].get(key)
                    for key in ("timeline_version_id", "timeline_sequence")):
                raise ValueError("接收追加输入后任务版本发生变化，请重新查看对象后发送；未改绑新版。")
        except TurnRejected as exc:
            raise ValueError(str(exc.detail)) from exc
        references = snapshot["selected_references"]
        if fresh["kind"] == "task":
            selection = snapshot.get("material_selection")
        else:
            materials = [reference["selection"] for reference in references if reference["kind"] == "material"]
            selection = materials[0] if len(materials) == 1 else None
        material = material_tool_selection(selection)
        delta = {
            "INPUT_ID": item["input_id"], "INPUT_TURN_ID": turn_id,
            "USER_INSTRUCTION": item["message"], "SELECTED_REFS": json.dumps(fresh.get("selected_object_refs", [])),
            "SELECTED_REFERENCES": json.dumps(references, ensure_ascii=False),
            "PLAYHEAD_MS": "", "MATERIAL_SELECTION": json.dumps(material) if material is not None else "",
            "PROFILE_REFERENCE": json.dumps(snapshot["profile_reference"]) if snapshot.get("profile_reference") else "",
            "KNOWLEDGE_REFERENCE": json.dumps(snapshot["knowledge_reference"]) if snapshot.get("knowledge_reference") else "",
            "TASK_VERSION": json.dumps({key: snapshot[key] for key in ("timeline_version_id", "timeline_sequence")}) if fresh["kind"] == "task" else "",
            "TASK_READ_READY": "", "SCRIPT_DRAFT_UPDATED_AT": "", "EDIT_CAPABILITIES": "",
            "MEDIA_SCRIPT_CAPABILITIES": "", "SCRIPT_TOOL_CAPABILITIES": "",
        }
        return {"environment": {f"AI_VIDEO_DIARY_AGENT_{key}": value for key, value in delta.items()},
                "frozen_context": {"kind": fresh["kind"], "task_id": fresh.get("task_id"),
                    "selected_object_refs": fresh.get("selected_object_refs", []), "target_snapshot": snapshot}}

    def replay(self, turn_id, *, provider, model, draft_version):
        turn = self._conversations_for().get_turn(turn_id)
        if turn is None:
            raise TurnRejected(404, "对话轮次不存在。")
        if turn["status"] == "failed":
            failure = turn.get("result") or {}
            raise TurnRejected(failure.get("status_code", 503), failure.get("message", "上一轮已失败，请检查后明确重试。"))
        if turn["status"] in {"completed", "stopped"}:
            stored = turn.get("result")
            response = stored.get("response") if isinstance(stored, dict) else None
            if not isinstance(response, dict):
                raise TurnRejected(500, "已持久化轮次缺少原始结果，未重复执行工具。")
            return (yield RenderReplay(response))
        return (yield RenderRunningTurn(public_assistant_text(turn["assistant_text"]), provider, model, turn_id, draft_version))

    def stop(self, conversation_id, turn_id):
        workspace_id, member_id, _row = yield ReadConversationOwner(conversation_id)
        turn = self._conversations_for().get_turn(turn_id)
        if turn is None or turn["conversation_id"] != conversation_id:
            raise TurnRejected(404, "对话轮次不存在。")
        if turn["status"] != "running":
            if (turn["status"] == "completed" and (turn.get("result") or {}).get("awaiting_device_for_edit")
                    and self._conversations_for().stop_edit_device_wait(turn_id, conversation_id, workspace_id, member_id)):
                return {"turn_id": turn_id, "status": "stopped"}
            raise TurnRejected(409, "这一轮已经结束，未重复执行停止。")
        context = self._conversations_for().consumed_turn_request_context(turn_id, conversation_id, workspace_id, member_id)
        if not context:
            raise TurnRejected(409, "原请求回执无法核对，未确认停止；请先回查原请求。")
        if context.get("kind") == "script_generation":
            try:
                yield RequestGenerationStop(workspace_id, context["task_id"], context["generation_request_id"], member_id)
            except KeyError as exc:
                raise TurnRejected(404, "原生成请求不存在") from exc
            except PermissionError as exc:
                raise TurnRejected(403, str(exc)) from exc
            except ValueError as exc:
                raise TurnRejected(409, str(exc)) from exc
            yield StopControl(turn_id)
            return {"turn_id": turn_id, "status": "stopping"}
        if not (yield StopControl(turn_id)):
            raise TurnRejected(409, "这一轮已结束或没有可停止的助手进程。")
        yield InvalidateGoal(turn_id, "user_stopped")
        return {"turn_id": turn_id, "status": "stopping"}
