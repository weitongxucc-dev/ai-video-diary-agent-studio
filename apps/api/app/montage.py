from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
import sqlite3
import stat
import subprocess
import threading
import time
from tempfile import TemporaryDirectory
from collections.abc import Callable
from dataclasses import replace, asdict, dataclass, field
from datetime import datetime
from decimal import Decimal, ROUND_CEILING
from io import BytesIO
from pathlib import Path
from typing import Literal
from uuid import uuid4

from PIL import Image, ImageDraw, ImageFont

from app.creation.duration_requirement import DurationRequirement, DurationConflict, SectionWindow, stream_duration_seconds
from app.creation.execution_input import ExecutionScriptHeader
from app.creation.reference_picture_order import (
    FRAME_RATE as REFERENCE_FRAME_RATE, reference_picture_ranges, require_reference_picture_frames, take_reference_picture,
)
from app.creation.script_contracts import CreationTaskScriptSection
from app.audio_timeline import AudioTimeline, FINITE_LOUDNESS_FILTER
from app.video_tracks import VideoTrack, default_video_tracks
from app.device_scheduler import DeviceScheduler, Grant
from app.host_resource_probes import (
    HostCapacity,
    Y4M_SERIAL_PICTURE_FORMAT,
    ResourceAdmission,
    ResourceAdmissionRejected,
    ResourceSamplingUnavailable,
    admit_resource, is_accelerated_export,
    sample_host_capacity,
)
from app.canvas import AspectRatio, canvas_size
from app.visual_effects import clip_playback_rate, clip_video_filters
from app.transitions import dissolve_frames, join_picture_filters
from app.graphic_overlays import validate_overlays, write_graphic_overlay
from app.font_coverage import resolve_subtitle_font as _resolve_subtitle_font
from app.media.picture_layers import picture_window_layer_arguments
from app.media.video_track_picture import (PictureSpan, black_picture_input, extend_visible_dissolve_sources,
    FULL_FRAME, needs_composition, picture_frame, picture_input_count, reject_layered_window,
    track_picture_spans, trim_picture_frames, video_overlay_count, visible_transition_frames)
from app.subtitle_schedule import subtitle_schedule, schedule_srt, narration_schedule
from app.material_speech import speech_text_for_range
from app.media_encoder import (DIRECT_EXPORT, SOFTWARE_H264, VideoEncoder, hardware_initialization_failed,
                               select_video_encoder)
from app.models import Episode, EpisodeStatus, ScriptPackage, utc_now
from app.production import (
    automatic_segment_eligible,
    MaterialAsset,
    MaterialSegment,
    ProductionBatch,
    ProductionProfile,
    effective_segment_usage_role,
)
from app.creation.script_contracts import CreationTaskScript
from app.video import SUPPORTED_VIDEO_EXTENSIONS
from app.visual_semantics import VisualSemanticError, VisualSemanticProvider

MontagePlanStatus = Literal[
    "waiting_for_user",
    "ready",
    "rendering",
    "rendered",
    "failed",
]

logger = logging.getLogger(__name__)


class MontageRenderError(OSError):
    """A failed ffmpeg/ffprobe boundary with actionable process evidence."""

    def __init__(self, *, tool: str, exit_code: int, stderr: str) -> None:
        self.tool = tool
        self.exit_code = exit_code
        self.stderr = stderr.strip() or "(no stderr produced)"
        super().__init__(
            f"{tool} exited with code {exit_code}: {self.stderr}"
        )


@dataclass
class NarrationCue:
    id: str
    source_section_id: str
    text: str
    duration_seconds: float
    narration_segment_id: str = ""
    timeline_start_seconds: float | None = None
    subtitle_emphasis: list[str] = field(default_factory=list)
    subtitle_style: dict[str, object] = field(default_factory=dict)
    subtitle_emphasis_ranges: list[tuple[int, int]] | None = None


@dataclass
class MontageClip:
    id: str
    cue_id: str | None
    asset_id: str
    segment_id: str | None
    source_path: str
    source_start_seconds: float
    source_end_seconds: float
    timeline_start_seconds: float
    timeline_end_seconds: float
    match_score: float
    match_reasons: list[str]
    needs_confirmation: bool
    role: Literal["a_roll", "b_roll"] = "b_roll"
    locked: bool = False
    manually_selected: bool = False
    person_render_id: str | None = None
    fit_mode: Literal["fill", "fit"] = "fill"
    crop_x: float = 0.5
    crop_y: float = 0.5
    visual_effects: dict[str, float] = field(default_factory=dict)
    transition_in_seconds: float = 0
    fade_envelope_rate: float = 1
    fade_envelope_offset_frames: float = 0
    fade_envelope_duration_frames: float | None = None
    source_adoption_id: str | None = None
    video_track_id: str = "v1"
    linked_audio_clip_ids: list[str] = field(default_factory=list)
    compositing: Literal["replace", "overlay"] = "replace"
    layout: dict[str, float] | None = None


@dataclass
class MontagePlan:
    id: str
    workspace_id: str
    batch_id: str
    episode_id: str
    script_title: str
    status: MontagePlanStatus
    cues: list[NarrationCue]
    clips: list[MontageClip]
    duration_seconds: float
    low_confidence_clip_count: int
    narration_audio_path: str | None = None
    output_path: str | None = None
    subtitle_path: str | None = None
    message: str = ""
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)


@dataclass
class CreationTaskMontagePlan:
    id: str
    workspace_id: str
    task_id: str
    script_id: str | None
    script_title: str
    status: MontagePlanStatus
    cues: list[NarrationCue]
    clips: list[MontageClip]
    duration_seconds: float
    low_confidence_clip_count: int
    presenter_share_target: int = 0
    aspect_ratio: AspectRatio = "9:16"
    narration_audio_path: str | None = None
    output_path: str | None = None
    subtitle_path: str | None = None
    message: str = ""
    graphic_overlays: list[dict] = field(default_factory=list)
    audio_timeline: AudioTimeline | None = None
    video_tracks: list[VideoTrack] = field(default_factory=default_video_tracks)
    # 人物镜头排序把原本没有音轨的方案第一次按来源分成多段；该方案此前的整片 loudnorm 是对
    # 整条配音源做的，标记表示这次响度要落在混音里的整源上，而不是分段后再在母线上补一次。
    # 已经有自定义音轨的方案本来就是省略 loudnorm 的，不受此标记影响。
    narration_linkage_created_audio_timeline: bool = False
    delivery_window: dict | None = None
    duration_requirement: dict | None = None
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)


class MontageRepository:
    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path).expanduser()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS production_montage_plans (
                    id TEXT PRIMARY KEY,
                    workspace_id TEXT NOT NULL,
                    batch_id TEXT NOT NULL,
                    episode_id TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_montage_workspace_batch
                    ON production_montage_plans(workspace_id, batch_id, updated_at DESC);
                """
            )

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.database_path)
        conn.row_factory = sqlite3.Row
        return conn

    def get(self, workspace_id: str, plan_id: str) -> MontagePlan:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT payload FROM production_montage_plans
                WHERE workspace_id = ? AND id = ?
                """,
                (workspace_id, plan_id),
            ).fetchone()
        if row is None:
            raise KeyError(plan_id)
        return _plan_from_payload(json.loads(str(row["payload"])))

    def list_for_batch(self, workspace_id: str, batch_id: str) -> list[MontagePlan]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload FROM production_montage_plans
                WHERE workspace_id = ? AND batch_id = ?
                ORDER BY updated_at DESC
                """,
                (workspace_id, batch_id),
            ).fetchall()
        return [_plan_from_payload(json.loads(str(row["payload"]))) for row in rows]

    def recent(self, workspace_id: str, limit: int = 12) -> list[MontagePlan]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT payload FROM production_montage_plans
                WHERE workspace_id = ? ORDER BY updated_at DESC LIMIT ?
                """,
                (workspace_id, max(1, min(limit, 50))),
            ).fetchall()
        return [_plan_from_payload(json.loads(str(row["payload"]))) for row in rows]


