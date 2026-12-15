"""Formal companion command admission and read-only original request projection."""
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from functools import partial
import json
from pathlib import Path
import re
from sqlite3 import Connection
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.assistant.failures import FAILURE_BILLING_REQUIRED, turn_billing_failure
from app.assistant.inputs import latest_consumed_input
from app.assistant.projection import public_assistant_text
from app.assistant.turn_admission_use_case import DirectTurnAdmission, TransferredVideo
from app.companion.identity import CompanionIdentity
from app.conversation_repository import ConversationRepository
from app.creation.contracts import CreationTask, TimelineVersion
from app.mobile_transfers import MobileTransferActor, MobileTransferError, MobileTransfers
from app.schemas import CreationTaskAssistantTurnRequest, WorkspaceAssistantPlanTurnRequest
from app.source_policy import knowledge_item_readable


TaskID = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Instruction = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)]
CommandStatus = Literal["running", "completed", "failed", "stopped", "recovered"]
PRIVATE_TEXT = re.compile(
    r"(?i)(?:file|smb)://|(?<![a-z0-9_])[a-z]:[\\/]|\\\\[^\s\\]+\\"
    r"|https?://(?:localhost\b|127\.\d+\.\d+\.\d+\b|\[::1\])"
    r"|\beyJ[\w-]+\.[\w-]+\.[\w-]+\b"
)

# Keep the query and fragment in the slash check: both can contain local paths.
# Credentials and loopback addresses are checked against the full original text.
WEB_LINK_BASE = re.compile(r"""https?://[^\s?#<>"'(),;|：，。；！？、“”‘’（）【】]+""", re.I)
LOCAL_PATH = re.compile(
    r"(?<![\w/])/(?![/\s])"
    # A directory needs no extension. Prefer hiding ambiguous 甲/乙/丙 over
    # exposing a private path. Single separators and spaced lists stay visible.
    r"|(?<=[\u3400-\u9fff])/[\w.-][\w. -]*/(?=[^/\s])"
)


class CommandTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: TaskID | None


class NewHomeFrom(BaseModel):
    model_config = ConfigDict(extra="forbid")

    conversation_id: UUID
    last_turn_id: UUID


class ContextRequest(CommandTarget):
    new_home_from: NewHomeFrom | None = None


class CommandContext(CommandTarget):
    conversation_id: UUID
    expected_draft_version: int = Field(strict=True, ge=0)
    expected_reference_version: int = Field(strict=True, ge=0)
    expected_timeline_version_id: str | None
    expected_timeline_sequence: int | None = Field(strict=True, ge=0)


class CommandSubmission(CommandContext):
    client_request_id: UUID
    message: Instruction
    transfer_request_ids: list[UUID] = Field(default_factory=list, min_length=1, max_length=12)


class CommandReply(CommandTarget):
    reply: str | None
    reply_only: Literal[True] | None = None
    failure_reason: Literal["model_billing_required"] | None = None


class CommandResult(CommandReply):
    conversation_id: UUID
    client_request_id: UUID
    turn_id: UUID | None
    status: CommandStatus


class CommandHistoryTurn(CommandReply):
    source_turn_id: UUID | None = None
    waiting_reason: Literal["await_render_device_preparation"] | None = None
    turn_id: UUID
    client_request_id: UUID | None
    message: str | None
    status: CommandStatus
    created_at: datetime


class CommandHistory(CommandTarget):
    conversation_id: UUID | None
    turns: list[CommandHistoryTurn]


def desktop_conflict() -> HTTPException:
    return HTTPException(409, detail={
        "error": "companion_command_conflict",
        "message": "电脑上的草稿、选中引用、对话或作品状态已变化。请先在电脑处理，再在手机重新确认。",
    })


def receipt_not_found() -> HTTPException:
    return HTTPException(404, detail="未找到这次指令的正式回执。")


