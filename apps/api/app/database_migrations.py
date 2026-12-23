from __future__ import annotations

import sqlite3
from app.materials.discovery_store import DISCOVERY_SCHEMA


PRODUCTION_SCHEMA_VERSION = 37


# The local_members schema is also self-provisioned by app.local_members so a
# fresh (test) database can use the service without running the full migration
# chain, which is not idempotent on an empty file (migration 10 alters a table
# created outside the migration list). Keep both sources in sync here.
LOCAL_MEMBERS_TABLE_DDL = """
CREATE TABLE IF NOT EXISTS local_members (
    member_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('owner', 'member')),
    created_at TEXT NOT NULL,
    onboarding_complete INTEGER NOT NULL DEFAULT 0
);
"""

LOCAL_MEMBERS_SEED_DDL = """
INSERT OR IGNORE INTO local_members (member_id, name, role, created_at)
VALUES (
    '00000000-0000-0000-0000-000000000001',
    '本机创作者',
    'owner',
    strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
);
"""


# Explicit local adoption also installs only this table inside its data transaction.
# It must not run the general startup migration chain against the reviewed input.
LOCAL_ADOPTION_RECEIPTS_DDL = """
CREATE TABLE IF NOT EXISTS local_adoption_receipts (
    operation_id TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL CHECK (workspace_id = 'local'),
    member_id TEXT NOT NULL,
    manifest_sha256 TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
"""


# Also installed by the explicit owner operation when preserving an older QA
# database without running or stamping the general startup migration chain.
PRIVATE_SCENE_CANCELLATIONS_DDL = """
CREATE TABLE IF NOT EXISTS private_scene_cancellations (
    id INTEGER PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE REFERENCES device_work_requests(id),
    actor_id TEXT NOT NULL,
    prior_state TEXT NOT NULL CHECK (prior_state IN ('waiting', 'blocked')),
    prior_wait_reason TEXT,
    reason TEXT NOT NULL,
    cancelled_at TEXT NOT NULL
);
"""


VOICE_SAMPLING_TASKS_DDL = """
CREATE TABLE IF NOT EXISTS voice_sampling_tasks (
    workspace_id TEXT NOT NULL,
    id TEXT NOT NULL,
    owner_user_id TEXT NOT NULL,
    request_id TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (workspace_id, id),
    UNIQUE (workspace_id, owner_user_id, request_id)
);
"""


