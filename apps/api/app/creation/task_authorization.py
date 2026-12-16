"""Task-scoped authority; network observation never runs in a process watchdog."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
import json
import logging
import threading
from uuid import uuid4

from app.creation.contracts import TaskAuthorization, TaskAuthorizationConflict
from app.materials.contracts import MediaAuthorityError
from app.source_policy import knowledge_item_readable


logger = logging.getLogger(__name__)
TASK_AUTHORIZATION_LIFETIME = timedelta(hours=24)
AUTHORIZATION_OBSERVATION_INTERVAL = timedelta(minutes=1)
TASK_OPERATIONS = ("narration", "person_render", "montage_plan", "render", "narration_edit", "person_edit", "cover", "task_media", "quality_check", "task_goal")


class TaskAuthorizationDenied(PermissionError):
    """This task's original identity or concrete source scope cannot be used."""


class TaskAuthorizationUseCase:
    def __init__(self, repository, verify_identity, *, clock=lambda: datetime.now(timezone.utc)):
        self.repository, self.verify_identity, self.clock = repository, verify_identity, clock
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self.last_error = None

    @staticmethod
    def identity(actor):
        return {"workspace_id": actor.workspace_id, **actor.identity_payload()}

    def _requirements(self, workspace_id, task_id, *, connection=None):
        task = self.repository.task_records.get_creation_task(workspace_id, task_id, connection=connection)
        with (self.repository._connect() if connection is None else nullcontext(connection)) as conn:
            row = conn.execute("SELECT payload FROM creation_plans WHERE workspace_id=? AND id=?", (workspace_id,task.plan_id)).fetchone()
            plan = json.loads(row["payload"])
            montage = conn.execute("SELECT payload FROM creation_task_montage_plans WHERE workspace_id=? AND task_id=?", (workspace_id,task_id)).fetchone()
            montage = json.loads(montage["payload"]) if montage is not None else {}
            selected_assets = set(plan.get("selected_material_asset_ids", []))
            if selected_assets:
                assets = conn.execute(
                    "SELECT id,visibility,json_extract(payload,'$.owner_user_id') AS owner_user_id "
                    "FROM material_assets WHERE workspace_id=? AND id IN (SELECT value FROM json_each(?))",
                    (workspace_id, json.dumps(sorted(selected_assets))),
                )
                readable = {row["id"] for row in assets if knowledge_item_readable(user_id=task.owner_user_id,
                    local_diagnostic=False, visibility=row["visibility"], owner_user_id=row["owner_user_id"])}
                if readable != selected_assets:
                    raise TaskAuthorizationDenied("作品选定的素材已不可读取，请核对选材范围")
        clip_assets = {clip["asset_id"] for clip in montage.get("clips", [])
                       if clip.get("asset_id") and not clip.get("person_render_id")}
        if selected_assets and not clip_assets <= selected_assets:
            raise TaskAuthorizationDenied("当前镜头超出本作品选定的素材范围")
        matched_assets = {item["asset_ref"].removeprefix("asset:") for item in plan.get("material_matches", [])}
        result = {"assets": selected_assets or matched_assets | clip_assets,
                  "voices": set(), "persons": set(), "references": set()}
        for key, kind in (("selected_voice", "voices"), ("selected_person", "persons")):
            ref = plan.get(key)
            if ref:
                result[kind].add(f"{ref['profile_id']}:{ref['version']}")
        def references(value):
            if isinstance(value, dict):
                for child in value.values():
                    references(child)
            elif isinstance(value, list):
                for child in value:
                    references(child)
            elif isinstance(value, str) and value.startswith(("workspace://", "artifact://", "narration://", "person-render://", "artifacts/")):
                result["references"].add(value)
        references({key:value for key,value in montage.items() if key not in {'output_path','subtitle_path'}})
        return task, {key: sorted(values) for key, values in result.items()}

    def _scope(self, identity, task_id):
        workspace_id = identity["workspace_id"]
        task, required = self._requirements(workspace_id, task_id)
        reader = identity.get("user_id") or identity["member_id"]
        if task.owner_user_id is not None and task.owner_user_id != reader:
            raise TaskAuthorizationDenied("任务授权只能绑定原任务所有者")
        if task.owner_user_id is None and (identity.get("device_id") or workspace_id != "local"):
            raise TaskAuthorizationDenied("原任务缺少可信所有者，不能签发任务授权")
        assets = self.repository.list_assets(workspace_id, viewer_user_id=reader, local_diagnostic=False)
        allowed_assets = {asset.id for asset in assets}
        if not set(required["assets"]) <= allowed_assets:
            raise TaskAuthorizationDenied("目标素材不在原成员有权使用的范围内")
        scope = self.repository.task_authorization_records.task_authorization_material_scope(workspace_id, task_id)
        # A concrete approved selection is a boundary, not a suggestion to expand.
        if required["assets"]:
            allowed_assets = set(required["assets"])
        elif scope is not None and scope.get("kind") != "workspace_library":
            raise TaskAuthorizationDenied("原目标的限定素材尚未确认，不能授权整个素材库")
        required["assets"] = sorted(allowed_assets)
        try:
            required["references"] = sorted({self.repository.workspace_media_reference_for_asset(workspace_id, asset_id)
                                              for asset_id in allowed_assets})
        except (KeyError, MediaAuthorityError) as exc:
            raise TaskAuthorizationDenied(f"原任务素材引用不可用：{exc}") from exc
        plan = self.repository.plan_records.get_creation_plan(workspace_id, task.plan_id)
        if plan.selected_voice is not None:
            try:
                self.repository.creation_plan_voice_reference(workspace_id, plan.selected_voice.profile_id,
                    plan.selected_voice.version, viewer_user_id=reader, local_diagnostic=False)
            except json.JSONDecodeError:
                raise  # Corrupt persisted data is not a resource permission refusal.
            except (KeyError, ValueError, PermissionError) as exc:
                raise TaskAuthorizationDenied(f"原任务声音参考不可用：{exc}") from exc
        if plan.selected_person is not None:
            try:
                self.repository.creation_plan_person_reference(workspace_id, plan.selected_person.profile_id,
                    plan.selected_person.version, viewer_user_id=reader, local_diagnostic=False)
            except json.JSONDecodeError:
                raise
            except (KeyError, ValueError, PermissionError) as exc:
                raise TaskAuthorizationDenied(f"原任务人物参考不可用：{exc}") from exc
        return required

    def _derived_reference(self, conn, authorization, task, reference, seen, *, live_render_inputs=False):
        """Only persisted outputs of this original task inherit its authority."""
        if not isinstance(reference, str):
            return False
        if reference.startswith("asset:"):
            asset_id = reference.removeprefix("asset:")
            if asset_id not in authorization.resource_scope.get("assets", []):
                return False
            return not live_render_inputs or self._render_material_readable(conn, authorization, asset_id)
        if reference in authorization.resource_scope.get("references", []):
            if not live_render_inputs or not reference.startswith("workspace://"):
                return True
            try:
                path = self.repository.resolve_workspace_media_reference(authorization.workspace_id, reference, connection=conn)
            except MediaAuthorityError:
                return False
            material = conn.execute("SELECT id FROM material_assets WHERE workspace_id=? AND file_path=?",
                (authorization.workspace_id, str(path))).fetchone()
            # Approved workspace references can also be generated resources outside the library.
            return material is None or self._render_material_readable(conn, authorization, material["id"])
        if reference in seen:
            return False
        seen.add(reference)
        ws, task_id = authorization.workspace_id, authorization.task_id
        if reference.startswith("narration://artifact/"):
            row = conn.execute("SELECT payload FROM narration_artifacts WHERE workspace_id=? AND cache_key=?",
                               (ws, reference.removeprefix("narration://artifact/"))).fetchone()
            if row is not None:
                value = json.loads(row[0])
                return (value.get("task_id") == task_id and value.get("script_id") == task.confirmed_script_id
                    and (value.get("source_kind") == "recorded" and self._derived_reference(conn, authorization, task,
                         value.get("source_artifact_ref"), seen, live_render_inputs=live_render_inputs)
                         or value.get("voice_profile_id") in {item.split(":", 1)[0] for item in authorization.resource_scope.get("voices", [])}))
        if reference.startswith("person-render://"):
            row = conn.execute("SELECT p.person_profile_id,p.person_version,p.voice_profile_id,p.voice_version "
                "FROM person_renders p JOIN narration_segments n ON n.id=p.narration_segment_id AND n.workspace_id=p.workspace_id "
                "WHERE p.workspace_id=? AND p.task_id=? AND p.id=? AND n.task_id=? AND n.script_id=?",
                (ws,task_id,reference.removeprefix("person-render://"),task_id,task.confirmed_script_id)).fetchone()
            return row is not None and f"{row[0]}:{row[1]}" in authorization.resource_scope.get("persons", []) and f"{row[2]}:{row[3]}" in authorization.resource_scope.get("voices", [])
        segment = conn.execute("SELECT voice_profile_id,voice_version,source_kind,source_artifact_ref "
            "FROM narration_segments WHERE workspace_id=? AND task_id=? AND script_id=? AND audio_reference=?",
            (ws,task_id,task.confirmed_script_id,reference)).fetchone()
        if segment is not None:
            return (segment[2] == "generated" and f"{segment[0]}:{segment[1]}" in authorization.resource_scope.get("voices", [])
                or segment[2] == "recorded" and self._derived_reference(conn, authorization, task,
                    segment[3], seen, live_render_inputs=live_render_inputs))
        row = conn.execute("SELECT a.input_refs_json,a.kind,a.producer_job_id,j.kind AS producer_kind,"
            "j.status AS producer_status,j.input_digest,j.output_refs_json FROM artifact_records a JOIN job_runs j "
            "ON j.workspace_id=a.workspace_id AND j.id=a.producer_job_id "
            "WHERE a.workspace_id=? AND a.task_id=? AND j.task_id=? AND a.logical_ref=?",
            (ws,task_id,task_id,reference)).fetchone()
        if row is None:
            return False
        inputs = json.loads(row['input_refs_json'])
        plans = [ref for ref in inputs if isinstance(ref, str) and ref.startswith('montage-plan://')]
        if plans and not self._owns_render_plan_input(conn, authorization, task, reference, row, inputs, plans):
            return False
        return all(self._derived_reference(conn, authorization, task, ref, seen.copy(),
                   live_render_inputs=live_render_inputs or bool(plans)) for ref in inputs if ref not in plans)

    def _render_material_readable(self, conn, authorization, asset_id):
        if asset_id not in authorization.resource_scope.get("assets", []):
            return False
        try:
            asset = self.repository.get_asset(authorization.workspace_id, asset_id, connection=conn)
        except KeyError:
            return False
        reader = authorization.identity.get("user_id") or authorization.identity["member_id"]
        return knowledge_item_readable(user_id=reader, local_diagnostic=False,
            visibility=asset.visibility, owner_user_id=asset.owner_user_id)

    def _owns_render_plan_input(self, conn, authorization, task, reference, artifact, inputs, plans):
        """Validate the plan metadata edge of a published render, separately from media inputs."""
        field = {'rendered_video': 'output_path', 'subtitle_track': 'subtitle_path'}.get(artifact['kind'])
        if (field is None or artifact['producer_kind'] != 'creation_task_montage_render'
                or artifact['producer_status'] != 'succeeded' or not task.current_timeline_version_id
                or len(inputs) <= len(plans)
                or not task.montage_plan_id or plans != [f'montage-plan://{task.id}/{task.montage_plan_id}']):
            return False
        try:
            version = self.repository.timeline_records.get_timeline_version(task.workspace_id,
                task.current_timeline_version_id, connection=conn)
            snapshot = version.snapshot
            montage = snapshot['montage']
            transform = self.repository.lineage_records.get_transform_run(task.workspace_id,
                snapshot['transform_run_id'], connection=conn)
        except KeyError:
            return False
        outputs = json.loads(artifact['output_refs_json'])
        if (version.task_id != task.id or not version.parent_version_id
                or snapshot.get('render_input_timeline_version_id') != version.parent_version_id
                or snapshot.get('render_input_digest') != artifact['input_digest']
                or (montage.get('workspace_id'), montage.get('task_id'), montage.get('id'), montage.get('status'), montage.get(field))
                    != (task.workspace_id, task.id, task.montage_plan_id, 'rendered', reference)
                or reference not in outputs or outputs != snapshot.get('output_refs')
                or (transform.task_id, transform.job_id, transform.transform_type, transform.status, transform.input_digest)
                    != (task.id, artifact['producer_job_id'], 'montage_render', 'succeeded', artifact['input_digest'])
                or transform.input_refs != inputs or transform.output_refs != outputs):
            return False
        try:
            base = self.repository.timeline_records.get_timeline_version(task.workspace_id,
                version.parent_version_id, connection=conn)
            from app.creation.render_stage_use_case import render_input_refs
            from app.montage import creation_task_montage_plan_from_payload
            input_plan = creation_task_montage_plan_from_payload(base.snapshot['montage'])
        except (KeyError, ValueError):
            return False
        if ((base.task_id, input_plan.workspace_id, input_plan.task_id, input_plan.id)
                != (task.id, task.workspace_id, task.id, task.montage_plan_id)
                or render_input_refs(task, input_plan) != inputs):
            return False
        # A clip explicitly bound to a granted library asset must still point to that asset.
        scoped_assets = set(authorization.resource_scope.get("assets", []))
        for asset_id, source_ref in {(clip.asset_id, clip.source_path) for clip in input_plan.clips
                if clip.asset_id in scoped_assets and clip.source_path.startswith("workspace://")}:
            try:
                expected = self.repository.workspace_media_reference_for_asset(task.workspace_id, asset_id, connection=conn)
            except (KeyError, MediaAuthorityError):
                return False
            if source_ref != expected or not self._render_material_readable(conn, authorization, asset_id):
                return False
        return conn.execute('SELECT 1 FROM creation_task_montage_plans WHERE workspace_id=? AND task_id=? AND id=?',
            (task.workspace_id, task.id, task.montage_plan_id)).fetchone() is not None

    def ensure(self, task, actor, *, interactive=False):
        identity = self.identity(actor)
        current = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id)
        goal = self.repository.task_authorization_records.task_authorization_goal_revision(task.workspace_id, task.id)
        if current is not None:
            if current.identity != identity:
                raise TaskAuthorizationDenied("任务授权不能切换原设备或账号")
            if current.revoked_at is not None:
                raise TaskAuthorizationDenied("原任务授权已明确撤销")
            if current.goal_revision == goal and self.status(task.workspace_id, task.id, identity=identity) == "valid":
                # A workspace-library goal can receive newly confirmed material
                # after the interactive task grant was issued. Refresh that
                # finite scope before execution starts, while the task still
                # has no adopted montage or open execution job. Once production
                # has begun, the original scope remains immutable.
                if self._can_refresh_material_scope(task):
                    refreshed_scope = self._scope(identity, task.id)
                    if refreshed_scope != current.resource_scope:
                        try:
                            return self.repository.task_authorization_records.save_task_authorization(
                                replace(current, resource_scope=refreshed_scope,
                                    revision=current.revision + 1, last_checked_at=self.clock(),
                                    last_verdict="ready"),
                                expected_revision=current.revision,
                            )
                        except TaskAuthorizationConflict:
                            return self.repository.task_authorization_records.get_task_authorization(
                                task.workspace_id, task.id)
                return current
            if not interactive:
                self._wake.set()
                return current
        verdict = self.verify_identity(identity)  # Before any writer transaction.
        now = self.clock()
        scope = current.resource_scope if current else {}
        refusal = None
        if verdict == "ready":
            try:
                scope = self._scope(identity, task.id)
            except TaskAuthorizationDenied as exc:
                refusal = exc
                verdict = f"scope_refused: {exc}"
        authorization = TaskAuthorization(current.id if current else f"task_authorization_{uuid4().hex}",
            task.workspace_id, task.id, identity, goal if verdict == "ready" else (current.goal_revision if current else goal),
            TASK_OPERATIONS, scope,
            current.issued_at if current and current.issued_at else now if verdict == "ready" else None,
            now if verdict == "ready" else current.verified_at if current else None,
            now + TASK_AUTHORIZATION_LIFETIME if verdict == "ready" else current.expires_at if current else None,
            (current.revision + 1) if current else 1,
            now if verdict == "unauthorized" else None, now, str(verdict))
        try:
            result = self.repository.task_authorization_records.save_task_authorization(authorization, expected_revision=current.revision if current else None)
        except TaskAuthorizationConflict:
            result = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id)
        self._wake.set()
        if refusal is not None:
            raise refusal
        return result

    def _can_refresh_material_scope(self, task) -> bool:
        """Allow workspace-library scope refresh only before production starts."""
        material_scope = self.repository.task_authorization_records.task_authorization_material_scope(
            task.workspace_id, task.id)
        if material_scope is not None and material_scope.get("kind") != "workspace_library":
            return False
        if (getattr(task, "stage_status", None) != "not_started"
                or getattr(task, "montage_plan_id", None) is not None
                or getattr(task, "current_timeline_version_id", None) is not None):
            return False
        with self.repository._connect() as connection:
            return not self.repository.job_records.has_open_task_job(connection, task.workspace_id, task.id)

    def prepare_voice_selection(self, task, actor, voice_profile_id, voice_version):
        """Verify one fixed replacement before the caller opens its writer transaction."""
        identity = self.identity(actor)
        current = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id)
        if self.status(task.workspace_id, task.id, identity=identity, operation='narration') != 'valid':
            raise TaskAuthorizationDenied('原任务授权无效，不能扩大声音范围')
        if self.verify_identity(identity) != 'ready':
            raise TaskAuthorizationDenied('本次设备或账号权限尚未核实，声音选择未提交')
        plan = self.repository.plan_records.get_creation_plan(task.workspace_id, task.plan_id)
        previous_voice = f'{plan.selected_voice.profile_id}:{plan.selected_voice.version}' if plan.selected_voice else None
        with self.repository._connect() as conn:
            candidate_current = self.repository.profile_records.capture_local_check(conn, task.workspace_id,
                [('voice', voice_profile_id, voice_version)])
        candidate = self.repository.creation_plan_voice_reference(task.workspace_id, voice_profile_id,
            voice_version, viewer_user_id=identity.get('user_id') or identity['member_id'], local_diagnostic=False)

        def commit(connection, selected_voice):
            latest = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id, connection=connection)
            if latest != current:
                raise TaskAuthorizationConflict('声音核验期间原任务授权已变化，选择未提交')
            if (self.clock() >= current.expires_at
                    or self.repository.task_authorization_records.task_authorization_goal_revision(task.workspace_id, task.id, connection=connection) != current.goal_revision
                    or selected_voice != candidate or candidate_current(connection) != 'ready'):
                raise TaskAuthorizationDenied('原目标、有效期或候选声音权限已变化，选择未提交')
            voices = set(current.resource_scope.get('voices', []))
            if previous_voice is not None:
                voices.discard(previous_voice)
            voices.add(f'{candidate.profile_id}:{candidate.version}')
            updated = replace(current, revision=current.revision + 1,
                resource_scope={**current.resource_scope, 'voices': sorted(voices)},
                last_checked_at=self.clock(), last_verdict='ready')
            self.repository.task_authorization_records.save_task_authorization(updated, expected_revision=current.revision, connection=connection)
            if self.status(task.workspace_id, task.id, identity=identity, operation='narration', connection=connection) != 'valid':
                raise TaskAuthorizationDenied('声音选择后的原任务授权不可用，未提交')

        return commit

    def prepare_recipe_selection(self, task, actor, definition_ref, *, source, request_inputs, recipe_current):
        """Bind only an interactively selected recipe definition to this task."""
        identity = self.identity(actor)
        current = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id)
        if self.status(task.workspace_id, task.id, identity=identity, operation='task_media') != 'valid':
            raise TaskAuthorizationDenied('原任务授权无效，不能选择配方来源')
        if (source['workspace_id'], source['task_id'], source['member_id'], source['actor_identity'],
                source['request_id'], source['expected_timeline_version_id'], source['expected_timeline_sequence']) != (
                task.workspace_id, task.id, actor.user_id or actor.member_id, actor.identity_payload(),
                request_inputs['request_id'], request_inputs['expected_timeline_version_id'], request_inputs['expected_timeline_sequence']):
            raise TaskAuthorizationDenied('配方选择与原任务请求或操作者不一致')
        if self.verify_identity(identity) != 'ready':
            raise TaskAuthorizationDenied('本次设备或账号权限尚未核实，配方选择未提交')

        def request_current(connection):
            target = self.repository.task_records.get_creation_task(task.workspace_id, task.id, connection=connection)
            version = (self.repository.timeline_records.get_timeline_version(task.workspace_id,
                target.current_timeline_version_id, connection=connection) if target.current_timeline_version_id else None)
            if (target.current_timeline_version_id, version.sequence if version else 0) != (
                    source['expected_timeline_version_id'], source['expected_timeline_sequence']):
                raise TaskAuthorizationConflict('配方选择的原目标版本已变化')
            rows = connection.execute("SELECT id,payload_json FROM task_events WHERE workspace_id=? AND task_id=? "
                "AND event_type='edit_request_claimed' AND json_extract(payload_json,'$.member_id')=? "
                "AND json_extract(payload_json,'$.request_id')=? AND json_extract(payload_json,'$.phase')='script'",
                (task.workspace_id, task.id, source['member_id'], source['request_id'])).fetchall()
            if len(rows) != 1 or json.loads(rows[0]['payload_json'])['inputs'] != request_inputs:
                raise TaskAuthorizationDenied('配方选择没有匹配的原请求输入')
            return tuple(rows[0])

        with self.repository._connect() as connection:
            request = request_current(connection)

        def commit(connection):
            latest = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id, connection=connection)
            if latest != current:
                raise TaskAuthorizationConflict('配方核验期间原任务授权已变化')
            if (request_current(connection) != request or recipe_current(connection) is not True
                    or self.status(task.workspace_id, task.id, identity=identity,
                        operation='task_media', connection=connection) != 'valid'):
                raise TaskAuthorizationDenied('原请求、目标、成员或配方来源已变化，选择未提交')
            references = set(current.resource_scope.get('references', []))
            if definition_ref not in references:
                references.add(definition_ref)
                self.repository.task_authorization_records.save_task_authorization(replace(current,
                    resource_scope={**current.resource_scope, 'references': sorted(references)},
                    revision=current.revision + 1, last_checked_at=self.clock(), last_verdict='ready'),
                    expected_revision=current.revision, connection=connection)

        return commit

    def prepare_material_edit(self, task, editor_identity, asset_ids):
        """Prepare only newly used fixed materials; ordinary editing does not issue a task grant."""
        current = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id)
        reader = editor_identity.get('user_id') or editor_identity['member_id']
        status = self.status(task.workspace_id, task.id, operation='render')
        additions = set(asset_ids) - set(current.resource_scope.get('assets', [])) if current else set(asset_ids)
        reason = None
        if current is None or status != 'valid':
            reason = 'task_authorization_' + status
        elif additions and reader != (current.identity.get('user_id') or current.identity['member_id']):
            reason = 'original_execution_identity_differs'
        elif additions and self.verify_identity(current.identity) != 'ready':
            reason = 'original_execution_identity_unverified'

        def material_facts(connection):
            return [tuple(row) for row in connection.execute('SELECT id,updated_at,visibility,payload FROM material_assets '
                'WHERE workspace_id=? AND id IN (SELECT value FROM json_each(?)) ORDER BY id',
                (task.workspace_id, json.dumps(sorted(additions))))]

        references = []
        with self.repository._connect() as conn:
            facts = material_facts(conn)
        if len(facts) != len(additions):
            raise TaskAuthorizationDenied('本次替换素材已不存在')
        for asset_id in sorted(additions):
            asset = self.repository.get_asset(task.workspace_id, asset_id)
            if not knowledge_item_readable(user_id=reader, local_diagnostic=editor_identity.get('local_diagnostic', False),
                    visibility=asset.visibility, owner_user_id=asset.owner_user_id):
                raise TaskAuthorizationDenied('当前编辑成员无权使用替换素材')
            references.append(self.repository.workspace_media_reference_for_asset(task.workspace_id, asset_id))

        def commit(connection):
            if material_facts(connection) != facts:
                raise TaskAuthorizationConflict('替换素材的权限或版本在提交前已变化')
            if reason is not None:
                return {'status': 'not_ready', 'reason_code': reason, 'device_admission': 'not_checked'}
            if additions:
                latest = self.repository.task_authorization_records.get_task_authorization(task.workspace_id, task.id, connection=connection)
                if latest != current:
                    raise TaskAuthorizationConflict('素材核验期间原任务授权已变化')
                if (self.clock() >= current.expires_at
                        or self.repository.task_authorization_records.task_authorization_goal_revision(task.workspace_id, task.id, connection=connection) != current.goal_revision):
                    raise TaskAuthorizationDenied('原任务授权已到期或目标变化，素材选择未提交')
                scope = {**current.resource_scope,
                    'assets': sorted(set(current.resource_scope.get('assets', [])) | additions),
                    'references': sorted(set(current.resource_scope.get('references', [])) | set(references))}
                self.repository.task_authorization_records.save_task_authorization(replace(current, resource_scope=scope,
                    revision=current.revision+1,last_checked_at=self.clock(),last_verdict='ready'),
                    expected_revision=current.revision,connection=connection)
            verdict = self.status(task.workspace_id, task.id, operation='render', connection=connection)
            return {'status': 'authorization_ready' if verdict == 'valid' else 'not_ready',
                'reason_code': None if verdict == 'valid' else 'task_authorization_' + verdict,
                'device_admission': 'not_checked'}
        return commit

    def status(self, workspace_id, task_id, *, identity=None, operation=None, connection=None, check_scope=True):
        authorization = self.repository.task_authorization_records.get_task_authorization(workspace_id, task_id, connection=connection, metadata_only=not check_scope)
        if authorization is None:
            return "unverified"
        if identity is not None and authorization.identity != identity:
            return "outside_scope"
        if authorization.revoked_at is not None:
            return "revoked"
        # Local roster membership is a live local fact. The durable task grant
        # must not keep a removed member active until the background refresh.
        # Account identities keep their existing remote-observation lifecycle.
        if workspace_id == 'local' and authorization.identity.get('device_id') is None:
            with (self.repository._connect() if connection is None else nullcontext(connection)) as conn:
                member = conn.execute('SELECT 1 FROM local_members WHERE member_id=?',
                    (authorization.identity['member_id'],)).fetchone()
            if member is None:
                return 'revoked'
        if authorization.expires_at is None:
            return "unverified"
        if self.clock() >= authorization.expires_at:
            return "expired"
        if self.repository.task_authorization_records.task_authorization_goal_revision(workspace_id, task_id, connection=connection) != authorization.goal_revision:
            return "outside_scope"
        if operation is not None and operation not in authorization.allowed_operations:
            return "outside_scope"
        task = self.repository.task_records.get_creation_task(workspace_id, task_id, connection=connection)
        reader = authorization.identity.get("user_id") or authorization.identity["member_id"]
        if (task.owner_user_id is not None and task.owner_user_id != reader
                or task.owner_user_id is None and (workspace_id != "local" or authorization.identity.get("device_id"))):
            return "outside_scope"
        if not check_scope:
            return "valid"
        try:
            task, required = self._requirements(workspace_id, task_id, connection=connection)
        except TaskAuthorizationDenied:
            return "outside_scope"
        if any(not set(values) <= set(authorization.resource_scope.get(key, []))
               for key, values in required.items() if key != "references"):
            return "outside_scope"
        with (self.repository._connect() if connection is None else nullcontext(connection)) as conn:
            if any(not self._derived_reference(conn, authorization, task, ref, set()) for ref in required["references"]):
                return "outside_scope"
        return "valid"

    def material_asset_ids(self, workspace_id, task_id, *, connection=None):
        with self.repository.execution_inputs.creation_execution_read(connection) as conn:
            if self.status(workspace_id, task_id, operation="montage_plan", connection=conn) != "valid":
                raise PermissionError("原任务的选材授权未就绪")
            authorization = self.repository.task_authorization_records.get_task_authorization(workspace_id, task_id, connection=conn)
            return frozenset(authorization.resource_scope["assets"])

    @staticmethod
    def business_context_id(goal):
        import hashlib
        value = [goal["task_id"],goal["original_turn_id"],goal.get("revision",0),goal.get("source_input_id")]
        return "event_task_business_"+hashlib.sha256(json.dumps(value,sort_keys=True).encode()).hexdigest()

    def bind_business_context(self, task, actor, goal, *, memory, references=None, write_guard=None):
        """Called at actual interactive adoption; never reconstruct private scope on restart."""
        from app.creation.contracts import TaskEvent
        authorization = self.ensure(task,actor,interactive=True)
        if self.status(task.workspace_id,task.id,identity=self.identity(actor)) != "valid":
            raise TaskAuthorizationDenied("原目标授权尚未核实，未封存后台读取范围")
        plan = self.repository.plan_records.get_creation_plan(task.workspace_id,task.plan_id)
        source_revisions=self.repository.task_authorization_records.task_source_revisions(task.workspace_id,
            [item.id for item in plan.knowledge_references],[item.id for item in plan.source_references])
        payload = {"authorization_id":authorization.id,"identity":authorization.identity,
            "goal_revision":goal.get("revision",0),"original_turn_id":goal["original_turn_id"],
            "source_input_id":goal.get("source_input_id"),"memory":memory,
            "source_revisions":source_revisions,
            **(references or {}),
            "knowledge":[asdict(item) for item in plan.knowledge_references],
            "sources":[asdict(item) for item in plan.source_references]}
        event_id=self.business_context_id(goal)
        with self.repository._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if write_guard is not None:
                write_guard(conn)
            if self.repository.task_authorization_records.task_source_revisions(task.workspace_id,
                    [item.id for item in plan.knowledge_references],[item.id for item in plan.source_references],connection=conn)!=source_revisions:
                raise TaskAuthorizationDenied("原目标资料在签发期间已变化")
            if self.status(task.workspace_id,task.id,identity=authorization.identity,connection=conn,check_scope=False) != "valid":
                raise TaskAuthorizationDenied("任务采用期间原授权已失效")
            if "task_goal" not in authorization.allowed_operations:
                authorization=self.repository.task_authorization_records.save_task_authorization(replace(authorization,
                    revision=authorization.revision+1,allowed_operations=TASK_OPERATIONS),
                    expected_revision=authorization.revision,connection=conn)
            try:
                return self.repository.execution_records.get_task_event(task.workspace_id,event_id,connection=conn)
            except KeyError:
                return self.repository.execution_records.append_task_event(TaskEvent(event_id,task.workspace_id,task.id,None,
                    "task_business_scope",payload),connection=conn)

    def inherit_business_context(self, old_goal, goal, context, *, connection):
        """Same writer as input consumption; copy only the original sealed authority."""
        from app.creation.contracts import TaskEvent
        ws,task_id=goal['workspace_id'],goal['task_id']
        previous=self.repository.execution_records.get_task_event(ws,self.business_context_id(old_goal),connection=connection).payload
        authorization=self.repository.task_authorization_records.get_task_authorization(ws,task_id,connection=connection,metadata_only=True)
        if (authorization is None or authorization.id!=previous['authorization_id']
                or authorization.identity!=previous['identity']
                or self.status(ws,task_id,identity=previous['identity'],operation='task_goal',connection=connection,check_scope=False)!='valid'):
            raise TaskAuthorizationDenied('原任务授权已到期或撤销；追加输入未获新的授权')
        if self.repository.task_authorization_records.task_source_revisions(ws,[item['id'] for item in previous['knowledge']],
                [item['id'] for item in previous['sources']],connection=connection)!=previous['source_revisions']:
            raise TaskAuthorizationDenied('原任务固定资料已变化；需要重新授权')
        payload={**previous,'goal_revision':goal['revision'],'source_input_id':goal.get('source_input_id'),
            'selected_references':context['target_snapshot'].get('selected_references',[])}
        self.repository.execution_records.append_task_event(TaskEvent(self.business_context_id(goal),ws,task_id,None,
            'task_business_scope',payload),connection=connection)
        return payload

    def adopted_goal_input_valid(self, goal, *, connection):
        """Local owner check used when a turn ends before its adopted goal does."""
        ws,task_id=goal['workspace_id'],goal['task_id']
        authorization=self.repository.task_authorization_records.get_task_authorization(ws,task_id,connection=connection,metadata_only=True)
        if (authorization is None or (authorization.identity.get('user_id') or authorization.identity['member_id'])!=goal['member_id']
                or self.status(ws,task_id,identity=authorization.identity,operation='task_goal',connection=connection)!='valid'):
            return False
        try:
            event=self.repository.execution_records.get_task_event(ws,self.business_context_id(goal),connection=connection)
        except KeyError:
            return False  # Ordinary consumed input has no atomic goal adoption.
        sealed=event.payload
        if (event.task_id!=task_id or event.event_type!='task_business_scope'
                or sealed['authorization_id']!=authorization.id or sealed['identity']!=authorization.identity
                or sealed['original_turn_id']!=goal['original_turn_id']
                or sealed['source_input_id']!=goal.get('source_input_id') or sealed['goal_revision']!=goal.get('revision',0)):
            return False
        plan=json.loads(connection.execute('SELECT payload FROM creation_plans WHERE workspace_id=? AND id='
            "(SELECT json_extract(payload,'$.plan_id') FROM creation_tasks WHERE workspace_id=? AND id=?)",
            (ws,ws,task_id)).fetchone()[0])
        return (sealed['knowledge']==plan['knowledge_references'] and sealed['sources']==plan['source_references']
            and self.repository.task_authorization_records.task_source_revisions(ws,[item['id'] for item in sealed['knowledge']],
                [item['id'] for item in sealed['sources']],connection=connection)==sealed['source_revisions'])

    def verdict(self, actor, task_id, operation, *, references=(), connection=None, check_scope=True):
        status = self.status(actor.workspace_id, task_id, identity=self.identity(actor), operation=operation,
                             connection=connection, check_scope=check_scope)
        if status != "valid":
            return "unknown" if status in {"unverified", "expired"} else "unauthorized"
        if not references:
            return "ready"
        authorization = self.repository.task_authorization_records.get_task_authorization(actor.workspace_id, task_id, connection=connection)
        task = self.repository.task_records.get_creation_task(actor.workspace_id, task_id, connection=connection)
        with (self.repository._connect() if connection is None else nullcontext(connection)) as conn:
            return "ready" if all(self._derived_reference(conn, authorization, task, ref, set()) for ref in references) else "unauthorized"

    def refresh(self, authorization):
        if authorization.revoked_at is not None:
            return
        verdict = self.verify_identity(authorization.identity)
        now = self.clock()
        ready = (verdict == "ready" and self.repository.task_authorization_records.task_authorization_goal_revision(
            authorization.workspace_id, authorization.task_id) == authorization.goal_revision)
        scope = authorization.resource_scope
        if ready and authorization.issued_at is None:
            try:
                scope = self._scope(authorization.identity, authorization.task_id)
            except TaskAuthorizationDenied as exc:
                ready = False
                verdict = f"scope_refused: {exc}"
        updated = replace(authorization, revision=authorization.revision + 1,
            issued_at=authorization.issued_at or (now if ready else None),
            verified_at=now if ready else authorization.verified_at,
            expires_at=now + TASK_AUTHORIZATION_LIFETIME if ready else authorization.expires_at,
            revoked_at=now if verdict == "unauthorized" else None,
            resource_scope=scope, last_checked_at=now, last_verdict=str(verdict))
        try:
            self.repository.task_authorization_records.save_task_authorization(updated, expected_revision=authorization.revision)
        except TaskAuthorizationConflict:
            pass  # A newer/revoked record owns the result; this observation cannot restore it.

    def _run(self):
        while not self._stop.is_set():
            try:
                now = self.clock()
                for authorization in self.repository.task_authorization_records.list_task_authorizations(due_before=now-AUTHORIZATION_OBSERVATION_INTERVAL):
                    if self._stop.is_set():
                        break
                    if (authorization.revoked_at is None and (authorization.last_checked_at is None
                            or now - authorization.last_checked_at >= AUTHORIZATION_OBSERVATION_INTERVAL)):
                        self.refresh(authorization)
            except Exception as exc:
                self.last_error = exc
                logger.exception("Task authorization observation stopped; existing local authorizations keep their own expiry")
                self._stop.set()
            self._wake.wait(1.0)
            self._wake.clear()

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="task-authorization-observation", daemon=True)
        self._thread.start()

    def stop(self, timeout_seconds):
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(max(0, timeout_seconds))
            return not self._thread.is_alive()
        return True