class MontagePlanner:
    """Build a traceable script-to-shot plan from approved material metadata.

    This planner is deliberately conservative: filename, transcript and human or
    model supplied visual descriptions are evidence. A duration-only fallback is
    retained for review, but never marked ready for unattended rendering.
    """

    def __init__(
        self,
        semantic_provider: VisualSemanticProvider | None = None,
        visual_feature_loader: Callable[[str, str, str], list[float] | None]
        | None = None,
        semantic_auto_confirm_threshold: float | None = None,
    ) -> None:
        self.semantic_provider = semantic_provider
        self.visual_feature_loader = visual_feature_loader
        # Automatic acceptance stays disabled until a real-material benchmark
        # establishes a product-specific threshold. Vectors may rank clips now,
        # but semantic-only matches still require human confirmation.
        self.semantic_auto_confirm_threshold = semantic_auto_confirm_threshold

    def build(
        self,
        *,
        workspace_id: str,
        batch: ProductionBatch,
        episode: Episode,
        profile: ProductionProfile,
        assets: list[MaterialAsset],
        narration_audio_path: str | None = None,
        narration_duration_seconds: float | None = None,
    ) -> MontagePlan:
        if batch.workspace_id != workspace_id or episode.workspace_id != workspace_id:
            raise ValueError("批次或 Episode 不属于当前工作区")
        if batch.status == "blocked":
            raise ValueError("生产批次仍被基础配置阻断")
        if episode.script is None or episode.status not in _SCRIPT_APPROVED_STATUSES:
            raise ValueError("只有已确认文案的 Episode 才能生成混剪计划")

        b_roll_candidates = [
            (asset, segment)
            for asset in assets
            if asset.workspace_id == workspace_id
            for segment in asset.segments
            if automatic_segment_eligible(asset, segment, workspace_id)
            and effective_segment_usage_role(asset, segment) == "b_roll"
            and segment.end_seconds - segment.start_seconds >= 0.75
        ]
        if not b_roll_candidates:
            raise ValueError("可用素材库中没有可自动选用的补充镜头")
        a_roll_candidates = [
            (asset, segment)
            for asset in assets
            if asset.workspace_id == workspace_id
            for segment in asset.segments
            if automatic_segment_eligible(asset, segment, workspace_id)
            and effective_segment_usage_role(asset, segment) == "a_roll"
            and segment.end_seconds - segment.start_seconds >= 0.75
        ]

        cues = _build_cues(
            episode.script,
            min_seconds=profile.target_duration_min_seconds,
            max_seconds=profile.target_duration_max_seconds,
            narration_duration_seconds=narration_duration_seconds,
        )
        cue_vectors, segment_vectors, semantic_note = self._semantic_vectors(
            workspace_id,
            cues,
            b_roll_candidates,
        )
        clips: list[MontageClip] = []
        segment_usage: dict[str, int] = {}
        asset_usage: dict[str, int] = {}
        timeline_cursor = 0.0

        for cue_index, cue in enumerate(cues):
            use_a_roll = bool(a_roll_candidates) and (
                cue_index == 0 or cue_index == len(cues) - 1
            )
            if use_a_roll:
                duration_candidates = [
                    item
                    for item in a_roll_candidates
                    if item[1].end_seconds - item[1].start_seconds >= cue.duration_seconds
                ]
                if not duration_candidates:
                    raise ValueError("A-roll 镜头时长不足，无法完整覆盖对应旁白")
                asset, segment = min(
                    duration_candidates,
                    key=lambda item: (
                        asset_usage.get(item[0].id, 0),
                        segment_usage.get(item[1].id, 0),
                        item[1].start_seconds,
                    ),
                )
                score = 1.0
                lexical_score = 1.0
                visual_score = None
                reasons = [
                    "人物主镜头作为叙事锚点",
                    "片头或片尾保留人物出镜",
                ]
                role: Literal["a_roll", "b_roll"] = "a_roll"
            else:
                duration_candidates = [
                    item
                    for item in b_roll_candidates
                    if item[1].end_seconds - item[1].start_seconds >= cue.duration_seconds
                ]
                if not duration_candidates:
                    raise ValueError("B-roll 镜头时长不足，无法完整覆盖对应旁白")
                ranked = sorted(
                    (
                        _score_candidate(
                            cue,
                            asset,
                            segment,
                            segment_usage.get(segment.id, 0),
                            asset_usage.get(asset.id, 0),
                            visual_score=_cosine_similarity(
                                cue_vectors.get(cue.id),
                                segment_vectors.get(segment.id),
                            ),
                        )
                        for asset, segment in duration_candidates
                    ),
                    key=lambda item: item[0],
                    reverse=True,
                )
                score, lexical_score, visual_score, asset, segment, reasons = ranked[0]
                role = "b_roll"
            if role == "b_roll" and visual_score is None:
                reasons.append(semantic_note or "该片段缺少可用的当前模型视觉向量，仅按素材文字与时长推荐")
            clip_duration = round(cue.duration_seconds, 3)
            semantic_confirmed = (
                visual_score is not None
                and self.semantic_auto_confirm_threshold is not None
                and visual_score >= self.semantic_auto_confirm_threshold
            )
            needs_confirmation = (
                role == "b_roll"
                and lexical_score < 0.12
                and not semantic_confirmed
            )
            clips.append(
                MontageClip(
                    id=f"clip_{uuid4().hex[:10]}",
                    cue_id=cue.id,
                    asset_id=asset.id,
                    segment_id=segment.id,
                    source_path=asset.path,
                    source_start_seconds=segment.start_seconds,
                    source_end_seconds=round(segment.start_seconds + clip_duration, 3),
                    timeline_start_seconds=round(timeline_cursor, 3),
                    timeline_end_seconds=round(timeline_cursor + clip_duration, 3),
                    match_score=round(score, 3),
                    match_reasons=reasons,
                    needs_confirmation=needs_confirmation,
                    role=role,
                )
            )
            timeline_cursor += clip_duration
            segment_usage[segment.id] = segment_usage.get(segment.id, 0) + 1
            asset_usage[asset.id] = asset_usage.get(asset.id, 0) + 1

        low_confidence_count = sum(clip.needs_confirmation for clip in clips)
        status: MontagePlanStatus = "ready" if low_confidence_count == 0 else "waiting_for_user"
        return MontagePlan(
            id=f"montage_{uuid4().hex[:10]}",
            workspace_id=workspace_id,
            batch_id=batch.id,
            episode_id=episode.id,
            script_title=(episode.script.title_options[0] if episode.script.title_options else "未命名成片"),
            status=status,
            cues=cues,
            clips=clips,
            duration_seconds=round(timeline_cursor, 3),
            low_confidence_clip_count=low_confidence_count,
            narration_audio_path=narration_audio_path,
            message=(
                "镜头均有文案或画面语义依据，可以进入渲染。"
                if status == "ready"
                else f"有 {low_confidence_count} 个低置信镜头需要确认或补充画面描述。"
            ),
        )

    def build_for_creation_task(
        self,
        *,
        workspace_id: str,
        task_id: str,
        script: CreationTaskScript,
        profile: ProductionProfile,
        duration_target_seconds: int,
        assets: list[MaterialAsset],
        media_reference_for_asset: Callable[[str], str],
        narration_audio_path: str,
        narration_duration_seconds: float,
        narration_segment_ids_by_section: dict[str, str] | None = None,
        narration_segment_durations_by_section: dict[str, float] | None = None,
        person_render_by_section: dict[str, tuple[str, float]] | None = None,
        presenter_share_target: int = 0,
        delivery_windows=None,
    ) -> CreationTaskMontagePlan:
        prepared = self.prepare_creation_inputs(
            lambda: iter(script.sections), profile=profile, duration_target_seconds=duration_target_seconds,
            narration_duration_seconds=narration_duration_seconds,
            narration_segment_ids_by_section=narration_segment_ids_by_section,
            narration_segment_durations_by_section=narration_segment_durations_by_section)
        return self.build_for_creation_inputs(workspace_id=workspace_id, task_id=task_id,
            script_header=script, prepared=prepared, assets=assets,
            media_reference_for_asset=media_reference_for_asset, narration_audio_path=narration_audio_path,
            person_render_by_section=person_render_by_section, presenter_share_target=presenter_share_target,
            delivery_windows=delivery_windows)

    @staticmethod
    def prepare_creation_inputs(section_reader, *, profile, duration_target_seconds,
                                narration_duration_seconds, narration_segment_ids_by_section,
                                narration_segment_durations_by_section):
        """Prepare real captions and semantic queries inside the source snapshot."""
        cues = _build_creation_section_cues(None, section_reader=section_reader,
            min_seconds=profile.target_duration_min_seconds, max_seconds=duration_target_seconds,
            narration_duration_seconds=narration_duration_seconds,
            narration_segment_ids_by_section=narration_segment_ids_by_section,
            narration_segment_durations_by_section=narration_segment_durations_by_section)
        grouped = {}
        for cue in cues:
            grouped.setdefault(cue.source_section_id, []).append(cue)
        visual_cues, visual_requirements = [], {}
        for section in section_reader():
            section_cues = grouped.get(section.id)
            if section_cues:
                visual_cues.append(replace(section_cues[0], text=section.content,
                    duration_seconds=round(sum(cue.duration_seconds for cue in section_cues), 3)))
                visual_requirements[section.id] = section.visual_prompt.strip()
        return cues, visual_cues, visual_requirements

    def build_for_creation_inputs(self, *, workspace_id, task_id, script_header, prepared,
                                  assets, media_reference_for_asset, narration_audio_path,
                                  person_render_by_section=None, presenter_share_target=0, delivery_windows=None,
                                  reference_order=None, reference_offset_frames=0):
        self._validate_creation_planning_source(workspace_id, task_id, script_header, narration_audio_path)
        cues, visual_cues, visual_requirements = prepared
        return self._build_creation_plan(
            workspace_id=workspace_id, task_id=task_id, script_id=script_header.id, script_title=script_header.title,
            cues=cues, visual_cues=visual_cues, visual_requirements=visual_requirements, assets=assets,
            media_reference_for_asset=media_reference_for_asset, narration_audio_path=narration_audio_path,
            person_render_by_section=person_render_by_section, presenter_share_target=presenter_share_target,
            delivery_windows=delivery_windows, reference_order=reference_order, reference_offset_frames=reference_offset_frames)

    def build_for_creation_section(
        self, *, workspace_id: str, task_id: str, script_header: ExecutionScriptHeader,
        section: CreationTaskScriptSection, profile: ProductionProfile, duration_target_seconds: int,
        assets: list[MaterialAsset], media_reference_for_asset: Callable[[str], str],
        narration_audio_path: str, narration_duration_seconds: float,
        narration_segment_id: str, delivery_window: SectionWindow, reference_order=None, reference_offset_frames=0,
    ) -> CreationTaskMontagePlan:
        """Plan one selected section; the header still describes the real script."""
        prepared = self.prepare_creation_inputs(lambda: iter((section,)), profile=profile,
            duration_target_seconds=duration_target_seconds, narration_duration_seconds=narration_duration_seconds,
            narration_segment_ids_by_section={section.id: narration_segment_id},
            narration_segment_durations_by_section={section.id: narration_duration_seconds})
        return self.build_for_creation_inputs(workspace_id=workspace_id, task_id=task_id,
            script_header=script_header, prepared=prepared, assets=assets,
            media_reference_for_asset=media_reference_for_asset, narration_audio_path=narration_audio_path,
            delivery_windows=(delivery_window,), reference_order=reference_order, reference_offset_frames=reference_offset_frames)

    @staticmethod
    def _validate_creation_planning_source(workspace_id, task_id, script, narration_audio_path):
        if script.workspace_id != workspace_id or script.task_id != task_id:
            raise ValueError("文案不属于当前创作任务")
        if script.selection_status != "confirmed":
            raise ValueError("只有已确认文案才能生成剪辑计划")
        if not narration_audio_path.startswith("narration://artifact/"):
            raise ValueError("剪辑计划必须引用已持久化的创作任务配音")

    def _build_creation_plan(
        self, *, workspace_id, task_id, script_id, script_title, cues, visual_cues, visual_requirements, assets,
        media_reference_for_asset, narration_audio_path, person_render_by_section,
        presenter_share_target, delivery_windows, reference_order=None, reference_offset_frames=0,
    ) -> CreationTaskMontagePlan:
        b_roll_candidates = [
            (asset, segment)
            for asset in assets
            if reference_order is None and asset.workspace_id == workspace_id
            for segment in asset.segments
            if automatic_segment_eligible(asset, segment, workspace_id)
            and effective_segment_usage_role(asset, segment) == "b_roll"
            and segment.end_seconds - segment.start_seconds >= 0.75
        ]
        cues_by_section: dict[str, list[NarrationCue]] = {}
        for cue in cues:
            cues_by_section.setdefault(cue.source_section_id, []).append(cue)
        if delivery_windows is not None:
            windows = {window.section_id: window for window in delivery_windows}
            shifted = []
            for section_id, section_cues in cues_by_section.items():
                window = windows[section_id]
                speech = sum(cue.duration_seconds for cue in section_cues)
                if speech > window.duration_seconds + .001:
                    raise DurationConflict("真实配音超过本段画面窗口，须按实测重新规划未采用窗口或重确认受影响画面。")
                # Caption durations are emitted on the millisecond clock above;
                # audio_timeline places these same sections using integer milliseconds.
                at_ms = round(window.start_seconds * 1000)
                for cue in section_cues:
                    shifted.append(replace(cue, timeline_start_seconds=at_ms / 1000))
                    at_ms += round(cue.duration_seconds * 1000)
            cues = shifted
            visual_cues = [replace(cue, duration_seconds=windows[cue.source_section_id].duration_seconds)
                           for cue in visual_cues]
        person_render_by_section = person_render_by_section or {}
        if reference_order is not None and delivery_windows is None:
            raise DurationConflict("按参考片顺序需要已核实的各段交付时长。")
        if reference_order is None and not b_roll_candidates and any(cue.source_section_id not in person_render_by_section for cue in visual_cues):
            error = DurationConflict if delivery_windows is not None else ValueError
            raise error("可用素材库中没有可自动选用的补充画面，无法覆盖未露脸的配音段落")
        # Use the confirmed visual requirement for retrieval; narration remains
        # unchanged for audio and subtitles. These projections are never persisted.
        retrieval_cues = {
            cue.id: replace(cue, text=visual_requirements.get(cue.source_section_id) or cue.text)
            for cue in visual_cues
        }
        if reference_order is None:
            cue_vectors, segment_vectors, semantic_note = self._semantic_vectors(
                workspace_id, list(retrieval_cues.values()), b_roll_candidates)
        else:
            ordered_ranges = reference_picture_ranges(workspace_id, assets,
                reference_order.asset_ids, reference_order.source_start_seconds)
            needed_frames = sum(round(window.end_seconds * REFERENCE_FRAME_RATE)
                - round(window.start_seconds * REFERENCE_FRAME_RATE)
                for window in windows.values() if window.section_id not in person_render_by_section)
            require_reference_picture_frames(ordered_ranges, reference_offset_frames, needed_frames)
        clips: list[MontageClip] = []
        segment_usage: dict[str, int] = {}
        asset_usage: dict[str, int] = {}
        timeline_cursor = 0.0
        person_source_cursor: dict[str, float] = {}
        source_ranges = []
        covered = {}
        if delivery_windows is not None and reference_order is None:
            for asset, segment in sorted(b_roll_candidates, key=lambda item: (item[0].id, item[1].start_seconds, item[1].end_seconds)):
                begin = max(segment.start_seconds, covered.get(asset.id, segment.start_seconds))
                if begin < segment.end_seconds:
                    source_ranges.append([asset, segment, begin, segment.end_seconds])
                    covered[asset.id] = segment.end_seconds
            needed = sum(cue.duration_seconds for cue in visual_cues if cue.source_section_id not in person_render_by_section)
            available = sum(end - begin for _asset, _segment, begin, end in source_ranges)
            needed_frames = round(needed * 30)
            capacities = [math.floor((end - begin) * 30 + 1e-9) for _asset, _segment, begin, end in source_ranges]
            if sum(capacities) >= needed_frames:
                for item, capacity in zip(source_ranges, capacities):
                    item.extend([capacity, 1.0])
            else:
                total, previous = 0.0, 0
                for item in source_ranges:
                    length = item[3] - item[2]
                    total += length
                    end_frame = round(needed_frames * total / available) if available else 0
                    capacity = end_frame - previous
                    item.extend([capacity, length * 30 / capacity if capacity else 1.0])
                    previous = end_frame
            if any(item[5] < .25 for item in source_ranges) or not source_ranges and needed_frames:
                raise DurationConflict("授权动态素材不足以覆盖目标时长；请补充素材或明确调整时长，不循环或冻结画面")
        for cue in visual_cues:
            if delivery_windows is not None:
                timeline_cursor = windows[cue.source_section_id].start_seconds
            clip_duration = (windows[cue.source_section_id].end_seconds - timeline_cursor
                             if delivery_windows is not None else round(cue.duration_seconds, 3))
            if cue.source_section_id in person_render_by_section:
                render_id, render_duration = person_render_by_section[cue.source_section_id]
                source_start = person_source_cursor.get(cue.source_section_id, 0.0)
                source_end = round(source_start + clip_duration, 3)
                if source_end > render_duration + 1 / 30:
                    raise ValueError("人物口型输出不足以覆盖露脸段落")
                clips.append(MontageClip(
                    id=f"clip_{uuid4().hex[:10]}", cue_id=cue.id,
                    asset_id=f"person:{render_id}", segment_id=cue.narration_segment_id,
                    source_path=f"person-render://{render_id}",
                    source_start_seconds=round(source_start, 3),
                    source_end_seconds=min(source_end, render_duration),
                    timeline_start_seconds=round(timeline_cursor, 3),
                    timeline_end_seconds=round(timeline_cursor + clip_duration, 3),
                    match_score=1.0,
                    match_reasons=["按当前配音生成口型", f"露脸目标 {presenter_share_target}%"],
                    needs_confirmation=False, role="a_roll", person_render_id=render_id,
                ))
                person_source_cursor[cue.source_section_id] = source_end
                timeline_cursor += clip_duration
                continue
            if reference_order is not None:
                start_frame = round(timeline_cursor * REFERENCE_FRAME_RATE)
                end_frame = round(windows[cue.source_section_id].end_seconds * REFERENCE_FRAME_RATE)
                spans = take_reference_picture(ordered_ranges, reference_offset_frames, end_frame - start_frame)
                for span in spans:
                    frames = span.end_frame - span.start_frame
                    clips.append(MontageClip(
                        id=f"clip_{uuid4().hex[:10]}", cue_id=cue.id,
                        asset_id=span.asset.id, segment_id=span.segment.id,
                        source_path=media_reference_for_asset(span.asset.id),
                        source_start_seconds=span.start_frame / REFERENCE_FRAME_RATE,
                        source_end_seconds=span.end_frame / REFERENCE_FRAME_RATE,
                        timeline_start_seconds=start_frame / REFERENCE_FRAME_RATE,
                        timeline_end_seconds=(start_frame + frames) / REFERENCE_FRAME_RATE,
                        match_score=1.0, match_reasons=["按本作品确认的参考片顺序"], needs_confirmation=False, role="b_roll",
                    ))
                    start_frame += frames
                    reference_offset_frames += frames
                timeline_cursor = windows[cue.source_section_id].end_seconds
                continue
            if delivery_windows is not None:
                end = windows[cue.source_section_id].end_seconds
                while timeline_cursor < end - .0005:
                    available = [item for item in source_ranges if item[4] > 0]
                    if not available:
                        raise DurationConflict("授权动态源区间已用尽，不能循环补足时长")
                    ranked = sorted(((_score_candidate(retrieval_cues[cue.id], asset, segment,
                        segment_usage.get(segment.id, 0), asset_usage.get(asset.id, 0),
                        visual_score=_cosine_similarity(cue_vectors.get(cue.id), segment_vectors.get(segment.id)),
                        visual_only=True), item) for item in available for asset, segment in [item[:2]]),
                        key=lambda item: item[0][0], reverse=True)
                    (score, lexical_score, visual_score, asset, segment, reasons), selected = ranked[0]
                    begin, visual_rate = selected[2], selected[5]
                    frames = min(round((end - timeline_cursor) * 30), selected[4])
                    if frames < 1:
                        raise DurationConflict("画面区间不足一个输出帧，须重新确认目标窗口")
                    stop = min(end, (round(timeline_cursor * 30) + frames) / 30)
                    source_end = min(selected[3], begin + frames / 30 * visual_rate)
                    selected[2] = source_end
                    selected[4] -= frames
                    reasons.insert(0, f"画面要求：{retrieval_cues[cue.id].text}")
                    if visual_rate < 1:
                        reasons.insert(0, f"仅画面 {visual_rate:.4f} 倍播放以满足目标时长；原配音不变，请确认节奏")
                    semantic_confirmed = (visual_score is not None and self.semantic_auto_confirm_threshold is not None
                        and visual_score >= self.semantic_auto_confirm_threshold)
                    clips.append(MontageClip(id=f"clip_{uuid4().hex[:10]}", cue_id=cue.id,
                        asset_id=asset.id, segment_id=segment.id, source_path=media_reference_for_asset(asset.id),
                        source_start_seconds=begin, source_end_seconds=source_end,
                        timeline_start_seconds=timeline_cursor, timeline_end_seconds=stop,
                        match_score=round(score, 3), match_reasons=reasons,
                        needs_confirmation=visual_rate < 1 or lexical_score < .12 and not semantic_confirmed,
                        role="b_roll"))
                    timeline_cursor = stop
                    segment_usage[segment.id] = segment_usage.get(segment.id, 0) + 1
                    asset_usage[asset.id] = asset_usage.get(asset.id, 0) + 1
                continue
            # Source talking-head footage is not aligned with generated narration.
            duration_candidates = [
                item for item in b_roll_candidates
                if item[1].end_seconds - item[1].start_seconds >= cue.duration_seconds
            ]
            if not duration_candidates:
                raise ValueError("B-roll 镜头时长不足，无法完整覆盖对应旁白")
            ranked = sorted(
                (_score_candidate(
                    retrieval_cues[cue.id], asset, segment,
                    segment_usage.get(segment.id, 0), asset_usage.get(asset.id, 0),
                    visual_score=_cosine_similarity(cue_vectors.get(cue.id), segment_vectors.get(segment.id)),
                    visual_only=True,
                ) for asset, segment in duration_candidates),
                key=lambda item: item[0], reverse=True,
            )
            score, lexical_score, visual_score, asset, segment, reasons = ranked[0]
            reasons.insert(0, f"画面要求：{retrieval_cues[cue.id].text}")
            observation = segment.understanding
            if observation and observation.status == "ready":
                actions = [fact for fact in observation.facts if fact["kind"] == "action"
                    and len({time for time in fact["sample_times"]
                        if segment.start_seconds <= time < segment.start_seconds + cue.duration_seconds}) >= 2]
                reasons.extend(
                    f"局部动作观察：{fact['text']}（原片 "
                    + "、".join(f"{time:.2f}秒" for time in fact["sample_times"]
                        if segment.start_seconds <= time < segment.start_seconds + cue.duration_seconds)
                    + "）" for fact in actions)
                if not actions:
                    reasons.append("选取区间缺少多帧动作证据；物体相似不代表动作符合")
                reasons.extend(f"画面未确认：{item}" for item in observation.unknowns)
            else:
                reasons.append("缺少本地多帧画面观察；尚未核验动作要求")
            role: Literal["a_roll", "b_roll"] = "b_roll"
            if role == "b_roll" and visual_score is None:
                reasons.append(semantic_note or "该片段缺少可用的当前模型视觉向量，仅按素材文字与时长推荐")
            semantic_confirmed = (
                visual_score is not None
                and self.semantic_auto_confirm_threshold is not None
                and visual_score >= self.semantic_auto_confirm_threshold
            )
            needs_confirmation = (
                role == "b_roll" and lexical_score < 0.12 and not semantic_confirmed
            )
            clips.append(
                MontageClip(
                    id=f"clip_{uuid4().hex[:10]}",
                    cue_id=cue.id,
                    asset_id=asset.id,
                    segment_id=segment.id,
                    source_path=media_reference_for_asset(asset.id),
                    source_start_seconds=segment.start_seconds,
                    source_end_seconds=round(segment.start_seconds + clip_duration, 3),
                    timeline_start_seconds=round(timeline_cursor, 3),
                    timeline_end_seconds=round(timeline_cursor + clip_duration, 3),
                    match_score=round(score, 3),
                    match_reasons=reasons,
                    needs_confirmation=needs_confirmation,
                    role=role,
                )
            )
            timeline_cursor += clip_duration
            segment_usage[segment.id] = segment_usage.get(segment.id, 0) + 1
            asset_usage[asset.id] = asset_usage.get(asset.id, 0) + 1
        low_confidence_count = sum(clip.needs_confirmation for clip in clips)
        status: MontagePlanStatus = (
            "ready" if low_confidence_count == 0 else "waiting_for_user"
        )
        return CreationTaskMontagePlan(
            id=f"task_montage_{uuid4().hex[:10]}",
            workspace_id=workspace_id,
            task_id=task_id,
            script_id=script_id,
            script_title=script_title,
            status=status,
            cues=cues,
            clips=clips,
            duration_seconds=round(timeline_cursor, 3),
            low_confidence_clip_count=low_confidence_count,
            presenter_share_target=presenter_share_target,
            narration_audio_path=narration_audio_path,
            message=(
                "已按本作品确认的参考片顺序安排画面。" if reference_order is not None
                else "镜头均有文案或画面语义依据，可以进入渲染。"
                if status == "ready"
                else f"有 {low_confidence_count} 个低置信镜头需要确认或替换。"
            ),
        )

    def _semantic_vectors(
        self,
        workspace_id: str,
        cues: list[NarrationCue],
        candidates: list[tuple[MaterialAsset, MaterialSegment]],
    ) -> tuple[dict[str, list[float]], dict[str, list[float]], str]:
        provider = self.semantic_provider
        loader = self.visual_feature_loader
        if provider is None or loader is None or not provider.ready:
            return {}, {}, "本地视觉语义未就绪，本次仅按素材文字与时长推荐"
        try:
            text_vectors = provider.embed_texts([cue.text for cue in cues])
        except (OSError, ValueError, VisualSemanticError):
            return {}, {}, "本地视觉语义计算失败，本次仅按素材文字与时长推荐"
        if len(text_vectors) != len(cues):
            return {}, {}, "本地视觉语义结果数量不符，本次仅按素材文字与时长推荐"
        cue_vectors = {
            cue.id: vector for cue, vector in zip(cues, text_vectors, strict=True)
        }
        segment_vectors: dict[str, list[float]] = {}
        for _asset, segment in candidates:
            vector = loader(workspace_id, segment.id, provider.model_id)
            if vector:
                segment_vectors[segment.id] = vector
        return cue_vectors, segment_vectors, ""


