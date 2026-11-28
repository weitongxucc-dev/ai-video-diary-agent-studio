"""A conversation-owned, metadata-only unit on the existing device scheduler."""
from __future__ import annotations

import hashlib
import json
from contextlib import closing
from fractions import Fraction
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Event

from pydantic import ValidationError

from app.assistant.turn_attachments import attachment_items
from app.assistant.turn_video import (
    TurnVideoError, TurnVideoStore, VerifiedVideoTrack, decode_turn_video, video_reference,
)
from app.conversation_repository import ConversationReferenceVersionConflict
from app.creation_execution import CreationExecutionActor
from app.device_runtime import OwnerRegistration
from app.device_scheduler import SchedulePolicy, StaleGrantInput, SubmissionIntent, VerifiedWork
from app.granted_subprocess import GrantedCommandError, run_granted_command
from app.material_ingestion import PROBE_STDERR_LIMIT_BYTES, PROBE_TIMEOUT_SECONDS
from app.material_probe import MAX_PROBE_OUTPUT_BYTES

OWNER_TYPE = "assistant_turn_video"
UNIT_KEY = "turn-video-metadata:v1"
MP4_BRANDS = {"isom", "iso2", "iso4", "iso5", "iso6", "mp41", "mp42", "avc1", "M4V "}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def parse_mp4_track(stdout: bytes, *, sha256: str, size_bytes: int) -> VerifiedVideoTrack:
    """Use native MP4 stream timestamps only. No container or inferred duration."""
    try:
        result = json.loads(stdout)
        streams = result["streams"]
        brand = result["format"]["tags"]["major_brand"]
        video = [stream for stream in streams if stream["codec_type"] == "video"]
        audio = [stream for stream in streams if stream["codec_type"] == "audio"]
        if (brand not in MP4_BRANDS or len(video) != 1 or len(audio) > 1
                or len(streams) != 1 + len(audio)):
            raise ValueError
        track = video[0]
        if (track["codec_name"] != "h264" or track["disposition"]["attached_pic"] != 0
                or track["start_pts"] != 0 or int(track["nb_frames"]) <= 0
                or any(stream["codec_name"] != "aac" or stream["start_pts"] != 0 for stream in audio)):
            raise ValueError
        ticks = track["duration_ts"]
        if type(ticks) is not int:
            raise ValueError
        seconds = ticks * Fraction(track["time_base"])
        return VerifiedVideoTrack(
            sha256=sha256, size_bytes=size_bytes, time_base=track["time_base"], duration_ts=ticks,
            duration_ms=int(seconds * 1000), width=track["width"], height=track["height"], has_audio=bool(audio),
        )
    except (KeyError, TypeError, ValueError, ArithmeticError, UnicodeError):
        raise TurnVideoError(422, "无法从这份 MP4 核验零起点的视频轨时间。请选择可播放的 H.264 短片。") from None


def _run_probe(scheduler, grant, *, path, tool, cancel_event):
    return run_granted_command(
        scheduler, grant,
        [tool, "-v", "error", "-f", "mov", "-protocol_whitelist", "file",
         "-enable_drefs", "0", "-use_absolute_path", "0", "-max_streams", "2",
         "-codec_whitelist", "h264,aac", "-nofind_stream_info", "-threads", "1",
         "-show_entries", "stream=codec_name,codec_type,width,height,start_pts,time_base,duration_ts,nb_frames:"
         "stream_disposition=attached_pic:format_tags=major_brand",
         "-of", "json", "-i", str(path)],
        timeout_seconds=PROBE_TIMEOUT_SECONDS, max_stdout_bytes=MAX_PROBE_OUTPUT_BYTES,
        max_stderr_bytes=PROBE_STDERR_LIMIT_BYTES, cancel_event=cancel_event,
    )


