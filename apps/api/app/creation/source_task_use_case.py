"""Adopt a source-video range or verify the same source's revised binding."""
from __future__ import annotations

from contextlib import nullcontext
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from fractions import Fraction
from functools import cached_property
import hashlib
import json
import math
import os
from pathlib import Path
import stat
from typing import Literal
from uuid import UUID

from app.lipsync_models import LATENTSYNC_16_MODEL_ID
from app.audio_timeline import AudioTimeline, TimelineAudioClip, TimelineAudioTrack, with_resource_audio_tracks
from app.creation import evidence_source_recovery
from app.creation.duration_requirement import DurationRequirement
from app.creation.contracts import CreationTask, TaskEvent, TimelineVersion
from app.creation.plan_contracts import CreationPlan
from app.creation_execution import CreationExecutionActor
from app.material_speech import speech_text_for_range
from app.materials.contracts import material_usage_eligibility
from app.materials.source_files import MaterialSourceFileAccess
from app.models import utc_now
from app.montage import (CreationTaskMontagePlan, MontageClip, creation_task_montage_plan_from_payload,
                         creation_task_montage_plan_to_payload)
from app.source_policy import knowledge_item_readable


SourceTaskDeliveryIntent = Literal["render_adopted", "pending_edits", "save_only"]


@dataclass(frozen=True)
class SourceTaskCommand:
    request_id: str
    asset_id: str
    expected_asset_updated_at: datetime
    source_start_seconds: float
    source_end_seconds: float
    name: str
    aspect_ratio: str
    preserve_audio: bool
    delivery_intent: SourceTaskDeliveryIntent | None = None


@dataclass(frozen=True)
class EvidenceCut:
    asset_id: str
    expected_asset_updated_at: datetime
    segment_id: str
    segment_version: int
    start_ms: int
    end_ms: int
    preserve_audio: bool
    reason: str
    minimum_end_ms: int | None = None

    def __post_init__(self):
        if self.minimum_end_ms is None:
            return
        if self.preserve_audio:
            raise ValueError("保留原声的镜头不能授权自动缩短")
        if not self.start_ms + 34 <= self.minimum_end_ms <= self.end_ms:
            raise ValueError("可缩短的镜头至少保留一帧，且最早结束点必须在原建议内")


@dataclass(frozen=True)
class EvidenceSourceTaskCommand:
    request_id: str
    name: str
    aspect_ratio: str
    cuts: tuple[EvidenceCut, ...]
    duration_range_seconds: tuple[float, float] | None = None
    delivery_intent: SourceTaskDeliveryIntent | None = None

    def __post_init__(self):
        # Resolve the proposal before the route freezes the consumed input.
        _ = self.adopted_cuts

    @cached_property
    def adopted_cuts(self):
        if self.duration_range_seconds is None:
            return self.cuts
        lower, upper = self.duration_range_seconds
        agreement = DurationRequirement(lower, "approximate", self.duration_range_seconds)
        proposed_ms = sum(cut.end_ms - cut.start_ms for cut in self.cuts)
        excess_ms = proposed_ms - int(Fraction(str(upper)) * 1000)
        if excess_ms <= 0:
            agreement.require(proposed_ms / 1000, 30, source="所选片段合计")
            return self.cuts
        adopted = list(self.cuts)
        for index in reversed(range(len(adopted))):
            cut = adopted[index]
            if cut.minimum_end_ms is not None:
                shortened_ms = min(excess_ms, cut.end_ms - cut.minimum_end_ms)
                adopted[index] = replace(cut, end_ms=cut.end_ms - shortened_ms)
                excess_ms -= shortened_ms
            if excess_ms == 0:
                break
        if excess_ms:
            agreement.require(proposed_ms / 1000, 30, source="所选片段合计")
        agreement.require(sum(cut.end_ms - cut.start_ms for cut in adopted) / 1000, 30, source="缩短后片段合计")
        return tuple(adopted)


@dataclass(frozen=True)
class SourceRevisionRecoveryCommand:
    request_id: str
    expected_timeline_version_id: str
    expected_timeline_sequence: int
    asset_id: str
    expected_bound_asset_updated_at: datetime
    expected_asset_updated_at: datetime


class SourceTaskConflict(ValueError):
    """The original request or selected source revision no longer matches."""


class SourceTaskIdentityUnavailable(RuntimeError):
    """Identity could not be observed; this does not establish revocation."""


_BINDING_PROOF_FIELDS = {"asset_updated_at", "file_signature"}
MANUAL_SCENE_PROOF = "manual_scene_proof"


def _eligibility_conflict(eligibility):
    """Keep the governing usage reason and its concrete recovery action together."""
    detail = eligibility.reason
    if eligibility.repair_action:
        detail += f" 下一步：{eligibility.repair_action}"
    return SourceTaskConflict(detail)


def _manual_scene_proof(repository, conn, asset, reader, *, start, end, preserve_audio):
    if (not knowledge_item_readable(user_id=reader, local_diagnostic=False,
            visibility=asset.visibility, owner_user_id=asset.owner_user_id)
            or material_usage_eligibility(asset, purpose="manual").status != "processing"):
        return None
    return repository.scene_records.manual_source_proof(
        conn, asset, start_seconds=start, end_seconds=end, preserve_audio=preserve_audio)


@dataclass(frozen=True)
class AdoptedManualSource:
    workspace_id: str
    task_id: str
    asset_id: str
    reference: str
    path: Path
    start_seconds: float
    end_seconds: float
    preserve_audio: bool
    sha256: str

    def window_binding(self):
        return {"sha256": self.sha256, "start_seconds": self.start_seconds, "end_seconds": self.end_seconds}

    def _require_range(self, start, end):
        if not self.start_seconds <= start < end <= self.end_seconds:
            raise PermissionError("使用区间超出用户已采用的原片窗")

    def video(self, clip):
        if clip.asset_id != self.asset_id and clip.source_path != self.reference:
            return None
        if clip.asset_id != self.asset_id or clip.source_path != self.reference or clip.segment_id:
            raise PermissionError("镜头不属于用户已采用的原片")
        self._require_range(clip.source_start_seconds, clip.source_end_seconds)
        return self.path

    def audio(self, clips):
        ranges = [clip for clip in clips if clip.source_ref == self.reference]
        if not ranges:
            return None
        if not self.preserve_audio:
            raise PermissionError("用户未采用该原片的声音")
        for clip in ranges:
            self._require_range(clip.source_start_ms / 1000, clip.source_end_ms / 1000)
        return self.path


