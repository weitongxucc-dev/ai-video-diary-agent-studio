from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys

import pytest

from app.database_migrations import PRODUCTION_SCHEMA_VERSION
from app.workspace_backup import DATABASE, MANIFEST, RESTORED_DATABASE, main
from app.production import ProductionRepository
from app.workspace_restore_state import (
    OFFLINE_APPLICATION_ID,
    RESTORE_ACTIVATION_EXIT,
    WorkspaceRestoreActivationRequired,
    require_active_workspace,
)


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source"
    materials, outputs = root / "materials", root / "outputs"
    materials.mkdir(parents=True)
    outputs.mkdir()
    database = root / "studio.sqlite3"
    ProductionRepository(database, materials)
    material = materials / "clip.mp4"
    material.write_bytes(b"sealed-original")
    output = outputs / "movie.mp4"
    output.write_bytes(b"archived-output")
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT MAX(version) FROM production_schema_migrations").fetchone()[0] == PRODUCTION_SCHEMA_VERSION
        connection.executescript("""
            ALTER TABLE local_members ADD COLUMN token TEXT;
            INSERT OR REPLACE INTO device_permit(id, token_hash, state)
                VALUES (1, 'fixture-active-device-hash', 'held');
        """)
        connection.execute("UPDATE local_members SET token=?", ("fixture-local-bearer-not-in-backup",))
        connection.execute("INSERT INTO material_ingestion_binding (id,workspace_id,library_path) VALUES (1,'local',?)", (str(materials),))
        connection.execute("INSERT INTO material_assets (id,workspace_id,file_path,payload,updated_at) VALUES ('asset','local',?,'{}','now')", (str(material),))
        connection.execute("""
            INSERT INTO material_ingestion_files
                (workspace_id,file_path,size_bytes,mtime_ns,observed_at,completed_digest,state)
            VALUES ('local',?, ?, 0, 0, ?, 'ready')
        """, (str(material), material.stat().st_size, hashlib.sha256(material.read_bytes()).hexdigest()))
        connection.execute("""
            INSERT INTO artifact_records VALUES
            ('art','local','task','rendered_video','movie.mp4',?,?,'job','[]','now')
        """, (hashlib.sha256(output.read_bytes()).hexdigest(), output.stat().st_size))
        connection.execute("""
            INSERT INTO creation_tasks (id,workspace_id,plan_id,payload,updated_at)
            VALUES ('task','local','plan',?,'now')
        """, (json.dumps({"owner_user_id": "original-owner", "current_timeline_version_id": "v2"}),))
        connection.execute("""
            INSERT INTO timeline_versions (id,workspace_id,task_id,sequence,snapshot_json,created_at)
            VALUES ('v1','local','task',1,'{"clips":["asset"]}','now'),
                   ('v2','local','task',2,'{"outputs":["movie.mp4"]}','now')
        """)
        connection.execute("""
            INSERT INTO job_runs (id,workspace_id,task_id,kind,idempotency_key,input_digest,
                                  status,progress,attempt,output_refs_json,created_at,updated_at)
            VALUES ('job','local','task','render','key-1','input','succeeded',100,1,'["movie.mp4"]','now','now'),
                   ('waiting','local','task','render','key-2','input','queued',0,0,'[]','now','now')
        """)
    return database, materials, outputs


def create_args(source, destination):
    database, materials, outputs = source
    return ["create", "--database", str(database), "--materials", str(materials),
            "--outputs", str(outputs), "--destination", str(destination)]