def admit_creation_render(*, source_duration_s: float, input_count: int,
                          cpu_threads: int, wall_clock_s: float,
                          capacity: HostCapacity | None = None) -> ResourceAdmission:
    """Admit a bounded CPU render through the SCHED ``creation_render`` registry.

    The declared dimensions use the registry's field semantics: source duration,
    input clip count, requested encoder threads, and the wall-clock budget. An
    undeclared field, an over-limit value, a type mismatch, or a missing field
    raises :class:`ResourceAdmissionRejected` with a readable reason; a host
    sample that cannot complete raises :class:`ResourceSamplingUnavailable`
    instead of fabricating a budget.
    """
    if capacity is None:
        capacity = sample_host_capacity()
    return admit_resource("creation_render", {
        "source_duration_s": source_duration_s,
        "input_count": input_count,
        "cpu_threads": cpu_threads,
        "wall_clock_s": wall_clock_s,
    }, capacity=capacity)


def bounded_render_command(command, threads, max_output_bytes):
    """Use the same decoder/filter/encoder limits in rendering and calibration."""
    bounded = []
    for argument in command:
        if argument == '-i':
            bounded.extend(['-threads', str(threads)])
        bounded.append(argument)
    bounded[2:2] = ['-filter_threads', str(threads), '-filter_complex_threads', str(threads)]
    bounded[-1:-1] = ['-threads:v', str(threads), '-threads:a', str(threads), '-fs', str(max_output_bytes)]
    return bounded


def _seek_visible_clip(clip, span, transition_handle):
    count = span.end - span.start + transition_handle
    rate = clip_playback_rate(clip)
    start = clip.source_start_seconds + span.offset * rate / 30
    end = min(clip.source_end_seconds, start + count * rate / 30)
    envelope_frames = clip.fade_envelope_duration_frames
    if envelope_frames is None:
        envelope_frames = picture_frame(clip.timeline_end_seconds) - picture_frame(clip.timeline_start_seconds)
    return replace(clip, source_start_seconds=start, source_end_seconds=end,
                   timeline_start_seconds=span.start / 30, timeline_end_seconds=(span.start + count) / 30,
                   fade_envelope_duration_frames=envelope_frames,
                   fade_envelope_offset_frames=clip.fade_envelope_offset_frames + span.offset * clip.fade_envelope_rate)


def _direct_picture_filters(clip, width, height, *, original_rate=None):
    recipe = clip_video_filters(clip, width=width, height=height, select_before_framing=True,
                                original_rate=original_rate)
    # Select 30 fps before expensive framing. The spatial filters are frame-local.
    spatial, separator, clock = recipe.partition(",setpts=(PTS-STARTPTS)/")
    if separator:
        rate, _, tail = clock.partition(",fps=30,")
        recipe = f"setpts=(PTS-STARTPTS)/{rate},fps=30,{spatial},{tail}"
    ratio = "decrease" if clip.fit_mode == "fit" else "increase"
    prefix = f"force_original_aspect_ratio={ratio}"
    return recipe.replace(prefix, f"{prefix}:reset_sar=1", 1)


def _voice_cut_fades(timeline: AudioTimeline | None) -> list[str]:
    """Apply 20 ms edge fades on the sample clock where speech is isolated."""
    if timeline is None:
        return []
    active = [clip for track in timeline.tracks if not track.muted for clip in track.clips if not clip.muted]
    cuts = set()
    for track in timeline.tracks:
        if track.muted or track.role not in {"original", "narration"}:
            continue
        clips = sorted((clip for clip in track.clips if not clip.muted), key=lambda clip: clip.timeline_start_ms)
        for left, right in zip(clips, clips[1:]):
            cut = right.timeline_start_ms
            if (left.timeline_start_ms + left.duration_ms != cut or min(left.duration_ms, right.duration_ms) < 40
                    or left.fade_out_ms or right.fade_in_ms or left.gain_points or right.gain_points
                    or (left.source_ref == right.source_ref and left.source_end_ms == right.source_start_ms)):
                continue
            if any(other.id not in {left.id, right.id} and other.timeline_start_ms < cut + 20
                   and other.timeline_start_ms + other.duration_ms > cut - 20 for other in active):
                continue
            cuts.add(cut)
    if not cuts:
        return []
    gain = "*".join(f"min(1,abs(t-{cut/1000:.3f})/0.020)" for cut in sorted(cuts))
    return [f"aeval='val(ch)*{gain}':channel_layout=same"]


def _compatible_video_copy(plan, size, *, run, resolved_source=None):
    if len(plan.clips) != 1 or track_picture_spans(plan) is not None:
        return None
    clip = plan.clips[0]
    if (clip.source_start_seconds != 0 or clip.timeline_start_seconds != 0 or clip.visual_effects
            or clip.transition_in_seconds or clip.source_end_seconds != clip.timeline_end_seconds
            or clip.timeline_end_seconds != plan.duration_seconds or plan.graphic_overlays):
        return None
    source = Path(resolved_source or clip.source_path).resolve()
    if source.suffix.lower() not in {".mp4", ".mov"} or not source.is_file():
        return None
    result = run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-select_streams", "v",
        "-show_entries", "stream=width,height,codec_name,pix_fmt,sample_aspect_ratio,avg_frame_rate,r_frame_rate,"
        "start_pts,duration,duration_ts,time_base:stream_disposition=attached_pic:stream_side_data=rotation",
        "-of", "json", str(source)])
    streams = json.loads(result.stdout).get("streams", [])
    if len(streams) != 1:
        return None
    stream = streams[0]
    duration = stream_duration_seconds(stream)
    if ((stream.get("width"), stream.get("height")) == size and stream.get("codec_name") == "h264"
            and stream.get("pix_fmt") == "yuv420p" and stream.get("sample_aspect_ratio") in {None, "N/A", "1:1"}
            and stream.get("avg_frame_rate") == stream.get("r_frame_rate") == "30/1"
            and stream.get("start_pts") == 0 and not stream.get("disposition", {}).get("attached_pic")
            and not any("rotation" in item for item in stream.get("side_data_list", ()))
            and duration is not None and abs(duration - plan.duration_seconds) < 0.001):
        return source
    return None


def probe_original_video_copy(plan, size, resolved_source) -> bool:
    def run(command):
        return subprocess.run(command, check=True, capture_output=True, timeout=3)

    try:
        return _compatible_video_copy(plan, size, run=run, resolved_source=resolved_source) is not None
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
        return False


def _picture_source(path):
    source = Path(path).expanduser().resolve()
    if not source.is_file() or source.suffix.lower() not in SUPPORTED_VIDEO_EXTENSIONS:
        raise ValueError("画面素材无法读取，请检查文件后再试。")
    return source


def picture_span_recipe(*, base, span, size, first_input, output, handle=0, direct=False):
    """One output clock, independent source clocks. Keep video layers below titles."""
    inputs, filters = [], []
    width, height = size
    overlays = span.overlays if span is not None else ()
    for layer, clip in enumerate((base, *overlays)):
        number = first_input + layer
        window = span
        w, h = width, height
        if layer:
            window = PictureSpan(clip, span.start, span.end)
            layout = clip.layout or FULL_FRAME
            # 4:2:0 samples share chroma in 2x2 blocks. Quantize edges on that grid.
            x, y = round(width * layout['x'] / 2) * 2, round(height * layout['y'] / 2) * 2
            w = round(width * (layout['x'] + layout['width']) / 2) * 2 - x
            h = round(height * (layout['y'] + layout['height']) / 2) * 2 - y
            if not w or not h:
                raise ValueError('叠层画面太小，请放大后再试。')
        offset = 0
        if clip is None:
            inputs.append(None)
            recipe = 'null'
        else:
            original_rate = None
            if window is not None:
                if direct:
                    original_rate = clip_playback_rate(clip)
                    # One output frame may contain no source frame at 24 fps, or
                    # only the rounded tail. Decode a short lead-in before trimming.
                    count = window.end - window.start + handle
                    # Bound the lead-in in source time as well as output time.
                    # Slow motion can map several output frames to one source frame.
                    minimum = max(3, math.ceil(3 / original_rate))
                    offset = min(window.offset, max(0, minimum - count))
                    seek = replace(window, start=window.start-offset)
                    clip = _seek_visible_clip(clip, seek, handle)
                else:
                    offset = window.offset
            duration = clip.source_end_seconds - clip.source_start_seconds
            inputs.append({'ref': clip.source_path, 'start': f'{clip.source_start_seconds:.10f}',
                           'duration': f'{duration:.10f}'})
            recipe = (_direct_picture_filters(clip, w, h, original_rate=original_rate) if direct
                      else clip_video_filters(clip, width=w, height=h))
        if window is not None:
            recipe = trim_picture_frames(recipe, offset, offset + window.end - window.start + handle)
        if overlays:
            # Fades can leave a 90 kHz clock. Pair frames by their exact window index.
            recipe += ',settb=1/30,setpts=N'
        result = output if layer == len(overlays) else f'[canvas{number}]'
        if layer:
            opacity = layout['opacity']
            filters.append(f'[{number}:v]{recipe},format=yuva420p,lut=a=val*{opacity:.12f}[layer{number}]')
            filters.append(f'[canvas{number-1}][layer{number}]overlay={x}:{y}:shortest=1{result}')
        else:
            filters.append(f'[{number}:v]{recipe}{result}')
    return inputs, filters


def _span_inputs(command, specs, size, resolve, *, hardware=False, threads=None):
    for spec in specs:
        if spec is None:
            command.extend(black_picture_input(size))
            continue
        if hardware:
            command.extend(['-hwaccel', 'auto'])
        if threads is not None:
            command.extend(['-protocol_whitelist', 'file,pipe', '-threads', str(threads)])
        command.extend(['-ss', spec['start'], '-t', spec['duration'], '-i', str(resolve(spec['ref']))])


def _append_picture_span(inputs, filters, *, base, span, size, first_input, output, handle=0,
                         direct=False, hardware=False, serial_threads=None):
    specs, graph = picture_span_recipe(base=base, span=span, size=size, first_input=first_input,
                                       output=output, handle=handle, direct=direct)
    _span_inputs(inputs, specs, size, _picture_source, hardware=direct and hardware, threads=serial_threads)
    filters.extend(graph)
    return len(specs)