_MIGRATIONS: tuple[tuple[int, str], ...] = (
    (
        1,
        """
        CREATE TABLE IF NOT EXISTS timeline_versions (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            parent_version_id TEXT,
            sequence INTEGER NOT NULL CHECK (sequence >= 1),
            snapshot_json TEXT NOT NULL,
            created_by_operation_id TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(workspace_id, task_id, sequence)
        );
        CREATE INDEX IF NOT EXISTS idx_timeline_versions_task
            ON timeline_versions(workspace_id, task_id, sequence ASC);
        CREATE TRIGGER IF NOT EXISTS timeline_versions_no_update
        BEFORE UPDATE ON timeline_versions
        BEGIN
            SELECT RAISE(ABORT, 'timeline_versions are immutable');
        END;

        CREATE TABLE IF NOT EXISTS job_runs (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            input_digest TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'interrupted')
            ),
            progress INTEGER NOT NULL CHECK (progress BETWEEN 0 AND 100),
            attempt INTEGER NOT NULL CHECK (attempt >= 0),
            output_refs_json TEXT NOT NULL,
            failure_reason TEXT,
            impact TEXT,
            repair_action TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, idempotency_key)
        );
        CREATE INDEX IF NOT EXISTS idx_job_runs_task
            ON job_runs(workspace_id, task_id, created_at ASC);
        CREATE INDEX IF NOT EXISTS idx_job_runs_status
            ON job_runs(workspace_id, status, updated_at ASC);

        CREATE TABLE IF NOT EXISTS artifact_records (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            logical_ref TEXT NOT NULL,
            sha256 TEXT NOT NULL,
            size_bytes INTEGER NOT NULL CHECK (size_bytes >= 0),
            producer_job_id TEXT NOT NULL,
            input_refs_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(workspace_id, logical_ref)
        );
        CREATE INDEX IF NOT EXISTS idx_artifact_records_task
            ON artifact_records(workspace_id, task_id, created_at ASC);
        CREATE INDEX IF NOT EXISTS idx_artifact_records_job
            ON artifact_records(workspace_id, producer_job_id, created_at ASC);

        CREATE TABLE IF NOT EXISTS task_events (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            job_id TEXT,
            event_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_task_events_task
            ON task_events(workspace_id, task_id, created_at ASC, id ASC);
        CREATE INDEX IF NOT EXISTS idx_task_events_job
            ON task_events(workspace_id, job_id, created_at ASC, id ASC);
        """,
    ),
    (
        2,
        """
        CREATE TABLE IF NOT EXISTS transform_runs (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            job_id TEXT NOT NULL,
            transform_type TEXT NOT NULL,
            input_digest TEXT NOT NULL,
            input_refs_json TEXT NOT NULL,
            output_refs_json TEXT NOT NULL,
            engine TEXT NOT NULL,
            parameters_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('running', 'succeeded', 'failed')
            ),
            started_at TEXT NOT NULL,
            finished_at TEXT,
            failure_reason TEXT,
            remediation TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_transform_runs_task
            ON transform_runs(workspace_id, task_id, started_at ASC, id ASC);
        CREATE INDEX IF NOT EXISTS idx_transform_runs_job
            ON transform_runs(workspace_id, job_id, started_at ASC, id ASC);

        CREATE TABLE IF NOT EXISTS dependency_edges (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            upstream_ref TEXT NOT NULL,
            downstream_ref TEXT NOT NULL,
            created_by_transform_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(
                workspace_id,
                task_id,
                upstream_ref,
                downstream_ref,
                created_by_transform_id
            )
        );
        CREATE INDEX IF NOT EXISTS idx_dependency_edges_task
            ON dependency_edges(workspace_id, task_id, created_at ASC, id ASC);
        CREATE INDEX IF NOT EXISTS idx_dependency_edges_transform
            ON dependency_edges(
                workspace_id,
                created_by_transform_id,
                created_at ASC,
                id ASC
            );
        """,
    ),
    (
        3,
        """
        CREATE TABLE IF NOT EXISTS edit_intents (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            raw_command TEXT NOT NULL,
            context_stage TEXT NOT NULL,
            selected_object_refs_json TEXT NOT NULL,
            playhead_ms INTEGER,
            intent_type TEXT NOT NULL,
            scope_json TEXT NOT NULL,
            constraints_json TEXT NOT NULL,
            confidence REAL NOT NULL CHECK (confidence BETWEEN 0.0 AND 1.0),
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_edit_intents_task
            ON edit_intents(workspace_id, task_id, created_at ASC, id ASC);
        CREATE TRIGGER IF NOT EXISTS edit_intents_no_update
        BEFORE UPDATE ON edit_intents
        BEGIN
            SELECT RAISE(ABORT, 'edit_intents are immutable');
        END;

        CREATE TABLE IF NOT EXISTS edit_proposals (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            intent_id TEXT NOT NULL,
            summary TEXT NOT NULL,
            target_refs_json TEXT NOT NULL,
            operation_json TEXT NOT NULL,
            invalidated_refs_json TEXT NOT NULL,
            preview_json TEXT NOT NULL,
            external_effects_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('proposed', 'confirmed', 'rejected', 'expired')
            ),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_edit_proposals_task
            ON edit_proposals(workspace_id, task_id, created_at ASC, id ASC);
        CREATE INDEX IF NOT EXISTS idx_edit_proposals_intent
            ON edit_proposals(workspace_id, intent_id, created_at ASC, id ASC);
        CREATE TRIGGER IF NOT EXISTS edit_proposals_valid_transition
        BEFORE UPDATE ON edit_proposals
        WHEN NOT (
            OLD.status = 'proposed'
            AND NEW.status IN ('confirmed', 'rejected', 'expired')
            AND OLD.id = NEW.id
            AND OLD.workspace_id = NEW.workspace_id
            AND OLD.task_id = NEW.task_id
            AND OLD.intent_id = NEW.intent_id
            AND OLD.summary = NEW.summary
            AND OLD.target_refs_json = NEW.target_refs_json
            AND OLD.operation_json = NEW.operation_json
            AND OLD.invalidated_refs_json = NEW.invalidated_refs_json
            AND OLD.preview_json = NEW.preview_json
            AND OLD.external_effects_json = NEW.external_effects_json
            AND OLD.created_at = NEW.created_at
        )
        BEGIN
            SELECT RAISE(ABORT, 'invalid edit_proposal transition');
        END;

        CREATE TABLE IF NOT EXISTS edit_operations (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            proposal_id TEXT NOT NULL,
            operation_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            base_version_id TEXT NOT NULL,
            result_version_id TEXT,
            status TEXT NOT NULL CHECK (
                status IN ('running', 'applied', 'failed')
            ),
            failure_reason TEXT,
            created_at TEXT NOT NULL,
            applied_at TEXT,
            UNIQUE(workspace_id, task_id, proposal_id)
        );
        CREATE INDEX IF NOT EXISTS idx_edit_operations_task
            ON edit_operations(workspace_id, task_id, created_at ASC, id ASC);
        CREATE TRIGGER IF NOT EXISTS edit_operations_applied_no_update
        BEFORE UPDATE ON edit_operations
        WHEN OLD.status = 'applied'
        BEGIN
            SELECT RAISE(ABORT, 'applied edit_operations are immutable');
        END;
        """,
    ),
    (
        4,
        """
        CREATE TABLE IF NOT EXISTS narration_segments (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            script_id TEXT NOT NULL,
            source_section_id TEXT NOT NULL,
            text TEXT NOT NULL,
            audio_reference TEXT,
            duration_seconds REAL,
            sample_rate INTEGER,
            model_id TEXT NOT NULL,
            voice_profile_id TEXT NOT NULL,
            voice_version TEXT NOT NULL,
            language TEXT NOT NULL,
            pronunciation_version TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('pending', 'generating', 'ready', 'failed')
            ),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, task_id, script_id, source_section_id)
        );
        CREATE INDEX IF NOT EXISTS idx_narration_segments_task
            ON narration_segments(
                workspace_id,
                task_id,
                script_id,
                created_at ASC,
                id ASC
            );
        CREATE TRIGGER IF NOT EXISTS narration_segments_stable_identity
        BEFORE UPDATE ON narration_segments
        WHEN NOT (
            OLD.id = NEW.id
            AND OLD.workspace_id = NEW.workspace_id
            AND OLD.task_id = NEW.task_id
            AND OLD.script_id = NEW.script_id
            AND OLD.source_section_id = NEW.source_section_id
            AND OLD.created_at = NEW.created_at
        )
        BEGIN
            SELECT RAISE(ABORT, 'narration_segment identity is immutable');
        END;
        """,
    ),
    (
        5,
        """
        CREATE TABLE IF NOT EXISTS person_renders (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            person_profile_id TEXT NOT NULL,
            person_version TEXT NOT NULL,
            voice_profile_id TEXT NOT NULL,
            voice_version TEXT NOT NULL,
            narration_segment_id TEXT NOT NULL,
            visual_reference TEXT NOT NULL,
            model_id TEXT NOT NULL,
            motion TEXT NOT NULL,
            expression TEXT NOT NULL,
            cache_key TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('pending', 'running', 'ready', 'failed')
            ),
            output_path TEXT,
            duration_seconds REAL,
            alignment_evidence TEXT,
            failure_reason TEXT,
            impact TEXT,
            repair_action TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, task_id, cache_key)
        );
        CREATE INDEX IF NOT EXISTS idx_person_renders_task
            ON person_renders(workspace_id, task_id, created_at ASC, id ASC);
        CREATE INDEX IF NOT EXISTS idx_person_renders_narration
            ON person_renders(
                workspace_id,
                task_id,
                narration_segment_id,
                created_at ASC
            );
        CREATE TRIGGER IF NOT EXISTS person_renders_stable_identity
        BEFORE UPDATE ON person_renders
        WHEN NOT (
            OLD.id = NEW.id
            AND OLD.workspace_id = NEW.workspace_id
            AND OLD.task_id = NEW.task_id
            AND OLD.person_profile_id = NEW.person_profile_id
            AND OLD.person_version = NEW.person_version
            AND OLD.voice_profile_id = NEW.voice_profile_id
            AND OLD.voice_version = NEW.voice_version
            AND OLD.narration_segment_id = NEW.narration_segment_id
            AND OLD.visual_reference = NEW.visual_reference
            AND OLD.model_id = NEW.model_id
            AND OLD.motion = NEW.motion
            AND OLD.expression = NEW.expression
            AND OLD.cache_key = NEW.cache_key
            AND OLD.created_at = NEW.created_at
        )
        BEGIN
            SELECT RAISE(ABORT, 'person_render identity is immutable');
        END;
        """,
    ),
    (
        6,
        """
        ALTER TABLE person_renders ADD COLUMN artifact_ref TEXT;
        CREATE TRIGGER IF NOT EXISTS person_renders_artifact_ref_write_once
        BEFORE UPDATE ON person_renders
        WHEN OLD.artifact_ref IS NOT NULL
             AND NEW.artifact_ref IS NOT OLD.artifact_ref
        BEGIN
            SELECT RAISE(ABORT, 'person_render artifact ref is immutable');
        END;
        """,
    ),
    (
        7,
        """
        CREATE TABLE IF NOT EXISTS subtitle_tracks (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            timeline_version_id TEXT NOT NULL,
            language TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, task_id, timeline_version_id, language)
        );
        CREATE INDEX IF NOT EXISTS idx_subtitle_tracks_task
            ON subtitle_tracks(
                workspace_id,
                task_id,
                created_at ASC,
                id ASC
            );

        CREATE TABLE IF NOT EXISTS cover_assets (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            timeline_version_id TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, task_id, timeline_version_id)
        );
        CREATE INDEX IF NOT EXISTS idx_cover_assets_task
            ON cover_assets(
                workspace_id,
                task_id,
                created_at ASC,
                id ASC
            );
        """,
    ),
    (
        8,
        """
        CREATE TABLE device_work_requests (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            member_id TEXT,
            owner_type TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            input_digest TEXT NOT NULL,
            unit_key TEXT NOT NULL,
            source_refs_json TEXT NOT NULL,
            work_class TEXT NOT NULL CHECK (work_class IN ('preview_dependency', 'normal_make', 'background')),
            policy TEXT NOT NULL CHECK (policy IN ('asap', 'idle', 'scheduled')),
            not_before_utc TEXT,
            window_json TEXT,
            first_ready_at_utc TEXT NOT NULL,
            eligible_since_utc TEXT,
            eligible_wait_seconds REAL NOT NULL DEFAULT 0,
            state TEXT NOT NULL CHECK (state IN ('waiting', 'blocked', 'granted', 'yield_requested', 'done', 'cancelled')),
            wait_reason TEXT,
            checkpoint_ref TEXT,
            resources_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, owner_type, owner_id, input_digest, unit_key)
        );
        CREATE INDEX idx_device_work_pending
            ON device_work_requests(state, work_class, first_ready_at_utc, id);

        CREATE TABLE device_permit (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            lock_key TEXT,
            generation INTEGER NOT NULL DEFAULT 0,
            request_id TEXT,
            token_hash TEXT,
            holder_json TEXT,
            children_json TEXT NOT NULL DEFAULT '[]',
            granted_at_utc TEXT,
            heartbeat_at_utc TEXT,
            state TEXT NOT NULL DEFAULT 'free' CHECK (state IN ('free', 'held', 'reconciling')),
            last_groups_json TEXT NOT NULL DEFAULT '{}',
            preview_burst INTEGER NOT NULL DEFAULT 0,
            normal_burst INTEGER NOT NULL DEFAULT 0
        );
        INSERT INTO device_permit (id) VALUES (1);

        CREATE TABLE device_session_activity (
            session_id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            member_id TEXT NOT NULL,
            last_heartbeat_at_utc TEXT NOT NULL,
            last_interaction_at_utc TEXT NOT NULL,
            playing INTEGER NOT NULL CHECK (playing IN (0, 1)),
            recording INTEGER NOT NULL CHECK (recording IN (0, 1)),
            editing INTEGER NOT NULL CHECK (editing IN (0, 1))
        );
        CREATE INDEX idx_device_session_heartbeat
            ON device_session_activity(last_heartbeat_at_utc);
        """,
    ),
    (
        9,
        """
        ALTER TABLE device_work_requests RENAME TO device_work_requests_v8;
        CREATE TABLE device_work_requests (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            member_id TEXT,
            owner_type TEXT NOT NULL,
            owner_id TEXT NOT NULL,
            input_digest TEXT NOT NULL,
            unit_key TEXT NOT NULL,
            source_refs_json TEXT NOT NULL,
            work_class TEXT NOT NULL CHECK (work_class IN ('preview_dependency', 'normal_make', 'background')),
            policy TEXT NOT NULL CHECK (policy IN ('asap', 'idle', 'scheduled')),
            not_before_utc TEXT,
            window_json TEXT,
            first_ready_at_utc TEXT NOT NULL,
            eligible_since_utc TEXT,
            eligible_wait_seconds REAL NOT NULL DEFAULT 0,
            state TEXT NOT NULL CHECK (state IN ('waiting', 'blocked', 'granted', 'yield_requested', 'done', 'cancelled', 'failed')),
            wait_reason TEXT,
            checkpoint_ref TEXT,
            resources_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            attempt_number INTEGER NOT NULL DEFAULT 1 CHECK (attempt_number >= 1),
            retry_not_before_utc TEXT,
            last_failure_reason TEXT,
            last_grant_generation INTEGER,
            UNIQUE(workspace_id, owner_type, owner_id, input_digest, unit_key)
        );
        INSERT INTO device_work_requests
            (id, workspace_id, member_id, owner_type, owner_id, input_digest, unit_key,
             source_refs_json, work_class, policy, not_before_utc, window_json,
             first_ready_at_utc, eligible_since_utc, eligible_wait_seconds, state,
             wait_reason, checkpoint_ref, resources_json, created_at, updated_at)
        SELECT id, workspace_id, member_id, owner_type, owner_id, input_digest, unit_key,
               source_refs_json, work_class, policy, not_before_utc, window_json,
               first_ready_at_utc, eligible_since_utc, eligible_wait_seconds, state,
               wait_reason, checkpoint_ref, resources_json, created_at, updated_at
        FROM device_work_requests_v8;
        DROP TABLE device_work_requests_v8;
        CREATE INDEX idx_device_work_pending
            ON device_work_requests(state, work_class, first_ready_at_utc, id);

        CREATE TABLE device_request_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id TEXT NOT NULL,
            attempt_number INTEGER NOT NULL,
            permit_generation INTEGER,
            event_type TEXT NOT NULL CHECK (event_type IN ('deferred', 'failed', 'retried')),
            reason TEXT NOT NULL,
            actor_id TEXT,
            prior_state TEXT NOT NULL,
            prior_checkpoint_ref TEXT,
            created_at_utc TEXT NOT NULL
        );
        CREATE INDEX idx_device_request_events_request
            ON device_request_events(request_id, id);
        """,
    ),
    (
        10,
        """
        ALTER TABLE material_ingestion_files ADD COLUMN provisional_revision TEXT;

        CREATE TABLE material_analysis_checkpoints (
            workspace_id TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            source_sha256 TEXT NOT NULL,
            provisional_revision TEXT NOT NULL,
            unit_key TEXT NOT NULL,
            stage_input_digest TEXT NOT NULL,
            result_json TEXT,
            result_ref TEXT,
            completed_at TEXT NOT NULL,
            PRIMARY KEY (workspace_id, asset_id, provisional_revision, source_sha256, unit_key),
            CHECK (result_json IS NOT NULL OR result_ref IS NOT NULL)
        );
        CREATE INDEX idx_material_analysis_checkpoint_source
            ON material_analysis_checkpoints(workspace_id, asset_id, source_sha256, unit_key);
        """,
    ),
    (
        11,
        LOCAL_MEMBERS_TABLE_DDL + "\n" + LOCAL_MEMBERS_SEED_DDL,
    ),
    (
        12,
        """
        CREATE TABLE scheduled_tasks (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_type TEXT NOT NULL CHECK (task_type IN ('material_analysis', 'creation_render')),
            trigger_mode TEXT NOT NULL CHECK (trigger_mode IN ('idle', 'scheduled')),
            target_ref TEXT NOT NULL,
            not_before_utc TEXT,
            window_json TEXT,
            enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_scheduled_tasks_workspace
            ON scheduled_tasks(workspace_id, enabled, created_at);
        """,
    ),
    # Version 13 marks the members-auth visibility change. Neither the member
    # token column nor the content visibility columns live in static SQL here:
    # both target tables that are created outside the migration list (the
    # members table is self-provisioned by app.local_members; creation_tasks and
    # material_assets are provisioned by production_schema.initialize_production_schema),
    # and the migration chain is also applied standalone (see test_device_runtime)
    # against a bare database lacking those tables. SQLite has no ADD COLUMN IF
    # NOT EXISTS and static SQL cannot PRAGMA-guard, so a plain ALTER here would
    # collide on a re-open or crash the standalone chain. The columns are added
    # by PRAGMA-guarded ensures in app.local_members._ensure_member_columns and in
    # production_schema.initialize_production_schema instead.
    (
        13,
        "",
    ),
    (
        14,
        "",
    ),
    (
        15,
        """
        DROP TRIGGER IF EXISTS narration_segments_stable_identity;
        ALTER TABLE narration_segments RENAME TO narration_segments_v14;
        CREATE TABLE narration_segments (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            script_id TEXT NOT NULL,
            source_section_id TEXT NOT NULL,
            text TEXT NOT NULL,
            audio_reference TEXT,
            duration_seconds REAL,
            sample_rate INTEGER,
            model_id TEXT,
            voice_profile_id TEXT,
            voice_version TEXT,
            language TEXT NOT NULL,
            pronunciation_version TEXT NOT NULL,
            status TEXT NOT NULL CHECK (
                status IN ('pending', 'generating', 'ready', 'failed')
            ),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            source_kind TEXT NOT NULL DEFAULT 'generated' CHECK (
                source_kind IN ('generated', 'recorded')
            ),
            source_artifact_ref TEXT,
            source_sha256 TEXT,
            source_script_digest TEXT,
            UNIQUE(workspace_id, task_id, script_id, source_section_id)
        );
        INSERT INTO narration_segments (
            id, workspace_id, task_id, script_id, source_section_id, text,
            audio_reference, duration_seconds, sample_rate, model_id,
            voice_profile_id, voice_version, language, pronunciation_version,
            status, created_at, updated_at, source_kind, source_script_digest
        )
        SELECT id, workspace_id, task_id, script_id, source_section_id, text,
               audio_reference, duration_seconds, sample_rate, model_id,
               voice_profile_id, voice_version, language, pronunciation_version,
               status, created_at, updated_at, 'generated', NULL
        FROM narration_segments_v14;
        DROP TABLE narration_segments_v14;
        CREATE INDEX idx_narration_segments_task
            ON narration_segments(workspace_id, task_id, script_id, created_at ASC, id ASC);
        CREATE TRIGGER narration_segments_stable_identity
        BEFORE UPDATE ON narration_segments
        WHEN NOT (
            OLD.id = NEW.id
            AND OLD.workspace_id = NEW.workspace_id
            AND OLD.task_id = NEW.task_id
            AND OLD.script_id = NEW.script_id
            AND OLD.source_section_id = NEW.source_section_id
            AND OLD.created_at = NEW.created_at
        )
        BEGIN
            SELECT RAISE(ABORT, 'narration_segment identity is immutable');
        END;
        """,
    ),
    (
        16,
        """
        CREATE TABLE automations (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            member_id TEXT NOT NULL,
            actor_json TEXT NOT NULL,
            name TEXT NOT NULL,
            goal TEXT NOT NULL,
            template_id TEXT NOT NULL,
            template_version INTEGER NOT NULL CHECK(template_version >= 1),
            template_snapshot_json TEXT NOT NULL,
            trigger_json TEXT NOT NULL,
            source_scope_json TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 1,
            paused INTEGER NOT NULL DEFAULT 0 CHECK(paused IN (0,1)),
            status TEXT NOT NULL CHECK(status IN ('active','paused','running','waiting_review','blocked','failed')),
            next_due_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX idx_automations_due ON automations(paused,next_due_at);
        CREATE INDEX idx_automations_member ON automations(workspace_id,member_id,created_at);
        CREATE TABLE automation_runs (
            id TEXT PRIMARY KEY,
            automation_id TEXT NOT NULL,
            workspace_id TEXT NOT NULL,
            member_id TEXT NOT NULL,
            automation_revision INTEGER NOT NULL,
            due_key TEXT NOT NULL,
            due_at TEXT NOT NULL,
            definition_json TEXT NOT NULL,
            input_snapshot_json TEXT,
            state TEXT NOT NULL,
            stage TEXT NOT NULL,
            reason_code TEXT,
            reason TEXT,
            repair_action TEXT,
            plan_id TEXT,
            task_id TEXT,
            job_id TEXT,
            confirmation_json TEXT NOT NULL DEFAULT '{}',
            execution_json TEXT NOT NULL DEFAULT '{}',
            revision INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(automation_id,due_key)
        );
        CREATE INDEX idx_automation_runs_scope ON automation_runs(workspace_id,member_id,automation_id,created_at);
        """,
    ),
    (
        17,
        """
        CREATE TABLE creation_requests (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            owner_user_id TEXT NOT NULL,
            request_key TEXT NOT NULL,
            input_fingerprint TEXT NOT NULL,
            creation_input_digest TEXT NOT NULL,
            goal TEXT NOT NULL,
            target_count INTEGER NOT NULL CHECK(target_count > 0 AND target_count <= 9007199254740991),
            output_relation TEXT,
            requirements_json TEXT NOT NULL,
            material_scope_json TEXT NOT NULL,
            clarification_questions_json TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK(revision > 0),
            status TEXT NOT NULL CHECK(status IN ('awaiting_clarification','awaiting_plan','awaiting_confirmation','active')),
            current_window_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, owner_user_id, request_key)
        );
        CREATE INDEX idx_creation_requests_owner ON creation_requests(workspace_id,owner_user_id,created_at);
        CREATE TABLE creation_request_windows (
            id TEXT PRIMARY KEY,
            request_id TEXT NOT NULL REFERENCES creation_requests(id),
            ordinal_start INTEGER NOT NULL CHECK(ordinal_start > 0),
            input_fingerprint TEXT NOT NULL,
            request_revision INTEGER NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('proposed','confirmed','superseded')),
            created_at TEXT NOT NULL,
            confirmed_at TEXT
        );
        CREATE INDEX idx_creation_request_windows_request ON creation_request_windows(request_id,status,ordinal_start);
        CREATE TABLE creation_request_items (
            window_id TEXT NOT NULL REFERENCES creation_request_windows(id),
            ordinal INTEGER NOT NULL CHECK(ordinal > 0),
            plan_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            plan_payload TEXT NOT NULL,
            task_payload TEXT NOT NULL,
            PRIMARY KEY(window_id,ordinal),
            UNIQUE(window_id,plan_id),
            UNIQUE(window_id,task_id)
        );
        """,
    ),
    (18, LOCAL_ADOPTION_RECEIPTS_DDL),
    (19, VOICE_SAMPLING_TASKS_DDL),
    (20, DISCOVERY_SCHEMA),
    (21, """
        CREATE TABLE IF NOT EXISTS task_authorizations (
            workspace_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            id TEXT NOT NULL UNIQUE,
            revision INTEGER NOT NULL,
            identity_json TEXT NOT NULL,
            goal_revision TEXT NOT NULL,
            allowed_operations_json TEXT NOT NULL,
            resource_scope_json TEXT NOT NULL,
            issued_at TEXT,
            verified_at TEXT,
            expires_at TEXT,
            revoked_at TEXT,
            last_checked_at TEXT,
            last_verdict TEXT NOT NULL,
            PRIMARY KEY(workspace_id, task_id),
            FOREIGN KEY(task_id) REFERENCES creation_tasks(id)
        );
    """),
    (22, ""),  # Transactional section-row migration is applied below.
    (23, ""),
    (24, """
        CREATE TABLE IF NOT EXISTS material_evidence_refs (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            segment_id TEXT,
            source_ref TEXT NOT NULL,
            source_revision_json TEXT NOT NULL,
            source_time_range_json TEXT NOT NULL,
            locator_type TEXT NOT NULL,
            locator_json TEXT NOT NULL,
            modality TEXT NOT NULL,
            model_or_rule TEXT NOT NULL,
            analysis_version TEXT NOT NULL,
            sampling_coverage_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('valid', 'stale', 'unresolved')),
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_material_evidence_asset
            ON material_evidence_refs(workspace_id, asset_id, created_at, id);

        CREATE TABLE IF NOT EXISTS material_asset_assertions (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            segment_id TEXT,
            field_ref TEXT NOT NULL,
            value_json TEXT NOT NULL,
            unit TEXT,
            qualifiers_json TEXT NOT NULL,
            evidence_refs_json TEXT NOT NULL,
            origin TEXT NOT NULL CHECK (origin IN (
                'visual_observation', 'audio_transcript', 'ocr_observation',
                'business_fact', 'user_note', 'user_confirmation', 'model_inference'
            )),
            confidence REAL CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
            status TEXT NOT NULL CHECK (status IN ('candidate', 'confirmed', 'rejected', 'unresolved')),
            asserted_by TEXT NOT NULL,
            supersedes_ref TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_material_assertions_asset
            ON material_asset_assertions(workspace_id, asset_id, created_at, id);

        CREATE TABLE IF NOT EXISTS material_index_records (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            index_type TEXT NOT NULL,
            source_revision_json TEXT NOT NULL,
            source_digest TEXT,
            model_or_rule TEXT NOT NULL,
            index_version TEXT NOT NULL,
            coverage_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('building', 'ready', 'stale', 'failed')),
            invalid_reason TEXT,
            built_at TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, asset_id, index_type, index_version)
        );
        CREATE INDEX IF NOT EXISTS idx_material_indexes_asset
            ON material_index_records(workspace_id, asset_id, updated_at DESC);
    """),
    (25, """
        CREATE TABLE IF NOT EXISTS semantic_field_definitions (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            canonical_id TEXT NOT NULL,
            display_name TEXT NOT NULL,
            value_type TEXT NOT NULL CHECK (value_type IN (
                'text', 'integer', 'number', 'boolean', 'enum', 'datetime',
                'range', 'object_ref', 'list'
            )),
            unit_family TEXT,
            allowed_units_json TEXT NOT NULL,
            aliases_json TEXT NOT NULL,
            applies_to_json TEXT NOT NULL,
            version INTEGER NOT NULL CHECK (version > 0),
            status TEXT NOT NULL CHECK (status IN ('active', 'deprecated')),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, canonical_id, version)
        );
        CREATE INDEX IF NOT EXISTS idx_semantic_fields_workspace
            ON semantic_field_definitions(workspace_id, canonical_id, version DESC);

        CREATE TABLE IF NOT EXISTS knowledge_claims (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            knowledge_item_id TEXT NOT NULL,
            knowledge_version TEXT NOT NULL,
            field_ref TEXT NOT NULL,
            value_json TEXT NOT NULL,
            unit TEXT,
            qualifiers_json TEXT NOT NULL,
            evidence_refs_json TEXT NOT NULL,
            origin TEXT NOT NULL CHECK (origin IN (
                'business_fact', 'model_inference', 'user_note', 'user_confirmation'
            )),
            confidence REAL CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
            status TEXT NOT NULL CHECK (status IN ('candidate', 'confirmed', 'rejected', 'unresolved')),
            asserted_by TEXT NOT NULL,
            supersedes_ref TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_knowledge_claims_item
            ON knowledge_claims(workspace_id, knowledge_item_id, knowledge_version, created_at, id);

        CREATE TABLE IF NOT EXISTS material_segment_lineage (
            workspace_id TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            parent_segment_id TEXT NOT NULL,
            child_segment_id TEXT NOT NULL,
            relation TEXT NOT NULL CHECK (relation IN ('preserved', 'split', 'merge', 'resegmented')),
            source_revision_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (workspace_id, asset_id, parent_segment_id, child_segment_id, relation)
        );
        CREATE INDEX IF NOT EXISTS idx_material_segment_lineage_asset
            ON material_segment_lineage(workspace_id, asset_id, created_at DESC);
    """),
    (26, """
        CREATE TABLE IF NOT EXISTS material_quality_profiles (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            source_revision_json TEXT NOT NULL,
            source_digest TEXT,
            analysis_run_id TEXT,
            profile_version TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('observed', 'partial', 'unavailable', 'unknown')),
            metrics_json TEXT NOT NULL,
            unavailable_reasons_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, asset_id, source_revision_json, profile_version)
        );
        CREATE INDEX IF NOT EXISTS idx_material_quality_asset
            ON material_quality_profiles(workspace_id, asset_id, updated_at DESC);

        CREATE TABLE IF NOT EXISTS material_index_rebuild_jobs (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            index_type TEXT NOT NULL,
            source_revision_json TEXT NOT NULL,
            source_digest TEXT,
            index_version TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
            attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
            error_message TEXT,
            requested_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, asset_id, index_type, source_revision_json, index_version)
        );
        CREATE INDEX IF NOT EXISTS idx_material_index_rebuild_jobs_pending
            ON material_index_rebuild_jobs(status, requested_at, id);

        CREATE TABLE IF NOT EXISTS material_clip_reference_migrations (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            asset_id TEXT NOT NULL,
            old_segment_id TEXT NOT NULL,
            old_segment_version INTEGER NOT NULL,
            new_segment_id TEXT,
            new_segment_version INTEGER,
            relation TEXT NOT NULL CHECK (relation IN ('preserved', 'split', 'merge', 'resegmented', 'unresolved')),
            status TEXT NOT NULL CHECK (status IN ('current', 'migrated', 'needs_review')),
            explanation TEXT NOT NULL,
            source_revision_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_material_clip_reference_migrations_asset
            ON material_clip_reference_migrations(workspace_id, asset_id, old_segment_id, created_at DESC);
    """),
    (27, """
        CREATE TABLE IF NOT EXISTS resource_manifests (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            resource_id TEXT NOT NULL,
            resource_kind TEXT NOT NULL CHECK (resource_kind IN ('material', 'template', 'font', 'model', 'service')),
            resource_version TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('candidate', 'catalog_only', 'planned', 'connected')),
            source_revision_json TEXT NOT NULL,
            digest TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(workspace_id, resource_id, resource_version)
        );
        CREATE INDEX IF NOT EXISTS idx_resource_manifests_workspace
            ON resource_manifests(workspace_id, resource_kind, resource_id, resource_version);

        CREATE TABLE IF NOT EXISTS resource_manifest_licenses (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            manifest_id TEXT NOT NULL,
            layer TEXT NOT NULL CHECK (layer IN ('asset', 'font', 'model', 'service')),
            identifier TEXT NOT NULL,
            source_ref TEXT NOT NULL,
            terms_ref TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            UNIQUE(workspace_id, manifest_id, layer, identifier),
            FOREIGN KEY(manifest_id) REFERENCES resource_manifests(id)
        );
        CREATE INDEX IF NOT EXISTS idx_resource_licenses_manifest
            ON resource_manifest_licenses(workspace_id, manifest_id, layer);

        CREATE TABLE IF NOT EXISTS resource_usage_records (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            manifest_id TEXT NOT NULL,
            resource_version TEXT NOT NULL,
            stage TEXT NOT NULL CHECK (stage IN ('candidate', 'installed', 'imported', 'adopted', 'task_input', 'timeline', 'render', 'output_observation')),
            task_id TEXT,
            timeline_version_id TEXT,
            artifact_ref TEXT,
            observation_ref TEXT,
            actor_ref TEXT,
            metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(workspace_id, manifest_id, resource_version, stage, task_id, timeline_version_id, artifact_ref, observation_ref),
            FOREIGN KEY(manifest_id) REFERENCES resource_manifests(id)
        );
        CREATE INDEX IF NOT EXISTS idx_resource_usage_task
            ON resource_usage_records(workspace_id, task_id, created_at, id);
        CREATE INDEX IF NOT EXISTS idx_resource_usage_artifact
            ON resource_usage_records(workspace_id, artifact_ref, created_at, id);
    """),
    # Migration 28 is applied by _migrate_resource_manifest_kinds below. The
    # marker keeps the version ledger linear in tests and on partial databases.
    (28, ""),
    (29, ""),
    (
        30,
        """
        CREATE TABLE IF NOT EXISTS material_rebind_receipts (
            operation_id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            old_root TEXT NOT NULL,
            new_root TEXT NOT NULL,
            manifest_sha256 TEXT NOT NULL,
            manifest_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('prepared', 'applied')),
            created_at TEXT NOT NULL,
            applied_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_material_rebind_receipts_workspace
            ON material_rebind_receipts(workspace_id, created_at DESC);
        """,
    ),
    (31, ""),
    (32, """
        CREATE TABLE assistant_turn_video_probes (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            member_id TEXT NOT NULL,
            conversation_id TEXT NOT NULL,
            reference_version INTEGER NOT NULL,
            actor_identity_json TEXT NOT NULL,
            input_json TEXT NOT NULL,
            input_digest TEXT NOT NULL,
            request_id TEXT UNIQUE,
            checkpoint_json TEXT,
            attached_reference_version INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX idx_assistant_turn_video_probes_draft
            ON assistant_turn_video_probes(workspace_id, member_id, conversation_id, reference_version);
    """),
    (33, PRIVATE_SCENE_CANCELLATIONS_DDL),
    (34, """
        CREATE TABLE device_request_queue_windows (
            epoch INTEGER PRIMARY KEY,
            request_id TEXT NOT NULL,
            attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
            queued_at_utc TEXT NOT NULL,
            permit_generation INTEGER,
            granted_at_utc TEXT,
            CHECK ((permit_generation IS NULL) = (granted_at_utc IS NULL)),
            UNIQUE (request_id, permit_generation)
        );
        CREATE INDEX idx_device_request_queue_windows_epoch
            ON device_request_queue_windows (request_id, epoch);

        -- Measure when each write executes, since scheduler policy timestamps
        -- can be captured before getting the SQLite lock or checking admission.
        CREATE TRIGGER device_request_queue_first_wait
        AFTER INSERT ON device_work_requests
        WHEN NEW.state IN ('waiting','blocked')
        BEGIN
            INSERT INTO device_request_queue_windows(request_id, attempt_number, queued_at_utc)
            VALUES (NEW.id, NEW.attempt_number, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
        END;

        CREATE TRIGGER device_request_queue_wait_again
        AFTER UPDATE OF state ON device_work_requests
        WHEN NEW.state IN ('waiting','blocked') AND OLD.state NOT IN ('waiting','blocked')
        BEGIN
            INSERT INTO device_request_queue_windows(request_id, attempt_number, queued_at_utc)
            VALUES (NEW.id, NEW.attempt_number, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'));
        END;

        CREATE TRIGGER device_request_queue_granted
        AFTER UPDATE OF state ON device_permit
        WHEN OLD.state='free' AND NEW.state='held' AND NEW.granted_at_utc IS NOT NULL
        BEGIN
            UPDATE device_request_queue_windows
            SET permit_generation=NEW.generation, granted_at_utc=strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
            WHERE permit_generation IS NULL AND epoch=(
                SELECT w.epoch FROM device_request_queue_windows w
                JOIN device_work_requests r ON r.id=w.request_id
                WHERE r.id=NEW.request_id AND r.state='granted'
                  AND r.last_grant_generation=NEW.generation AND r.attempt_number=w.attempt_number
                ORDER BY w.epoch DESC LIMIT 1
            );
        END;
    """),
    (35, """
        CREATE TABLE IF NOT EXISTS agent_runs (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('conversation','creation','edit','material_analysis','publish','automation','recovery')),
            source TEXT NOT NULL CHECK (source IN ('desktop','mobile','conversation','scheduled_task','automation','system')),
            title TEXT NOT NULL,
            goal_summary TEXT NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('created','planning','running','waiting_user','waiting_resource','interrupted','unknown','succeeded','failed','cancelled')),
            stage TEXT NOT NULL,
            progress INTEGER NOT NULL CHECK (progress BETWEEN 0 AND 100),
            needs_user_action INTEGER NOT NULL CHECK (needs_user_action IN (0,1)),
            waiting_reason TEXT,
            conversation_id TEXT,
            automation_id TEXT,
            automation_run_id TEXT,
            creation_request_id TEXT,
            creation_task_id TEXT,
            parent_run_id TEXT,
            idempotency_key TEXT NOT NULL,
            authorization_ref TEXT,
            current_attempt_id TEXT,
            current_step_id TEXT,
            current_job_id TEXT,
            current_timeline_version_id TEXT,
            decision_request_id TEXT,
            input_refs_json TEXT NOT NULL,
            output_refs_json TEXT NOT NULL,
            failure_json TEXT,
            unknown_result_json TEXT,
            trace_group_id TEXT NOT NULL,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            updated_at TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision >= 1),
            UNIQUE (workspace_id, idempotency_key),
            UNIQUE (workspace_id, trace_group_id)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_runs_workspace_updated
            ON agent_runs(workspace_id, updated_at DESC, id);
        CREATE INDEX IF NOT EXISTS idx_agent_runs_workspace_state
            ON agent_runs(workspace_id, state, updated_at DESC);

        CREATE TABLE IF NOT EXISTS agent_run_attempts (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            attempt_number INTEGER NOT NULL CHECK (attempt_number >= 1),
            parent_attempt_id TEXT,
            trace_id TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('created','running','waiting','succeeded','failed','cancelled','interrupted','unknown')),
            executor_kind TEXT NOT NULL,
            runtime_version TEXT NOT NULL,
            input_digest TEXT NOT NULL,
            output_digest TEXT,
            resume_from_event_id TEXT,
            checkpoint_ref TEXT,
            current_step_id TEXT,
            last_heartbeat_at TEXT,
            usage_json TEXT,
            failure_json TEXT,
            created_at TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            updated_at TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision >= 1),
            UNIQUE (workspace_id, run_id, attempt_number)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_run_attempts_run
            ON agent_run_attempts(workspace_id, run_id, attempt_number);

        CREATE TABLE IF NOT EXISTS agent_steps (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            attempt_id TEXT NOT NULL,
            parent_step_id TEXT,
            sequence INTEGER NOT NULL CHECK (sequence >= 1),
            kind TEXT NOT NULL CHECK (kind IN ('understand','plan','retrieve','material_analysis','model_call','tool_call','job_run','decision','timeline_edit','render','observe_output','evaluate')),
            title TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending','running','waiting','succeeded','failed','skipped','unknown')),
            progress INTEGER NOT NULL CHECK (progress BETWEEN 0 AND 100),
            summary_json TEXT NOT NULL,
            input_refs_json TEXT NOT NULL,
            output_refs_json TEXT NOT NULL,
            tool_receipt_id TEXT,
            job_id TEXT,
            decision_request_id TEXT,
            creation_task_id TEXT,
            timeline_version_id TEXT,
            retry_of_step_id TEXT,
            child_count INTEGER NOT NULL CHECK (child_count >= 0),
            error_json TEXT,
            started_at TEXT,
            finished_at TEXT,
            duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision >= 1),
            UNIQUE (workspace_id, attempt_id, sequence)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_steps_attempt
            ON agent_steps(workspace_id, attempt_id, sequence, id);
        CREATE INDEX IF NOT EXISTS idx_agent_steps_run
            ON agent_steps(workspace_id, run_id, updated_at DESC);

        CREATE TABLE IF NOT EXISTS agent_tool_receipts (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            attempt_id TEXT NOT NULL,
            step_id TEXT NOT NULL,
            invocation_id TEXT NOT NULL,
            tool_name TEXT NOT NULL,
            tool_version TEXT NOT NULL,
            capability_id TEXT NOT NULL,
            request_digest TEXT NOT NULL,
            input_summary_json TEXT NOT NULL,
            input_refs_json TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('requested','started','succeeded','failed','cancelled','unknown')),
            effect TEXT NOT NULL CHECK (effect IN ('none','read','created','modified','published','scheduled')),
            output_summary_json TEXT NOT NULL,
            output_refs_json TEXT NOT NULL,
            business_refs_json TEXT NOT NULL,
            started_at TEXT,
            finished_at TEXT,
            duration_ms INTEGER CHECK (duration_ms IS NULL OR duration_ms >= 0),
            retry_count INTEGER NOT NULL CHECK (retry_count >= 0),
            failure_reason TEXT,
            impact TEXT,
            repair_action TEXT,
            permission_scope_json TEXT NOT NULL,
            idempotency_key TEXT NOT NULL,
            created_at TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision >= 1),
            UNIQUE (workspace_id, idempotency_key),
            UNIQUE (workspace_id, invocation_id)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_tool_receipts_step
            ON agent_tool_receipts(workspace_id, step_id, created_at);

        CREATE TABLE IF NOT EXISTS agent_decision_requests (
            id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            attempt_id TEXT NOT NULL,
            step_id TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('approval','input','selection','permission','repair','publish_confirmation')),
            title TEXT NOT NULL,
            question TEXT NOT NULL,
            context_summary_json TEXT NOT NULL,
            target_refs_json TEXT NOT NULL,
            impact_summary_json TEXT NOT NULL,
            options_json TEXT NOT NULL,
            default_option_id TEXT,
            status TEXT NOT NULL CHECK (status IN ('open','answered','expired','cancelled')),
            response_json TEXT,
            requested_by TEXT NOT NULL,
            required_authority TEXT NOT NULL,
            blocking INTEGER NOT NULL CHECK (blocking IN (0,1)),
            expires_at TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            revision INTEGER NOT NULL CHECK (revision >= 1)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_decision_requests_run
            ON agent_decision_requests(workspace_id, run_id, status, updated_at DESC);

        CREATE TABLE IF NOT EXISTS agent_run_events (
            event_id TEXT PRIMARY KEY,
            workspace_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            attempt_id TEXT,
            step_id TEXT,
            parent_step_id TEXT,
            sequence INTEGER NOT NULL CHECK (sequence >= 1),
            event_type TEXT NOT NULL,
            schema_version INTEGER NOT NULL CHECK (schema_version >= 1),
            occurred_at TEXT NOT NULL,
            recorded_at TEXT NOT NULL,
            source TEXT NOT NULL,
            actor_json TEXT NOT NULL,
            causation_id TEXT,
            correlation_id TEXT,
            idempotency_key TEXT NOT NULL,
            trace_id TEXT,
            span_id TEXT,
            refs_json TEXT NOT NULL,
            status TEXT,
            visibility TEXT NOT NULL CHECK (visibility IN ('user','workspace','diagnostic')),
            redaction_json TEXT NOT NULL,
            payload_schema TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            producer_version TEXT NOT NULL,
            UNIQUE (workspace_id, run_id, sequence),
            UNIQUE (workspace_id, idempotency_key)
        );
        CREATE INDEX IF NOT EXISTS idx_agent_run_events_run_sequence
            ON agent_run_events(workspace_id, run_id, sequence);
        CREATE INDEX IF NOT EXISTS idx_agent_run_events_trace
            ON agent_run_events(workspace_id, trace_id, occurred_at);
    """),
    (36, """
        ALTER TABLE agent_runs ADD COLUMN current_device_request_id TEXT;
    """),
    (37, ""),
)