def test_restore_preserves_original_identity_versions_jobs_and_output_without_session_material(
    source, tmp_path, capsys,
):
    database, _, outputs = source
    archive, restored = tmp_path / "archive", tmp_path / "restored"
    assert main(create_args(source, archive)) == 0
    assert main(["restore", str(archive), str(restored)]) == 0
    capsys.readouterr()
    assert main(["verify", str(restored), "--task", "task"]) == 0
    task = json.loads(capsys.readouterr().out)["task"]
    assert task["owner_user_id"] == "original-owner"
    assert task["current_version"] == "v2"
    assert task["versions"] == [["v1", 1], ["v2", 2]]
    assert task["jobs"] == [["job", "succeeded"], ["waiting", "queued"]]
    assert (restored / "outputs/movie.mp4").read_bytes() == (outputs / "movie.mp4").read_bytes()
    assert (restored / DATABASE).read_bytes() == (archive / DATABASE).read_bytes()
    assert b"fixture-local-bearer-not-in-backup" not in (archive / DATABASE).read_bytes()
    assert b"fixture-active-device-hash" not in (archive / DATABASE).read_bytes()
    with sqlite3.connect(database) as original:
        assert original.execute("SELECT token FROM local_members").fetchone()[0] == "fixture-local-bearer-not-in-backup"
        assert original.execute("PRAGMA application_id").fetchone()[0] == 0
    for detached in (archive / DATABASE, restored / RESTORED_DATABASE):
        with closing(sqlite3.connect(detached.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
            assert conn.execute("PRAGMA application_id").fetchone()[0] == OFFLINE_APPLICATION_ID


def test_detached_database_cannot_start_or_mint_credentials(source, tmp_path):
    archive, restored = tmp_path / "archive", tmp_path / "restored"
    assert main(create_args(source, archive)) == 0
    assert main(["restore", str(archive), str(restored)]) == 0
    launch = tmp_path / "launch"
    launch.mkdir()
    database = launch / "renamed.sqlite3"
    shutil.copy2(restored / RESTORED_DATABASE, database)
    original_sha = hashlib.sha256(database.read_bytes()).hexdigest()
    empty_env = tmp_path / "empty.env"
    empty_env.touch()
    entry = Path(__file__).resolve().parents[1] / "server.py"
    completed = subprocess.run(
        [sys.executable, str(entry)], cwd=entry.parent,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "AUTH_MODE": "local",
             "AI_VIDEO_DIARY_DOTENV": str(empty_env), "DATABASE_PATH": str(database),
             "API_HOST": "127.0.0.1", "API_PORT": "0"},
        capture_output=True, text=True, timeout=30, check=False,
    )
    assert completed.returncode == RESTORE_ACTIVATION_EXIT, completed.stderr
    assert "需要验证原工作区成员身份" in completed.stderr
    assert list(launch.iterdir()) == [database]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == original_sha
    with closing(sqlite3.connect(database.as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        assert conn.execute("SELECT count(*) FROM local_members WHERE token IS NOT NULL").fetchone() == (0,)
        assert conn.execute("SELECT id, idempotency_key, status FROM job_runs WHERE id='waiting'").fetchone() == (
            "waiting", "key-2", "queued",
        )
    assert not (tmp_path / "Movies").exists()


def test_existing_v1_restore_layout_stays_offline(source, tmp_path):
    database, _, _ = source
    candidate = tmp_path / RESTORED_DATABASE
    shutil.copy2(database, candidate)
    (tmp_path / MANIFEST).write_text('{"format":"yaohe-workspace-backup/v1"}')
    with pytest.raises(WorkspaceRestoreActivationRequired):
        require_active_workspace(str(candidate))
    require_active_workspace(str(database))
    require_active_workspace(str(tmp_path / "not-yet-created.sqlite3"))


def test_relink_requires_original_digest_and_never_changes_the_backup(source, tmp_path, capsys):
    _, materials, _ = source
    reference = "materials/clip.mp4"
    candidate = tmp_path / "selected.mp4"
    candidate.write_bytes((materials / "clip.mp4").read_bytes())
    (materials / "clip.mp4").unlink()
    archive, restored = tmp_path / "archive", tmp_path / "restored"
    assert main(create_args(source, archive)) == 2
    assert main(["restore", str(archive), str(restored)]) == 2
    wrong = tmp_path / "wrong.mp4"
    wrong.write_bytes(b"different-bytes")
    assert main(["relink", str(restored), reference, str(wrong)]) == 1
    assert not (restored / reference).exists()
    assert not (restored / RESTORED_DATABASE).exists()
    assert main(["relink", str(restored), reference, str(candidate)]) == 0
    assert main(["verify", str(archive)]) == 2
    assert not (archive / reference).exists()
    assert (restored / reference).read_bytes() == candidate.read_bytes()
    with sqlite3.connect(restored / RESTORED_DATABASE) as conn:
        new_path = str(restored / reference)
        assert conn.execute("SELECT file_path FROM material_assets").fetchone()[0] == new_path
        assert conn.execute("SELECT file_path FROM material_ingestion_files").fetchone()[0] == new_path
        assert conn.execute("SELECT status FROM job_runs WHERE id='waiting'").fetchone()[0] == "queued"
    assert main(["relink", str(restored), reference, str(candidate)]) == 0
    assert "原修订" in capsys.readouterr().err


@pytest.mark.parametrize("damaged", ["corrupt_file", "missing_file", "omitted_manifest_entry"])
def test_corrupt_or_incomplete_backup_cannot_restore_into_destination(source, tmp_path, damaged):
    archive, restored = tmp_path / "archive", tmp_path / "restored"
    assert main(create_args(source, archive)) == 0
    output, manifest = archive / "outputs/movie.mp4", archive / MANIFEST
    if damaged == "corrupt_file":
        output.write_bytes(b"altered")
    elif damaged == "missing_file":
        output.unlink()
    else:
        data = json.loads(manifest.read_text())
        data["entries"] = [entry for entry in data["entries"] if entry["path"] != "outputs/movie.mp4"]
        manifest.write_text(json.dumps(data))
    assert main(["restore", str(archive), str(restored)]) == 1
    assert not restored.exists()


def test_already_existing_restore_directory_is_preserved(source, tmp_path):
    archive, restored = tmp_path / "archive", tmp_path / "restored"
    assert main(create_args(source, archive)) == 0
    restored.mkdir()
    saved = restored / "other-project"
    saved.write_text("keep")
    assert main(["restore", str(archive), str(restored)]) == 1
    assert saved.read_text() == "keep"
    assert sorted(item.name for item in restored.iterdir()) == [saved.name]


def test_binding_failure_can_retry_without_replacing_the_backup(source, tmp_path, monkeypatch):
    from app.materials.source_files import MaterialSourceFileAccess

    archive, restored = tmp_path / "archive", tmp_path / "restored"
    assert main(create_args(source, archive)) == 0
    original = MaterialSourceFileAccess.rebind_restored_sources
    with monkeypatch.context() as patch:
        def fail(*_):
            raise OSError("controlled binding interruption")
        patch.setattr(MaterialSourceFileAccess, "rebind_restored_sources", fail)
        assert main(["restore", str(archive), str(restored)]) == 1
    assert (restored / "materials/clip.mp4").exists()
    assert not (restored / RESTORED_DATABASE).exists()
    assert main(["restore", str(archive), str(restored)]) == 0
    assert MaterialSourceFileAccess.rebind_restored_sources is original
    assert (restored / DATABASE).read_bytes() == (archive / DATABASE).read_bytes()


@pytest.mark.parametrize("missing", [False, True])
def test_restore_knowledge_originals_under_production_lookup_root(source, tmp_path, missing):
    from app.source_repository import SourceRepository
    from tests.test_knowledge_original_files import uploaded
    from tests.test_knowledge_office_ingestion import word_file

    database, _, _ = source
    original = word_file()
    _, item = uploaded(SourceRepository(database), original, "资料.docx", workspace="local")
    unused = database.parent / "unregistered"
    unused.write_text("outside the project")
    archive, restored = tmp_path / "archive", tmp_path / "restored"
    if missing:
        raw = next(path for path in (database.parent / "originals").rglob("*") if path.is_file())
        relative = raw.relative_to(database.parent).as_posix()
        replacement = tmp_path / "资料.docx"
        raw.rename(replacement)
        assert main(create_args(source, archive)) == 2
        assert main(["restore", str(archive), str(restored)]) == 2
        assert main(["relink", str(restored), relative, str(replacement)]) == 0
    else:
        assert main(create_args(source, archive)) == 0
        assert main(["restore", str(archive), str(restored)]) == 0
    repository = SourceRepository(restored / RESTORED_DATABASE)
    loaded = repository.read_knowledge_original("local", item.id, "1", user_id="alice")
    assert loaded.content == original and loaded.owner_user_id == "alice"
    with pytest.raises(KeyError):
        repository.read_knowledge_original("local", item.id, "1", user_id="bob")
    assert not (archive / "unregistered").exists()