class MontageRenderer:
    def __init__(
        self,
        output_path: str | Path,
        runner: Callable[[list[str]], None] | None = None,
        duration_reader: Callable[[Path], float] | None = None,
    ) -> None:
        self.output_path = Path(output_path).expanduser()
        self.runner = runner or self._run
        self.duration_reader = duration_reader or _probe_duration

    def audio_duration(self, audio_path: str | Path, *, scheduler: DeviceScheduler | None = None,
                       grant: Grant | None = None, cancel_event: threading.Event | None = None,
                       deadline_monotonic: float | None = None) -> float:
        path = self._validated_audio_path(audio_path)
        duration = float(_probe_duration(path, scheduler=scheduler, grant=grant, cancel_event=cancel_event,
                                         deadline_monotonic=deadline_monotonic)
                         if grant is not None else self.duration_reader(path))
        if duration <= 0:
            raise ValueError("旁白音频时长无效")
        return duration

    def render(
        self,
        plan: MontagePlan | CreationTaskMontagePlan,
        audio_path: str | Path | None,
        *,
        job_staging_path: str | Path | None = None,
        subtitle_tracks=None,
        scheduler: DeviceScheduler | None = None,
        grant: Grant | None = None,
        cancel_event: threading.Event | None = None,
        max_output_bytes: int | None = None,
        threads: int | None = None,
        deadline_monotonic: float | None = None,
    ) -> MontagePlan | CreationTaskMontagePlan:
        if isinstance(plan, CreationTaskMontagePlan) and (scheduler is None or grant is None):
            raise PermissionError("CreationTask 媒体渲染必须取得设备许可")
        if (scheduler is None) != (grant is None):
            raise ValueError("渲染许可和调度器必须一起提供")
        if grant is not None and (max_output_bytes is None or max_output_bytes <= 0
                                  or threads is None or threads <= 0 or deadline_monotonic is None):
            raise ValueError("受许可渲染必须提供输出、线程和总时限")
        if plan.status != "ready":
            raise ValueError("混剪计划仍有待确认镜头，不能渲染")
        if not plan.clips:
            raise ValueError("混剪计划没有镜头")
        spans = track_picture_spans(plan)
        if grant is not None:
            try:
                admit_creation_render(
                    source_duration_s=plan.duration_seconds,
                    input_count=picture_input_count(spans) if spans is not None else len(plan.clips),
                    cpu_threads=threads,
                    wall_clock_s=deadline_monotonic - time.monotonic(),
                )
            except (ResourceAdmissionRejected, ResourceSamplingUnavailable) as exc:
                plan.status = "failed"
                plan.message = f"CPU 成片资源准入未通过：{exc}"
                raise
        resources = None
        if isinstance(plan, CreationTaskMontagePlan):
            resources = scheduler.resources._grant_resources(grant)
            if resources is None or resources.get("kind") not in {"creation_render", "creation_presenter_render"}:
                raise PermissionError("成片临时文件缺少同一许可的资源事实")
        if resources is not None and spans and any(span.overlays for span in spans):
            if (picture_input_count(spans) > resources.get('dynamic_clip_count_limit', resources.get('clip_count', 0))
                    or len(plan.graphic_overlays) + video_overlay_count(spans)
                    > resources.get('dynamic_overlay_count_limit', resources.get('overlay_count', 0))):
                raise PermissionError('叠层画面超出本次制作范围，请按当前作品重新准备后再试。')
        video_only = (resources is not None and resources.get('kind') == 'creation_render'
                      and resources.get('video_only') is True and 'audio_mix' not in resources)
        if (audio_path is None) != video_only:
            raise ValueError('成片音轨与本次许可的输出要求不一致')
        narration_path = self._validated_audio_path(audio_path) if audio_path is not None else None
        if isinstance(plan, CreationTaskMontagePlan):
            if narration_path is not None:
                narration_duration = self.audio_duration(narration_path, scheduler=scheduler, grant=grant,
                    cancel_event=cancel_event, deadline_monotonic=deadline_monotonic)
                # Allow encoder padding, but reject a changed voice before bounding the picture output.
                expected_voice = plan.duration_seconds if plan.audio_timeline is not None else sum(cue.duration_seconds for cue in plan.cues)
                if abs(narration_duration - expected_voice) > 0.25:
                    raise ValueError("配音与剪辑时长不一致，请按当前配音重新生成故事板后渲染。")
            if job_staging_path is None:
                raise ValueError("CreationTask 渲染必须提供 job-scoped 暂存目录")
            render_root = Path(job_staging_path).expanduser().resolve()
            render_root.mkdir(parents=True, exist_ok=True)
            output_path = render_root / "preview.mp4"
            subtitle_path = render_root / "subtitles.srt"
            plan.output_path = None
            plan.subtitle_path = None
        else:
            if job_staging_path is not None:
                raise ValueError("Legacy Batch/Episode 渲染不接受 CreationTask 暂存目录")
            self.output_path.mkdir(parents=True, exist_ok=True)
            output_path = self.output_path / f"{plan.batch_id}_{plan.episode_id}_preview.mp4"
            subtitle_path = self.output_path / f"{plan.batch_id}_{plan.episode_id}.srt"
        schedule = (subtitle_schedule(subtitle_tracks, plan.duration_seconds) if subtitle_tracks is not None
                    else narration_schedule(plan.cues, plan.duration_seconds) if isinstance(plan, CreationTaskMontagePlan)
                    else None)
        sidecar_schedule = schedule
        if subtitle_tracks and schedule == []:
            sidecar_schedule = subtitle_schedule([replace(track, style={**track.style, "enabled": True}) for track in subtitle_tracks], plan.duration_seconds)
        subtitle_text = schedule_srt(sidecar_schedule) if sidecar_schedule is not None else _plan_to_srt(plan)
        # A valid empty caption list has no cues. Keep its sidecar as a text
        # document so artifact publication can distinguish it from a missing file.
        subtitle_bytes = (subtitle_text or "\n").encode("utf-8")

        temporary_disk_bytes = None
        serial_picture_format = None
        if resources is not None:
            budget = (scheduler.resources.budget.presenter_cpu_render if resources["kind"] == "creation_presenter_render"
                else scheduler.resources.budget.cpu_render)
            if budget is None:
                raise PermissionError("成片临时磁盘预算尚未标定")
            temporary_disk_bytes = budget.additional_disk_bytes
            if resources["kind"] == "creation_presenter_render":
                serial_picture_format = budget.serial_picture_format
        plan.status = "rendering"
        plan.narration_audio_path = str(narration_path) if narration_path is not None else None
        direct = resources is not None and resources.get("picture_export") == DIRECT_EXPORT
        expected_size = canvas_size(plan.aspect_ratio) if isinstance(plan, CreationTaskMontagePlan) else (1080, 1920)

        def run(command, **limits):
            if grant is None:
                self.runner(command)
            else:
                _run_granted_media_command(scheduler, grant, command, cancel_event=cancel_event,
                    deadline_monotonic=deadline_monotonic, timeout_seconds=limits.pop("timeout_seconds", None),
                    **limits)

        def try_encoder(command):
            try:
                if grant is not None:
                    command = bounded_render_command(command, threads, max_output_bytes)
                run(command, timeout_seconds=5)
            except MontageRenderError:
                return False
            return True

        def check_publication():
            if cancel_event is not None and cancel_event.is_set():
                from app.granted_subprocess import GrantedCommandCancelled

                raise GrantedCommandCancelled("制作已取消")
            if grant is not None:
                scheduler.assert_grant(grant)

        try:
            with TemporaryDirectory(
                prefix=".subtitle-overlays-",
                dir=output_path.parent,
            ) as overlay_dir:
                staged_output = Path(overlay_dir) / output_path.name
                if schedule is None:
                    subtitle_overlays = _write_subtitle_overlays(plan,Path(overlay_dir))
                else:
                    subtitle_overlays=[]
                    for index,cue in enumerate(schedule):
                        path=Path(overlay_dir)/f"subtitle-{index:03}.png"
                        _write_subtitle_image(cue,path, size=canvas_size(plan.aspect_ratio) if isinstance(plan, CreationTaskMontagePlan) else (1080,1920))
                        subtitle_overlays.append(path)
                intervals=([(cue.start_seconds,cue.end_seconds) for cue in schedule] if schedule is not None else
                    [(clip.timeline_start_seconds,clip.timeline_end_seconds) for clip in plan.clips])
                subtitle_sequence = None
                overlay_positions = None
                if isinstance(plan, CreationTaskMontagePlan):
                    if schedule:
                        subtitle_sequence = _write_timed_subtitle_input(
                            schedule, subtitle_overlays, Path(overlay_dir),
                            size=canvas_size(plan.aspect_ratio), duration_seconds=plan.duration_seconds,
                        )
                    graphics=validate_overlays(plan.graphic_overlays,plan.duration_seconds)
                    graphic_paths=[]
                    overlay_positions=[]
                    for index,graphic in enumerate(graphics):
                        if graphic.kind == 'template':
                            from app.creation_execution import CpuRenderGrantContext
                            from app.media.template_frames import render_template_frames
                            context = CpuRenderGrantContext(scheduler, grant, deadline_monotonic,
                                max_output_bytes, threads, cancel_event)
                            path = render_template_frames(graphic.model_dump(),
                                Path(overlay_dir)/f'template-{index}', context,
                                size=canvas_size(plan.aspect_ratio), first_frame=0,
                                frame_count=round(plan.duration_seconds*30))
                            overlay_positions.append((0, 0))
                            graphic_paths.append(path)
                            continue
                        path=Path(overlay_dir)/f"graphic-{index}.png"
                        overlay_positions.append(_write_cropped_graphic_input(
                            graphic.model_dump(),path,canvas_size(plan.aspect_ratio)))
                        graphic_paths.append(path)
                    subtitle_overlays=graphic_paths
                    intervals=[(item.start_seconds,item.end_seconds) for item in graphics]
                picture_sequence = None
                transition_lengths = visible_transition_frames(spans) if spans is not None else dissolve_frames(plan.clips)
                if (isinstance(plan, CreationTaskMontagePlan) and not direct
                        and len(transition_lengths) > 1 and not any(transition_lengths)):
                    picture_sequence = self._render_serial_picture_input(plan, Path(overlay_dir) / "pictures",
                        output_path, temporary_disk_bytes, scheduler=scheduler, grant=grant,
                        cancel_event=cancel_event, threads=threads,
                        deadline_monotonic=deadline_monotonic, picture_format=serial_picture_format)
                copy_source = None
                if direct and video_only and not (subtitle_overlays or subtitle_sequence):
                    copy_source = _compatible_video_copy(plan, expected_size, run=lambda command:
                        _run_granted_media_command(scheduler, grant, command, timeout_seconds=5,
                            deadline_monotonic=deadline_monotonic, cancel_event=cancel_event))
                encoder, fallback = (select_video_encoder(expected_size, run_probe=try_encoder,
                    can_copy=copy_source is not None) if direct else (SOFTWARE_H264, None))

                def encode(selected):
                    if (direct and selected == SOFTWARE_H264 and is_accelerated_export(resources)
                            and budget.exceeds_picture_limits(resources, resources["timeout_seconds"])):
                        raise OSError("当前无法使用加速导出，这段视频超出普通导出的设备上限。请检查设备后重试。")
                    command = self.build_command(plan, narration_path, staged_output, subtitle_overlays,
                        subtitle_intervals=intervals, overlay_positions=overlay_positions,
                        subtitle_sequence=subtitle_sequence, picture_sequence=picture_sequence,
                        encoder=selected, direct=direct, copy_source=copy_source)
                    if grant is None:
                        run(command)
                        return
                    command = bounded_render_command(command, threads, max_output_bytes)
                    temporary_paths = self._temporary_render_paths(output_path, temporary_disk_bytes,
                                                                    staged_output=staged_output)
                    run(command, output_paths=temporary_paths, max_output_file_bytes=temporary_disk_bytes,
                        final_output=(staged_output, max_output_bytes))
                    self._temporary_render_paths(output_path, temporary_disk_bytes, staged_output=staged_output)

                try:
                    encode(encoder)
                except MontageRenderError as exc:
                    if not hardware_initialization_failed(encoder, exc.stderr):
                        raise
                    staged_output.unlink(missing_ok=True)
                    encoder, fallback = SOFTWARE_H264, "hardware_encoder_initialization_failed"
                    encode(encoder)
                if max_output_bytes is not None and staged_output.stat().st_size > max_output_bytes:
                    raise OSError("成片超出本次受许可输出上限")
                _validate_rendered_media(staged_output, expected_size=expected_size,
                                         expected_duration_seconds=plan.duration_seconds,
                                         audio_expected=not video_only, direct=direct,
                                         duration_requirement=(DurationRequirement(**plan.duration_requirement)
                                             if isinstance(plan, CreationTaskMontagePlan) and plan.duration_requirement
                                             and plan.delivery_window is None else None),
                                         scheduler=scheduler, grant=grant, cancel_event=cancel_event,
                                         deadline_monotonic=deadline_monotonic)
                from app.creation.subtitle_delivery_sidecar import atomic_write_subtitles

                staged_subtitles = staged_output.with_name(subtitle_path.name)
                atomic_write_subtitles(staged_subtitles, subtitle_bytes, check=check_publication)
                check_publication()
                os.replace(staged_output, output_path)
                os.replace(staged_subtitles, subtitle_path)
                logger.info("Validated montage export %s encoder_name=%s hardware_accelerated=%s fallback=%s",
                    plan.id, encoder.encoder_name, encoder.hardware_accelerated, fallback, extra={"plan_id": plan.id,
                    "encoder_name": encoder.encoder_name, "hardware_accelerated": encoder.hardware_accelerated,
                    "encoder_fallback_reason": fallback})
        except subprocess.CalledProcessError as exc:
            render_error = _render_error_from_process(exc)
            plan.status = "failed"
            plan.message = f"FFmpeg 渲染失败：{render_error}"
            raise render_error from exc
        except (OSError, subprocess.SubprocessError) as exc:
            plan.status = "failed"
            plan.message = f"FFmpeg 渲染失败：{exc}"
            raise
        except RuntimeError as exc:
            if grant is not None:
                plan.status = "failed"
                plan.message = f"受许可渲染中断：{exc}"
            raise
        plan.status = "rendered"
        if isinstance(plan, CreationTaskMontagePlan):
            plan.message = "MP4 与 SRT 已通过校验并写入任务暂存区，等待原子发布。"
        else:
            plan.output_path = str(output_path)
            plan.subtitle_path = str(subtitle_path)
            plan.message = "带中文字幕的 9:16 初版成片和独立 SRT 已生成，等待检查。"
        return plan

    @staticmethod
    def _temporary_render_paths(output_path: Path, limit: int, *, staged_output=None) -> tuple[Path, ...]:
        paths = tuple(path for path in output_path.parent.rglob("*")
                      if path.is_file() and path not in {output_path, staged_output})
        if sum(path.stat().st_size for path in paths) > limit:
            raise ValueError("成片中间片、混音及字幕临时文件超出同一许可磁盘上限")
        return paths

    def _render_serial_picture_input(self, plan, directory: Path, output_path: Path, temporary_disk_bytes: int,
        *, scheduler, grant, cancel_event, threads, deadline_monotonic, picture_format=None) -> Path:
        from app.creation_execution import CpuRenderGrantContext
        width, height = canvas_size(plan.aspect_ratio)
        context = CpuRenderGrantContext(scheduler, grant, deadline_monotonic, temporary_disk_bytes, threads, cancel_event)
        spans = track_picture_spans(plan)
        if spans is None:
            spans = [PictureSpan(clip, picture_frame(clip.timeline_start_seconds),
                                 picture_frame(clip.timeline_end_seconds)) for clip in plan.clips]
        frame_counts = [span.end - span.start for span in spans]
        fixed = picture_format == Y4M_SERIAL_PICTURE_FORMAT
        extension = ".y4m" if fixed else ".nut"
        manifest_text = picture_concat_manifest(frame_counts, extension)
        if fixed:
            other_bytes = sum(path.stat().st_size for path in self._temporary_render_paths(output_path, temporary_disk_bytes))
            required = y4m_picture_bytes(width, height, sum(frame_counts), len(frame_counts))
            if other_bytes + required + len(manifest_text.encode("utf-8")) > temporary_disk_bytes:
                raise ValueError("当前画面、字幕和混音超过同一许可的临时磁盘上限，请按当前规格重新准备")
        directory.mkdir()
        for index, (span, frames) in enumerate(zip(spans, frame_counts, strict=True)):
            clip = span.clip
            source = _picture_source(clip.source_path) if clip is not None else None
            target = directory / f"clip-{index:03}{extension}"
            paths = self._temporary_render_paths(output_path, temporary_disk_bytes)
            remaining_bytes = temporary_disk_bytes - sum(path.stat().st_size for path in paths)
            if remaining_bytes <= 0:
                raise ValueError("成片中间文件已耗尽同一许可磁盘上限")
            command = serial_picture_command(clip, source, target, size=(width, height),
                frames=frames, threads=threads, max_bytes=remaining_bytes, picture_format=picture_format,
                first_frame=span.offset, layered_span=span if span.overlays else None)
            _run_granted_media_command(scheduler, grant, command, timeout_seconds=None, cancel_event=cancel_event,
                deadline_monotonic=deadline_monotonic, output_paths=(*paths, target), max_output_file_bytes=temporary_disk_bytes)
            self._temporary_render_paths(output_path, temporary_disk_bytes)
            if fixed:
                validate_y4m_picture(target, size=(width, height), frames=frames)
                context.check()
            else:
                _probe_serial_picture_input(target, context, expected_size=(width,height), expected_frames=frames)
        manifest = directory / "picture.ffconcat"
        manifest.write_text(manifest_text, encoding="utf-8", newline="\n")
        self._temporary_render_paths(output_path, temporary_disk_bytes)
        return manifest

    def build_command(
        self,
        plan: MontagePlan | CreationTaskMontagePlan,
        audio_path: Path | None,
        output_path: Path,
        subtitle_overlays: list[Path],
        subtitle_intervals: list[tuple[float,float]] | None = None,
        *,
        overlay_positions: list[tuple[int, int]] | None = None,
        subtitle_sequence: tuple[Path, tuple[int, int]] | None = None,
        picture_sequence: Path | None = None,
        encoder: VideoEncoder = SOFTWARE_H264,
        direct: bool = False,
        copy_source: Path | None = None,
    ) -> list[str]:
        width,height = canvas_size(plan.aspect_ratio) if isinstance(plan, CreationTaskMontagePlan) else (1080,1920)
        command = ["ffmpeg", "-y"]
        if copy_source is not None:
            return [*command, "-i", str(copy_source), "-map", "0:v:0", "-an", "-map_metadata", "-1",
                    *encoder.arguments(), "-movflags", "+faststart", str(output_path)]
        filters: list[str] = []
        labels: list[str] = []
        spans = track_picture_spans(plan)
        if picture_sequence is not None:
            command.extend(["-f", "concat", "-safe", "1", "-protocol_whitelist", "file,pipe", "-i", str(picture_sequence)])
            filters.append("[0:v]setpts=PTS-STARTPTS[vbase]")
            output_label = "[vbase]"
            picture_inputs = 1
        else:
            extended, transitions = extend_visible_dissolve_sources(plan, spans)
            if spans is None:
                render_clips = extended
                ends = [picture_frame(clip.timeline_end_seconds) for clip in plan.clips]
            else:
                by_id = {clip.id: clip for clip in extended}
                render_clips = [by_id[span.clip.id] if span.clip is not None else None for span in spans]
                ends = [span.end for span in spans]
            picture_inputs = 0
            for index, clip in enumerate(render_clips):
                span = spans[index] if spans is not None else None
                handle = transitions[index + 1] if span is not None and index + 1 < len(spans) else 0
                labels.append(f"[v{index}]")
                picture_inputs += _append_picture_span(command, filters, base=clip, span=span, size=(width, height),
                    first_input=picture_inputs, output=labels[-1], handle=handle, direct=direct,
                    hardware=encoder.hardware_accelerated)

            output_label = "[v0]"
            if any(transitions):
                output_label = "[vbase]"
                filters.extend(join_picture_filters(ends, transitions))
            elif len(labels) > 1:
                output_label = "[vbase]"
                filters.append(f"{''.join(labels)}concat=n={len(labels)}:v=1:a=0[vbase]")
        overlay_start = picture_inputs
        if audio_path is not None:
            command.extend(["-i", str(audio_path)])
            overlay_start += 1
        for overlay_path in subtitle_overlays:
            if overlay_path.suffix == '.ffconcat':
                command.extend(['-f', 'concat', '-safe', '0', '-protocol_whitelist', 'file', '-i', str(overlay_path)])
            else:
                command.extend(["-loop", "1", "-framerate", "30", "-i", str(overlay_path)])
        intervals=subtitle_intervals if subtitle_intervals is not None else [(clip.timeline_start_seconds,clip.timeline_end_seconds) for clip in plan.clips]
        positions = overlay_positions if overlay_positions is not None else [(0, 0)] * len(subtitle_overlays)
        for index, ((start,end), overlay_path, (left,top)) in enumerate(zip(intervals,subtitle_overlays,positions,strict=True)):
            overlay_input = overlay_start + index
            next_label = f"[vsub{index}]"
            if overlay_path.suffix == '.ffconcat':
                # Template frames already encode visibility with alpha on the picture clock.
                options = "eof_action=pass:repeatlast=0:shortest=0"
            else:
                options = f"shortest=1:enable='gte(t,{start:.6f})*lt(t,{end:.6f})'"
            filters.append(
                f"{output_label}[{overlay_input}:v]overlay={left}:{top}:{options}{next_label}"
            )
            output_label = next_label
        if subtitle_sequence is not None:
            subtitle_manifest, (subtitle_x, subtitle_y) = subtitle_sequence
            subtitle_input = overlay_start + len(subtitle_overlays)
            # Only our job-local manifest is consumed. Its image options require
            # safe=0; the file-only protocol and generated relative names remain fixed.
            command.extend(["-f", "concat", "-safe", "0", "-protocol_whitelist", "file",
                            "-i", str(subtitle_manifest)])
            filters.append(
                f"[{subtitle_input}:v]setpts=PTS-STARTPTS,format=rgba[subtitleclock]"
            )
            filters.append(
                f"{output_label}[subtitleclock]overlay={subtitle_x}:{subtitle_y}:eof_action=pass:"
                "repeatlast=0:shortest=0[vsubtitles]"
            )
            output_label = "[vsubtitles]"
        picture_end_seconds = (picture_frame(plan.duration_seconds) if spans is not None else sum(
            round(clip.timeline_end_seconds * 30) - round(clip.timeline_start_seconds * 30)
            for clip in plan.clips
        )) / 30
        command.extend(["-filter_complex", ";".join(filters), "-map", output_label])
        if audio_path is None:
            command.append("-an")
        else:
            mixed_timeline = isinstance(plan, CreationTaskMontagePlan) and plan.audio_timeline is not None
            audio_filters = [] if mixed_timeline else ["loudnorm", FINITE_LOUDNESS_FILTER]
            if direct and mixed_timeline:
                audio_filters.extend(_voice_cut_fades(plan.audio_timeline))
                # Allow for intersample and AAC overshoot without turning down the whole mix.
                audio_filters.extend(["aresample=192000", "alimiter=limit=0.55:level=false:latency=true", "aresample=48000"])
            audio_filters.append(f"apad=whole_dur={picture_end_seconds:.10f}")
            command.extend([
                "-map",
                f"{picture_inputs}:a:0",
                "-af", ",".join(audio_filters),
                "-c:a", "aac", "-ar", "48000",
                *(["-b:a", "192k"] if direct else []),
            ])
        command.extend(
            [
                *encoder.arguments(),
                *(["-pix_fmt", encoder.input_pixel_format, "-map_metadata", "-1"] if direct else []),
                *(["-t", f"{picture_end_seconds:.10f}"] if isinstance(plan, CreationTaskMontagePlan) else ["-shortest"]),
                "-movflags",
                "+faststart",
                str(output_path),
            ]
        )
        return command

    def _validated_audio_path(self, raw_path: str | Path) -> Path:
        path = Path(raw_path).expanduser().resolve()
        if not path.is_file() or path.suffix.lower() not in {".wav", ".mp3", ".m4a", ".aac", ".flac"}:
            raise ValueError("旁白音频不存在或格式不支持")
        return path

    @staticmethod
    def _run(command: list[str]) -> None:
        completed = subprocess.run(command, capture_output=True, text=True)
        if completed.returncode:
            raise MontageRenderError(
                tool="ffmpeg",
                exit_code=completed.returncode,
                stderr=completed.stderr,
            )