def build_command_router(
    *,
    identity_for: Callable[[Request], CompanionIdentity],
    conversations_for: Callable[[], ConversationRepository],
    transfers_for: Callable[[], MobileTransfers],
    validate_scope: Callable[[Request, str, str], None],
    owned_conversation: Callable[[Request, str], tuple[str, str, dict]],
    read_task: Callable[..., CreationTask],
    read_timeline: Callable[..., TimelineVersion],
    execute_home: Callable[[Request, WorkspaceAssistantPlanTurnRequest], object],
    execute_task: Callable[[str, Request, CreationTaskAssistantTurnRequest], object],
    safe_text: Callable[[str, str], str],
) -> APIRouter:
    router = APIRouter(prefix="/api/companion")

    def scope(task_id: str | None) -> tuple[str, str]:
        return ("home", "home") if task_id is None else ("task", task_id)

    def read_target(identity, task_id, *, connection: Connection | None = None):
        if task_id is None:
            return None, (None, None)
        try:
            task = read_task(identity.workspace_id, task_id, connection=connection)
        except KeyError as exc:
            raise HTTPException(404, detail="作品不存在或当前成员无权访问。") from exc
        if not knowledge_item_readable(user_id=identity.member_id, local_diagnostic=False,
                                       visibility=task.visibility, owner_user_id=task.owner_user_id):
            raise HTTPException(404, detail="作品不存在或当前成员无权访问。")
        if task.owner_user_id and task.owner_user_id != identity.member_id:
            raise HTTPException(403, detail="当前成员不能向此作品下达指令。")
        version_id = task.current_timeline_version_id
        if version_id is None:
            return task, (None, 0)
        try:
            version = read_timeline(identity.workspace_id, version_id, connection=connection)
        except KeyError as exc:
            raise desktop_conflict() from exc
        if version.task_id != task.id:
            raise desktop_conflict()
        return task, (version.id, version.sequence)

    def check_editor(request: Request, identity: CompanionIdentity, task_id: str | None):
        if task_id is None:
            return
        # Only the managed desktop chooses this per-launch path. The LAN request
        # cannot supply a path, member or draft state. Never cache across admission.
        path = request.app.state.desktop_pending_editors
        if not path:
            if request.headers.get("x-yaohe-desktop-editor"):
                raise desktop_conflict()
            return
        try:
            pending = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise desktop_conflict() from exc
        if not isinstance(pending, list) or [identity.workspace_id, task_id, identity.member_id] in pending:
            raise desktop_conflict()

    def context_for(request, identity, task_id, new_home_from: NewHomeFrom | None = None):
        kind, scope_id = scope(task_id)
        validate_scope(request, kind, scope_id)
        task, (version_id, sequence) = read_target(identity, task_id)
        check_editor(request, identity, task_id)
        conversations = conversations_for()
        if new_home_from is not None:
            if task_id is not None:
                raise desktop_conflict()
            row = conversations.create_home_from(
                identity.workspace_id, identity.member_id, str(new_home_from.conversation_id),
                str(new_home_from.last_turn_id),
            )
            if row is None:
                raise desktop_conflict()
        else:
            row = conversations.current_or_create(identity.workspace_id, identity.member_id, kind, scope_id)
        if row["draft_text"] or row["selected_reference"] is not None or conversations.has_running_turn(row["id"]):
            raise desktop_conflict()
        return task, CommandContext(
            task_id=task_id, conversation_id=row["id"], expected_draft_version=row["draft_version"],
            expected_reference_version=row["reference_version"],
            expected_timeline_version_id=version_id, expected_timeline_sequence=sequence,
        )

    def conversation_task(request, identity, conversation_id):
        workspace_id, member_id, row = owned_conversation(request, str(conversation_id))
        if (workspace_id, member_id) != (identity.workspace_id, identity.member_id):
            raise receipt_not_found()
        kind, scope_id = row["scope_kind"], row["scope_id"]
        if kind != "task" and (kind, scope_id) != ("home", "home"):
            raise receipt_not_found()
        validate_scope(request, kind, scope_id)
        return scope_id if kind == "task" else None

    def original_receipt(identity, task_id, conversation_id, request_id):
        receipt = conversations_for().get_request_receipt(
            str(request_id), str(conversation_id), identity.workspace_id, identity.member_id,
        )
        if receipt is not None:
            saved = receipt["request_context"]
            if (saved.get("companion_device_id") != identity.device_id
                    or saved.get("kind") != scope(task_id)[0] or saved.get("task_id") != task_id):
                raise receipt_not_found()
        return receipt

    def visible_text(identity, text):
        if (text and "[已隐藏凭据]" not in text and "[本机路径]" not in text
                and not PRIVATE_TEXT.search(text) and not LOCAL_PATH.search(WEB_LINK_BASE.sub(" ", text))
                and safe_text(text, identity.workspace_id) == text):
            return text
        return None

    def turn_reply(identity, turn):
        if (turn_billing_failure(turn) and turn["user_message"]
                and latest_consumed_input(turn["events"]) is None):
            return {"reply": None, "failure_reason": FAILURE_BILLING_REQUIRED}
        if turn["status"] == "completed" and latest_consumed_input(turn["events"]) is None:
            reply = visible_text(identity, public_assistant_text(turn["assistant_text"]))
            result = turn.get("result") or {}
            if reply and result.get("kind") == "task_turn" and result.get("reply_only") is True:
                return {"reply": reply, "reply_only": True}
            return {"reply": reply}
        return {"reply": None}

    def project(identity, task_id, receipt):
        turn_id, reply = receipt["turn_id"], {"reply": None}
        if receipt["outcome"] == "recovered":
            status = "recovered"
        else:
            turn = conversations_for().get_turn(turn_id)
            if turn is None or turn["conversation_id"] != receipt["conversation_id"]:
                raise receipt_not_found()
            status = turn["status"]
            reply = turn_reply(identity, turn)
        return CommandResult(
            task_id=task_id, conversation_id=receipt["conversation_id"], client_request_id=receipt["client_request_id"],
            turn_id=turn_id, status=status, **reply,
        )

    def replay(identity, payload, receipt):
        saved = receipt["request_context"]
        if (receipt["user_message"] != payload.message
                or saved.get("transfer_request_ids", []) != [str(key) for key in payload.transfer_request_ids]
                or receipt["expected_draft_version"] != payload.expected_draft_version
                or receipt["expected_reference_version"] != payload.expected_reference_version
                or (saved.get("expected_timeline_version_id"), saved.get("expected_timeline_sequence"))
                != (payload.expected_timeline_version_id, payload.expected_timeline_sequence)):
            raise desktop_conflict()
        return project(identity, payload.task_id, receipt)

    def authorized_adoptions(request, identity, conversation_id, turns):
        adopted_by_turn = defaultdict(set)
        roots = {}
        waiting = set()
        authorized = {}
        for turn in turns:
            result = turn["result"] or {}
            if result.get("kind") != "creation_task_adopted":
                continue
            goal = result.get("goal_continuation") or {}
            if ((goal.get("workspace_id"), goal.get("member_id"), goal.get("conversation_id"),
                 goal.get("original_turn_id"))
                    != (identity.workspace_id, identity.member_id, conversation_id, turn["id"])):
                continue
            task_id = goal.get("task_id")
            source_turn = (goal.get("creation_adoption") or {}).get("turn_id")
            if not task_id or not source_turn:
                continue
            if task_id not in authorized:
                try:
                    validate_scope(request, "task", task_id)
                except HTTPException as exc:
                    if exc.status_code not in {403, 404}:
                        raise
                    authorized[task_id] = False
                else:
                    authorized[task_id] = True
            if authorized[task_id]:
                if not goal.get("source_input_id") and not goal["creation_adoption"].get("input_id"):
                    roots[turn["id"]] = (source_turn, set(goal.get("handled_event_ids", [])))
                adopted_by_turn[source_turn].add(task_id)
                adopted_by_turn[turn["id"]].add(task_id)
                if (goal.get("status") == "waiting_result"
                        and goal.get("waiting_reason") == "await_render_device_preparation"):
                    waiting.add(source_turn)
        unique = {turn_id: next(iter(ids)) for turn_id, ids in adopted_by_turn.items() if len(ids) == 1}
        # Only the host's original adoption and its claimed business events
        # can link an automatic step back to a visible human instruction.
        sources = {}
        human = {turn["id"] for turn in turns if turn["user_message"] and latest_consumed_input(turn["events"]) is None}
        for turn in turns:
            if turn["user_message"] or latest_consumed_input(turn["events"]) is not None:
                continue
            key = turn["id"]
            root = key
            if key not in roots:
                start = next(iter(turn["events"]), {})
                if (start.get("type") != "goal_continuation_started" or start.get("source_kind") != "business_event"
                        or turn["client_request_id"] != key):
                    continue
                root = start.get("original_turn_id")
                if root not in roots or start.get("event_id") not in roots[root][1]:
                    continue
            source = roots[root][0]
            if source in human and source in unique and unique[source] == unique.get(root):
                sources[key] = source
                unique[key] = unique[source]
        return unique, waiting.intersection(unique), sources

    @router.get("/conversation", response_model=CommandHistory, response_model_exclude_unset=True)
    def command_conversation(request: Request, task_id: TaskID | None = None):
        identity = identity_for(request)
        kind, scope_id = scope(task_id)
        validate_scope(request, kind, scope_id)
        conversations = conversations_for()
        row = conversations.get_current(identity.workspace_id, identity.member_id, kind, scope_id)
        if row is None:
            return CommandHistory(conversation_id=None, task_id=task_id, turns=[])
        turns = conversations.list_turns(row["id"], include_request_ids=True)
        adopted, waiting, sources = (authorized_adoptions(request, identity, row["id"], turns)
                                     if task_id is None else ({}, set(), {}))
        return CommandHistory(
            conversation_id=row["id"], task_id=task_id, turns=[
                CommandHistoryTurn(
                    turn_id=turn["id"], client_request_id=turn["client_request_id"] if turn["user_message"] else None,
                    message=visible_text(identity, turn["user_message"]), **turn_reply(identity, turn),
                    status=turn["status"], created_at=turn["created_at"],
                    task_id=task_id if task_id is not None else adopted.get(turn["id"]),
                    **({"source_turn_id": sources[turn["id"]]} if turn["id"] in sources else {}),
                    **({"waiting_reason": "await_render_device_preparation"} if (
                        turn["id"] in waiting and turn["user_message"] and turn["status"] == "completed"
                        and latest_consumed_input(turn["events"]) is None
                    ) else {}),
                ) for turn in turns
            ],
        )

    @router.post("/command-context", response_model=CommandContext)
    def command_context(request: Request, payload: ContextRequest):
        return context_for(request, identity_for(request), payload.task_id, payload.new_home_from)[1]

    @router.post("/commands", response_model=CommandResult, response_model_exclude_unset=True)
    def command(request: Request, payload: CommandSubmission):
        identity = identity_for(request)
        task_id = conversation_task(request, identity, payload.conversation_id)
        if task_id != payload.task_id:
            raise desktop_conflict()
        lookup = partial(original_receipt, identity, task_id, payload.conversation_id, payload.client_request_id)
        if receipt := lookup():
            return replay(identity, payload, receipt)

        try:
            task, current = context_for(request, identity, task_id)
            if current != CommandContext.model_validate(payload.model_dump(
                    exclude={"client_request_id", "message", "transfer_request_ids"})):
                raise desktop_conflict()

            transfer_ids = tuple(map(str, payload.transfer_request_ids))
            if transfer_ids and (task is not None or len(set(transfer_ids)) != len(transfer_ids)):
                raise desktop_conflict()

            def selected_videos(connection=None):
                if not transfer_ids:
                    return ()
                actor = MobileTransferActor(identity.workspace_id, identity.member_id, identity.member_id)
                try:
                    return transfers_for().command_videos(actor, transfer_ids, connection=connection)
                except MobileTransferError as exc:
                    raise desktop_conflict() from exc

            videos = selected_videos()

            def verify_target(connection: Connection) -> None:
                if selected_videos(connection) != videos:
                    raise desktop_conflict()
                check_editor(request, identity, task_id)
                latest_task, latest_timeline = read_target(identity, task_id, connection=connection)
                if (latest_timeline != (current.expected_timeline_version_id, current.expected_timeline_sequence)
                        or (latest_task is not None and latest_task.stage != task.stage)):
                    raise desktop_conflict()

            request.state.direct_turn_admission = DirectTurnAdmission(
                identity.device_id, verify_target, tuple(
                    TransferredVideo(key, video.asset_id, video.updated_at.isoformat(), video.revision)
                    for key, video in zip(transfer_ids, videos, strict=True)
                ))
            common = {
                "conversation_id": payload.conversation_id,
                "client_request_id": payload.client_request_id,
                "message": payload.message,
                "expected_draft_version": payload.expected_draft_version,
                "expected_reference_version": payload.expected_reference_version,
            }
            if task is None:
                execute_home(request, WorkspaceAssistantPlanTurnRequest(**common))
            else:
                execute_task(task.id, request, CreationTaskAssistantTurnRequest(
                    **common, context_stage=task.stage,
                    expected_timeline_version_id=payload.expected_timeline_version_id,
                    expected_timeline_sequence=payload.expected_timeline_sequence,
                ))
        except HTTPException as exc:
            if receipt := lookup():
                return replay(identity, payload, receipt)
            if exc.status_code == 409:
                raise desktop_conflict() from exc
            if exc.status_code < 500:
                raise HTTPException(exc.status_code, detail="主机未接收此指令，请检查当前作品及指令。") from exc
        else:
            if receipt := lookup():
                return replay(identity, payload, receipt)
        raise HTTPException(503, detail="暂未取得正式回执，请按原请求编号查询。")

    @router.get("/commands/{conversation_id}/{client_request_id}", response_model=CommandResult, response_model_exclude_unset=True)
    def read_command(request: Request, conversation_id: UUID, client_request_id: UUID):
        identity = identity_for(request)
        task_id = conversation_task(request, identity, conversation_id)
        receipt = original_receipt(identity, task_id, conversation_id, client_request_id)
        if receipt is None:
            raise receipt_not_found()
        return project(identity, task_id, receipt)

    return router