def _migrate_task_run_states(conn: sqlite3.Connection) -> None:
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM production_schema_migrations WHERE version=37").fetchone():
            return
        schema = conn.execute("SELECT sql FROM sqlite_master WHERE name='agent_runs' AND type='table'").fetchone()[0]
        indexes = conn.execute("SELECT sql FROM sqlite_master WHERE tbl_name='agent_runs' AND type='index' AND sql IS NOT NULL").fetchall()
        old_states = "'created','planning','running','waiting_user','waiting_resource','interrupted','unknown','succeeded','failed','cancelled'"
        new_states = "'running','needs_confirmation','succeeded','failed','cancelled'"
        old_check = f"CHECK (state IN ({old_states}))"
        if old_check not in schema:
            raise RuntimeError("Unexpected run state constraint")
        columns = ", ".join('"' + row[1].replace('"', '""') + '"' for row in conn.execute("PRAGMA table_info(agent_runs)"))
        schema = schema.replace(old_check, f"CHECK (state IN ({new_states}) OR (task_run_schema=1 AND state IN ({old_states})))")
        first_column = schema.index("(") + 1
        conn.execute("CREATE TABLE agent_runs_v37 (task_run_schema INTEGER NOT NULL DEFAULT 2 CHECK (task_run_schema IN (1,2))," + schema[first_column:])
        conn.execute(f"INSERT INTO agent_runs_v37 (task_run_schema, {columns}) SELECT 1, {columns} FROM agent_runs")
        conn.execute("DROP TABLE agent_runs")
        conn.execute("ALTER TABLE agent_runs_v37 RENAME TO agent_runs")
        for (index_sql,) in indexes:
            conn.execute(index_sql)
        conn.execute("INSERT INTO production_schema_migrations(version) VALUES (37)")