_SCRIPT_APPROVED_STATUSES = {
    EpisodeStatus.SCRIPT_APPROVED,
    EpisodeStatus.WAITING_VIDEO,
    EpisodeStatus.VIDEO_PROCESSING,
    EpisodeStatus.DRAFT_READY,
    EpisodeStatus.PUBLISHED,
}


def _build_cues(
    script: ScriptPackage,
    *,
    min_seconds: int,
    max_seconds: int,
    narration_duration_seconds: float | None,
) -> list[NarrationCue]:
    entries: list[tuple[str, str, float]] = []
    if script.hook.strip():
        entries.append(("hook", script.hook.strip(), 5.0))
    for section in script.sections:
        parts = _split_narration(section.content)
        total_chars = max(1, sum(len(part) for part in parts))
        for part in parts:
            weight = max(1.5, section.estimated_seconds * len(part) / total_chars)
            entries.append((section.id, part, weight))
    if not entries:
        raise ValueError("文案没有可用于时间线的旁白内容")

    raw_total = sum(weight for _, _, weight in entries)
    if narration_duration_seconds is not None and narration_duration_seconds > max_seconds:
        raise ValueError(
            "实际配音时长"
            f" {narration_duration_seconds:.1f} 秒，超过生产档案上限 {max_seconds} 秒"
        )
    requested_total = narration_duration_seconds or min(max(raw_total, min_seconds), max_seconds)
    if not math.isfinite(requested_total) or requested_total <= 0:
        raise ValueError("旁白时长无效")
    scale = requested_total / raw_total
    cues: list[NarrationCue] = []
    for section_id, text, weight in entries:
        scaled_duration = max(0.75, weight * scale)
        part_count = max(1, math.ceil(scaled_duration / 8.0))
        text_parts = _split_text_evenly(text, part_count)
        part_duration = scaled_duration / len(text_parts)
        for text_part in text_parts:
            cues.append(
                NarrationCue(
                    id=f"cue_{len(cues) + 1:03d}",
                    source_section_id=section_id,
                    text=text_part,
                    duration_seconds=round(part_duration, 3),
                )
            )
    return cues


def _build_creation_task_cues(
    script: CreationTaskScript,
    *,
    min_seconds: int,
    max_seconds: int,
    narration_duration_seconds: float,
    narration_segment_ids_by_section: dict[str, str] | None = None,
    narration_segment_durations_by_section: dict[str, float] | None = None,
) -> list[NarrationCue]:
    return _build_creation_section_cues(
        script.sections, min_seconds=min_seconds, max_seconds=max_seconds,
        narration_duration_seconds=narration_duration_seconds,
        narration_segment_ids_by_section=narration_segment_ids_by_section,
        narration_segment_durations_by_section=narration_segment_durations_by_section)


def _build_creation_section_cues(
    sections, *, min_seconds: int, max_seconds: int, narration_duration_seconds: float,
    narration_segment_ids_by_section: dict[str, str] | None = None,
    narration_segment_durations_by_section: dict[str, float] | None = None,
    section_reader=None,
) -> list[NarrationCue]:
    if section_reader is None:
        def section_reader():
            return iter(sections)
    if narration_duration_seconds > max_seconds:
        raise ValueError(
            f"实际配音时长 {narration_duration_seconds:.1f} 秒，超过创作方案上限 {max_seconds} 秒"
        )
    if not math.isfinite(narration_duration_seconds) or narration_duration_seconds <= 0:
        raise ValueError("旁白时长无效")
    raw_total = 0.0
    weights_by_section: dict[str, float] = {}
    for section in section_reader():
        for part in _split_narration(section.content):
            weight = max(1.0, float(len(part)))
            raw_total += weight
            weights_by_section[section.id] = weights_by_section.get(section.id, 0.0) + weight
    if not weights_by_section:
        raise ValueError("文案没有可用于时间线的旁白内容")
    requested_total = narration_duration_seconds
    scale = requested_total / raw_total
    if narration_segment_durations_by_section is not None:
        durations = [narration_segment_durations_by_section.get(section_id) for section_id in weights_by_section]
        if any(value is None or not math.isfinite(value) or value <= 0 for value in durations):
            raise ValueError("每个文案段落必须有有效的真实配音时长")
        if abs(sum(durations) - narration_duration_seconds) > 0.03:
            raise ValueError("分段配音时长与完整旁白不一致，请重新生成配音")
    cues: list[NarrationCue] = []
    cursor = 0.0
    rounded_cursor = 0.0
    for section in section_reader():
        for text in _split_narration(section.content):
            section_id, weight = section.id, max(1.0, float(len(text)))
            section_duration = (
                narration_segment_durations_by_section.get(section_id)
                if narration_segment_durations_by_section
                else None
            )
            scaled_duration = (
                section_duration * weight / weights_by_section[section_id]
                if section_duration is not None
                else weight * scale
            )
            part_count = max(1, math.ceil(scaled_duration / 8.0))
            text_parts = _split_text_evenly(text, part_count)
            part_duration = scaled_duration / len(text_parts)
            for text_part in text_parts:
                cursor += part_duration
                rounded_end = round(cursor, 3)
                cue_duration = round(rounded_end - rounded_cursor, 3)
                if cue_duration <= 0:
                    raise ValueError("配音时长不足以为字幕分配有效时间区间")
                rounded_cursor = rounded_end
                cues.append(
                    NarrationCue(
                        id=f"cue_{len(cues) + 1:03d}",
                        source_section_id=section_id,
                        text=text_part,
                        duration_seconds=cue_duration,
                        narration_segment_id=(
                            narration_segment_ids_by_section.get(section_id, "")
                            if narration_segment_ids_by_section
                            else ""
                        ),
                    )
                )
    return cues


def select_presenter_sections(
    section_durations: list[tuple[str, float]], target_percent: int
) -> list[str]:
    """Choose complete narration sections so only visible speech needs lip sync."""
    if target_percent not in {0, 20, 40, 60, 80, 100}:
        raise ValueError("露脸占比必须选择 0%、20%、40%、60%、80% 或 100%")
    if not section_durations or target_percent == 0:
        return []
    if target_percent == 100:
        return [section_id for section_id, _ in section_durations]
    total = sum(duration for _, duration in section_durations)
    if total <= 0:
        raise ValueError("配音段落时长无效")
    target = total * target_percent / 100
    # Intro and closing speech establish the speaker; retain script order in output.
    priority = [section_durations[0], *section_durations[-1:], *section_durations[1:-1]]
    chosen: set[str] = set()
    covered = 0.0
    while len(chosen) < len(section_durations):
        remaining = [(section_id, duration) for section_id, duration in priority if section_id not in chosen]
        section_id, duration = min(remaining, key=lambda item: abs(target - covered - item[1]))
        if chosen and abs(target - (covered + duration)) >= abs(target - covered):
            break
        chosen.add(section_id)
        covered += duration
    return [section_id for section_id, _ in section_durations if section_id in chosen]


def _split_narration(text: str) -> list[str]:
    sentences = [item.strip() for item in re.split(r"(?<=[。！？!?；;])\s*|(?<=\.)\s+(?=[A-Z])", text) if item.strip()]
    chunks: list[str] = []
    for sentence in sentences or [text.strip()]:
        while len(sentence) > 48:
            boundaries = _narration_text_boundaries(sentence)
            if not boundaries:
                break
            before_limit = [position for position in boundaries if position <= 48]
            comma_ends = [position for position in before_limit if sentence[position - 1] in "，,"]
            split_at = max(comma_ends or before_limit) if before_limit else min(boundaries)
            chunks.append(sentence[:split_at].strip())
            sentence = sentence[split_at:].strip()
        if sentence:
            chunks.append(sentence)
    return chunks


def _narration_text_boundaries(text: str) -> list[int]:
    # Chinese can wrap between characters; English words, contractions and
    # decimal/version numbers must remain intact across generated cues.
    protected = set()
    for word in re.finditer(r"[A-Za-z0-9]+(?:['’.-][A-Za-z0-9]+)*", text):
        protected.update(range(word.start() + 1, word.end()))
    return [position for position in range(1, len(text))
            if position not in protected and text[:position].strip() and text[position:].strip()
            and text[position] not in "，,。.!?！？；;：:"]


def _split_text_evenly(text: str, part_count: int) -> list[str]:
    if part_count <= 1 or len(text) <= 1:
        return [text]
    # Retain whitespace until all joins are finished, so merging does not
    # concatenate neighbouring English words.
    parts = [part for part in re.findall(r"[^，,]*[，,]|[^，,]+$", text) if part]
    while len(parts) < part_count:
        candidates = [(index, _narration_text_boundaries(value)) for index, value in enumerate(parts)]
        candidates = [(index, boundaries) for index, boundaries in candidates if boundaries]
        if not candidates:
            break
        index, boundaries = max(candidates, key=lambda item: len(parts[item[0]]))
        value = parts[index]
        split_at = min(boundaries, key=lambda position: abs(position - len(value) / 2))
        parts[index : index + 1] = [
            value[:split_at],
            value[split_at:],
        ]
    while len(parts) > part_count:
        index = min(
            range(len(parts) - 1),
            key=lambda item: len(parts[item]) + len(parts[item + 1]),
        )
        parts[index : index + 2] = [f"{parts[index]}{parts[index + 1]}"]
    return [part.strip() for part in parts if part.strip()]