class TurnVideoProbe:
    def __init__(self, conversations, verify_identity, *, run_probe=_run_probe):
        self.conversations = conversations
        self.database = Path(conversations.database_path).resolve()
        self.store = TurnVideoStore(self.database)
        self.verify_identity = verify_identity
        self.run_probe = run_probe
        self.stop = Event()

    def registration(self):
        return OwnerRegistration(self, self)

    def request_stop(self):
        self.stop.set()

    @staticmethod
    def availability():
        if sys.platform not in {"darwin", "linux"} or shutil.which("ffprobe") is None:
            return "这台设备暂不支持本轮视频核验。"
        return None

    @staticmethod
    def _owned(row, actor):
        return (isinstance(actor, CreationExecutionActor) and row["workspace_id"] == actor.workspace_id
                and row["member_id"] == (actor.user_id or actor.member_id)
                and row["actor_identity_json"] == _json(actor.identity_payload()))

    @staticmethod
    def _row(conn, probe_id):
        return conn.execute("SELECT * FROM assistant_turn_video_probes WHERE id=?", (probe_id,)).fetchone()

    @staticmethod
    def _draft(conn, row):
        return conn.execute(
            "SELECT * FROM assistant_conversations c WHERE id=? AND workspace_id=? AND member_id=? "
            "AND scope_kind='home' AND NOT EXISTS "
            "(SELECT 1 FROM assistant_conversation_turns WHERE conversation_id=c.id)",
            (row["conversation_id"], row["workspace_id"], row["member_id"]),
        ).fetchone()

    def _current(self, conn, row):
        draft = self._draft(conn, row)
        if draft is None or draft["reference_version"] != row["reference_version"]:
            return False
        if "id" not in row.keys():
            return True
        latest = conn.execute(
            "SELECT id FROM assistant_turn_video_probes WHERE workspace_id=? AND member_id=? "
            "AND conversation_id=? AND reference_version=? ORDER BY rowid DESC LIMIT 1",
            (row["workspace_id"], row["member_id"], row["conversation_id"], row["reference_version"]),
        ).fetchone()
        return latest is not None and latest["id"] == row["id"]

    @staticmethod
    def _input(row):
        raw = row["input_json"]
        if _digest(raw) != row["input_digest"]:
            raise TurnVideoError(409, "视频核验原请求的输入摘要不一致。")
        value = json.loads(raw)
        if (value["contract"], value["workspace_id"], value["member_id"], value["conversation_id"],
                value["reference_version"], value["actor_identity"]) != (
                UNIT_KEY, row["workspace_id"], row["member_id"], row["conversation_id"],
                row["reference_version"], json.loads(row["actor_identity_json"])):
            raise TurnVideoError(409, "视频核验原请求的会话绑定不一致。")
        return value

    @staticmethod
    def _intent(row):
        return SubmissionIntent(row["workspace_id"], OWNER_TYPE, row["id"], row["input_digest"], UNIT_KEY, SchedulePolicy())

    @staticmethod
    def _resources(value):
        return {"kind": "material_probe_meta", "size_bytes": value["size_bytes"]}

    def verify_submission(self, intent, actor, *, connection=None):
        if connection is None:
            raise PermissionError("视频核验必须与原请求一起提交。")
        row = self._row(connection, intent.owner_id)
        if row is None or not self._owned(row, actor) or intent != self._intent(row) or not self._current(connection, row):
            raise PermissionError("视频核验的会话或成员已变化。")
        value = self._input(row)
        return VerifiedWork(intent.workspace_id, OWNER_TYPE, intent.owner_id, intent.input_digest,
                            UNIT_KEY, actor.member_id, "preview_dependency", self._resources(value))

    def _local(self, request, conn):
        row = self._row(conn, request.owner_id)
        if row is None or not self._current(conn, row) or row["request_id"] != request.id:
            return None
        try:
            value = self._input(row)
            actor = CreationExecutionActor.from_event(row["workspace_id"], value["actor_identity"])
        except (TurnVideoError, ValueError, KeyError):
            return None
        if (request.owner_type, request.workspace_id, request.member_id, request.input_digest, request.unit_key,
                request.work_class, request.source_refs, request.resources) != (
                OWNER_TYPE, row["workspace_id"], actor.member_id, row["input_digest"], UNIT_KEY,
                "preview_dependency", (), self._resources(value)):
            return None
        return actor, row["input_digest"]

    def check_current(self, request, conn):
        local = self._local(request, conn)
        if local is None:
            return "stale"
        if self.availability():
            return "dependency"
        return self.verify_identity(local[0])

    def capture_local(self, request, conn):
        seen = self._local(request, conn)
        return lambda current: "ready" if seen is not None and self._local(request, current) == seen else "stale"

    def check_local(self, request, conn, observed):
        return observed(conn)

    def can_manage(self, request, actor):
        return self.can_view_detail(request, actor)

    def can_wake(self, request, actor):
        return self.can_view_detail(request, actor)

    def can_view_detail(self, request, actor):
        with closing(self.conversations._connect()) as conn:
            row = self._row(conn, request.owner_id)
            return row is not None and row["request_id"] == request.id and self._owned(row, actor) and self.verify_identity(actor) == "ready"

    def verify_retry(self, request, actor, reason, conn):
        raise PermissionError("请从原会话明确重新选择视频核验。")

    def start(self, owner, payload, actor, runtime_for):
        workspace, member, conversation = owner
        if actor.workspace_id != workspace or (actor.user_id or actor.member_id) != member:
            raise TurnVideoError(403, "视频核验的成员与当前会话不一致。")
        data = decode_turn_video(payload)
        value = {"contract": UNIT_KEY, "workspace_id": workspace, "member_id": member,
                 "actor_identity": actor.identity_payload(), "conversation_id": conversation,
                 "reference_version": payload.expected_reference_version, "filename": payload.filename,
                 "start_ms": payload.start_ms, "end_ms": payload.end_ms,
                 "sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}
        raw = _json(value)
        probe_id = str(payload.client_request_id)
        with closing(self.conversations._connect()) as conn:
            if existing := self._row(conn, probe_id):
                return self._replay(conn, existing, owner, actor, raw)
            if not self._current(conn, value):
                raise TurnVideoError(409, "首轮草稿引用已变化，请重新选择。")
        if reason := self.availability():
            raise TurnVideoError(503, reason)
        runtime = runtime_for()
        if runtime.scheduler.database_path != self.database or OWNER_TYPE not in runtime.registrations:
            raise TurnVideoError(503, "当前全机调度尚未接通会话视频核验。")
        if self.verify_identity(actor) != "ready":
            raise TurnVideoError(403, "原成员或设备许可已失效。")
        with closing(self.conversations._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if existing := self._row(conn, probe_id):
                return self._replay(conn, existing, owner, actor, raw)
            identity = _json(actor.identity_payload())
            conn.execute(
                "INSERT INTO assistant_turn_video_probes(id,workspace_id,member_id,conversation_id,reference_version,"
                "actor_identity_json,input_json,input_digest) VALUES (?,?,?,?,?,?,?,?)",
                (probe_id, workspace, member, conversation, payload.expected_reference_version, identity, raw, _digest(raw)),
            )
            row = self._row(conn, probe_id)
            if not self._current(conn, row):
                raise TurnVideoError(409, "首轮草稿引用已变化，请重新选择。")
            active = conn.execute(
                "SELECT 1 FROM assistant_turn_video_probes p JOIN device_work_requests w ON w.id=p.request_id "
                "WHERE p.workspace_id=? AND p.member_id=? AND p.conversation_id=? AND p.reference_version=? "
                "AND w.state IN ('waiting','blocked','granted','yield_requested') LIMIT 1",
                (*owner, payload.expected_reference_version),
            ).fetchone()
            if active:
                raise TurnVideoError(409, "这份草稿已有视频核验请求，请先查看原请求。")
            self.store.stage(*owner, value["sha256"], data)
            request = runtime.scheduler.submit(self._intent(row), actor, connection=conn)
            conn.execute("UPDATE assistant_turn_video_probes SET request_id=? WHERE id=?", (request.id, probe_id))
        runtime.wake()
        return self.status(owner, actor, probe_id)

    def _replay(self, conn, row, owner, actor, raw):
        if not self._owned(row, actor) or row["conversation_id"] != owner[2]:
            raise TurnVideoError(404, "当前会话没有这次视频核验请求。")
        if row["input_json"] != raw:
            raise TurnVideoError(409, "原视频核验请求已绑定不同输入。")
        return self._status(conn, row)

    def _request(self, conn, row):
        request = conn.execute("SELECT * FROM device_work_requests WHERE id=?", (row["request_id"],)).fetchone()
        value = self._input(row)
        actor = CreationExecutionActor.from_event(row["workspace_id"], value["actor_identity"])
        if request is None or (request["workspace_id"], request["member_id"], request["owner_type"], request["owner_id"],
                request["input_digest"], request["unit_key"], request["work_class"], json.loads(request["resources_json"]),
                json.loads(request["source_refs_json"])) != (row["workspace_id"], actor.member_id, OWNER_TYPE,
                row["id"], row["input_digest"], UNIT_KEY, "preview_dependency", self._resources(value), []):
            raise TurnVideoError(409, "原视频核验与设备请求的记录不一致。")
        return request

    def _status(self, conn, row):
        request = self._request(conn, row)
        value = self._input(row)
        state = request["state"]
        if row["attached_reference_version"] is not None:
            state = "attached"
        elif not self._current(conn, row):
            state = "superseded"
        return {"id": row["id"], "request_id": request["id"], "state": state,
                "filename": value["filename"], "start_ms": value["start_ms"], "end_ms": value["end_ms"],
                "reason": request["wait_reason"]}

    def status(self, owner, actor, probe_id=None):
        with closing(self.conversations._connect()) as conn, conn:
            conn.execute("BEGIN")
            if probe_id is None:
                row = conn.execute(
                    "SELECT p.* FROM assistant_turn_video_probes p JOIN assistant_conversations c ON c.id=p.conversation_id "
                    "WHERE p.workspace_id=? AND p.member_id=? AND p.conversation_id=? AND p.reference_version=c.reference_version "
                    "AND p.actor_identity_json=? AND p.attached_reference_version IS NULL ORDER BY p.rowid DESC LIMIT 1",
                    (*owner, _json(actor.identity_payload())),
                ).fetchone()
                if row is None:
                    return None
            else:
                row = self._row(conn, probe_id)
            if row is None or not self._owned(row, actor) or row["conversation_id"] != owner[2]:
                raise TurnVideoError(404, "当前会话没有这次视频核验请求。")
            return self._status(conn, row)

    def _checkpoint(self, row, request):
        raw = row["checkpoint_json"]
        if (request["state"] != "done" or not raw or request["last_grant_generation"] is None
                or request["checkpoint_ref"] != f"{UNIT_KEY}:{_digest(raw)}"):
            raise TurnVideoError(409, "视频核验还没有可用的完成检查点。")
        data = json.loads(raw)
        if (data["request_id"], data["generation"], data["input_digest"]) != (
                request["id"], request["last_grant_generation"], row["input_digest"]):
            raise TurnVideoError(409, "视频核验检查点与原设备请求不一致。")
        try:
            return VerifiedVideoTrack.model_validate(data["track"])
        except ValidationError:
            raise TurnVideoError(409, "视频轨核验记录不可用，请重新选择。") from None

    @staticmethod
    def _reference(value, track):
        return video_reference(filename=value["filename"], start_ms=value["start_ms"], end_ms=value["end_ms"],
                               sha256=value["sha256"], size_bytes=value["size_bytes"], facts=track)

    def attach(self, owner, actor, probe_id):
        if self.verify_identity(actor) != "ready":
            raise TurnVideoError(403, "原成员或设备许可已失效。")
        with closing(self.conversations._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = self._row(conn, probe_id)
            if row is None or not self._owned(row, actor) or row["conversation_id"] != owner[2]:
                raise TurnVideoError(404, "当前会话没有这次视频核验请求。")
            request = self._request(conn, row)
            value = self._input(row)
            reference = self._reference(value, self._checkpoint(row, request))
            if row["attached_reference_version"] is not None:
                draft = self._draft(conn, row)
                if (draft is not None and draft["reference_version"] == row["attached_reference_version"]
                        and reference.model_dump() in attachment_items(json.loads(draft["selected_reference_json"]))):
                    return self.conversations._conversation(draft)
                raise TurnVideoError(409, "这次视频引用已消费、移除或替换，请读取当前草稿。")
            if not self._current(conn, row):
                raise TurnVideoError(409, "首轮草稿引用已变化，请重新选择。")
            data = self.store.read(*owner, reference)
            try:
                saved = self.conversations.save_reference(owner[2], owner[0], owner[1], None, row["reference_version"],
                    new_turn_attachment=(reference.model_dump(), data), connection=conn)
            except ConversationReferenceVersionConflict as exc:
                raise TurnVideoError(409, str(exc)) from None
            if saved is None:
                raise TurnVideoError(404, "原会话已不可读取。")
            conn.execute("UPDATE assistant_turn_video_probes SET attached_reference_version=? WHERE id=?",
                         (saved["reference_version"], probe_id))
            return saved

    def execute(self, grant, scheduler):
        # Only a hash-checked, bounded snapshot can reach the local demuxer.
        try:
            scheduler.assert_grant(grant)
            with closing(self.conversations._connect()) as conn:
                row = self._row(conn, grant.owner_id)
                value = self._input(row)
            original = self.store.read_original(row["workspace_id"], row["member_id"], row["conversation_id"],
                                                value["sha256"], value["size_bytes"])
            tool = shutil.which("ffprobe")
            if tool is None:
                raise TurnVideoError(503, "本机视频轨核验工具不可用。")
            with TemporaryDirectory(prefix="turn-video-", dir=self.database.parent) as directory:
                source = Path(directory) / "source.mp4"
                source.write_bytes(original)
                result = self.run_probe(scheduler, grant, path=source, tool=tool, cancel_event=self.stop)
                if result.returncode != 0 or result.stderr:
                    raise TurnVideoError(422, "原片无法通过视频轨核验。")
                track = parse_mp4_track(result.stdout, sha256=value["sha256"], size_bytes=value["size_bytes"])
                self._reference(value, track)
            raw = _json({"request_id": grant.request_id, "generation": grant.generation,
                         "input_digest": grant.input_digest, "track": track.model_dump()})

            def checkpoint(conn, active):
                saved = conn.execute(
                    "UPDATE assistant_turn_video_probes SET checkpoint_json=? "
                    "WHERE id=? AND request_id=? AND checkpoint_json IS NULL",
                    (raw, active.owner_id, active.request_id),
                )
                if saved.rowcount != 1:
                    raise TurnVideoError(409, "原视频核验请求无法登记检查点。")
                return f"{UNIT_KEY}:{_digest(raw)}"

            scheduler.complete_unit(grant, checkpoint_database_path=self.database, checkpoint_write=checkpoint)
        except StaleGrantInput:
            scheduler.defer_unit(grant, reason="input_stale")
        except (TurnVideoError, GrantedCommandError, OSError) as exc:
            code = "video_track_invalid" if isinstance(exc, TurnVideoError) and exc.status_code == 422 else "video_probe_failed"
            scheduler.fail_unit(grant, reason=code, failure_write=lambda _conn, _active: None)