def _migrate_timeline_candidates(conn: sqlite3.Connection) -> None:
    conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("SELECT 1 FROM production_schema_migrations WHERE version=31").fetchone():
            conn.commit()
            return
        # The original uniqueness constraint covers every version in a task.
        # Keep the formal sequence and introduce a separately ordered candidate scope.
        conn.execute("""
            CREATE TABLE timeline_versions_scoped (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                parent_version_id TEXT,
                sequence INTEGER NOT NULL CHECK (sequence >= 1),
                snapshot_json TEXT NOT NULL,
                created_by_operation_id TEXT,
                created_at TEXT NOT NULL,
                candidate_id TEXT
            )
        """)
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='timeline_versions'").fetchone():
            conn.execute("""
                INSERT INTO timeline_versions_scoped
                    (id, workspace_id, task_id, parent_version_id, sequence, snapshot_json,
                     created_by_operation_id, created_at)
                SELECT id, workspace_id, task_id, parent_version_id, sequence, snapshot_json,
                       created_by_operation_id, created_at
                FROM timeline_versions
            """)
            conn.execute("DROP TABLE timeline_versions")
        conn.execute("ALTER TABLE timeline_versions_scoped RENAME TO timeline_versions")
        conn.execute("""
            CREATE UNIQUE INDEX idx_timeline_versions_task
            ON timeline_versions(workspace_id, task_id, sequence) WHERE candidate_id IS NULL
        """)
        conn.execute("""
            CREATE UNIQUE INDEX idx_timeline_versions_candidate
            ON timeline_versions(workspace_id, task_id, candidate_id, sequence) WHERE candidate_id IS NOT NULL
        """)
        conn.execute("""
            CREATE TRIGGER timeline_versions_no_update BEFORE UPDATE ON timeline_versions
            BEGIN
                SELECT RAISE(ABORT, 'timeline_versions are immutable');
            END
        """)
        conn.execute("""
            CREATE TABLE timeline_candidates (
                workspace_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                id TEXT NOT NULL,
                base_version_id TEXT NOT NULL,
                head_version_id TEXT NOT NULL,
                PRIMARY KEY (workspace_id, task_id, id)
            )
        """)
        conn.execute("INSERT INTO production_schema_migrations(version) VALUES (31)")
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


