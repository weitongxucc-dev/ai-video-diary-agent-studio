"""MP4 metadata must establish the source clock independently of the browser."""
import base64
import hashlib
import json
import sqlite3
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.assistant.turn_video import TurnVideoError, TurnVideoStore, TurnVideoUpload, decode_turn_video, video_reference
from app.assistant.turn_video_probe import parse_mp4_track
from app import database_migrations
from app.conversation_repository import ConversationRepository
from app.production import ProductionRepository


SOURCE = b"\x00\x00\x00\x18ftypisom" + b"synthetic-metadata-fixture"
SHA = hashlib.sha256(SOURCE).hexdigest()
TRACK = {"codec_type": "video", "codec_name": "h264", "start_pts": 0, "duration_ts": 30720,
         "time_base": "1/15360", "nb_frames": "60", "width": 1280, "height": 720,
         "disposition": {"attached_pic": 0}}


def metadata(track=TRACK):
    return json.dumps({"streams": [track], "format": {
        "duration": "8.0", "tags": {"major_brand": "isom"},
    }}).encode()


def test_video_range_uses_exact_track_clock_and_source_digest():
    track = parse_mp4_track(metadata(), sha256=SHA, size_bytes=len(SOURCE))
    assert track.duration_ms == 2000 and track.duration_ts == 30720
    binding = {"filename": "QA clip.mp4", "start_ms": 250, "end_ms": 1250,
               "sha256": SHA, "size_bytes": len(SOURCE), "facts": track}
    assert video_reference(**binding).end_ms == 1250
    with pytest.raises(TurnVideoError, match="超出已核验"):
        video_reference(**{**binding, "end_ms": 2001})
    with pytest.raises(TurnVideoError, match="摘要不一致"):
        video_reference(**{**binding, "sha256": "a" * 64})


@pytest.mark.parametrize("changes", [
    {"disposition": {"attached_pic": 1}}, {"start_pts": 1}, {"time_base": "N/A"},
    {"duration_ts": "N/A"}, {"nb_frames": "N/A"}, {"codec_type": "audio"},
])
def test_container_duration_does_not_authorize_an_unknown_video_clock(changes):
    with pytest.raises(TurnVideoError, match="零起点的视频轨时间"):
        parse_mp4_track(metadata({**TRACK, **changes}), sha256=SHA, size_bytes=len(SOURCE))


def test_video_upload_rejects_browser_facts_and_bad_file():
    payload = {"client_request_id": str(uuid4()), "filename": "QA.mp4",
               "content_base64": base64.b64encode(SOURCE).decode(),
               "expected_reference_version": 3, "start_ms": 250, "end_ms": 1250}
    with pytest.raises(ValidationError):
        TurnVideoUpload.model_validate({**payload, "duration_ms": 2000})
    assert decode_turn_video(TurnVideoUpload.model_validate(payload)) == SOURCE
    with pytest.raises(TurnVideoError, match="MP4 原片"):
        decode_turn_video(TurnVideoUpload.model_validate({**payload, "content_base64": "bm90LW1lZGlh"}))


def test_turn_video_original_is_scoped_to_owner_and_rechecked_on_read(tmp_path):
    database = tmp_path / "conversation.sqlite3"
    owner = ("workspace", "member", "chat")
    store = TurnVideoStore(database)
    store.stage(*owner, SHA, SOURCE)
    reopened = TurnVideoStore(database)
    assert reopened.read_original(*owner, SHA, len(SOURCE)) == SOURCE
    for other in (("other", "member", "chat"), ("workspace", "other", "chat"), ("workspace", "member", "other")):
        with pytest.raises(TurnVideoError, match="不可读取") as missing:
            reopened.read_original(*other, SHA, len(SOURCE))
        assert missing.value.status_code == 404
    path, = (tmp_path / "originals").rglob(SHA)
    path.write_bytes(b"x" * len(SOURCE))
    with pytest.raises(TurnVideoError, match="摘要校验失败") as changed:
        reopened.read_original(*owner, SHA, len(SOURCE))
    assert changed.value.status_code == 409


def test_video_probe_migration_preserves_existing_conversation_draft(tmp_path, monkeypatch):
    database = tmp_path / "production.sqlite3"
    with monkeypatch.context() as older:
        older.setattr(database_migrations, "PRODUCTION_SCHEMA_VERSION", 31)
        older.setattr(database_migrations, "_MIGRATIONS", [
            (version, sql) for version, sql in database_migrations._MIGRATIONS if version <= 31
        ])
        ProductionRepository(database, tmp_path)
    conversations = ConversationRepository(database)
    draft = conversations.create("workspace", "member", "home", "home")
    saved = conversations.save_draft(draft["id"], "workspace", "member", "未发送的目标", draft["draft_version"])
    ProductionRepository(database, tmp_path)
    assert ConversationRepository(database).get(draft["id"], "workspace", "member") == saved
    with sqlite3.connect(database) as conn:
        assert conn.execute("SELECT COUNT(*) FROM assistant_turn_video_probes").fetchone() == (0,)
        assert conn.execute("SELECT COUNT(*) FROM production_schema_migrations WHERE version=32").fetchone() == (1,)
