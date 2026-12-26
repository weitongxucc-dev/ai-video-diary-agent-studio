import type { ReactElement } from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { CreationTask, CreationTaskWorkspace as WorkspaceState } from "@/lib/types";
import type { CreationTaskWorkspace } from "../CreationTaskWorkspace";

export const baseTask: CreationTask = {
  visibility: "private",
  id: "task-1",
  workspace_id: "local",
  plan_id: "plan-1",
  name: "本地真成片",
  scenario: "制作一条中文口播视频",
  stage: "narration",
  stage_status: "failed",
  status: "failed",
  progress: 40,
  recovery_point: "script_confirmed",
  selected_topic_id: "topic-1",
  confirmed_script_id: "script-1",
  narration_cache_key: null,
  montage_plan_id: null,
  current_timeline_version_id: null,
  timeline_sequence: 0,
  can_undo: false,
  output_ready: false,
  stage_reason: "voice_identity_missing",
  stage_impact: "当前创作任务未生成配音，未调用声音模型。",
  stage_repair_action: "重新预检并选择已授权的中文声音版本。",
  stage_retryable: true,
  created_at: "2026-08-30T00:00:00Z",
  updated_at: "2026-08-30T00:00:00Z",
};

// Primary editing views stay visible; preparation/recovery is a real menu action.
export function queryWorkspaceViewControl(name: string | RegExp) {
  const tab = screen.queryByRole("tab", { name });
  if (tab) return tab;
  if (!screen.queryByRole("menu", { name: "制作进度与恢复" })) fireEvent.click(screen.getByRole("button", { name: "制作进度" }));
  return screen.queryByRole("menuitem", { name });
}
export function getWorkspaceViewControl(name: string | RegExp) {
  const control = queryWorkspaceViewControl(name);
  if (!control) throw new Error(`Work view is unavailable: ${name}`);
  return control;
}

// Historical business cases explicitly navigate to the view they exercise.
// These business scenarios inspect the optional detailed shot list explicitly.
export function openStoryboardClip(index: number) {
  const expand = screen.queryByLabelText("展开镜头列表");
  if (expand) fireEvent.click(expand);
  return within(screen.getByLabelText("镜头故事板")).getByRole("button", { name: `选择镜头 ${index}` });
}

export function renderTaskSubject(element: ReactElement<Parameters<typeof CreationTaskWorkspace>[0]>) {
  const view = render(element);
  const workspace = element.props.initialWorkspace;
  const stage = workspace.task.stage === "review" && workspace.montage?.output_url
    && workspace.subtitle_tracks.some(track => track.status === "valid") && workspace.cover_asset?.status !== "valid"
    ? "subtitle_cover" : workspace.task.stage;
  const title = { prepare: "资料准备", topic: "选题", script: "文案", narration: "配音", person: "人物与口型", montage: "视频剪辑", subtitle: "字幕与封面", subtitle_cover: "字幕与封面", review: "检查与输出", publish: "发布与数据" }[stage];
  const control = queryWorkspaceViewControl(new RegExp(`^${title}：`));
  if (control) fireEvent.click(control);
  return view;
}

export async function clickAndSettle(control: HTMLElement) {
  await act(async () => { fireEvent.click(control); });
}

export function workspace(task: CreationTask, montage: WorkspaceState["montage"] = null): WorkspaceState {
  return {
    task,
    plan: {
      updated_at:task.updated_at,
      goal: task.scenario,
      name: task.name,
      target_count: 1,
      language: "zh-CN",
      aspect_ratio: "9:16",
      duration_target_seconds: 30,
      knowledge_references: [],
      source_references: [],
      selected_voice: null,
      pronunciation_references: [],
      approved_asset_count: 1,
      approved_clip_count: 1,
      material_rule_summary: "只用已审核素材",
      material_matches: [{ asset_ref: "asset:asset-1", segment_ref: "segment:segment-1", score: 0.9, reasons: ["已审核"] }],
      model_snapshot: [],
      confirmation_points: [],
      blockers: [],
      confirmable: true,
      preflight_fingerprint: "f".repeat(64),
    },
    selected_topic: null,
    topic_evidence: [],
    scripts: [],
    available_voices: [],
    narration: null,
    person_renders: [],
    person_render_capability: {
      available: true,
      model_id: "musetalk-local",
      message: "本地人物口型模型可用。",
      repair_action: null,
    },
    montage,
    subtitle_tracks: [],
    cover_asset: null,
    subtitle_translation_capability: {
      available: false,
      model_id: null,
      message: "当前未配置英文翻译模型。",
      repair_action: "在设置中连接文字模型。",
    },
    cover_frame_capability: {
      available: true,
      model_id: "ffmpeg+Pillow",
      message: "可从当前成片选帧生成封面。",
      repair_action: null,
    },
    image_generation_capability: {
      available: false,
      model_id: null,
      message: "尚未配置图片模型。",
      repair_action: "配置图片模型后再使用 AI 生图。",
    },
  };
}

export function subtitleCoverWorkspace() {
  const task = {
    ...baseTask,
    stage: "review" as const,
    stage_status: "waiting_for_user" as const,
    status: "waiting_for_user" as const,
    progress: 90,
    current_timeline_version_id: "timeline-version-6",
    timeline_sequence: 6,
    can_undo: true,
    output_ready: true,
    stage_reason: null,
    stage_impact: null,
    stage_repair_action: null,
  };
  const result = workspace(task, {
    id: "montage-1", task_id: task.id, script_id: "script-1", script_title: "成片",
    status: "rendered", cues: [], clips: [], duration_seconds: 12,
    low_confidence_clip_count: 0, narration_reference: "narration://artifact/audio-1",
    output_url: `/api/creation-tasks/${task.id}/output`, subtitle_url: null,
    message: "成片已就绪", created_at: task.created_at, updated_at: task.updated_at,
  });
  result.subtitle_tracks = [{
    id: "subtitle-track-zh", workspace_id: "local", task_id: task.id, timeline_version_id: "timeline-version-6",
    language: "zh-CN", source_language: null,
    style: {
      name: "default", font_family: "PingFang SC", font_size: 40,
      primary_color: "#FFFFFF", emphasis_color: "#F0B35F", position: "bottom",
      bilingual_order: "source_then_translation",
    },
    cues: [{
      id: "subtitle-cue-1", source_cue_id: null, text: "真实运行不是口号",
      start_seconds: 0, end_seconds: 3.2, speaker: "主讲人", line_breaks: [], emphasis: [],
    }],
    generation_method: "timeline", model_id: null, status: "valid",
    artifact_ref: "artifact:subtitle:zh:v6", transform_id: "transform:subtitle:v6",
    failure_reason: null, impact: null, repair_action: null,
    created_at: task.created_at, updated_at: task.updated_at,
  }];
  return result;
}