def _migrate_resource_manifest_kinds(conn: sqlite3.Connection) -> None:
    """Expand resource manifests without losing existing usage or licenses.

    SQLite cannot alter a CHECK constraint in place. Rebuild the three related
    tables together so their foreign keys continue to point at the new parent.
    The operation is data-preserving and only changes the allowed resource-kind
    vocabulary for audio, transitions and method Skills.
    """
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='resource_manifests'"
    ).fetchone()
    if exists is None:
        return
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        conn.execute("BEGIN IMMEDIATE")
        for index in (
            "idx_resource_manifests_workspace", "idx_resource_licenses_manifest",
            "idx_resource_usage_task", "idx_resource_usage_artifact",
        ):
            conn.execute(f"DROP INDEX IF EXISTS {index}")
        conn.execute("ALTER TABLE resource_manifest_licenses RENAME TO resource_manifest_licenses_v27")
        conn.execute("ALTER TABLE resource_usage_records RENAME TO resource_usage_records_v27")
        conn.execute("ALTER TABLE resource_manifests RENAME TO resource_manifests_v27")
        conn.executescript("""
            CREATE TABLE resource_manifests (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                resource_id TEXT NOT NULL,
                resource_kind TEXT NOT NULL CHECK (resource_kind IN ('material', 'template', 'font', 'model', 'service', 'audio', 'transition', 'skill')),
                resource_version TEXT NOT NULL,
                state TEXT NOT NULL CHECK (state IN ('candidate', 'catalog_only', 'planned', 'connected')),
                source_revision_json TEXT NOT NULL,
                digest TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(workspace_id, resource_id, resource_version)
            );
            CREATE TABLE resource_manifest_licenses (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                manifest_id TEXT NOT NULL,
                layer TEXT NOT NULL CHECK (layer IN ('asset', 'font', 'model', 'service')),
                identifier TEXT NOT NULL,
                source_ref TEXT NOT NULL,
                terms_ref TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                UNIQUE(workspace_id, manifest_id, layer, identifier),
                FOREIGN KEY(manifest_id) REFERENCES resource_manifests(id)
            );
            CREATE TABLE resource_usage_records (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL,
                manifest_id TEXT NOT NULL,
                resource_version TEXT NOT NULL,
                stage TEXT NOT NULL CHECK (stage IN ('candidate', 'installed', 'imported', 'adopted', 'task_input', 'timeline', 'render', 'output_observation')),
                task_id TEXT,
                timeline_version_id TEXT,
                artifact_ref TEXT,
                observation_ref TEXT,
                actor_ref TEXT,
                metadata_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(workspace_id, manifest_id, resource_version, stage, task_id, timeline_version_id, artifact_ref, observation_ref),
                FOREIGN KEY(manifest_id) REFERENCES resource_manifests(id)
            );
        """)
        conn.execute("""INSERT INTO resource_manifests
            SELECT id, workspace_id, resource_id, resource_kind, resource_version, state,
                   source_revision_json, digest, metadata_json, created_at, updated_at
            FROM resource_manifests_v27""")
        conn.execute("""INSERT INTO resource_manifest_licenses
            SELECT id, workspace_id, manifest_id, layer, identifier, source_ref, terms_ref, metadata_json
            FROM resource_manifest_licenses_v27""")
        conn.execute("""INSERT INTO resource_usage_records
            SELECT id, workspace_id, manifest_id, resource_version, stage, task_id,
                   timeline_version_id, artifact_ref, observation_ref, actor_ref, metadata_json, created_at
            FROM resource_usage_records_v27""")
        conn.executescript("""
            DROP TABLE resource_manifest_licenses_v27;
            DROP TABLE resource_usage_records_v27;
            DROP TABLE resource_manifests_v27;
            CREATE INDEX idx_resource_manifests_workspace
                ON resource_manifests(workspace_id, resource_kind, resource_id, resource_version);
            CREATE INDEX idx_resource_licenses_manifest
                ON resource_manifest_licenses(workspace_id, manifest_id, layer);
            CREATE INDEX idx_resource_usage_task
                ON resource_usage_records(workspace_id, task_id, created_at, id);
            CREATE INDEX idx_resource_usage_artifact
                ON resource_usage_records(workspace_id, artifact_ref, created_at, id);
        """)
        conn.execute("INSERT OR IGNORE INTO production_schema_migrations(version) VALUES (28)")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.execute("PRAGMA foreign_keys=ON")