def _score_candidate(
    cue,
    asset,
    segment,
    segment_usage: int,
    asset_usage: int,
    *,
    visual_score: float | None = None,
    visual_only: bool = False,
):
    automatic_description = segment.understanding.summary if segment.understanding and segment.understanding.status == "ready" else ""
    # Manual description is a correction: stale model observations must not
    # override it. User tags remain searchable regardless of that correction.
    visual_facts = segment.understanding.facts if not segment.description and segment.understanding and segment.understanding.status == "ready" else []
    related_tags = [tag for tag in (*segment.system_tags, *segment.user_tags, *asset.user_tags)
                    if not tag.startswith("用途:")]
    observation_text = " ".join(fact["text"] for fact in visual_facts)
    metadata = " ".join(item for item in (
        segment.description or automatic_description,
        observation_text,
        " ".join(related_tags),
        (segment.transcript or speech_text_for_range(asset.speech_analysis, segment.start_seconds, segment.end_seconds))
        if not visual_only else "",
    ) if item)
    cue_tokens = _tokens(cue.text)
    metadata_tokens = _tokens(metadata)
    lexical_score = (
        len(cue_tokens & metadata_tokens) / max(1, len(cue_tokens))
        if metadata_tokens
        else 0.0
    )
    reviewed_tokens = _tokens(segment.description)
    reviewed_lexical_score = len(cue_tokens & reviewed_tokens) / max(1, len(cue_tokens))
    available = segment.end_seconds - segment.start_seconds
    # A long source can be trimmed without degrading duration coverage.
    duration_score = (
        min(1.0, available / max(cue.duration_seconds, 0.001))
        if visual_only else
        max(0.0, 1.0 - abs(available - cue.duration_seconds) / max(cue.duration_seconds, 1.0))
    )
    if visual_score is None:
        score = lexical_score * 0.72 + duration_score * 0.2
    else:
        score = lexical_score * 0.37 + max(0.0, visual_score) * 0.43 + duration_score * 0.12
    # Actual visual/label overlap is the first ranking tier. Duration,
    # repetition and vector similarity cannot promote an unrelated shot above it.
    if lexical_score > 0:
        score += 1.0
    if segment_usage == 0:
        score += 0.08
    score -= min(0.36, segment_usage * 0.22 + asset_usage * 0.04)
    score -= min(0.3, segment.usage_count * 0.05)
    reasons = [
        f"文字词重合 {round(lexical_score * 100)}%",
        f"镜头时长适配 {round(duration_score * 100)}%",
    ]
    if lexical_score > reviewed_lexical_score:
        reasons.append(
            "自动画面观察命中相关内容；仍需核对原片"
            if visual_only else
            "自动观察命中相关内容；仍需核对画面，语音证据不能确认画面匹配"
        )
    matching_tags = [tag for tag in related_tags if _tokens(tag.split(":", 1)[-1]) & cue_tokens]
    if matching_tags:
        reasons.append("标签依据：" + "、".join(matching_tags))
    if observation_text and _tokens(observation_text) & cue_tokens:
        reasons.append("片段观察中的主体、动作或场景命中画面要求")
    if visual_score is not None:
        reasons.insert(1, f"画面语义排序分 {visual_score:.3f}（不是准确概率）")
    if segment_usage == 0:
        reasons.append("优先使用未重复镜头")
    else:
        reasons.append("素材不足，存在重复使用")
    if segment.usage_count:
        reasons.append(f"历史成片已使用 {segment.usage_count} 次，降低重复优先级")
    return score, reviewed_lexical_score, visual_score, asset, segment, reasons


def _cosine_similarity(
    left: list[float] | None,
    right: list[float] | None,
) -> float | None:
    if left is None or right is None or len(left) != len(right) or not left:
        return None
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm <= 1e-12 or right_norm <= 1e-12:
        return None
    return sum(a * b for a, b in zip(left, right, strict=True)) / (
        left_norm * right_norm
    )


def _tokens(value: str) -> set[str]:
    normalized = value.lower()
    ascii_tokens = set(re.findall(r"[a-z0-9]{2,}", normalized))
    chinese_tokens = {
        phrase[index : index + 2]
        for phrase in re.findall(r"[\u4e00-\u9fff]+", normalized)
        for index in range(len(phrase) - 1)
    }
    return ascii_tokens | chinese_tokens


def _plan_to_srt(plan: MontagePlan | CreationTaskMontagePlan) -> str:
    cue_by_id = {cue.id: cue for cue in plan.cues}
    lines: list[str] = []
    for index, clip in enumerate(plan.clips, start=1):
        cue = cue_by_id[clip.cue_id]
        lines.extend(
            [
                str(index),
                f"{_srt_time(clip.timeline_start_seconds)} --> {_srt_time(clip.timeline_end_seconds)}",
                "\n".join(_wrap_subtitle_text(cue.text, max_chars=24)),
                "",
            ]
        )
    return "\n".join(lines)


def _write_subtitle_overlays(
    plan: MontagePlan | CreationTaskMontagePlan,
    output_dir: Path,
) -> list[Path]:
    cue_by_id = {cue.id: cue for cue in plan.cues}
    overlays: list[Path] = []
    for index, clip in enumerate(plan.clips, start=1):
        cue = cue_by_id[clip.cue_id]
        path = output_dir / f"subtitle-{index:03}.png"
        _write_subtitle_image(cue,path)
        overlays.append(path)
    return overlays


def _subtitle_frame_boundary(seconds: float) -> int:
    # The existing overlay enables use six decimal places on a 30fps picture clock.
    return int((Decimal(f"{seconds:.6f}") * 30).to_integral_value(rounding=ROUND_CEILING))