def resolve_adopted_manual_source(repository, task, plan, actor, *, connection=None) -> AdoptedManualSource | None:
    """Resolve a durable manual exception, or leave ready sources to normal validation."""
    source = plan.source_media or {}
    adoption = source.get(MANUAL_SCENE_PROOF)
    if adoption is None:
        return None
    if not isinstance(actor, CreationExecutionActor):
        raise PermissionError("复核未完成语义分析的原片需要原采用成员")
    reader = actor.user_id or actor.member_id
    plan_adoption = plan.adoption or {}
    delegated = plan_adoption.get("kind") == "delegated_system"
    authority = plan_adoption.get("authorization_source") if delegated else {"kind": "manual_action", "member_id": reader}
    if delegated and (not isinstance(authority, dict) or authority.get("kind") != "conversation_input"
            or not authority.get("selected_window") or authority.get("member_id") != reader):
        raise PermissionError("缺少原回合已采用的原片区间")
    if (task.workspace_id != actor.workspace_id or task.plan_id != plan.id or plan.creation_task_id != task.id
            or task.owner_user_id != reader or plan.owner_user_id != reader
            or adoption.get("actor") != actor.identity_payload()
            or (plan.adoption or {}).get("authorization_source") != authority
            or plan_adoption.get("kind") not in {"manual", "delegated_system"}):
        raise PermissionError("当前任务或成员与原片采用证明不一致")
    with repository._connect() if connection is None else nullcontext(connection) as conn:
        SourceTaskUseCase._member(conn, actor)
        event = repository.execution_records.get_task_event(task.workspace_id,
            SourceTaskUseCase._event_id(adoption["request_id"], actor), connection=conn)
        if (event.task_id != task.id or event.event_type != "source_task_created"
                or event.payload.get("source") != authority):
            raise PermissionError("原片采用没有对应用户操作回执")
        original = event.payload["receipt"].get("source_media")
        if not isinstance(original, dict):
            raise PermissionError("原片采用没有对应用户操作回执")
        asset = repository.get_asset(task.workspace_id, source["asset_id"], connection=conn)
        if asset.updated_at.isoformat() != source["asset_updated_at"]:
            raise ValueError("采用的源视频修订已变化，请重新核对素材")
        if asset.analysis_status == "ready":
            readable = knowledge_item_readable(user_id=reader, local_diagnostic=False,
                visibility=asset.visibility, owner_user_id=asset.owner_user_id)
            if (not material_usage_eligibility(asset, purpose="manual", readable=readable).eligible
                    or not source_task_binding_matches(conn, workspace_id=task.workspace_id, task_id=task.id,
                        plan_id=plan.id, member_id=reader, source_event_id=event.id, original=original, current=source)):
                raise PermissionError("已就绪原片的采用或复核绑定不可核验")
            return None
        if original != source:
            raise PermissionError("原片采用没有对应用户操作回执")
        start, end = source["source_start_seconds"], source["source_end_seconds"]
        proof = _manual_scene_proof(repository, conn, asset, reader, start=start, end=end,
                                    preserve_audio=source["preserve_audio"])
        if proof is None or proof != adoption["structural"]:
            raise PermissionError("原片使用权限、范围或来源检查点已变化")
        reference = source["source_ref"]
        registered = repository.workspace_media_reference_for_asset(task.workspace_id, asset.id, connection=conn)
        path = repository.resolve_workspace_media_reference(task.workspace_id, reference,
                                                            require_registered=True, connection=conn)
        if (reference != registered or path != Path(asset.path)
                or proof["file_signature"] != source["file_signature"]
                or repository.material_source_files.material_copy_revision(path.stat()) != source["file_signature"]):
            raise ValueError("采用的源视频文件已变化，请重新核对素材")
    return AdoptedManualSource(task.workspace_id, task.id, asset.id, reference, path, start, end,
                               source["preserve_audio"], proof["sha256"])


def _same_source_selection(original, current):
    return {k: v for k, v in original.items() if k not in _BINDING_PROOF_FIELDS} == {
        k: v for k, v in current.items() if k not in _BINDING_PROOF_FIELDS}


def _original_receive_proof(conn, workspace_id, owner_id, digest, original):
    row = conn.execute(
        "SELECT payload FROM material_discovery_receipts WHERE workspace_id=? AND owner_user_id=? AND digest=?",
        (workspace_id, owner_id, digest),
    ).fetchone()
    if row is None:
        return None
    receipt = json.loads(row[0])
    revision = receipt.get("revision")
    if receipt.get("asset_id") != original["asset_id"] or not isinstance(revision, list) or len(revision) != 5:
        return None
    signature = dict(zip(("inode", "size_bytes", "mtime_ns", "ctime_ns"), map(str, revision[1:])))
    if signature != original["file_signature"]:
        return None
    return receipt


def source_task_binding_matches(conn, *, workspace_id, task_id, plan_id, member_id, source_event_id, original, current):
    """Read the original adoption or an explicitly recovered proof, without opening media."""
    if current is None:
        return False
    if original == current:
        return True
    if "selections" in original:
        return evidence_source_recovery.evidence_binding_matches(conn, workspace_id=workspace_id, task_id=task_id,
            plan_id=plan_id, member_id=member_id, source_event_id=source_event_id, original=original, current=current)
    if not _same_source_selection(original, current):
        return False
    rows = conn.execute(
        "SELECT payload_json FROM task_events WHERE workspace_id=? AND task_id=? "
        "AND event_type='source_revision_recovered' AND json_extract(payload_json,'$.source_event_id')=?",
        (workspace_id, task_id, source_event_id),
    )
    for row in rows:
        event = json.loads(row[0])
        proof = event["proof"]
        result = event["receipt"]
        received = _original_receive_proof(conn, workspace_id, proof["owner_user_id"], proof["sha256"], original)
        if (event["member_id"] == member_id and result["task_id"] == task_id and result["plan_id"] == plan_id
                and event["original_source_media"] == original and event["source_media"] == current
                and received is not None and received == proof["receive_receipt"]):
            return True
    return False