def _migrate_clip_reference_migration_status(conn: sqlite3.Connection) -> None:
    """Persist an explicit, fail-closed status for historical clip mappings."""
    table = "material_clip_reference_migrations"
    exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if exists is None:
            conn.executescript("""
                CREATE TABLE material_clip_reference_migrations (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    asset_id TEXT NOT NULL,
                    old_segment_id TEXT NOT NULL,
                    old_segment_version INTEGER NOT NULL,
                    new_segment_id TEXT,
                    new_segment_version INTEGER,
                    relation TEXT NOT NULL CHECK (relation IN ('preserved', 'split', 'merge', 'resegmented', 'unresolved')),
                    status TEXT NOT NULL CHECK (status IN ('current', 'migrated', 'needs_review')),
                    explanation TEXT NOT NULL,
                    source_revision_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE INDEX idx_material_clip_reference_migrations_asset
                    ON material_clip_reference_migrations(workspace_id, asset_id, old_segment_id, created_at DESC);
            """)
        else:
            columns = {
                str(row[1])
                for row in conn.execute(f"PRAGMA table_info({table})")
            }
            if "status" not in columns:
                conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN status TEXT NOT NULL DEFAULT 'needs_review'"
                )
            conn.execute(
                f"UPDATE {table} SET status = CASE relation "
                "WHEN 'preserved' THEN 'current' "
                "WHEN 'resegmented' THEN 'migrated' "
                "ELSE 'needs_review' END"
            )
        conn.execute("INSERT OR IGNORE INTO production_schema_migrations(version) VALUES (29)")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# 「内容可见性」地基（父条目 WIL-110 R05，子 issue WIL-112 第①段）。