def _write_cropped_graphic_input(value, path, size):
    """Decode the graphic's content box instead of a full transparent canvas."""
    write_graphic_overlay(value, path, size)
    with Image.open(path) as image:
        bounds = image.getbbox(alpha_only=False)
        if bounds is None:
            return (0, 0)
        # Even origins preserve yuv420 overlay placement, including alpha edges
        # and RGB stored in zero-alpha pixels.
        box = (bounds[0] // 2 * 2, bounds[1] // 2 * 2,
            min(size[0], (bounds[2] + 1) // 2 * 2), min(size[1], (bounds[3] + 1) // 2 * 2))
        cropped = image.crop(box)
    cropped.save(path)
    return box[:2]


def _write_timed_subtitle_input(schedule, images: list[Path], output_dir: Path, *,
                                size: tuple[int, int], duration_seconds: float) -> tuple[Path, tuple[int, int]]:
    frame_count = round(duration_seconds * 30)
    spans = [(min(frame_count, _subtitle_frame_boundary(cue.start_seconds)),
              min(frame_count, _subtitle_frame_boundary(cue.end_seconds))) for cue in schedule]
    return _write_frame_subtitle_input(spans, images, output_dir, size=size, frame_count=frame_count)


def _matches_generated_subtitle_png(path: Path, size: int, digest: bytes) -> bool:
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not stat.S_ISREG(opened.st_mode) or opened.st_size != size:
            return False
        if hashlib.sha256(stream.read(size + 1)).digest() != digest:
            return False
        current = path.lstat()
        return os.path.samestat(opened, current) and (
            opened.st_size, opened.st_mtime_ns, opened.st_ctime_ns
        ) == (current.st_size, current.st_mtime_ns, current.st_ctime_ns)


def _write_frame_subtitle_input(spans, images, output_dir, *, size, frame_count, crop_to_content=True, check=None,
                                generated_pngs: dict[Path, tuple[tuple[int, int], int, bytes]] | None = None):
    """Rasterize the existing subtitle layers on an explicit integer frame clock."""
    if (len(spans) != len(images) or type(frame_count) is not int or frame_count <= 0
            or any(type(first) is not int or type(last) is not int or not 0 <= first <= last <= frame_count
                   for first, last in spans)):
        raise ValueError('字幕图层帧区间与输入数量不符合画面窗口')
    bounds = None
    for path in images:
        if check is not None:
            check()
        with Image.open(path) as layer:
            # Alpha content is always retained. A zero-opacity colored panel
            # also stores RGB with A=0; retain those bytes for exact RGBA recovery.
            visible = layer.getbbox(alpha_only=False) if crop_to_content else None
        if visible is not None:
            bounds = visible if bounds is None else (
                min(bounds[0], visible[0]), min(bounds[1], visible[1]),
                max(bounds[2], visible[2]), max(bounds[3], visible[3]),
            )
    if bounds is None or not crop_to_content:
        bounds = (0, 0, *size)
    # Every frame shares this box. Even offsets preserve the original positions
    # when overlay negotiates yuv420 chroma coordinates; never shrink alpha edges.
    crop = (bounds[0] // 2 * 2, bounds[1] // 2 * 2,
            min(size[0], (bounds[2] + 1) // 2 * 2),
            min(size[1], (bounds[3] + 1) // 2 * 2))
    cropped_size = (crop[2] - crop[0], crop[3] - crop[1])
    for path in dict.fromkeys(images):
        if check is not None:
            check()
        generated = generated_pngs.get(path) if generated_pngs and not crop_to_content else None
        # Only reuse bytes emitted by the current caption writer. Pillow can
        # accept malformed PNGs that FFmpeg rejects without this normalization.
        if generated is not None:
            generated_size, byte_count, digest = generated
            if generated_size == cropped_size and _matches_generated_subtitle_png(path, byte_count, digest):
                continue
        with Image.open(path) as layer:
            cropped = layer.crop(crop)
        cropped.save(path)
    boundaries = sorted({0, frame_count, *(frame for span in spans for frame in span)})
    transparent = output_dir / "subtitle-transparent.png"
    Image.new("RGBA", cropped_size, (0, 0, 0, 0)).save(transparent)
    frames: dict[tuple[int, ...], Path] = {(): transparent}
    lines = ["ffconcat version 1.0"]
    for start, end in zip(boundaries, boundaries[1:]):
        if check is not None:
            check()
        active = tuple(index for index, (first, last) in enumerate(spans) if first <= start < last)
        if active not in frames:
            if len(active) == 1:
                frames[active] = images[active[0]]
            else:
                composite = Image.new("RGBA", cropped_size, (0, 0, 0, 0))
                for index in active:
                    with Image.open(images[index]) as layer:
                        composite.alpha_composite(layer)
                frames[active] = output_dir / f"subtitle-composite-{len(frames):03}.png"
                composite.save(frames[active])
        # Concat stores durations in microseconds. Differences of absolute
        # boundaries avoid accumulating rounding drift across many captions.
        start_us = (start * 1_000_000 + 15) // 30
        end_us = (end * 1_000_000 + 15) // 30
        # A sparse PNG followed by fps needs the NEXT cue before it can emit;
        # framesync also looks ahead. Emit current-image packets every 1/30s
        # inside this single demuxer instead. The exclusive outpoint lies halfway
        # after the last wanted packet, avoiding microsecond boundary rounding.
        lines.extend([f"file {frames[active].name}", "option framerate 30", "option loop 1",
                      f"outpoint {(end - start - .5) / 30:.6f}",
                      f"duration {(end_us - start_us) / 1_000_000:.6f}"])
    # One non-looped transparent frame at the exact end supplies EOF after the
    # last picture frame; overlay passes the main picture after EOF, never text.
    lines.extend([f"file {transparent.name}", "option framerate 30"])
    manifest = output_dir / "subtitles.ffconcat"
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    if check is not None:
        check()
    return manifest, (crop[0], crop[1])


def _write_subtitle_image(cue, path: Path, *, size=(1080,1920),
                          capture_png: bool = False) -> tuple[tuple[int, int], int, bytes] | None:
    width,height = size
    margin_y = round(height * 250 / 1920)
    overlay = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font, lines = _subtitle_font_and_lines(cue.text, cue.subtitle_style, size=size)
    stroke_width = cue.subtitle_style.get("stroke_width", 3)
    spacing = 10
    line_boxes = [draw.textbbox((0, 0), line, font=font, stroke_width=stroke_width) for line in lines]
    line_heights = [box[3] - box[1] for box in line_boxes]
    block_height = sum(line_heights) + spacing * max(0, len(lines) - 1)
    widest = max(box[2] - box[0] for box in line_boxes)
    left = (width - widest) / 2 - 26
    panel_height = block_height + 40
    position = cue.subtitle_style.get("position", "bottom")
    if position == "top":
        top = margin_y
    elif position == "middle":
        top = (height - panel_height) / 2
    elif position == "bottom":
        top = height - margin_y - panel_height
    else:
        raise OSError(f"不支持的字幕位置：{position}；请选择 top、middle 或 bottom")
    right = (width + widest) / 2 + 26
    bottom = top + block_height + 40
    draw.rounded_rectangle(
        (left, top, right, bottom),
        radius=18,
        fill=(*_subtitle_color(cue.subtitle_style.get("background_color"), fallback=(0, 0, 0, 255))[:3],
              round(cue.subtitle_style.get("background_opacity", 158 / 255) * 255)),
    )
    compact_text = re.sub(r"\s+", "", "".join(lines))
    terms = sorted({re.sub(r"\s+", "", term) for term in cue.subtitle_emphasis} - {""}, key=len, reverse=True)
    emphasized_indices: set[int] = set()
    if cue.subtitle_emphasis_ranges is not None:
        for start, end in cue.subtitle_emphasis_ranges:
            emphasized_indices.update(range(start, end))
    elif terms:
        for match in re.finditer("|".join(re.escape(term) for term in terms), compact_text):
            emphasized_indices.update(range(match.start(), match.end()))
    text_offset = 0
    cursor_y = top + 20
    for line, box, line_height in zip(lines, line_boxes, line_heights, strict=True):
        emphasis_mask = []
        for character in line:
            emphasis_mask.append(not character.isspace() and text_offset in emphasized_indices)
            if not character.isspace():
                text_offset += 1
        line_width = box[2] - box[0]
        _draw_subtitle_line(
            draw,
            line=line,
            x=(width - line_width) / 2 - box[0],
            y=cursor_y - box[1],
            font=font,
            primary_color=_subtitle_color(
                cue.subtitle_style.get("primary_color"),
                fallback=(255, 255, 255, 255),
            ),
            emphasis_mask=emphasis_mask,
            emphasis_color=_subtitle_color(
                cue.subtitle_style.get("emphasis_color"),
                fallback=(255, 213, 79, 255),
            ),
            stroke_width=stroke_width,
            stroke_color=_subtitle_color(cue.subtitle_style.get("stroke_color"), fallback=(0, 0, 0, 230)),
        )
        cursor_y += line_height + spacing
    if not capture_png:
        overlay.save(path)
        return None
    with BytesIO() as encoded:
        overlay.save(encoded, format="PNG")
        with encoded.getbuffer() as data:
            proof = size, len(data), hashlib.sha256(data).digest()
            path.write_bytes(data)
    return proof



def _draw_subtitle_line(
    draw: ImageDraw.ImageDraw,
    *,
    line: str,
    x: float,
    y: float,
    font: ImageFont.FreeTypeFont | ImageFont.ImageFont,
    primary_color: tuple[int, int, int, int],
    emphasis_mask: list[bool],
    emphasis_color: tuple[int, int, int, int],
    stroke_width: int,
    stroke_color: tuple[int, int, int, int] = (0, 0, 0, 230),
) -> None:
    start = 0
    while start < len(line):
        end = start + 1
        while end < len(line) and emphasis_mask[end] == emphasis_mask[start]:
            end += 1
        draw.text(
            (x + draw.textlength(line[:start], font=font), y), line[start:end], font=font,
            fill=emphasis_color if emphasis_mask[start] else primary_color,
            stroke_width=stroke_width, stroke_fill=stroke_color,
        )
        start = end


def _subtitle_color(
    value: object,
    *,
    fallback: tuple[int, int, int, int],
) -> tuple[int, int, int, int]:
    if isinstance(value, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", value):
        return (
            int(value[1:3], 16),
            int(value[3:5], 16),
            int(value[5:7], 16),
            255,
        )
    return fallback


def _subtitle_font_and_lines(
    text: str,
    style: dict[str, object],
    *, size=(1080,1920),
) -> tuple[ImageFont.FreeTypeFont | ImageFont.ImageFont, list[str]]:
    canvas_width, canvas_height = size
    safe_width = canvas_width - 200
    safe_height = canvas_height - 2 * round(canvas_height * 250 / 1920) - 40
    size = style.get("font_size", 40)
    if not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= 1920:
        raise OSError("字幕字号必须是 1–1920 的整数；请调整字号后重试")
    family = style.get("font_family")
    font = _subtitle_font(size, family=family)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    while size > 0:
        lines: list[str] = []
        for explicit_line in _wrap_subtitle_text(text, max_chars=max(1, len(text))):
            remaining = explicit_line
            while remaining:
                low, high = 1, len(remaining)
                while low < high:
                    end = (low + high + 1) // 2
                    box = draw.textbbox((0, 0), remaining[:end], font=font, stroke_width=style.get("stroke_width", 3))
                    if box[2] - box[0] <= safe_width:
                        low = end
                    else:
                        high = end - 1
                line = _wrap_subtitle_text(remaining, max_chars=low)[0]
                if len(line) > low:
                    line = remaining[:low].rstrip()
                lines.append(line)
                remaining = remaining[len(line):].lstrip()
            if not explicit_line:
                lines.append("")
        boxes = [draw.textbbox((0, 0), line, font=font, stroke_width=style.get("stroke_width", 3)) for line in lines]
        height = sum(box[3] - box[1] for box in boxes) + 10 * max(0, len(lines) - 1)
        if height <= safe_height and all(box[2] - box[0] <= safe_width for box in boxes):
            return font, lines
        size -= 1
        font = _subtitle_font(size, family=family) if size else font
    raise OSError("字幕无法放入画面安全区；请缩短字幕后重试")


def _subtitle_font(
    size: int, *, family: object = None,
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    if family is not None:
        if not isinstance(family, str) or not family.strip():
            raise OSError("字幕字体名称无效；请选择已安装字体后重试")
        path, index = _resolve_subtitle_font(family.strip())
        return ImageFont.truetype(path, size=size, index=index)
    for candidate in (
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/STHeiti Medium.ttc",
        "/System/Library/Fonts/STHeiti Light.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
        "C:/Windows/Fonts/msyh.ttc",
    ):
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size=size)
    return ImageFont.load_default()


def _wrap_subtitle_text(text: str, *, max_chars: int) -> list[str]:
    explicit_lines = [
        re.sub(r"[\t\f\v ]+", " ", line.strip())
        for line in re.split(r"\r?\n", text.strip())
        if line.strip()
    ]
    if not explicit_lines:
        return [""]
    lines: list[str] = []
    for explicit_line in explicit_lines:
        remaining = explicit_line
        while remaining:
            if len(remaining) <= max_chars:
                lines.append(remaining)
                break
            split_at = max(
                remaining.rfind("，", 0, max_chars + 1),
                remaining.rfind("。", 0, max_chars + 1),
                remaining.rfind("？", 0, max_chars + 1),
                remaining.rfind("！", 0, max_chars + 1),
                remaining.rfind(" ", 0, max_chars + 1),
            )
            # A short prefix can precede a long English word that fits on its
            # own line. Keep the word intact when a prior break is available.
            cuts_word = re.fullmatch(r"[A-Za-z0-9]{2}", remaining[max_chars - 1:max_chars + 1])
            if split_at < 0 or (split_at < max_chars // 2 and not cuts_word):
                split_at = max_chars
            else:
                split_at += 1
            lines.append(remaining[:split_at].strip())
            remaining = remaining[split_at:].strip()
    return lines


def _srt_time(seconds: float) -> str:
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _y4m_max_header_bytes(width, height):
    # Longest header for progressive 30fps, square pixels, 8-bit 4:2:0.
    return len(f"YUV4MPEG2 W{width} H{height} F30:1 Ip A1:1 C420mpeg2 XYSCSS=420MPEG2 XCOLORRANGE=LIMITED\n")


def y4m_picture_bytes(width, height, frames, clip_count=1):
    return clip_count * _y4m_max_header_bytes(width, height) + frames * (width * height * 3 // 2 + len(b"FRAME\n"))


def validate_y4m_picture(path, *, size, frames):
    width, height = size
    with path.open("rb") as file:
        header = file.readline(_y4m_max_header_bytes(width, height) + 1)
        fields = header.split()
        if (len(header) > _y4m_max_header_bytes(width, height) or not header.endswith(b"\n")
                or fields[:6] != [b"YUV4MPEG2", f"W{width}".encode(), f"H{height}".encode(), b"F30:1", b"Ip", b"A1:1"]
                or fields[6:7] not in ([b"C420jpeg"], [b"C420mpeg2"], [b"C420paldv"], [b"C420"])):
            raise ValueError("成片内部中间片不符合固定 Y4M 画幅、像素或帧率")
        frame_bytes = width * height * 3 // 2
        expected = len(header) + frames * (frame_bytes + len(b"FRAME\n"))
        if path.stat().st_size != expected:
            raise ValueError("成片内部 Y4M 中间片帧数或容量不完整")
        for _ in range(frames):
            if file.read(6) != b"FRAME\n":
                raise ValueError("成片内部 Y4M 中间片帧头不完整")
            file.seek(frame_bytes, os.SEEK_CUR)
        return expected


def picture_concat_manifest(frame_counts, extension):
    lines = ["ffconcat version 1.0"]
    for index, frames in enumerate(frame_counts):
        lines.extend((f"file clip-{index:03}{extension}", f"duration {frames/30:.10f}"))
    return "\n".join(lines) + "\n"


def serial_picture_command(clip, source: Path | None, target: Path, *, size, frames, threads, max_bytes,
                           picture_format=None, first_frame=0, layered_span=None):
    width, height = size
    if layered_span is not None:
        inputs, graph = [], []
        _append_picture_span(inputs, graph, base=clip, span=layered_span, size=size, first_input=0,
                             output='[composed]', serial_threads=threads)
        filters = 'null'
    elif clip is None:
        inputs = black_picture_input(size)
        filters = 'null'
    else:
        inputs = ["-ss", f"{clip.source_start_seconds:.3f}", "-t", f"{clip.source_end_seconds-clip.source_start_seconds:.3f}",
                  "-threads", str(threads), "-i", str(source)]
        filters = clip_video_filters(clip, width=width, height=height)
        if first_frame:
            filters = trim_picture_frames(filters, first_frame, first_frame + frames)
    fixed = picture_format == Y4M_SERIAL_PICTURE_FORMAT
    codec = (["-c:v", "wrapped_avframe"] if fixed else
             ["-c:v", "ffv1", "-level", "3", "-coder", "0", "-context", "0",
              "-g", "1", "-slices", "4", "-slicecrc", "1"])
    if fixed:
        # FFV1's yuv420p encoder negotiates limited range. Match its
        # conversion before wrapping frames, including full-range inputs.
        filters += ",scale=iw:ih:out_range=tv,format=yuv420p,setfield=prog"
        max_bytes = min(max_bytes, y4m_picture_bytes(width, height, frames))
    if layered_span is not None:
        graph.append(f'[composed]{filters}[picture]')
        filtering = ['-filter_complex', ';'.join(graph), '-map', '[picture]']
    else:
        filtering = ['-vf', filters]
    return ["ffmpeg", "-v", "error", "-y", "-protocol_whitelist", "file,pipe",
        "-filter_threads", str(threads), "-filter_complex_threads", str(threads),
        *inputs, *filtering,
        "-an", *codec, "-pix_fmt", "yuv420p",
        "-frames:v", str(frames), "-threads:v", str(threads), "-fs", str(max_bytes),
        "-f", "yuv4mpegpipe" if fixed else "nut", str(target)]


def _run_granted_media_command(scheduler: DeviceScheduler, grant: Grant, command: list[str], *,
                               timeout_seconds: float | None, cancel_event: threading.Event | None,
                               deadline_monotonic: float | None,
                               output_paths=(), max_output_file_bytes: int | None = None, probe_input_fd=None,
                               final_output: tuple[Path, int] | None = None):
    from app.granted_subprocess import GrantedCommandTimeout, run_granted_command

    if deadline_monotonic is None:
        raise ValueError("受许可媒体命令缺少阶段总时限")
    remaining = deadline_monotonic - time.monotonic()
    if remaining <= 0:
        raise GrantedCommandTimeout("渲染阶段已超出总时限")
    timeout_seconds = min(timeout_seconds, remaining) if timeout_seconds is not None else remaining

    resources = scheduler._get(grant.request_id).resources
    if resources.get('kind') == 'creation_packet_copy':
        stdout_bytes, stderr_bytes = resources['max_stdout_bytes'], resources['max_stderr_bytes']
    else:
        stdout_bytes, stderr_bytes = 64 * 1024, 256 * 1024
    result = run_granted_command(scheduler, grant, command, timeout_seconds=timeout_seconds,
                                 max_stdout_bytes=stdout_bytes, max_stderr_bytes=stderr_bytes,
                                 cancel_event=cancel_event, output_paths=output_paths,
                                 max_output_file_bytes=max_output_file_bytes,
                                 deadline_monotonic=deadline_monotonic,
                                 probe_input_fd=probe_input_fd, final_output=final_output)
    if result.returncode:
        raise MontageRenderError(tool=Path(command[0]).name, exit_code=result.returncode,
                                 stderr=result.stderr.decode("utf-8", errors="replace"))
    return result


def _probe_duration(path: Path, *, scheduler: DeviceScheduler | None = None,
                    grant: Grant | None = None, cancel_event: threading.Event | None = None,
                    deadline_monotonic: float | None = None) -> float:
    command = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ]
    if grant is not None:
        if scheduler is None:
            raise ValueError("音频探测缺少调度器")
        return float(_run_granted_media_command(scheduler, grant, command, timeout_seconds=30,
                                                cancel_event=cancel_event,
                                                deadline_monotonic=deadline_monotonic).stdout.strip())
    completed = subprocess.run(command, check=True, capture_output=True, text=True)
    return float(completed.stdout.strip())


def _validate_rendered_media(output_path: Path, *, expected_size=(1080,1920),
                             expected_duration_seconds: float | None = None,
                             audio_expected: bool | None = True,
                             scheduler: DeviceScheduler | None = None, grant: Grant | None = None,
                             cancel_event: threading.Event | None = None,
                             deadline_monotonic: float | None = None, duration_requirement=None,
                             direct=False) -> None:
    if not output_path.is_file() or output_path.stat().st_size <= 0:
        raise OSError("FFmpeg 未生成有效输出文件")
    command = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name,width,height,duration,avg_frame_rate,duration_ts,time_base,"
            "sample_aspect_ratio,pix_fmt,nb_frames:stream_side_data=rotation",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(output_path),
        ]
    if grant is not None:
        if scheduler is None:
            raise ValueError("成片探测缺少调度器")
        result = _run_granted_media_command(scheduler, grant, command, timeout_seconds=30,
                                            cancel_event=cancel_event,
                                            deadline_monotonic=deadline_monotonic)
        completed = subprocess.CompletedProcess(command, result.returncode,
                                                result.stdout.decode("utf-8", errors="replace"),
                                                result.stderr.decode("utf-8", errors="replace"))
    else:
        completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode:
        raise MontageRenderError(
            tool="ffprobe",
            exit_code=completed.returncode,
            stderr=completed.stderr,
        )
    try:
        metadata = json.loads(completed.stdout)
        streams = metadata.get("streams", [])
    except json.JSONDecodeError as exc:
        raise OSError("ffprobe 返回了无效的媒体元数据") from exc
    video_stream = next(
        (stream for stream in streams if stream.get("codec_type") == "video"),
        None,
    )
    audio_stream = next(
        (stream for stream in streams if stream.get("codec_type") == "audio"),
        None,
    )
    if video_stream is None or video_stream.get("codec_name") != "h264":
        raise OSError("渲染输出缺少 H.264 视频轨")
    if audio_expected is False and audio_stream is not None:
        raise OSError("无声成片包含未采用的音轨")
    if (audio_expected is True and audio_stream is None
            or audio_stream is not None and audio_stream.get("codec_name") != "aac"):
        raise OSError("渲染输出缺少 AAC 音频轨")
    if (video_stream.get("width"), video_stream.get("height")) != expected_size:
        raise OSError(f"渲染输出画幅不符合 {expected_size[0]}×{expected_size[1]}")
    if direct and (len(streams) != (2 if audio_stream else 1) or video_stream.get("avg_frame_rate") != "30/1"
            or video_stream.get("pix_fmt") != "yuv420p"
            or video_stream.get("sample_aspect_ratio") not in {None, "N/A", "1:1"}
            or any(item.get("rotation") for item in video_stream.get("side_data_list", ()))):
        raise OSError("成片画面方向、比例或媒体轨道与导出规格不符")
    if duration_requirement is not None:
        duration_requirement.require(stream_duration_seconds(video_stream), video_stream.get("avg_frame_rate"))
    if expected_duration_seconds is not None:
        if not math.isfinite(expected_duration_seconds) or expected_duration_seconds <= 0:
            raise ValueError("成片计划时长无效")
        if direct and video_stream.get("nb_frames") != str(picture_frame(expected_duration_seconds)):
            raise OSError("成片缺少计划要求的完整画面帧")
        for stream in (video_stream,) if audio_stream is None else (video_stream, audio_stream):
            try:
                duration = float(stream["duration"])
            except (KeyError, TypeError, ValueError) as exc:
                raise OSError("渲染输出缺少可核对的音视频时长") from exc
            if not math.isfinite(duration) or duration + 0.1 < expected_duration_seconds:
                raise OSError("渲染输出音视频时长不足，未完成整段计划")
            if direct and duration > expected_duration_seconds + 0.1:
                raise OSError("成片时长超出导出规格")


def _render_error_from_process(exc: subprocess.CalledProcessError) -> MontageRenderError:
    command = exc.cmd
    if isinstance(command, list | tuple) and command:
        tool = Path(str(command[0])).name
    else:
        tool = "ffmpeg"
    stderr = exc.stderr if isinstance(exc.stderr, str) else ""
    return MontageRenderError(
        tool=tool,
        exit_code=exc.returncode,
        stderr=stderr,
    )


def _json_default(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"cannot serialize {type(value).__name__}")


def omit_default_composition(clip):
    # Preserve the original serialized clip and sealed window digest for legacy cuts.
    if clip["compositing"] == "replace":
        del clip["compositing"]
    if clip["layout"] is None:
        del clip["layout"]
    return clip


def creation_task_montage_plan_to_payload(
    plan: CreationTaskMontagePlan,
) -> dict[str, object]:
    payload = asdict(plan)
    for clip in payload["clips"]:
        omit_default_composition(clip)
        if clip["source_adoption_id"] is None:
            del clip["source_adoption_id"]
    payload["audio_timeline"] = plan.audio_timeline.model_dump() if plan.audio_timeline else None
    return json.loads(json.dumps(payload, ensure_ascii=False, default=_json_default))


def creation_task_montage_plan_from_payload(
    data: dict[str, object],
) -> CreationTaskMontagePlan:
    payload = dict(data)
    if "video_tracks" in payload:
        payload["video_tracks"] = [VideoTrack(**track) for track in payload["video_tracks"]]
    if payload.get("audio_timeline") is not None:
        payload["audio_timeline"] = AudioTimeline.model_validate(payload["audio_timeline"])
    cue_payloads = payload.pop("cues", [])
    clip_payloads = payload.pop("clips", [])
    for key in ("created_at", "updated_at"):
        if isinstance(payload.get(key), str):
            payload[key] = datetime.fromisoformat(str(payload[key]))
    return CreationTaskMontagePlan(
        **payload,
        cues=[NarrationCue(**item) for item in cue_payloads if isinstance(item, dict)],
        clips=[MontageClip(**item) for item in clip_payloads if isinstance(item, dict)],
    )


def _plan_from_payload(data: dict[str, object]) -> MontagePlan:
    cue_payloads = data.pop("cues", [])
    clip_payloads = data.pop("clips", [])
    for key in ("created_at", "updated_at"):
        if isinstance(data.get(key), str):
            data[key] = datetime.fromisoformat(str(data[key]))
    return MontagePlan(
        **data,
        cues=[NarrationCue(**item) for item in cue_payloads if isinstance(item, dict)],
        clips=[MontageClip(**item) for item in clip_payloads if isinstance(item, dict)],
    )


def _picture_window_input(window, source: Path | dict[str, Path] | None, *, threads: int):
    window.validate()
    width, height = canvas_size(window.aspect_ratio)
    command = ['ffmpeg', '-v', 'error', '-y', '-protocol_whitelist', 'file,pipe',
               '-filter_threads', str(threads), '-filter_complex_threads', str(threads)]
    if window.layered:
        from app.creation.assembly_manifest import layered_recipe
        from app.creation.picture_leaf_reuse import file_identity

        clips = window.clips
        recipe = layered_recipe(clips, window.timeline_start_frame, window.timeline_end_frame, window.aspect_ratio)
        if recipe != window.composition:
            raise ValueError('叠层画面处理方式已变化，请重新制作。')
        paths = {}
        for clip, identity in zip(clips, json.loads(window.source_identity_json), strict=True):
            if clip is None:
                if identity != {'generated_input': black_picture_input((width, height))}:
                    raise ValueError('叠层底色已变化，请重新制作。')
                continue
            path = _picture_source(source[clip.source_path])
            if str(path) != identity['path'] or file_identity(path) != identity['file_identity']:
                raise PermissionError('叠层素材已变化，请核对素材后再试。')
            paths[clip.source_path] = path
        _span_inputs(command, recipe['inputs'], (width, height), paths.__getitem__, threads=threads)
        return command, (width, height), recipe['graph']
    clip = window.clip
    if clip is not None and needs_composition(clip):
        reject_layered_window()
    recipe = window.source_filter_recipe
    first_frame = window.first_frame_in_clip
    if clip is None:
        inputs = black_picture_input((width, height))
        if source is not None or recipe != 'null' or json.loads(window.source_identity_json) != {'generated_input': inputs}:
            raise ValueError('黑底画面窗口不接受媒体来源或其他生成配方')
        command.extend(inputs)
    else:
        # Persisted windows must run the exact recipe sealed into their ID, including
        # older fast cuts which scaled before frame selection.
        if (clip_video_filters(clip, width=width, height=height, select_before_framing=True) != recipe
                and clip_video_filters(clip, width=width, height=height) != recipe):
            raise ValueError('画面窗口滤镜契约已变化，不能复用旧片段')
        source = source.expanduser().resolve()
        if not source.is_file() or source.suffix.lower() not in SUPPORTED_VIDEO_EXTENSIONS:
            raise ValueError('画面窗口来源不存在或格式不支持')
        if window.seek_to_window:
            clip = window.input_clip()
            recipe = _direct_picture_filters(clip, width, height)
            first_frame = 0
        command.extend(['-ss', f'{clip.source_start_seconds:.10f}', '-t', f'{clip.source_end_seconds-clip.source_start_seconds:.10f}',
                        '-threads', str(threads), '-i', str(source)])
    filters = trim_picture_frames(recipe, first_frame, first_frame + window.frame_count)
    return command, (width, height), filters


def _verify_picture_grant(window, context, frame_layers, *, diagnostic=False):
    from app.creation.picture_fragment_layers import picture_fragment_recipe

    resources = context.scheduler._get(context.grant.request_id).resources
    sealed = resources.get('picture_fragment_recipe')
    if window.layered or (sealed and 'video_refs' in sealed):
        if (not window.layered or not resources.get('picture_fragment_unit')
                or sealed != picture_fragment_recipe(window, frame_layers)
                or resources.get('clip_count') != len(window.clips)
                or resources.get('overlay_count') != len(window.clips) - 1 + len(frame_layers)):
            raise PermissionError('叠层画面不属于本次制作范围，请按当前作品重新准备。')
    elif not diagnostic and (frame_layers or sealed is not None):
        if sealed != picture_fragment_recipe(window, frame_layers):
            raise PermissionError('烧录窗口的实际图层内容或栅格合同不属于原许可配方')


def render_granted_picture_window(window, source: Path | dict[str, Path], output: Path, context, *, frame_layers=()):
    """Select a lossless diagnostic window on the original clip's filter clock."""
    context.check()
    _verify_picture_grant(window, context, frame_layers, diagnostic=True)
    command, (width, height), filters = _picture_window_input(window, source, threads=context.threads)
    command += picture_window_layer_arguments(window, output, context, frame_layers, filters, (width, height))
    command += ['-an', '-c:v', 'ffv1', '-level', '3', '-coder', '0', '-context', '0', '-g', '1',
        '-slices', '4', '-slicecrc', '1', '-pix_fmt', 'yuv420p', '-frames:v', str(window.frame_count),
        '-threads:v', str(context.threads), '-fs', str(context.max_output_bytes), '-f', 'nut', str(output)]
    _run_granted_media_command(context.scheduler, context.grant, command, timeout_seconds=None,
        cancel_event=context.cancel_event, deadline_monotonic=context.deadline_monotonic,
        output_paths=(output,), max_output_file_bytes=context.max_output_bytes)
    _probe_serial_picture_input(output, context, expected_size=(width, height), expected_frames=window.frame_count)
    context.check()
    return output


PICTURE_FRAGMENT_CONTRACT = 'h264-crf20-b0-fmp4/v1'
_PICTURE_FRAGMENT_FLAGS = '+empty_moov+frag_keyframe+default_base_moof+negative_cts_offsets+skip_trailer+skip_sidx'


def render_granted_picture_fragment(window, source: Path | dict[str, Path] | None, output: Path, context, *, frame_layers=()):
    """Encode each selected frame once; fragments use a fixed 90 kHz packet clock."""
    context.check()
    _verify_picture_grant(window, context, frame_layers)
    command, size, filters = _picture_window_input(window, source, threads=context.threads)
    command += picture_window_layer_arguments(window, output, context, frame_layers, filters, size)
    command += ['-an', '-map_metadata', '-1', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
        '-bf', '0', '-pix_fmt', 'yuv420p', '-frames:v', str(window.frame_count),
        '-threads:v', str(context.threads), '-video_track_timescale', '90000',
        '-movflags', _PICTURE_FRAGMENT_FLAGS, '-fs', str(context.max_output_bytes), '-f', 'mp4', str(output)]
    _run_granted_media_command(context.scheduler, context.grant, command, timeout_seconds=None,
        cancel_event=context.cancel_event, deadline_monotonic=context.deadline_monotonic,
        output_paths=(output,), max_output_file_bytes=context.max_output_bytes)
    # Bind the probe to the open file, even if a parent directory changes
    # and changes back while ffprobe is starting.
    with os.fdopen(os.open(output, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as reader:
        probed = os.fstat(reader.fileno())
        if not stat.S_ISREG(probed.st_mode):
            raise ValueError('待探测画面片段不是普通文件')
        stream = probe_granted_picture_fragment(output, context, expected_size=size,
            expected_frames=window.frame_count, max_bytes=context.max_output_bytes, probe_input_fd=reader.fileno())
    context.check()
    # The same-volume consumer checks this pre-probe identity against the
    # original open output before sealing its SHA and saving the receipt.
    return probed, stream


def probe_granted_picture_fragment(path: Path, context, *, expected_size, expected_frames, max_bytes=None, probe_input_fd=None):
    # The subprocess runner checks the full grant before launch and before exec.
    context.check_execution_limits()
    command = ['ffprobe', '-v', 'error', '-count_packets', '-show_entries',
        'stream=codec_type,codec_name,width,height,pix_fmt,avg_frame_rate,time_base,start_pts,duration_ts,nb_read_packets,has_b_frames',
        '-of', 'json', '/dev/fd/0' if probe_input_fd is not None else str(path)]
    completed = _run_granted_media_command(context.scheduler, context.grant, command, timeout_seconds=None,
        cancel_event=context.cancel_event, deadline_monotonic=context.command_deadline_monotonic, probe_input_fd=probe_input_fd)
    streams = json.loads(completed.stdout).get('streams', [])
    _check_picture_streams(streams, expected_size, expected_frames)
    if not path.is_file() or path.stat().st_size <= 0 or max_bytes is not None and path.stat().st_size > max_bytes:
        raise ValueError('画面片段文件不存在、为空或超出本单元实际许可输出上限')
    return streams[0]


def _check_picture_streams(streams, expected_size, expected_frames):
    if (len(streams) != 1 or streams[0].get('codec_type') != 'video'
            or streams[0].get('codec_name') != 'h264' or streams[0].get('pix_fmt') != 'yuv420p'
            or (streams[0].get('width'), streams[0].get('height')) != expected_size
            or streams[0].get('avg_frame_rate') != '30/1' or streams[0].get('time_base') != '1/90000'
            or streams[0].get('start_pts') != 0 or streams[0].get('has_b_frames') != 0
            or streams[0].get('duration_ts') != expected_frames * 3000
            or streams[0].get('nb_read_packets') != str(expected_frames)):
        raise ValueError(f'画面片段的编码、静音范围、画幅或完整30fps包时钟不符合请求（期望{expected_frames}帧）：{streams}')


def packet_concat_manifest(paths):
    lines = ['ffconcat version 1.0']
    for path in paths:
        path = str(Path(path).resolve())
        if '\n' in path or '\r' in path:
            raise ValueError('画面父产物路径不能含ffconcat行分隔符')
        escaped = path.replace("'", "'\\''")
        lines.append(f"file '{escaped}'")
    return ('\n'.join(lines) + '\n').encode('utf-8')


def concatenate_granted_picture_fragments(inputs, output: Path, context, *, expected_size, verified_streams=None):
    """Use FFmpeg packet copy; every actual parent remains a declared input."""
    context.check()
    request = context.scheduler._get(context.grant.request_id)
    if not inputs or len(inputs) != request.resources.get('input_count'):
        raise ValueError('画面归约必须声明全部真实父片段，不能用manifest冒充一个媒体输入')
    frames = 0
    manifest_bytes = packet_concat_manifest(path for path, _ in inputs)
    if request.resources.get('kind') == 'creation_packet_copy' and len(manifest_bytes) != request.resources['manifest_bytes']:
        raise ValueError('画面归约清单字节与原许可不一致')
    for path, count in inputs:
        if type(count) is not int or count <= 0:
            raise ValueError('画面父片段完整帧计数无效')
        stream = verified_streams.get(path) if verified_streams is not None else None
        if stream is None:
            probe_granted_picture_fragment(Path(path).resolve(), context, expected_size=expected_size, expected_frames=count)
        else:
            _check_picture_streams([stream], expected_size, count)
        frames += count
    manifest = output.with_suffix('.ffconcat')
    with manifest.open('xb') as stream:
        stream.write(manifest_bytes)
    command = ['ffmpeg', '-v', 'error', '-y', '-protocol_whitelist', 'file,pipe', '-f', 'concat',
        '-safe', '0', '-i', str(manifest), '-map', '0:v:0', '-map_metadata', '-1', '-an', '-c:v', 'copy',
        '-video_track_timescale', '90000', '-movflags', _PICTURE_FRAGMENT_FLAGS,
        '-fs', str(context.max_output_bytes), '-f', 'mp4', str(output)]
    _run_granted_media_command(context.scheduler, context.grant, command, timeout_seconds=None,
        cancel_event=context.cancel_event, deadline_monotonic=context.deadline_monotonic,
        output_paths=(output,), max_output_file_bytes=context.max_output_bytes)
    probe_granted_picture_fragment(output, context, expected_size=expected_size, expected_frames=frames,
        max_bytes=context.max_output_bytes)
    context.check()
    return output


def _probe_serial_picture_input(path: Path, context, *, expected_size, expected_frames):
    """Validate only our silent FFV1/NUT intermediate, using frames rather than its last PTS."""
    context.check()
    command = ["ffprobe", "-v", "error", "-threads", str(context.threads), "-count_frames", "-show_entries",
        "stream=codec_type,codec_name,width,height,pix_fmt,r_frame_rate,nb_read_frames:format=format_name",
        "-of", "json", str(path)]
    completed = _run_granted_media_command(context.scheduler, context.grant, command, timeout_seconds=30,
        cancel_event=context.cancel_event, deadline_monotonic=context.deadline_monotonic)
    data = json.loads(completed.stdout)
    streams = data.get("streams", [])
    if (data.get("format", {}).get("format_name") != "nut" or len(streams) != 1
            or streams[0].get("codec_type") != "video" or streams[0].get("codec_name") != "ffv1"
            or streams[0].get("pix_fmt") != "yuv420p"
            or (streams[0].get("width"), streams[0].get("height")) != expected_size
            or streams[0].get("r_frame_rate") != "30/1"
            or streams[0].get("nb_read_frames") != str(expected_frames)):
        raise ValueError("成片内部中间片的NUT编码、画幅、像素格式、30fps帧数或静音范围不符合请求")
    if not path.is_file() or not 0 < path.stat().st_size <= context.max_output_bytes:
        raise ValueError("成片内部中间片不符合许可输出上限")


def probe_preview_video(path: Path, context, *, expected_size, expected_duration_seconds, silent=False,
                        record_resources=None):
    """Check a granted preview as video; silent clips require no audio stream."""
    context.check()
    command = ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name,width,height,duration:format=duration", "-of", "json", str(path)]
    completed = _run_granted_media_command(context.scheduler, context.grant, command, timeout_seconds=30,
        cancel_event=context.cancel_event, deadline_monotonic=context.deadline_monotonic)
    if record_resources is not None:
        record_resources(completed.observed_resources)
    data = json.loads(completed.stdout)
    video = next((item for item in data.get("streams", []) if item.get("codec_type") == "video"), None)
    audio = next((item for item in data.get("streams", []) if item.get("codec_type") == "audio"), None)
    if (video is None or video.get("codec_name") != "h264"
            or (video.get("width"), video.get("height")) != expected_size
            or (silent and audio is not None) or (not silent and audio is None)):
        raise ValueError("视频预览的画幅、编码或声音范围不符合请求")
    duration = float(video.get("duration", data.get("format", {}).get("duration", 0)))
    if not math.isfinite(duration) or abs(duration - expected_duration_seconds) > .1:
        raise ValueError("视频预览未覆盖请求窗口或超出请求时长")
    if not path.is_file() or path.stat().st_size <= 0 or path.stat().st_size > context.max_output_bytes:
        raise ValueError("视频预览文件不符合许可输出上限")
    return {"duration_seconds": duration, "sample_rate": None, "channels": None,
            "width_px": video["width"], "height_px": video["height"], "silent": silent}


def render_granted_clip_preview(clip, source: Path, output: Path, context, *, aspect_ratio, max_seconds=5,
                                record_resources=None):
    from app.canvas import preview_size
    from app.visual_effects import clip_video_filters, clip_playback_rate, VisualEffects
    context.check()
    if not 0 < max_seconds <= 5:
        raise ValueError("镜头对比窗口必须在五秒以内")
    effects = VisualEffects.model_validate(clip.visual_effects)
    if effects.beauty_strength or effects.skin_exposure:
        raise ValueError("本机人像效果尚无受许可执行路径")
    width, height = preview_size(aspect_ratio)
    rate = clip_playback_rate(clip)
    source_duration = min(max_seconds * rate, clip.source_end_seconds - clip.source_start_seconds)
    expected = min(max_seconds, clip.timeline_end_seconds - clip.timeline_start_seconds)
    command = ["ffmpeg", "-v", "error", "-y", "-protocol_whitelist", "file,pipe",
        "-filter_threads", str(context.threads), "-filter_complex_threads", str(context.threads),
        "-ss", str(clip.source_start_seconds), "-t", str(source_duration), "-threads", str(context.threads), "-i", str(source),
        "-vf", clip_video_filters(clip, width=width, height=height, max_seconds=max_seconds),
        "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
        "-threads:v", str(context.threads), "-fs", str(context.max_output_bytes), "-movflags", "+faststart", str(output)]
    completed = _run_granted_media_command(context.scheduler, context.grant, command, timeout_seconds=None,
        cancel_event=context.cancel_event, deadline_monotonic=context.deadline_monotonic,
        output_paths=(output,), max_output_file_bytes=context.max_output_bytes)
    if record_resources is not None:
        record_resources(completed.observed_resources)
    return probe_preview_video(output, context, expected_size=(width,height), expected_duration_seconds=expected, silent=True,
        record_resources=record_resources)