def adopted_source_window(source, start, end):
    """A clip must stay inside one adopted window, including after a split."""
    windows = source.get("source_windows")
    bounds = ((item["start_ms"] / 1000, item["end_ms"] / 1000) for item in windows) if windows else (
        (source["source_start_seconds"], source["source_end_seconds"]),
    )
    return next(((left, right) for left, right in bounds if left <= start < end <= right), None)


def source_selections(source):
    """Enumerate the persisted ordered source bindings, including legacy plans."""
    if not source:
        return ()
    return source["selections"] if "selections" in source else (source,)


def evidence_adoption_id(binding):
    if "source_adoption_id" in binding:
        return binding["source_adoption_id"]
    # A uniquely matched legacy binding can be retained through later splits
    # without editing the immutable adoption plan or relying on its order.
    if "original_asset_updated_at" in binding:
        binding = dict(binding)
        binding["asset_updated_at"] = binding.pop("original_asset_updated_at")
        binding["file_signature"] = binding["evidence"]["source_revision"]
    digest = hashlib.sha256(json.dumps(binding, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return f"legacy-{digest}"


def evidence_window_for_clip(selections, clip):
    adoption_id = getattr(clip, "source_adoption_id", None)
    if adoption_id is None:
        candidates = [binding for binding in selections if "source_adoption_id" not in binding]
    else:
        candidates = [binding for binding in selections if evidence_adoption_id(binding) == adoption_id]
        if len(candidates) != 1:
            return None
    matches = [binding for binding in candidates
        if (clip.asset_id, clip.segment_id, clip.source_path) ==
            (binding["asset_id"], binding["segment_id"], binding["source_ref"])
        and clip.role == ("a_roll" if binding["preserve_audio"] else "b_roll")
        and adopted_source_window(binding, clip.source_start_seconds, clip.source_end_seconds) is not None]
    return matches[0] if len(matches) == 1 else None


def _media_signature(repository, path, asset):
    observed = path.stat()
    if (not stat.S_ISREG(observed.st_mode) or observed.st_size <= 0
            or observed.st_size != asset.size_bytes
            or datetime.fromtimestamp(observed.st_mtime, timezone.utc) != asset.modified_at):
        raise SourceTaskConflict("源视频文件与原资产修订不一致")
    return repository.material_source_files.material_copy_revision(observed)


def resolve_evidence_source(repository, workspace_id, reader, source, *, connection, verified_analysis_revision=None):
    """Check the adopted revision, segment, rights and actual file at use."""
    asset = repository.get_asset(workspace_id, source["asset_id"], connection=connection)
    if not knowledge_item_readable(user_id=reader, local_diagnostic=False,
            visibility=asset.visibility, owner_user_id=asset.owner_user_id):
        raise PermissionError("当前成员无权采用所选源视频 下一步：改用当前成员可读取的素材，或由素材所有者共享该素材")
    segment = next((item for item in asset.segments if item.id == source["segment_id"]), None)
    if (asset.updated_at != datetime.fromisoformat(source["asset_updated_at"])
            or segment is None or segment.version != source["segment_version"]):
        raise SourceTaskConflict("素材或证据片段修订已变化，请重新核对")
    eligibility = material_usage_eligibility(asset, segment, purpose="automatic")
    if not eligibility.eligible:
        raise _eligibility_conflict(eligibility)
    start, end = source["source_start_seconds"], source["source_end_seconds"]
    if (asset.media_type != "video" or asset.duration_seconds is None
            or not segment.start_seconds <= start < end <= min(segment.end_seconds, asset.duration_seconds)):
        raise SourceTaskConflict("所选区间超出固定证据片段或源视频时长")
    if source["preserve_audio"] and asset.speech_analysis is not None and asset.speech_analysis.audio_present is False:
        raise SourceTaskConflict("该原片无音轨，不能选择保留原声")
    ref = repository.workspace_media_reference_for_asset(workspace_id, asset.id, connection=connection)
    path = repository.resolve_workspace_media_reference(workspace_id, ref, require_registered=True, connection=connection)
    signature = _media_signature(repository, path, asset)
    if (segment.source_revision and segment.source_revision != signature
            and (segment.source_revision != verified_analysis_revision
                 or segment.analysis_version != source["evidence"]["analysis_version"])):
        raise SourceTaskConflict("证据片段与当前原片文件修订不一致")
    if "file_signature" in source and (ref != source["source_ref"] or signature != source["file_signature"]):
        raise SourceTaskConflict("已采用的原片文件或登记已变化")
    return asset, segment, ref, path, signature


def _require_evidence_in_shortened_cut(asset, segment, proposed, adopted):
    if proposed.end_ms == adopted.end_ms:
        return
    visual = segment.understanding
    speech = asset.speech_analysis
    # Keep timed evidence already inside the proposal, including any part of a
    # speech observation at the original end. Semantic selection stays with Pi.
    drops_sample = False
    if visual is not None and visual.status == "ready":
        visual_times = [*visual.sample_times,
            *(seconds for fact in visual.facts for seconds in fact.get("sample_times", [])),
            *(frame["timestamp_seconds"] for frame in visual.ocr_frames)]
        drops_sample = any(adopted.end_ms / 1000 <= seconds < proposed.end_ms / 1000 for seconds in visual_times)
    cuts_speech = speech is not None and speech.status == "ready" and any(
        item.start_ms < proposed.end_ms and item.end_ms > adopted.end_ms
        for item in speech.observations)
    if drops_sample or cuts_speech:
        raise SourceTaskConflict("自动缩短会移除原建议内的画面或语音证据，未采用区间")


class SourceTaskUseCase:
    def __init__(self, repository, verify_identity):
        self.repository = repository
        self.verify_identity = verify_identity

    @staticmethod
    def _event_id(request_id, actor):
        identity = {"workspace_id": actor.workspace_id, **actor.identity_payload()}
        value = [identity, str(UUID(request_id))]
        key = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        return f"source_task_{key}"

    def _publish(self, conn, plan, task, montage, version_id, *, event_id, request_id, inputs, source):
        payload = creation_task_montage_plan_to_payload(montage)
        receipt = {"request_id": request_id, "status": "created", "plan_id": plan.id, "task_id": task.id,
                   "montage_plan_id": montage.id, "timeline_version_id": version_id, "source_media": plan.source_media}
        if "delivery_intent" in inputs:
            receipt["delivery_intent"] = inputs["delivery_intent"]
        self.repository.plan_records.insert_confirmed_creation_plan(conn, plan, task)
        self.repository.montage_plan_adoption.save_creation_task_montage_plan(task.workspace_id, task.id, montage.id,
            payload, connection=conn, expected_current_version_id=None)
        self.repository.timeline_records.create_timeline_version(TimelineVersion(version_id, task.workspace_id,
            task.id, None, 1, {"montage": payload, "subtitle_track_ids": []}, None),
            connection=conn, expected_current_version_id=None)
        self.repository.execution_records.append_task_event(TaskEvent(event_id, task.workspace_id, task.id,
            None, "source_task_created", {"input_digest": plan.preflight_fingerprint, "inputs": inputs,
                "source": source, "receipt": receipt}), connection=conn)
        return receipt

    @staticmethod
    def _member(conn, actor):
        if actor.device_id is None:
            if actor.workspace_id != "local" or conn.execute(
                "SELECT 1 FROM local_members WHERE member_id=?", (actor.member_id,)
            ).fetchone() is None:
                raise PermissionError("原本地成员已不存在，不能采用源视频")

    def _receipt(self, conn, request_id, actor):
        self._member(conn, actor)
        try:
            return self.repository.execution_records.get_task_event(
                actor.workspace_id, self._event_id(request_id, actor), connection=conn)
        except KeyError:
            return None

    def read(self, request_id: str, actor: CreationExecutionActor):
        """Query only the original identity's receipt; never inspect its media."""
        with self.repository._connect() as conn:
            event = self._receipt(conn, request_id, actor)
        return event.payload["receipt"] if event is not None else None

    def _recovery_receipt(self, conn, task_id, request_id, actor, command=None):
        self._member(conn, actor)
        event_id = "revision_" + self._event_id(request_id, actor)
        try:
            event = self.repository.execution_records.get_task_event(actor.workspace_id, event_id, connection=conn)
        except KeyError:
            return None
        if event.task_id != task_id or event.event_type != "source_revision_recovered":
            if command is None:
                return None
            raise SourceTaskConflict("原复核请求已绑定其他作品")
        if command is not None and event.payload["inputs"] != command:
            raise SourceTaskConflict("原复核请求已绑定其他版本或素材修订")
        return event.payload["receipt"]

    def read_recovery(self, task_id, request_id, actor):
        with self.repository._connect() as conn:
            return self._recovery_receipt(conn, task_id, request_id, actor)

    def _recovery_target(self, conn, workspace_id, member_id, task_id, command):
        repo = self.repository
        task = repo.task_records.get_creation_task(workspace_id, task_id, connection=conn)
        plan = repo.plan_records.read_creation_plan(conn, workspace_id, task.plan_id)
        if task.owner_user_id != member_id or plan.owner_user_id != member_id:
            raise PermissionError("只有原作品所有者可以复核原片绑定")
        if plan.creation_task_id != task.id or task.confirmed_script_id is not None or plan.source_media is None:
            raise SourceTaskConflict("当前作品缺少可复核的原片绑定")
        if task.current_timeline_version_id != command.expected_timeline_version_id:
            raise SourceTaskConflict("时间线已变化，请重新打开作品后复核")
        version = repo.timeline_records.get_timeline_version(workspace_id, task.current_timeline_version_id, connection=conn)
        if version.task_id != task.id or version.sequence != command.expected_timeline_sequence:
            raise SourceTaskConflict("时间线已变化，请重新打开作品后复核")
        multi = "selections" in plan.source_media
        bindings = [s for s in source_selections(plan.source_media) if s["asset_id"] == command.asset_id]
        if not bindings or any(datetime.fromisoformat(s["asset_updated_at"]) != command.expected_bound_asset_updated_at
                               for s in bindings):
            raise SourceTaskConflict("作品的原片绑定已变化，请重新读取")
        source = bindings[0]
        asset = repo.get_asset(workspace_id, command.asset_id, connection=conn)
        if not knowledge_item_readable(user_id=member_id, local_diagnostic=False,
                visibility=asset.visibility, owner_user_id=asset.owner_user_id):
            raise PermissionError("当前成员无权使用该原片素材 下一步：改用当前成员可读取的素材，或由素材所有者共享该素材")
        eligibility = material_usage_eligibility(asset, purpose="manual",
            expected_asset_version=command.expected_asset_updated_at)
        if not eligibility.eligible:
            raise _eligibility_conflict(eligibility)
        if not multi and asset.updated_at == command.expected_bound_asset_updated_at:
            raise SourceTaskConflict("作品已绑定当前素材修订")
        start, end = source["source_start_seconds"], source["source_end_seconds"]
        montage = version.snapshot.get("montage") or {}
        clips = montage.get("clips") or []
        if multi:
            evidence_source_recovery.validate_montage(creation_task_montage_plan_from_payload(montage),
                                                     plan.source_media["selections"])
            for item in bindings:
                revised = {**item, "asset_updated_at": asset.updated_at.isoformat()}
                del revised["file_signature"]
                _, segment, ref, _, _ = resolve_evidence_source(repo, workspace_id, member_id, revised, connection=conn,
                    verified_analysis_revision=item["evidence"]["source_revision"])
                if (ref != item["source_ref"] or segment.analysis_version != item["evidence"]["analysis_version"]
                        or segment.source_revision != item["evidence"]["source_revision"]):
                    raise SourceTaskConflict("证据片段或登记来源已变化，无法复核")
        elif (asset.media_type != "video" or asset.duration_seconds is None or not math.isfinite(asset.duration_seconds)
                or not 0 <= start < end <= asset.duration_seconds
                or montage.get("script_id") is not None or not clips
                or any(clip.get("asset_id") != asset.id or clip.get("source_path") != source["source_ref"]
                    or clip.get("segment_id") is not None or clip.get("person_render_id")
                    or adopted_source_window(source, clip["source_start_seconds"], clip["source_end_seconds"]) is None
                    for clip in clips)):
            raise SourceTaskConflict("当前作品的原片区间无法复核")
        reference = repo.workspace_media_reference_for_asset(workspace_id, asset.id, connection=conn)
        if reference != source["source_ref"]:
            raise SourceTaskConflict("当前素材与作品登记的原片引用不一致")
        path = repo.resolve_workspace_media_reference(workspace_id, reference, require_registered=True, connection=conn)
        if path != Path(asset.path):
            raise SourceTaskConflict("当前登记原片不在已配置的素材目录")
        if multi and asset.updated_at == command.expected_bound_asset_updated_at:
            signature = MaterialSourceFileAccess.material_copy_revision(path.stat())
            if all(binding["file_signature"] == signature for binding in bindings):
                raise SourceTaskConflict("作品已绑定当前素材修订")
        rows = conn.execute(
            "SELECT id,payload_json FROM task_events WHERE workspace_id=? AND task_id=? AND event_type='source_task_created'",
            (workspace_id, task.id),
        ).fetchall()
        if len(rows) != 1:
            raise SourceTaskConflict("缺少唯一的原片采用回执，无法复核")
        adopted = json.loads(rows[0][1])
        receipt = adopted["receipt"]
        original = receipt["source_media"]
        digest = hashlib.sha256(json.dumps({"inputs": adopted["inputs"], "source": adopted["source"]},
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if (receipt["task_id"] != task.id or receipt["plan_id"] != plan.id
                or adopted["source"]["member_id"] != member_id
                or receipt["request_id"] != adopted["inputs"]["request_id"]
                or adopted["input_digest"] != digest or (plan.adoption or {}).get("version") != digest
                or (plan.adoption or {}).get("authorization_source") != adopted["source"]
                or not source_task_binding_matches(conn, workspace_id=workspace_id, task_id=task_id, plan_id=plan.id,
                    member_id=member_id, source_event_id=rows[0][0], original=original, current=plan.source_media)):
            raise SourceTaskConflict("当前原片区间与原采用回执不一致")
        return plan, asset, path, rows[0][0], original

    @staticmethod
    def _verify_current_file(observed, source, asset):
        signature = MaterialSourceFileAccess.material_copy_revision(observed)
        if (not stat.S_ISREG(observed.st_mode) or observed.st_size <= 0
                or ("selections" not in source and signature != source["file_signature"])
                or observed.st_size != asset.size_bytes
                or datetime.fromtimestamp(observed.st_mtime, timezone.utc) != asset.modified_at):
            raise SourceTaskConflict("当前原片文件身份已变化，无法复核")
        return observed.st_dev, signature

    def recover_revision(self, task_id: str, command: SourceRevisionRecoveryCommand, actor: CreationExecutionActor):
        workspace_id, member_id = actor.workspace_id, actor.user_id or actor.member_id
        request_id = str(UUID(command.request_id))
        inputs = {**asdict(command), "request_id": request_id,
                  "expected_bound_asset_updated_at": command.expected_bound_asset_updated_at.isoformat(),
                  "expected_asset_updated_at": command.expected_asset_updated_at.isoformat()}
        with self.repository._connect() as conn:
            conn.execute("BEGIN")
            receipt = self._recovery_receipt(conn, task_id, request_id, actor, inputs)
            if receipt is not None:
                return receipt
            target = self._recovery_target(conn, workspace_id, member_id, task_id, command)
        plan, asset, path, source_event_id, original = target
        observed = self._verify_current_file(path.stat(), plan.source_media, asset)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(path, flags), "rb") as stream:
            if self._verify_current_file(os.fstat(stream.fileno()), plan.source_media, asset) != observed:
                raise SourceTaskConflict("打开时原片已变化")
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if self._verify_current_file(os.fstat(stream.fileno()), plan.source_media, asset) != observed:
                raise SourceTaskConflict("复核期间原片文件已变化")
        multi = "selections" in original
        originals = evidence_source_recovery.asset_bindings(original, asset.id) if multi else original

        def read_proof(conn):
            if multi:
                analysis_ids = evidence_source_recovery.analysis_proof(conn, workspace_id, asset.id, digest, originals)
                return {"analysis_ids": analysis_ids} if analysis_ids else None
            received = _original_receive_proof(conn, workspace_id, asset.owner_user_id, digest, original)
            return {"receive_receipt": received} if received else None

        with self.repository._connect() as conn:
            conn.execute("BEGIN")
            proof = read_proof(conn)
        if proof is None:
            raise SourceTaskConflict("当前文件无法与原接收摘要及采用指纹匹配")
        verdict = self.verify_identity(actor)
        if verdict == "unknown":
            raise SourceTaskIdentityUnavailable("成员或设备身份暂不可核实，未复核原片")
        if verdict != "ready":
            raise PermissionError("当前成员或设备身份已失效")
        with self.repository._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            receipt = self._recovery_receipt(conn, task_id, request_id, actor, inputs)
            if receipt is not None:
                return receipt
            if self._recovery_target(conn, workspace_id, member_id, task_id, command) != target:
                raise SourceTaskConflict("原片绑定、素材登记或使用权限在复核期间已变化")
            if read_proof(conn) != proof:
                raise SourceTaskConflict("原接收证明在复核期间已变化")
            if self._verify_current_file(path.stat(), plan.source_media, asset) != observed:
                raise SourceTaskConflict("复核期间原片文件已变化")
            if conn.execute("SELECT 1 FROM job_runs WHERE workspace_id=? AND task_id=? "
                    "AND status IN ('queued','running') LIMIT 1", (workspace_id, task_id)).fetchone():
                raise SourceTaskConflict("作品仍有制作作业进行中，请等待结束后复核")
            if multi:
                revised = {**plan.source_media, "selections": [
                    evidence_source_recovery.revised_selection(current, before, asset, observed[1])
                    if current["asset_id"] == asset.id else current
                    for current, before in zip(plan.source_media["selections"], original["selections"], strict=True)]}
                recovered = evidence_source_recovery.asset_bindings(revised, asset.id)
            else:
                recovered = revised = {**plan.source_media, "asset_updated_at": asset.updated_at.isoformat(),
                                       "file_signature": observed[1]}
            result = {"request_id": request_id, "status": "recovered", "task_id": task_id, "plan_id": plan.id,
                "timeline_version_id": command.expected_timeline_version_id, "timeline_sequence": command.expected_timeline_sequence,
                "asset_id": asset.id, "previous_asset_updated_at": command.expected_bound_asset_updated_at.isoformat(),
                "asset_updated_at": asset.updated_at.isoformat()}
            self.repository.plan_records.write_plan_payload(conn, workspace_id,
                replace(plan, source_media=revised, updated_at=utc_now()))
            self.repository.execution_records.append_task_event(TaskEvent(
                "revision_" + self._event_id(request_id, actor), workspace_id, task_id, None, "source_revision_recovered",
                {"member_id": member_id, "source_event_id": source_event_id, "inputs": inputs, "receipt": result,
                 "original_source_media": originals, "source_media": recovered,
                 "proof": {"owner_user_id": asset.owner_user_id, "sha256": digest, **proof}}),
                connection=conn)
        return result

    def create(self, command: SourceTaskCommand, actor: CreationExecutionActor, *, source=None, write_guard=None):
        request_id = str(UUID(command.request_id))
        inputs = {**asdict(command), "request_id": request_id,
                  "expected_asset_updated_at": command.expected_asset_updated_at.isoformat()}
        if command.delivery_intent is None:
            del inputs["delivery_intent"]
        elif source is None or source.get("kind") != "conversation_input" or write_guard is None:
            raise SourceTaskConflict("交付意图需要本轮已消费的创作委托")
        authority = source if source is not None else {"kind": "manual_action", "member_id": actor.user_id or actor.member_id}
        fingerprint = hashlib.sha256(json.dumps({"inputs": inputs, "source": authority},
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()

        def replay(event):
            if event.payload["input_digest"] != fingerprint:
                raise SourceTaskConflict("原请求 UUID 已绑定其他源视频、区间或采用来源")
            return event.payload["receipt"]

        # A committed result stays queryable even after its source is offline.
        with self.repository._connect() as conn:
            previous = self._receipt(conn, request_id, actor)
        if previous is not None:
            return replay(previous)
        if (not command.name.strip() or command.aspect_ratio not in {"9:16", "16:9", "1:1"}
                or type(command.preserve_audio) is not bool
                or any(not math.isfinite(value) for value in (command.source_start_seconds, command.source_end_seconds))
                or not 0 <= command.source_start_seconds < command.source_end_seconds):
            raise ValueError("源视频名称、画幅或明确区间无效")
        with self.repository._connect() as conn:
            self._member(conn, actor)
            asset = self.repository.get_asset(actor.workspace_id, command.asset_id, connection=conn)
            asset_facts = tuple(conn.execute(
                "SELECT payload,visibility,updated_at FROM material_assets WHERE workspace_id=? AND id=?",
                (actor.workspace_id, command.asset_id)).fetchone())
        reader = actor.user_id or actor.member_id
        readable = knowledge_item_readable(user_id=reader, local_diagnostic=False,
            visibility=asset.visibility, owner_user_id=asset.owner_user_id)
        if not readable:
            raise PermissionError("当前成员无权采用所选源视频 下一步：改用当前成员可读取的素材，或由素材所有者共享该素材")
        single_window = (source or {}).get("selected_window")
        multiple_windows = (source or {}).get("selected_windows", [])
        windows = multiple_windows or ([single_window] if single_window else [])
        if windows:
            if (source.get("kind") != "conversation_input" or write_guard is None
                    or any(item["asset_id"] != asset.id
                           or datetime.fromisoformat(item["asset_updated_at"].replace("Z", "+00:00")) != asset.updated_at
                           or not 0 <= item["start_ms"] < item["end_ms"]
                           or item["preserve_audio"] != command.preserve_audio for item in windows)
                    or min(item["start_ms"] for item in windows) / 1000 != command.source_start_seconds
                    or max(item["end_ms"] for item in windows) / 1000 != command.source_end_seconds):
                raise SourceTaskConflict("请求与当前输入已固定的原片、修订、区间或声音选择不一致")
        eligibility = material_usage_eligibility(asset, purpose="automatic" if source is not None and not windows
            and source.get("selected_asset_id") != asset.id else "manual",
            expected_asset_version=command.expected_asset_updated_at)
        scene_proof = None
        if not eligibility.eligible and (source is None or single_window) and eligibility.status == "processing":
            with self.repository._connect() as conn:
                scene_proof = _manual_scene_proof(self.repository, conn, asset, reader,
                    start=command.source_start_seconds, end=command.source_end_seconds,
                    preserve_audio=command.preserve_audio)
        if not eligibility.eligible and scene_proof is None:
            raise _eligibility_conflict(eligibility)
        if (asset.media_type != "video" or asset.duration_seconds is None
                or not math.isfinite(asset.duration_seconds) or asset.duration_seconds <= 0):
            raise ValueError("源视频真实时长尚不可读取，不能猜测可用区间")
        if command.source_end_seconds > asset.duration_seconds:
            raise ValueError("所选区间超过源视频的已登记真实时长")
        reference = self.repository.workspace_media_reference_for_asset(actor.workspace_id, asset.id)
        path = self.repository.resolve_workspace_media_reference(actor.workspace_id, reference, require_registered=True)
        signature = _media_signature(self.repository, path, asset)
        if scene_proof is not None and scene_proof["file_signature"] != signature:
            raise SourceTaskConflict("原片签名与场景检查点不一致")
        verdict = self.verify_identity(actor)
        if verdict == "unknown":
            raise SourceTaskIdentityUnavailable("成员或设备身份暂不可核实，未创建原声任务")
        if verdict != "ready":
            raise PermissionError("当前成员或设备身份尚未核实，未创建原声任务")

        event_id = self._event_id(request_id, actor)
        key = event_id.removeprefix("source_task_")
        task_id, plan_id = f"task_source_{key}", f"plan_source_{key}"
        montage_id, version_id = f"montage_source_{key}", f"timeline_source_{key}"
        duration = command.source_end_seconds - command.source_start_seconds
        spans = [(command.source_start_seconds, command.source_end_seconds, 0.0, duration)]
        if multiple_windows:
            position_ms = 0
            spans = []
            for item in multiple_windows:
                start_ms, end_ms = item["start_ms"], item["end_ms"]
                next_position_ms = position_ms + end_ms - start_ms
                spans.append((start_ms / 1000, end_ms / 1000, position_ms / 1000, next_position_ms / 1000))
                position_ms = next_position_ms
            duration = position_ms / 1000
        source_media = {"asset_id": asset.id, "asset_updated_at": asset.updated_at.isoformat(),
            "source_ref": reference, "source_start_seconds": command.source_start_seconds,
            "source_end_seconds": command.source_end_seconds, "aspect_ratio": command.aspect_ratio,
            "preserve_audio": command.preserve_audio, "file_signature": signature}
        if multiple_windows:
            source_media["source_windows"] = [
                {"start_ms": item["start_ms"], "end_ms": item["end_ms"]} for item in multiple_windows
            ]
        if scene_proof is not None:
            source_media[MANUAL_SCENE_PROOF] = {
                "request_id": request_id, "actor": actor.identity_payload(), "structural": scene_proof,
            }
        plan = CreationPlan(id=plan_id, workspace_id=actor.workspace_id, goal=command.name.strip(),
            name=command.name.strip(), target_count=1, language="zh-CN", aspect_ratio=command.aspect_ratio,
            duration_target_seconds=duration, lipsync_quality="high", lipsync_model_id=LATENTSYNC_16_MODEL_ID,
            knowledge_references=[], source_references=[], selected_voice=None,
            pronunciation_references=[], approved_asset_count=1, approved_clip_count=0,
            material_rule_summary="按用户选择的顺序采用同一原片的区间；未进行自动选片或语义分析。" if multiple_windows
                else "用户明确选择的原视频区间；未进行自动选片或语义分析。",
            model_snapshot=[], confirmation_points=[], blockers=[], preflight_fingerprint=fingerprint,
            owner_user_id=reader, source_media=source_media,
            adoption={"kind": "delegated_system" if source is not None else "manual",
                      "operator": "system" if source is not None else "member", "member_id": reader,
                      "version": fingerprint, "authorization_source": authority})
        task = CreationTask(task_id, actor.workspace_id, plan_id, plan.name, "source_video_edit",
            stage="montage", stage_status="waiting_for_user", status="waiting_for_user",
            recovery_point="montage", owner_user_id=reader)
        audio = AudioTimeline(tracks=[])
        if command.preserve_audio:
            audio = AudioTimeline(tracks=[TimelineAudioTrack(id="audio-original", name="原声", role="original",
                clips=[TimelineAudioClip(id="audio-source" if not multiple_windows else f"audio-source-{index}",
                    source_ref=reference, name=asset.file_name, source_start_ms=round(start * 1000),
                    source_end_ms=round(end * 1000), timeline_start_ms=round(position * 1000))
                    for index, (start, end, position, _) in enumerate(spans, 1)])])
        montage = CreationTaskMontagePlan(id=montage_id, workspace_id=actor.workspace_id, task_id=task_id,
            script_id=None, script_title="", status="ready", cues=[],
            clips=[MontageClip(id="clip-source" if not multiple_windows else f"clip-source-{index}",
                cue_id=None, asset_id=asset.id, segment_id=None, source_path=reference, source_start_seconds=start,
                source_end_seconds=end, timeline_start_seconds=position, timeline_end_seconds=next_position,
                match_score=0, match_reasons=["用户明确选择原片区间"],
                needs_confirmation=False, role="a_roll", manually_selected=True, fit_mode="fit")
                for index, (start, end, position, next_position) in enumerate(spans, 1)],
            duration_seconds=duration, low_confidence_clip_count=0, aspect_ratio=command.aspect_ratio,
            audio_timeline=with_resource_audio_tracks(audio))
        with self.repository._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = self._receipt(conn, request_id, actor)
            if previous is not None:
                return replay(previous)
            if write_guard is not None:
                write_guard(conn)
            current = conn.execute(
                "SELECT payload,visibility,updated_at FROM material_assets WHERE workspace_id=? AND id=?",
                (actor.workspace_id, asset.id)).fetchone()
            claim = conn.execute("SELECT workspace_id FROM workspace_media_references WHERE reference=?",
                (reference,)).fetchone()
            self._member(conn, actor)
            if current is None or tuple(current) != asset_facts or claim is None or claim[0] != actor.workspace_id:
                raise SourceTaskConflict("源视频的修订、权限或登记在采用前已变化")
            if scene_proof is not None and (_manual_scene_proof(self.repository, conn, asset, reader,
                        start=command.source_start_seconds, end=command.source_end_seconds,
                        preserve_audio=command.preserve_audio) != scene_proof
                    or self.repository.material_source_files.material_copy_revision(path.stat()) != signature):
                raise SourceTaskConflict("原片权限、签名或场景检查点在采用前已变化")
            return self._publish(conn, plan, task, montage, version_id,
                event_id=event_id, request_id=request_id, inputs=inputs, source=authority)

    def create_evidence_cut(self, command: EvidenceSourceTaskCommand, actor: CreationExecutionActor, *,
                            source=None, write_guard=None):
        if (source is None or source.get("kind") != "conversation_input" or write_guard is None
                or any(source.get(key) for key in ("selected_window", "selected_windows", "selected_asset_id"))):
            raise SourceTaskConflict("自主选片需要本轮原始委托，且不能覆盖用户已固定的原片选择")
        request_id = str(UUID(command.request_id))
        inputs = {"request_id": request_id, "name": command.name, "aspect_ratio": command.aspect_ratio,
            "cuts": [{**{key: value for key, value in asdict(cut).items() if value is not None},
                      "expected_asset_updated_at": cut.expected_asset_updated_at.isoformat()}
                     for cut in command.cuts]}
        if command.duration_range_seconds is not None:
            inputs["duration_range_seconds"] = list(command.duration_range_seconds)
        if command.delivery_intent is not None:
            inputs["delivery_intent"] = command.delivery_intent
        fingerprint = hashlib.sha256(json.dumps({"inputs": inputs, "source": source},
            sort_keys=True, ensure_ascii=False).encode()).hexdigest()

        def replay(event):
            if event.payload["input_digest"] != fingerprint:
                raise SourceTaskConflict("原请求 UUID 已绑定其他源视频、区间或采用来源")
            return event.payload["receipt"]

        if (not command.name.strip() or command.aspect_ratio not in {"9:16", "16:9", "1:1"}
                or not 1 <= len(command.cuts) <= 12
                or any(not 0 <= cut.start_ms < cut.end_ms or not cut.reason.strip() for cut in command.cuts)):
            raise ValueError("自主选片需要每个镜头的有效区间和依据")
        reader = actor.user_id or actor.member_id
        bindings, adjusted = [], []
        with self.repository._connect() as conn:
            conn.execute("BEGIN")
            previous = self._receipt(conn, request_id, actor)
            if previous is not None:
                return replay(previous)
            self._member(conn, actor)
            for index, (proposed, cut) in enumerate(zip(command.cuts, command.adopted_cuts, strict=True), 1):
                binding = {"source_adoption_id": f"adoption-{index}",
                    "asset_id": cut.asset_id, "asset_updated_at": cut.expected_asset_updated_at.isoformat(),
                    "segment_id": cut.segment_id, "segment_version": cut.segment_version,
                    "source_start_seconds": cut.start_ms / 1000, "source_end_seconds": proposed.end_ms / 1000,
                    "preserve_audio": cut.preserve_audio, "reason": cut.reason.strip()}
                asset, segment, ref, _, signature = resolve_evidence_source(
                    self.repository, actor.workspace_id, reader, binding, connection=conn)
                if proposed.end_ms != cut.end_ms:
                    _require_evidence_in_shortened_cut(asset, segment, proposed, cut)
                    binding["source_end_seconds"] = cut.end_ms / 1000
                    adjusted.append({"source_adoption_id": binding["source_adoption_id"],
                        "source_start_ms": cut.start_ms, "proposed_end_ms": proposed.end_ms,
                        "minimum_end_ms": proposed.minimum_end_ms, "adopted_end_ms": cut.end_ms})
                start, end = binding["source_start_seconds"], binding["source_end_seconds"]
                visual = segment.understanding
                channels = [kind for kind, has_evidence in (
                    ("segment_description", segment.description.strip()),
                    ("segment_transcript", segment.transcript.strip()),
                    ("visual_sample", visual is not None and visual.status == "ready"
                        and any(start <= seconds < end for seconds in visual.sample_times)),
                    ("speech_observation", speech_text_for_range(asset.speech_analysis, start, end)),
                ) if has_evidence]
                if not channels:
                    raise SourceTaskConflict("所选区间缺少可回查的片段描述、画面或语音证据")
                binding.update(asset_updated_at=asset.updated_at.isoformat(), file_name=asset.file_name,
                    source_ref=ref, file_signature=signature, evidence={
                    "analysis_version": segment.analysis_version,
                    "source_revision": segment.source_revision,
                    "source_start_seconds": segment.start_seconds, "source_end_seconds": segment.end_seconds,
                    "channels": channels,
                })
                bindings.append(binding)
        verdict = self.verify_identity(actor)
        if verdict == "unknown":
            raise SourceTaskIdentityUnavailable("成员或设备身份暂不可核实，未创建原声任务")
        if verdict != "ready":
            raise PermissionError("当前成员或设备身份尚未核实，未创建原声任务")

        event_id = self._event_id(request_id, actor)
        key = event_id.removeprefix("source_task_")
        task_id, plan_id = f"task_source_{key}", f"plan_source_{key}"
        montage_id, version_id = f"montage_source_{key}", f"timeline_source_{key}"
        clips, original, position = [], [], 0
        for index, (cut, binding) in enumerate(zip(command.adopted_cuts, bindings, strict=True), 1):
            end = position + cut.end_ms - cut.start_ms
            clips.append(MontageClip(id=f"clip-source-{index}", cue_id=None, asset_id=cut.asset_id,
                segment_id=cut.segment_id, source_path=binding["source_ref"],
                source_start_seconds=binding["source_start_seconds"], source_end_seconds=binding["source_end_seconds"],
                timeline_start_seconds=position / 1000, timeline_end_seconds=end / 1000,
                match_score=0, match_reasons=[binding["reason"]], needs_confirmation=False,
                role="a_roll" if cut.preserve_audio else "b_roll", fit_mode="fit",
                source_adoption_id=binding["source_adoption_id"]))
            if cut.preserve_audio:
                original.append(TimelineAudioClip(id=f"audio-source-{index}", source_ref=binding["source_ref"],
                    name=binding["file_name"], source_start_ms=cut.start_ms, source_end_ms=cut.end_ms,
                    timeline_start_ms=position))
            position = end
        source_media = {"selections": bindings, "preserve_audio": bool(original), "aspect_ratio": command.aspect_ratio}
        if adjusted:
            proposed_ms = sum(cut.end_ms - cut.start_ms for cut in command.cuts)
            source_media["duration_adjustment"] = {
                "proposed_ms": proposed_ms, "adopted_ms": position, "shortened_ms": proposed_ms - position,
                "adjusted_cuts": adjusted,
            }
        plan = CreationPlan(id=plan_id, workspace_id=actor.workspace_id, goal=command.name.strip(),
            name=command.name.strip(), target_count=1, language="zh-CN", aspect_ratio=command.aspect_ratio,
            duration_target_seconds=position / 1000,
            duration_mode="approximate" if command.duration_range_seconds is not None else "exact",
            duration_range_seconds=command.duration_range_seconds, lipsync_quality="high", lipsync_model_id=LATENTSYNC_16_MODEL_ID,
            knowledge_references=[], source_references=[], selected_voice=None, pronunciation_references=[],
            approved_asset_count=len({cut.asset_id for cut in command.cuts}), approved_clip_count=len(clips),
            material_rule_summary="按委托目标和固定片段证据选用原片。",
            model_snapshot=[], confirmation_points=[], blockers=[], preflight_fingerprint=fingerprint,
            owner_user_id=reader, source_media=source_media,
            selected_material_asset_ids=list(dict.fromkeys(cut.asset_id for cut in command.cuts)),
            adoption={"kind": "delegated_system", "operator": "system", "member_id": reader,
                      "version": fingerprint, "authorization_source": source})
        task = CreationTask(task_id, actor.workspace_id, plan_id, plan.name, "source_video_edit",
            stage="montage", stage_status="waiting_for_user", status="waiting_for_user",
            recovery_point="montage", owner_user_id=reader)
        audio = AudioTimeline(tracks=[TimelineAudioTrack(id="audio-original", name="原声", role="original",
            clips=original)] if original else [])
        montage = CreationTaskMontagePlan(id=montage_id, workspace_id=actor.workspace_id, task_id=task_id,
            script_id=None, script_title="", status="ready", cues=[], clips=clips,
            duration_seconds=position / 1000, low_confidence_clip_count=0, aspect_ratio=command.aspect_ratio,
            audio_timeline=with_resource_audio_tracks(audio))
        with self.repository._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            previous = self._receipt(conn, request_id, actor)
            if previous is not None:
                return replay(previous)
            write_guard(conn)
            self._member(conn, actor)
            for binding in bindings:
                resolve_evidence_source(self.repository, actor.workspace_id, reader, binding, connection=conn)
            return self._publish(conn, plan, task, montage, version_id,
                event_id=event_id, request_id=request_id, inputs=inputs, source=source)