# 与 version 13 同一原因：这三张表都在迁移链之外创建（knowledge_items 由
# SourceRepository._init_database，creation_plans / video_templates 由
# production_schema.initialize_production_schema），迁移链本身也会被独立应用到裸库
# （见 test_device_runtime）。SQLite 没有 ADD COLUMN IF NOT EXISTS，静态 SQL
# 也无法 PRAGMA 守卫，所以这里不放静态 ALTER，改由下列 PRAGMA 守卫的 ensure
# 在各自 Repository 打开时幂等执行：表不存在就跳过（裸库安全），列已存在就
# 不重复加（重开安全）。
#
# 存量行回填 shared（不改动已有数据的语义）；表结构的 DEFAULT 是 private，
# 两者是不同的事，迁移回填不会把新建行的默认改回 shared。
CONTENT_VISIBILITY_TABLES = (
    "knowledge_items",
    "creation_plans",
    "video_templates",
    "creation_tasks",
    "material_assets",
)
CONTENT_VISIBILITY_LEGACY = "shared"
CONTENT_VISIBILITY_DEFAULT = "private"


def ensure_content_visibility_columns(conn: sqlite3.Connection) -> None:
    """给三张内容表补 visibility 列，幂等、可重复执行、裸库安全。

    - 表不存在：跳过（迁移链可在缺少这些表的裸库上独立运行）。
    - 列已存在：不重复 ALTER（SQLite 无 ADD COLUMN IF NOT EXISTS）。
    - 存量行：NULL 回填为 shared，保持「已有内容语义不变」。
    - 新建行：依赖建表 DDL 的 DEFAULT 'private'，本函数不改默认值。
    """
    for table in CONTENT_VISIBILITY_TABLES:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if exists is None:
            continue
        columns = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if "visibility" not in columns:
            # 关键：不带 DEFAULT 加列。SQLite 在 ADD COLUMN 带 DEFAULT 时会用该
            # 默认值回填所有存量行，那样老行会直接变成 private，与「存量行保持
            # shared」相反。所以先加一个无默认值的可空列，让老行保持 NULL，
            # 下面再把 NULL 显式回填为 shared。
            #
            # 新建行的 private 由两处承担：建表 DDL 的 DEFAULT 'private'
            # （fresh 库）与仓储层 INSERT 的显式赋值（升级库）。
            conn.execute(f"ALTER TABLE {table} ADD COLUMN visibility TEXT")
        # 存量行回填 shared：只动 NULL 的，不覆盖已显式写过的值。
        conn.execute(
            f"UPDATE {table} SET visibility = ? WHERE visibility IS NULL",
            (CONTENT_VISIBILITY_LEGACY,),
        )


