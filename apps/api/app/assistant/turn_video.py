"""Bounded, conversation-owned video originals and verified presentation ranges."""
from __future__ import annotations

import base64
import json
from fractions import Fraction
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.knowledge_file_store import (
    KnowledgeFileStore,
    KnowledgeOriginalIntegrityError,
    KnowledgeOriginalUnavailable,
)

MAX_VIDEO_BYTES = 4 * 1024 * 1024
MAX_VIDEO_BASE64 = 4 * ((MAX_VIDEO_BYTES + 2) // 3)
MAX_VIDEO_DURATION_MS = 30_000
MAX_VIDEO_SELECTION_MS = 10_000


class VerifiedVideoTrack(BaseModel):
    """Zero-origin MP4 track metadata. It carries no decoded-frame evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    sha256: str = Field(pattern="^[0-9a-f]{64}$")
    size_bytes: int = Field(gt=0, le=MAX_VIDEO_BYTES)
    duration_ms: int = Field(gt=0, le=MAX_VIDEO_DURATION_MS)
    time_base: str = Field(pattern=r"^[1-9][0-9]{0,9}/[1-9][0-9]{0,9}$")
    duration_ts: int = Field(gt=0)
    width: int = Field(gt=0, le=1920)
    height: int = Field(gt=0, le=1920)
    has_audio: bool

    @model_validator(mode="after")
    def verify_clock(self):
        milliseconds = self.duration_ts * Fraction(self.time_base) * 1000
        if int(milliseconds) != self.duration_ms or milliseconds > MAX_VIDEO_DURATION_MS:
            raise ValueError("视频轨时间基准与时长不符。")
        return self


class AssistantTurnVideoReference(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    kind: Literal["turn_video"]
    attachment_id: str = Field(pattern="^[0-9a-f]{64}$")
    label: str = Field(min_length=1, max_length=180)
    size_bytes: int = Field(gt=0, le=MAX_VIDEO_BYTES)
    duration_ms: int = Field(gt=0, le=MAX_VIDEO_DURATION_MS)
    width: int = Field(gt=0, le=1920)
    height: int = Field(gt=0, le=1920)
    has_audio: bool
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    verification_status: Literal["file_and_video_track_verified"] = "file_and_video_track_verified"
    analysis_status: Literal["not_analyzed"] = "not_analyzed"

    @model_validator(mode="after")
    def verify_range(self):
        if not self.start_ms < self.end_ms <= self.duration_ms:
            raise ValueError("所选范围须位于已核验的视频画面内。")
        if self.end_ms - self.start_ms > MAX_VIDEO_SELECTION_MS:
            raise ValueError("本轮片段最长 10 秒。")
        return self


class TurnVideoUpload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: UUID
    filename: str = Field(min_length=1, max_length=180)
    content_base64: str = Field(min_length=4, max_length=MAX_VIDEO_BASE64)
    expected_reference_version: int = Field(ge=0, strict=True)
    start_ms: int = Field(ge=0, lt=MAX_VIDEO_DURATION_MS, strict=True)
    end_ms: int = Field(gt=0, le=MAX_VIDEO_DURATION_MS, strict=True)


class TurnVideoError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code


def decode_turn_video(payload: TurnVideoUpload) -> bytes:
    if (Path(payload.filename).suffix.lower() != ".mp4"
            or any(char in payload.filename for char in ("/", "\\", "\r", "\n", "\x00"))):
        raise TurnVideoError(422, "请选择本地 MP4 文件。")
    if not 0 < payload.end_ms - payload.start_ms <= MAX_VIDEO_SELECTION_MS:
        raise TurnVideoError(422, "请选择大于 0 且不超过 10 秒的片段。")
    try:
        data = base64.b64decode(payload.content_base64, validate=True)
    except ValueError:
        raise TurnVideoError(422, "视频内容无效，请重新选择。") from None
    if not 8 <= len(data) <= MAX_VIDEO_BYTES or data[4:8] != b"ftyp":
        raise TurnVideoError(422, "请选择不超过 4 MiB 的 MP4 原片。")
    return data


def video_reference(*, filename, start_ms, end_ms, sha256, size_bytes, facts: VerifiedVideoTrack):
    if (facts.sha256, facts.size_bytes) != (sha256, size_bytes):
        raise TurnVideoError(409, "视频证据与所选原片的摘要不一致。")
    if end_ms > facts.duration_ms:
        raise TurnVideoError(422, "所选范围超出已核验的视频轨时间。")
    return AssistantTurnVideoReference(
        kind="turn_video", attachment_id=sha256, label=filename, start_ms=start_ms, end_ms=end_ms,
        **facts.model_dump(exclude={"sha256", "time_base", "duration_ts"}),
    )


class TurnVideoStore:
    """Original bytes reuse the immutable store under a conversation key.

    The caller must resolve a saved draft reference or an original turn
    receipt in the owned conversation before calling read.
    """

    def __init__(self, database_path: Path):
        self._files = KnowledgeFileStore(database_path.parent)

    @staticmethod
    def _scope(member_id: str, conversation_id: str) -> str:
        return json.dumps(["assistant-turn-video", member_id, conversation_id])

    def put(self, workspace_id: str, member_id: str, conversation_id: str,
            reference: AssistantTurnVideoReference, data: bytes) -> None:
        if len(data) != reference.size_bytes:
            raise TurnVideoError(409, "视频原片大小与已核验的范围记录不一致。")
        self.stage(workspace_id, member_id, conversation_id, reference.attachment_id, data)

    def stage(self, workspace_id, member_id, conversation_id, digest, data):
        try:
            self._files.put(workspace_id, self._scope(member_id, conversation_id), data, digest)
        except KnowledgeOriginalIntegrityError:
            raise TurnVideoError(409, "原片摘要校验失败，请重新选择附件。") from None
        except OSError:
            raise TurnVideoError(503, "附件存储暂不可用，请重试。") from None

    def read(self, workspace_id: str, member_id: str, conversation_id: str,
             reference: AssistantTurnVideoReference) -> bytes:
        return self.read_original(workspace_id, member_id, conversation_id,
                                  reference.attachment_id, reference.size_bytes)

    def read_original(self, workspace_id, member_id, conversation_id, digest, size_bytes):
        try:
            return self._files.read(workspace_id, self._scope(member_id, conversation_id), digest, size_bytes)
        except KnowledgeOriginalUnavailable:
            raise TurnVideoError(404, "当前会话的原片不可读取。") from None
        except KnowledgeOriginalIntegrityError:
            raise TurnVideoError(409, "原片摘要校验失败，请重新选择附件。") from None
        except OSError:
            raise TurnVideoError(503, "附件存储暂不可用，请重试。") from None