def rollback_content_visibility_columns(conn: sqlite3.Connection) -> list[str]:
    """回滚路径：删掉三张表上由本迁移新增的 visibility 列。

    SQLite 3.35+ 支持 DROP COLUMN；更老的版本自动回退到「重建表」路线。
    正常路径不应调用它——列是 CREATE TABLE 的一部分，删列会让依赖它的写入路径
    立刻失败。提供它是为了满足「可逆迁移」：迁移确实可以被撤销。
    """
    removed: list[str] = []
    for table in CONTENT_VISIBILITY_TABLES:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if exists is None:
            continue
        columns = {str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")}
        if "visibility" not in columns:
            continue
        try:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN visibility")
        except sqlite3.OperationalError:
            # 老版本 SQLite：把不含 visibility 的定义重建回去。
            _rebuild_table_without_visibility(conn, table)
        removed.append(table)
    conn.commit()
    return removed


def _rebuild_table_without_visibility(conn: sqlite3.Connection, table: str) -> None:
    """老版本 SQLite 的回滚兜底：按当前列定义重建表并去掉 visibility。"""
    columns = [str(row["name"]) for row in conn.execute(f"PRAGMA table_info({table})")]
    keep = [name for name in columns if name != "visibility"]
    joined = ", ".join(keep)
    conn.execute(f"ALTER TABLE {table} RENAME TO {table}_visibility_rollback")
    conn.execute(f"CREATE TABLE {table} ({joined})")
    conn.execute(f"INSERT INTO {table} ({joined}) SELECT {joined} FROM {table}_visibility_rollback")
    conn.execute(f"DROP TABLE {table}_visibility_rollback")


def apply_production_migrations(conn: sqlite3.Connection) -> None:
    """Apply this repository's schema changes to the existing shared database."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS production_schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    applied = {
        int(row[0])
        for row in conn.execute(
            "SELECT version FROM production_schema_migrations ORDER BY version"
        )
    }
    unknown = [version for version in applied if version > PRODUCTION_SCHEMA_VERSION]
    if unknown:
        raise RuntimeError(
            f"production schema version {max(unknown)} is newer than supported "
            f"version {PRODUCTION_SCHEMA_VERSION}"
        )
    conn.commit()
    for version, sql in _MIGRATIONS:
        if version in applied:
            continue
        if version == 23:
            from app.creation.script_windows import migrate_library_sections
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""CREATE TABLE IF NOT EXISTS script_library_entries (
                    id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, source_task_id TEXT NOT NULL,
                    name TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL)""")
                migrate_library_sections(conn)
                conn.execute("INSERT INTO production_schema_migrations(version) VALUES (23)")
            continue
        if version == 22:
            from app.creation.script_windows import migrate_script_sections
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""CREATE TABLE IF NOT EXISTS creation_task_scripts (
                    id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    run_id TEXT NOT NULL, payload TEXT NOT NULL, updated_at TEXT NOT NULL)""")
                migrate_script_sections(conn)
                conn.execute("INSERT INTO production_schema_migrations(version) VALUES (?)", (version,))
            continue
        if version == 28:
            _migrate_resource_manifest_kinds(conn)
            continue
        if version == 29:
            _migrate_clip_reference_migration_status(conn)
            continue
        if version == 31:
            _migrate_timeline_candidates(conn)
            continue
        if version == 37:
            _migrate_task_run_states(conn)
            continue
        # Older assembled databases can have migration markers for 1..14 but
        # lack the narration table originally created by migration 4. Restore
        # that real prerequisite before v15 transforms it; never stamp a missing
        # migration version to make the chain appear complete.
        if version == 15 and conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='narration_segments'"
        ).fetchone() is None:
            narration_schema = next(
                migration_sql for migration_version, migration_sql in _MIGRATIONS
                if migration_version == 4
            )
            try:
                conn.executescript("BEGIN IMMEDIATE;\n" + narration_schema + "\nCOMMIT;")
            except sqlite3.Error:
                conn.rollback()
                raise
        try:
            conn.executescript(
                "BEGIN IMMEDIATE;\n"
                + sql
                + "\nINSERT OR IGNORE INTO production_schema_migrations (version) "
                + f"VALUES ({version});\nCOMMIT;"
            )
        except sqlite3.Error:
            conn.rollback()
            raise
    # Intake is created by production_schema.initialize_production_schema, outside this migration chain.
    # A standalone database may record version 14 before that table exists.
    # Ensure the columns on each repository open, including that later creation.
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='material_ingestion_files'"
    ).fetchone() is not None:
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(material_ingestion_files)")}
        with conn:
            for name in ("confirmed_revision", "confirmation_source", "copy_confirmed_at"):
                if name not in columns:
                    conn.execute(f"ALTER TABLE material_ingestion_files ADD COLUMN {name} TEXT")
