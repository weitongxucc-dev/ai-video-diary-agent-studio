"use client";
import { useTaskLlmConnection, type TaskLlmSendAttempt } from "./useTaskLlmConnection";
import { AssistantContextUsage } from "./AssistantContextUsage";
import { DialogPreferencesPanel } from "./DialogPreferencesPanel";
import { ConversationUsage } from "./ModelUsageOverview";
import { Dialog } from "./ui/overlay";
import { TaskLlmConnectionPicker } from "./TaskLlmConnectionPicker";
import { AssistantFailureCard, failureCardData, publicFailureReason } from "./assistant-cards/AssistantFailureCard";
import { AssistantProposalCard, proposalCardData } from "./assistant-cards/AssistantProposalCard";
import { AssistantResultCard } from "./assistant-cards/AssistantResultCard";
import { AssistantClarificationCard, clarificationQuestions } from "./assistant-cards/AssistantClarificationCard";
import { AssistantComparisonCard, topicCardData } from "./assistant-cards/AssistantComparisonCard";
import { cardIdentity } from "./assistant-cards/card-fields";
import { CREATION_TASKS_CHANGED_EVENT } from "./creation-task/task-list-facts";
import { WorkspaceVideo } from "./workbench/WorkspaceMedia";
import { timelineVersionVideoPath } from "@/lib/native-media-auth";
import { InputGroup, InputGroupTextarea } from "./ui/input-group";
import { Button } from "./ui/button";
import { MessageBody } from "./agent-chat/MessageBody";
import { selectingWithin, TurnFlow, TurnTrail } from "./agent-chat/TurnFlow";
import { CandidateMedia } from "./agent-chat/CandidateMedia";
import { FindTurn } from "./agent-chat/FindTurn";
import { cardText } from "./assistant-cards/card-fields";
import { AssistantQueue } from "./agent-chat/AssistantQueue";
import type { Mode } from "./agent-chat/ModeRail";
import { ChatToolbar } from "./agent-chat/ChatToolbar";
import { ComposerEditor, insertObject } from "./agent-chat/ComposerEditor";
import { identity, serializeDocument } from "./agent-chat/content";
import type { EditorView } from "prosemirror-view";
import type { AssistantTurnContent } from "@/lib/types/assistant";
import "./agent-chat/chat.css";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "./ui/popover";
import { Tooltip } from "./ui/tooltip";
import { segmentRevisionStatus, segmentAdoptionReason, displaySavedReadiness, editExecutionReadinessMessage } from './creation-task/stage-labels';

import { ConversationMessage } from "./ui/conversation-message";
import { TurnActivity, TurnToolActivity, hasPrivateExecutionText, isExportActivity, turnBlocks, type TurnReadingState } from "./AssistantTurnExecutionRecord";
import { ReferencePicker } from "./ui/reference-picker";
import type { MaterialUsageContext } from "./ui/material-usage";
import { CatalogResourceReferenceDetails, ReferenceChips } from "./ui/reference-chips";
import { TurnPdfPreview } from "./ui/turn-pdf-preview";
import { TurnVideoPreview } from "./ui/turn-video-preview";
import { displaySkillVersion, useAssistantSkillChoices, type AssistantSkillChoice } from "./assistant-skill-choices";

import { Children, Fragment, isValidElement, useEffect, useLayoutEffect, useId, useMemo, useRef, useState, type FormEvent, type KeyboardEvent, type ReactNode } from "react";
import { useAssistantReferenceStatus, useAssistantSelection } from "./AssistantConversationProvider";
import { HomeCardDialog } from "./HomeCardDialog";
import "./AssistantConversation.css";
import { Plus, ChevronDown, History, Pencil, CircleHelp, ArrowUp, ArrowDown, Copy, Check, BookOpen, Slash, Square } from "lucide-react";
import ReactMarkdown from "react-markdown";
import { createPortal } from "react-dom";
import remarkGfm from "remark-gfm";
import Link from "next/link";
import { getAgentRunTrajectory, getAssistantCapabilities, getCreationExecution, previewCreationExecution, taskMediaJobLabel, taskMediaResourceCheckLabel } from "@/lib/api";
import { isLocalEditNotResolved, localEditNotResolvedMessage, localEditValidationFeedback } from "@/lib/api/creation-transport";
import type { AssistantConversation, AssistantConversationTurn, AssistantScriptToolReceipt, CreationExecutionStatus, ResourceAdmissionReceipt } from "@/lib/types";
import type { AgentRunTrajectory } from "@/lib/types/agent-runs";
import type { AssistantGoalContinuation, AssistantInputReceipt, AssistantStoryboardRegeneration, AssistantScriptWindowRequest, AssistantResultStage, OpenAssistantResult } from "@/lib/types/assistant";
import { completedLocalEditReplyMatchesReceipt, originalProductionJob, savedAssistantResultLocation, timelineEditTargetLabel } from "./creation-task/assistant-result-location";
import { completedAudioReplyMatchesReceipt } from "./creation-task/assistant-result-audio";
import type { useAssistantConversation } from "@/components/useAssistantConversation";
import { assistantRunningTurn, assistantLatestWorkTurn, assistantTaskTurnResult, assistantTurnNeedsResultRefresh, assistantTurnHasUnknownRequest, assistantTurnBudgetBlocked, assistantTurnMediaEditAuthorizationRefused, assistantConversationGoal, assistantTurnScriptWindowRequest, assistantScriptWindowReadKey, assistantTurnGoalRefreshState, assistantSavedEditDeviceState, isAssistantCompactionTurn } from "./useAssistantConversation";
import { AssistantAgentRunStatusSlot } from "./AssistantAgentRunStatusSlot";

const commandDescriptions: Record<string, { title: string; description: string; icon: typeof Plus }> = {
  "/new": { title: "新对话", description: "保留历史，开始新一段对话", icon: Plus },
  "/resume": { title: "恢复对话", description: "选择已有对话继续", icon: History },
  "/name": { title: "命名对话", description: "为当前对话设置名称", icon: Pencil },
  "/help": { title: "查看命令", description: "查看已接通的对话操作", icon: CircleHelp },
};

type Conversation = ReturnType<typeof useAssistantConversation>;

const appendRejectedFeedback = "上一条追加要求没有发送，草稿已保留。请核对草稿和引用后再发送。";

const conversationActionFeedback = {
  history: "暂时无法读取历史对话，请重新打开。",
  create: "暂时无法创建对话，当前对话仍保留。",
  resume: "暂时无法打开所选对话，请重新选择。",
} as const;
type ReadingState = TurnReadingState;
const historyAnchoringRestoreLimitMs = 120;
const commandReadTimeoutMs = 30_000;
const isNearBottom = (node: HTMLDivElement) => node.scrollHeight - node.clientHeight - node.scrollTop <= 48;

function assistantTurnAgentRunId(turn: AssistantConversationTurn | null | undefined): string | null {
  const value = turn?.result?.agent_run_id;
  return typeof value === "string" && value.trim() ? value : null;
}

function ReadingDetails({ reading, readingKey, defaultOpen = false, className, children }: {
  reading?: ReadingState; readingKey: string; defaultOpen?: boolean; className?: string; children: ReactNode;
}) {
  return <details className={className} data-reading-key={readingKey} open={reading?.get(readingKey, defaultOpen) ?? defaultOpen}
    onToggle={event => reading?.save(readingKey, event.currentTarget.open)}>{children}</details>;
}

const goalStateLabels: Record<string, string> = {
  running: "正在执行", waiting_result: "等待后台结果", waiting_adoption: "等待查看并采用修改",
  waiting_identity: "等待核验身份", waiting_unknown: "请求结果待核实", invalidated: "原目标已停止接续",
  no_progress: "接续未取得新进展", limit_reached: "接续已暂停",
  production_completed: "成片已生成", production_failed: "制作未完成", output_checked: "助手抽查结果已返回",
};
const goalReasonLabels: Record<string, string> = {
  output_not_checked: "本轮尚无完整的助手抽查结论。",
  await_real_adoption: "实际预览已返回，请查看修改方案后决定是否采用。",
  await_actual_preview_result: "正在等待原预览作业返回，草稿尚未改变。",
  read_original_request_result: "先查询原请求的实际结果，避免重复提交。",
  request_effect_not_verified: "原请求的影响尚未核实，先查询实际结果。",
  continue_after_real_adoption: "修改已实际采用，继续完成原要求。",
  original_execution_not_settled: "原制作作业尚未结束，继续等待实际结果。",
  original_media_job_not_settled: "原媒体作业尚未结束，继续等待实际结果。",
  interactive_identity_not_available: "当前身份尚未核验，暂不能继续操作。",
  current_task_or_member_not_authorized: "当前任务或成员权限已改变，原目标不再自动执行。",
  original_request_authority_or_version_rejected: "原请求的权限或版本核验未通过，需要重新确认当前对象。",
  original_execution_no_longer_current: "原制作作业已被替代，不能沿旧结果继续执行。",
  original_media_job_no_longer_authorized: "原媒体作业已不再可访问，不能继续采用它的结果。",
  unrelated_timeline_change: "剪辑版本已发生其他修改，原目标不再沿旧版本执行。",
  completed_source_no_longer_authorized_or_current: "原素材结果的权限或版本已改变，需要重新核验。",
  original_reference_authorization_changed: "原引用的权限已改变，暂不能继续操作。",
  adoption_result_not_current: "已采用的修改不再是当前版本，需要重新核验。",
  new_user_turn: "你已发送新要求，原目标停止自动接续。",
  new_user_instruction: "后续消息已结束这次自动接续；视频任务和素材仍保留。",
  continue_adopted_creation_task: "视频任务已创建，尚未开始制作。",
  no_new_business_action: "本轮没有取得新的业务动作；已有结果仍保留。",
};
const executionStageLabels: Record<string, string> = {
  admission: "制作条件", narration: "配音", person_render: "人物画面", montage_plan: "镜头编排", render: "生成成片", cover: "封面",
};
const executionStatusLabels: Record<string, string> = {
  queued: "已排队", pending: "待执行", running: "正在运行", succeeded: "已完成", failed: "未完成",
  completed: "已完成", not_started: "未开始", cancelled: "已取消", interrupted: "已中断", skipped: "未执行", stale: "旧结果失效",
};
const completedExecutionStageStatuses = new Set(["completed", "succeeded"]);

function completedGoalOutput(goal: AssistantGoalContinuation) {
  return goal.status === "output_checked" || goal.status === "no_progress" && goal.waiting_reason === "bounded_output_checkpoint_completed"
    ? goal.completed_output_checkpoint : undefined;
}

function goalOutputSampleTimes(turns: AssistantConversationTurn[], taskId: string,
  checkpoint: NonNullable<ReturnType<typeof completedGoalOutput>>) {
  if (checkpoint.measurement_scope !== "actual_output_bounded_frames") return [];
  for (const turn of turns) {
    const job = assistantTaskTurnResult(turn)?.response?.media_job;
    if (job?.job_id !== checkpoint.observation_job_id || job.status !== "succeeded"
      || job.operation !== "output_observation" || job.result_kind !== "observation"
      || job.base_version_id !== checkpoint.timeline_version_id) continue;
    const result = job.result;
    if (!result || typeof result !== "object" || !("observation_id" in result)
      || result.observation_id !== checkpoint.observation_job_id || result.task_id !== taskId
      || result.timeline_version_id !== checkpoint.timeline_version_id || result.target?.kind !== "final"
      || result.output_role !== "composed_output" || result.measurement_scope !== checkpoint.measurement_scope
      || result.output?.producer_job_id !== checkpoint.job_id || result.output?.sha256 !== checkpoint.sha256
      || !Array.isArray(result.samples)) continue;
    const times = new Set<number>();
    for (const sample of result.samples) {
      // The decoded frame can land later than the requested seek position.
      const time = sample?.frame_timestamp_seconds;
      if (typeof time === "number" && Number.isFinite(time) && time >= 0) times.add(time);
    }
    if (times.size) return [...times].sort((a, b) => a - b);
  }
  return [];
}

function GoalOutputPreview({ path }: { path: string }) {
  const [state, setState] = useState<"closed" | "open" | "failed">("closed");
  const control = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (state !== "open") return;
    // Collapsing a reading detail only hides its contents. Release the player too.
    const details = control.current?.closest("details");
    const close = () => { if (!details?.open) setState("closed"); };
    details?.addEventListener("toggle", close);
    return () => details?.removeEventListener("toggle", close);
  }, [state]);
  return <AssistantResultCard data={{kind:"clip", title:"本轮成片已交付", action:{
    label: state === "open" ? "收起成片" : state === "failed" ? "重新读取本轮成片" : "回看本轮成片",
    expanded: state === "open", open: trigger => { control.current = trigger; setState(state === "open" ? "closed" : "open"); },
  }}}>
    {state === "open" ? <WorkspaceVideo src={path} controls playsInline preload="metadata"
      aria-label="本轮交付的成片" onError={() => setState("failed")} /> : null}
    {state === "failed" ? <p role="alert">暂时无法播放这一版，请检查文件和查看权限后重试。</p> : null}
  </AssistantResultCard>;
}

function GoalOutputInspection({ checkpoint, sampleTimes, taskId }: {
  taskId?: string;
  checkpoint: NonNullable<ReturnType<typeof completedGoalOutput>>; sampleTimes: number[];
}) {
  const path = taskId && /^[0-9a-f]{64}$/i.test(checkpoint.sha256)
    ? `${timelineVersionVideoPath(taskId, checkpoint.timeline_version_id)}?preview=true&expected_sha256=${checkpoint.sha256.toLowerCase()}`
    : null;
  return <div className="assistant-goal-receipt" aria-label="实际输出检查范围">
    <p>这份检查记录对应本轮交付时的成片。</p>
    {path ? <GoalOutputPreview key={path} path={path} /> : null}
    <p>{checkpoint.measurement_scope === "actual_output_bounded_frames"
      ? "检查范围：实际成片的有限抽帧与媒体参数，未逐帧检查。" : "实际观察已返回；具体检查范围尚不能在这里核实。"}</p>
    {sampleTimes.length ? <p>实际抽帧时间 {sampleTimes.map(time =>
      `${time.toLocaleString("zh-CN", { maximumFractionDigits: 3, useGrouping: false })} 秒`).join("、")}</p> : null}
    {checkpoint.unavailable.length ? <ul aria-label="本次未检查的内容">{checkpoint.unavailable.map((item, index) => <li key={`${item.scope}:${index}`}>{item.reason}</li>)}</ul> : null}
    <p>助手抽查与自动质检分开记录。请回看成片，确认是否符合创作要求。</p>
  </div>;
}

function HistoricalGoalOutput({ conversation, root, reading }: {
  conversation: AssistantConversation; root: AssistantConversationTurn; reading: ReadingState;
}) {
  const goal = assistantTurnGoalRefreshState(root);
  if (!goal || goal.task_id !== conversation.scope_id || goal.conversation_id !== conversation.id
    || goal.workspace_id !== conversation.workspace_id) return null;
  const reportSuperseded = goal.status === "invalidated" && goal.waiting_reason === "new_user_instruction";
  const checkpoint = reportSuperseded ? goal.completed_output_checkpoint : completedGoalOutput(goal);
  if (!checkpoint) return null;
  const turns = conversation.turns.filter(turn => turn.id === root.id || (!turn.user_message.trim() && turn.events.some(event =>
    event.type === "goal_continuation_started" && event.original_turn_id === root.id)));
  return <ReadingDetails reading={reading} readingKey={`goal:${root.id}`} className="assistant-goal-progress">
    <summary>历史成片抽查</summary>
    <div className="assistant-goal-body">
      <GoalOutputInspection taskId={goal.task_id} checkpoint={checkpoint} sampleTimes={goalOutputSampleTimes(turns, goal.task_id, checkpoint)}/>
    </div>
  </ReadingDetails>;
}

function SavedEditDeviceProgress({ status, taskId, authorizationBlocked, stop, read }: {
  status: NonNullable<ReturnType<typeof assistantSavedEditDeviceState>>; taskId: string; authorizationBlocked: boolean;
  stop: () => Promise<void>; read: () => Promise<boolean | undefined>;
}) {
  const [feedback, setFeedback] = useState<"stopping" | "unconfirmed" | null>(null);
  const submitting = useRef(false);
  if (status === "stopped") return <p role="status">后续制作已停止。已保存的修改仍保留。</p>;
  const showDeviceProgress = !authorizationBlocked && feedback === null;

  async function checkStop() {
    if (await read()) setFeedback(null);
  }

  async function requestStop() {
    if (submitting.current) return;
    submitting.current = true;
    setFeedback("stopping");
    try { await stop(); }
    catch { setFeedback("unconfirmed"); }
    finally { submitting.current = false; }
  }

  return <div className="assistant-goal-progress">
    {showDeviceProgress && (status === "explicit"
      ? <p role="status">这次制作没有开始。请完成设备准备，再在这里发送「继续制作」。</p>
      : <p>{status === "ready" ? "即将继续制作。" : "设备准备完成后将继续制作。"}</p>)}
    <div className="assistant-result-actions">
      {status !== "ready" && showDeviceProgress ? <Link className="assistant-text-action" href={`/settings?section=runtime&task_id=${encodeURIComponent(taskId)}`}>查看设备准备</Link> : null}
      {feedback === "unconfirmed"
        ? <Button variant="ghost" type="button" onClick={() => void checkStop()}>核对停止结果</Button>
        : <Button variant="ghost" type="button" disabled={feedback === "stopping"} onClick={() => void requestStop()}>
          {feedback === "stopping" ? "正在核对停止结果…" : "停止后续制作"}</Button>}
    </div>
    {feedback === "unconfirmed" ? <p role="alert">暂时无法确认后续制作是否已停止，请先核对结果。已保存的修改仍保留。</p> : null}
  </div>;
}

function GoalProgress({ value, taskScopeId, reading, refreshPaused, onRead, readingResult }: {
  value: NonNullable<ReturnType<typeof assistantConversationGoal>>; taskScopeId?: string; reading: ReadingState;
  refreshPaused: boolean; onRead: () => void; readingResult: boolean;
}) {
  const {root, goal, turns} = value;
  const execution = [...turns].reverse().map(turn => assistantTaskTurnResult(turn)?.response?.execution_status)
    .find(value => value && (!goal.production_result || value.job?.id === goal.production_result.job_id && value.job?.status === goal.production_result.status));
  const job = execution?.job;
  // Summarize adjacent completions within this job's receipt. An intervening
  // stage or status starts a new group, and the saved receipt stays intact.
  const stages = execution?.stages?.filter((stage, index, events) => {
    const previous = events[index - 1];
    return !previous || previous.stage !== stage.stage || previous.reason !== stage.reason
      || !completedExecutionStageStatuses.has(previous.status) || !completedExecutionStageStatuses.has(stage.status);
  });
  const videoReady = goal.status !== "invalidated" && (goal.production_result?.video_ready === true || execution?.video_ready === true);
  const media = [...turns].reverse().map(turn => assistantTaskTurnResult(turn)?.response?.media_job).find(Boolean);
  const reason = goal.waiting_reason && goalReasonLabels[goal.waiting_reason];
  const completed = completedGoalOutput(goal);
  const sampleTimes = completed && (taskScopeId === undefined || taskScopeId === goal.task_id)
    ? goalOutputSampleTimes(turns, goal.task_id, completed) : [];
  const active = ["running", "waiting_result", "waiting_adoption", "waiting_identity", "waiting_unknown"].includes(goal.status);
  if (goal.status === "no_progress" && goal.waiting_reason === "no_new_business_action" && !completed && !job && !media) return null;
  const currentStep = goal.status === "waiting_result" && job ? `${executionStageLabels[execution?.current_stage ?? ""] ?? "制作作业"}：${executionStatusLabels[job.status] ?? "状态待核实"}`
    : goal.status === "waiting_result" && media ? `${String(media.result_kind) === "observation" ? "输出检查" : media.result_kind === "graphic_source" ? "准备图片" : "后台预览"}：${executionStatusLabels[media.status] ?? "状态待核实"}`
      : reason;
  return <ReadingDetails reading={reading} readingKey={`goal:${root.id}`} className="assistant-goal-progress">
    <summary aria-label="本次目标执行状态"><span>{completed ? "成片已生成，助手抽查已完成" : goalStateLabels[goal.status] ?? "状态待核实"}</span>
      {active && currentStep && currentStep !== reason ? <small>{currentStep}</small> : null}</summary>
    <div className="assistant-goal-body">
      {completed ? <GoalOutputInspection taskId={taskScopeId === goal.task_id ? taskScopeId : undefined} checkpoint={completed} sampleTimes={sampleTimes}/> : null}
      {reason ? <p>{reason}</p> : null}
      {goal.status === "production_completed" && !completed ? <p>自动质检结果请在作品的「成片检查」中查看。画面和声音请以成片回放为准。</p> : null}
      {goal.production_result && !execution ? <div className="assistant-goal-receipt" aria-label="实际制作结果"><p>{goal.production_result.status === "succeeded" && goal.production_result.video_ready ? "本轮记录显示成片已生成。" : "制作未完成，请查看原任务的实际原因。"}</p></div> : null}
      {goal.status === "production_failed" ? <p>制作未完成，原任务和已保存修改仍保留，可查看实际失败原因后继续。</p> : null}
      {execution && job ? <div className="assistant-goal-receipt" aria-label="实际制作结果">
        <p>{job.status === "succeeded" ? videoReady ? "本轮记录显示成片已生成。" : "制作已结束，还需确认成片是否可用。"
          : `制作作业 · ${executionStatusLabels[job.status] ?? "状态待核实"}`}</p>
        {job.failure_reason ? <p>制作未完成，可在原作品中查看这次作业。</p> : null}
        {stages?.length ? <ul aria-label="实际制作阶段">{stages.map((stage, index) => <li key={`${stage.stage}:${index}`}>
          {executionStageLabels[stage.stage] ?? "制作步骤"} · {executionStatusLabels[stage.status] ?? "状态待核实"}
        </li>)}</ul> : null}
      </div> : null}
      {completed || videoReady && (goal.production_result?.status === "succeeded" || job?.status === "succeeded")
        ? <div>
          <Link className="assistant-text-action" href={`/tasks/${encodeURIComponent(goal.task_id)}`}>打开作品</Link>
          <p>作品页会打开当前版本。此前的交付可在版本历史查看。</p>
        </div> : null}
      {refreshPaused && active ? <p>自动查询已暂停；后台状态仍以实际结果为准，可以手动查询。</p> : null}
      {active || job?.status === "interrupted" ? <Button variant="ghost" className="assistant-text-action" type="button" disabled={readingResult} onClick={onRead}>{readingResult ? "正在查询…" : "查询目标进展"}</Button> : null}
    </div>
  </ReadingDetails>;
}

export function AssistantFailureMessage({ summary = "这次操作未能确认。请查看当前对话中的结果，再决定是否继续。" }: { summary?: string }) {
  return <span>{summary}</span>;
}

function CopyReply({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState(false);
  if (!text) return null;
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true); setCopyError(false);
      window.setTimeout(() => setCopied(false), 1500);
    } catch { setCopyError(true); }
  }
  const label = copied ? "已复制" : copyError ? "复制未成功" : "复制回复";
  return <><Button variant="ghost" className="assistant-copy assistant-icon-action"
    aria-label={label} title={label} onClick={() => void copy()} type="button">
    {copied ? <Check size={14}/> : <Copy size={14}/>}
  </Button><span className="assistant-visually-hidden" aria-live="polite">
    {copied ? "已复制回复" : copyError ? "复制失败，可选中正文复制。" : ""}
  </span></>;
}

// Keep the latest public words visible while withholding incomplete inline
// delimiters from the current line. Settled content keeps its original source.
function streamingMarkdown(text: string) {
  const end = text.lastIndexOf("\n") + 1;
  const line = text.slice(end).replace(/(?<!\\)\[([^\[\]]*)\]\([^)]*$/, "$1");
  const markers = new Map<string, number>();
  for (const token of line.matchAll(/(?<![\\*_`])(?:\*{1,3}|_{1,3}|`+)(?![*_`])/g)) {
    if (token[0] === "*" && /^\s*$/.test(line.slice(0, token.index)) && /\s/.test(line[token.index + 1] ?? "")) continue;
    if (token[0].startsWith("_") && /[\p{L}\p{N}]/u.test(line[token.index - 1] ?? "")
      && /[\p{L}\p{N}]/u.test(line[token.index + token[0].length] ?? "")) continue;
    if (markers.has(token[0])) markers.delete(token[0]);
    else markers.set(token[0], token.index);
  }
  return text.slice(0, end) + [...markers].sort((a,b) => b[1] - a[1])
    .reduce((visible, [marker, index]) => visible.slice(0, index) + visible.slice(index + marker.length), line);
}

function returnedFailureText(turn: AssistantConversationTurn) {
  return [
    turn.result?.kind === "failure" ? turn.result.message : null,
    ...turn.events.flatMap(event => event.type === "error" || event.type === "unknown" ? [event.message]
      : event.type === "tool_end" && !event.ok
        ? [event.summary, event.failure?.reason, event.failure?.impact, event.failure?.repair_action] : []),
  ].filter((value): value is string => typeof value === "string" && Boolean(value.trim()));
}

const savedEditConclusion = "修改已保存到草稿，可撤销。";
const previewConclusion = "修改方案已准备好，可以查看并决定是否采用。";
const legacyEditBoilerplate = [
  "保留原素材与原声；这是草稿区间变化，听感与切点须用实际预览检查，可整组撤销。",
  "保留原素材与原声；这是草稿区间变化，听感与切点须实际预览检查，可整组撤销。",
  "请在工作台确认后应用本提案；确认修改不等于完整成片已生成，成片以实际输出结果为准。",
  "保存时已确认制作权限，尚未检查电脑是否能开始制作。",
  "本次保存时后台执行授权已核验；设备准入尚未检查。",
];
const editableConclusions = [
  savedEditConclusion, previewConclusion,
  "修改预览已完成，可以查看并决定是否采用；当前草稿尚未改变。",
  "修改已应用并保存到草稿，可撤销；成片尚未重新生成。",
  "修改已保存到可撤销的时间线版本；本次尚未重新生成视频。",
  "修改已保存，可撤销；成片尚未重新生成。",
];

function cleanEditReply(text: string, projectEditConclusion = false) {
  const suffixes = projectEditConclusion ? [...legacyEditBoilerplate, ...editableConclusions] : legacyEditBoilerplate;
  let reply = text.trimEnd();
  // A legacy host could append multiple receipts, including inside the final list item.
  while (reply) {
    const suffix = suffixes.find(value => reply.endsWith(value));
    if (!suffix) break;
    reply = reply.slice(0, -suffix.length).trimEnd();
  }
  return reply;
}

function readableAssistantReply(turn: AssistantConversationTurn) {
  const reply = turn.assistant_text.trimEnd();
  if (hasPrivateExecutionText(reply) || returnedFailureText(turn).some(message => reply.includes(message))) return "";
  return reply;
}

function TurnContent({ turn, blocks = turnBlocks(turn), reading, visibleResultNotes, receipt,
  conclusion, trajectory, ordered = false }: {
  ordered?: boolean;
  turn: AssistantConversationTurn; blocks?: ReturnType<typeof turnBlocks>; reading?: ReadingState;
  visibleResultNotes?: string; receipt?: ReactNode;
  conclusion?: {message: string; alert?: boolean} | null;
  trajectory?: AgentRunTrajectory | null;
}) {
  const goal = turn.result?.kind === "creation_task_adopted" ? assistantTurnGoalRefreshState(turn) : null;
  const needsPreparation = goal?.status === "waiting_result" && goal.waiting_reason === "await_render_device_preparation";
  const tools = blocks.flatMap(block => block.kind === "tools" ? block.tools : []);
  const firstToolBlock = blocks.find(block => block.kind === "tools");
  const surfacedElsewhere = [goal ? null : turn.assistant_text, visibleResultNotes].filter(Boolean).join("\n");
  const hasReceipt = blocks.some(block => block.kind === "result");
  const lastText = [...blocks].reverse().find(block => block.kind === "text");
  const returnedFailures = returnedFailureText(turn);
  const hasBody = blocks.some(block => block.kind === "text" && !hasPrivateExecutionText(block.text)
    && !returnedFailures.some(message => block.text.includes(message)));
  const fallbackConclusion = blocks.some(block => block.kind === "notice" && block.state === "unknown")
    ? {message: "这次请求的结果仍待核实。"}
    : !hasBody && turn.status === "failed" ? {message: "这轮回复未能完成。", alert: true} : null;
  const closing = conclusion === undefined ? fallbackConclusion : conclusion;
  const showTrajectory = trajectory && !closing && !visibleResultNotes && !goal ? trajectory : null;
  const render = (block: typeof blocks[number]) => {
      if (block.kind === "result") return <Fragment key={block.key}>{receipt}</Fragment>;
      if (block.kind === "notice") return null;
      if (block.kind === "input") return <InputReceipt key={block.key} item={block.item} reading={reading}/>;
      if (block.kind === "tools") return ordered ? <TurnToolActivity key={block.key} group={block.key}
        expanded={block.tools.some(t=>t.state!=="succeeded" && t.state!=="running")}
        turn={turn} tools={block.tools} reading={reading} surfacedElsewhere={surfacedElsewhere}/> : block === firstToolBlock ? <TurnToolActivity key={block.key}
        turn={turn} tools={tools} reading={reading} surfacedElsewhere={surfacedElsewhere}/> : null;
      if (goal && block === lastText) return null;
      if (hasPrivateExecutionText(block.text) || returnedFailures.some(message => block.text.includes(message))) return null;
      return <div key={block.key} className="assistant-markdown-wrap" aria-busy={turn.status === "running"}>
        <ConversationMessage className="assistant-markdown">
          <ReactMarkdown remarkPlugins={[remarkGfm]}>{turn.status === "running" && block === lastText ? streamingMarkdown(block.text) : block.text}</ReactMarkdown>
        </ConversationMessage>
      </div>;
  };
  return <>
    {ordered ? <TurnFlow blocks={blocks} turn={turn} reading={reading} render={render}/> : blocks.map(render)}
    {!hasReceipt ? receipt : null}
    {closing && !surfacedElsewhere.includes(closing.message)
      ? <p className="assistant-turn-conclusion" role={closing.alert ? "alert" : "status"}>{closing.message}</p> : null}
    {showTrajectory && !tools.length && turn.status !== "running" ? <AssistantAgentRunStatusSlot trajectory={showTrajectory}/> : null}
    {!closing && !goal ? <TurnActivity turn={turn} tools={tools} trajectory={showTrajectory}/> : null}
    {goal ? <div className="assistant-markdown-wrap">
      {needsPreparation ? <p>作品已保存，等待设备准备。<Link className="assistant-text-action"
        href={`/settings?section=runtime&task_id=${encodeURIComponent(goal.task_id)}`}>查看设备准备</Link>，完成后将继续制作。</p>
        : <p>{goalStateLabels[goal.status] ?? "任务状态待核实"}。</p>}
      {goal.waiting_reason && goalReasonLabels[goal.waiting_reason] ? <p>{goalReasonLabels[goal.waiting_reason]}</p> : null}
      <Link className="assistant-text-action" href={`/tasks/${encodeURIComponent(goal.task_id)}`}>打开这个视频任务</Link>
    </div> : null}
  </>;
}

function conversationHistoryTitle(conversation: AssistantConversation): string {
  if (
    conversation.scope_kind !== "home" || !conversation.scope_id.startsWith("draft:")
    || conversation.title !== "新对话" || conversation.turns.length > 0
  ) return conversation.title;

  const draft = Array.from(conversation.draft_text.trim().replace(/\s+/g, " "));
  if (!draft.length) return conversation.title;
  const preview = draft.length > 48 ? draft.slice(0, 48).join("") + "…" : draft.join("");
  return `未发送 · ${preview}`;
}

function AssistantConversationHeaderActions({ state, title, busy, openPreferences, onConversationChange, onInput, legacyHistory, historyOpen, onHistoryChange }: {
  state: Conversation; title: string; busy: boolean; onConversationChange?: () => void; onInput: (value: string) => void;
  openPreferences: () => void;
  legacyHistory?: ReactNode; historyOpen: boolean; onHistoryChange: (open: boolean) => void;
}) {
  const [name, setName] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const disabled = state.loading || busy || Boolean(assistantRunningTurn(state.conversation));
  const close = () => { onHistoryChange(false); setName(null); };
  return <div className="assistant-header-controls">
    <Popover open={historyOpen} onOpenChange={open => {
      if (!open) { close(); return; }
      onHistoryChange(true);
      void state.loadList().catch(() => state.setError(conversationActionFeedback.history));
    }}>
      <PopoverTrigger render={<Button variant="ghost" type="button" className="assistant-title-trigger"/>}
        aria-label={`历史对话：${title}`} title={title}>
        <span className="assistant-header-title">{title}</span><ChevronDown size={14} aria-hidden="true"/>
      </PopoverTrigger>
      <PopoverContent side="bottom" className="assistant-history-popover">
        <PopoverTitle className="assistant-list-title">历史对话</PopoverTitle>
        {name !== null ? <form className="assistant-history-rename" onSubmit={event => {
          event.preventDefault();
          const value = name.trim();
          if (!value || saving) return;
          setSaving(true);
          void state.rename(value).then(() => { setName(null); void state.loadList().catch(() => state.setError(conversationActionFeedback.history)); })
            .catch(() => state.setError("名称没有保存，请重试。")).finally(() => setSaving(false));
        }}>
          <input aria-label="对话名称" value={name} onChange={event => setName(event.target.value)} autoFocus/>
          <Button type="submit" disabled={!name.trim() || saving}>保存名称</Button>
        </form> : state.conversation ? <Button variant="ghost" type="button" disabled={disabled} onClick={() => setName(title)}><Pencil size={14}/>重命名</Button> : null}
        {state.conversation ? <Button variant="ghost" type="button" onClick={() => {
          close(); openPreferences();
        }}>对话偏好</Button> : null}
        <div className="assistant-resume-list">{state.conversations.map(item => <Button variant="ghost" type="button" key={item.id} disabled={disabled}
          aria-current={item.id === state.conversation?.id ? "true" : undefined}
          onClick={() => { void state.resume(item.id).then(next => { onConversationChange?.(); onInput(next.draft_text); close(); }).catch(() => state.setError(conversationActionFeedback.resume)); }}>
          <strong>{conversationHistoryTitle(item)}</strong></Button>)}</div>
        {legacyHistory}
      </PopoverContent>
    </Popover>
    <Button variant="ghost" className="assistant-icon-action" type="button" aria-label="新建对话" title="新建对话" disabled={disabled}
      onClick={() => { void state.createNew().then(next => { onConversationChange?.(); onInput(next.draft_text); }).catch(() => state.setError(conversationActionFeedback.create)); }}><Plus size={16}/></Button>
  </div>;
}

function turnProposalId(turn: AssistantConversationTurn) {
  const result = assistantTaskTurnResult(turn);
  const previewId = result?.response?.edit_preview?.proposal?.id;
  const continuationId = result?.continuation?.proposal_id;
  if (continuationId && previewId && continuationId !== previewId) return null;
  const id = continuationId ?? previewId;
  return cardIdentity(id) ? id : null;
}

function canOpenTurnProposal(turn: AssistantConversationTurn, taskId?: string | null, workspaceId?: string) {
  const result = assistantTaskTurnResult(turn);
  const proposal = result?.response?.edit_preview?.proposal;
  if (!taskId || !proposal || proposal.task_id !== taskId || proposal.status !== "proposed"
    || (workspaceId && proposal.workspace_id !== workspaceId) || !turnProposalId(turn)
    || turn.status === "running" || turn.status === "stopped") return false;
  const continuation = result.continuation;
  if (continuation) return (!continuation.task_id || continuation.task_id === taskId)
    && continuation.status === "proposed" && continuation.actionable;
  return turn.status === "completed" && result.edit_preview === true;
}

const resultStageLabels: Record<AssistantResultStage, string> = {
  script: "查看当前文案", narration: "查看当前配音", montage: "查看当前剪辑",
};

function savedResultLocation(turn: AssistantConversationTurn, taskId: string) {
  if (canOpenTurnProposal(turn, taskId) || assistantTurnHasUnknownRequest(turn, taskId)) return null;
  return savedAssistantResultLocation(turn, taskId);
}

function storyboardRegenerationSummary(outcome: AssistantStoryboardRegeneration | null | undefined) {
  if (!outcome) return null;
  if (outcome.kind !== "storyboard_regeneration_receipt") return outcome.kind === "storyboard_regeneration_unknown"
    ? "故事板重算结果尚未核实；原请求定位已保留，请查询原请求，不重复提交。"
    : "故事板重算请求已被拒绝；未取得新故事板版本。";
  if (outcome.receipt.status === "succeeded") return outcome.action === "query"
    ? "原请求记录：故事板版本已保存；不代表当前版本或成片已更新。"
    : "新故事板版本已保存，可撤销；成片尚未重新生成。";
  const statusLabels = {
    queued: "故事板重算已排队；尚未保存新故事板版本。",
    running: "正在重算故事板；尚未保存新故事板版本。",
    interrupted: "故事板重算已中断；尚未核实新故事板版本是否保存。",
    failed: "故事板重算失败；原稿保留。",
    cancelled: "故事板重算已取消；未保存新故事板版本。",
  };
  return `${outcome.action === "query" ? "原故事板重算请求：" : ""}${statusLabels[outcome.receipt.status]}`;
}

function scriptWindowSummary(receipt: AssistantScriptWindowRequest | null) {
  if (!receipt) return null;
  if (receipt.status === "saved") return receipt.operation === "start" ? "文案首窗已保存，可继续补全文案；尚未完整核查并采用。" : "文案窗口已保存，其他已存段保留；尚未完整核查并采用。";
  if (receipt.status === "confirmed") return "已核查并采用完整文案。";
  if (receipt.status === "not_submitted" || receipt.submission_effect === "not_submitted") return "这次文案修改未提交，原稿已保留。";
  if (receipt.status === "rejected" || receipt.submission_effect === "rejected") return "这次文案修改已被拒绝，原稿已保留。";
  return "暂时无法确认这次文案修改是否保存。请先查询原请求。";
}
function scriptToolSummary(receipt: AssistantScriptToolReceipt | null | undefined) {
  if (!receipt) return null;
  const action = {save: "保存", query: "查询", update: "更新", revoke: "停用"}[receipt.action];
  const name = typeof receipt.tool?.name === "string" ? `「${receipt.tool.name}」` : "";
  const version = receipt.tool_version ? `（v${receipt.tool_version}）` : "";
  if (receipt.status === "unknown") {
    return `工具${action}结果尚未核实；已保留本次输入，请先查看结果。${receipt.action === "update" || receipt.action === "revoke"
      ? `当前观察到的工具版本${version}不能证明本次${action}成功。` : ""}`;
  }
  if (receipt.status === "rejected") return `未获准${action}此工具，请核对权限和所选版本。`;
  if (receipt.status === "not_submitted") return `工具${action}请求没有提交；请查看具体原因。`;
  return receipt.action === "revoke" ? `工具${name}${version}已停用；已有图片和视频仍保留。`
    : receipt.action === "update" ? `工具${name}的新版本${version}已保存；已有图片和视频保持不变。`
      : receipt.action === "query" ? `已查到原工具${name}${version}。本次输入是否保存仍需核对。`
        : `可复用图片工具${name}${version}已保存；尚未应用图片或生成成片。`;
}

function ResourceWaitReceipt({ receipt, reading, readingKey }: {
  receipt: ResourceAdmissionReceipt; reading?: ReadingState; readingKey: string;
}) {
  const historical = receipt.context === "history";
  return <ReadingDetails reading={reading} readingKey={readingKey} defaultOpen={!historical}>
    <summary>{historical ? "历史资源检查" : "首次资源检查"} · {receipt.observation_kind === "first_unknown" ? "暂未核实" : "未通过"}</summary>
    <p>首次检查时间：<time dateTime={receipt.checked_at}>{new Date(receipt.checked_at).toLocaleString("zh-CN", { timeZone: "UTC", hour12: false })} UTC</time></p>
    <p>{receipt.observation_kind === "first_unknown" ? "首次检查没有确认设备资源是否足够。"
      : historical ? "首次检查时设备资源余量不足。" : "首次检查时设备资源余量不足，本请求仍在等待。"}</p>
    {historical ? <p>这是该请求的历史检查记录，不能代表当前设备资源或执行许可。</p> : null}
    {receipt.observed_interval_seconds !== null ? <p>采样窗口：{receipt.observed_interval_seconds.toLocaleString("zh-CN", { maximumFractionDigits: 20 })} 秒。</p> : null}
    {receipt.checks.length ? <ul aria-label="首次资源检查数值">{receipt.checks.map(check => <li key={check.metric}>{taskMediaResourceCheckLabel(check)}</li>)}</ul> : null}
    {!historical ? <p>请等待资源恢复后查询原请求。</p> : null}
  </ReadingDetails>;
}

const inputStatusLabels = { accepted: "等待当前步骤完成", consumed: "正在处理", completed: "已处理", withdrawn: "已撤回", rejected: "未执行", interrupted: "已中断" };

function InputReceipt({ item, reading }: { item: AssistantInputReceipt; reading?: ReadingState }) {
  const readingKey = `input:${item.input_id}`;
  const hasDetails = Boolean(item.understanding || item.business_effect || item.catalog_references?.length
    || item.reason === "turn_ended_before_input_receipt" || item.reason === "read_original_input_request");
  const ongoing = item.status === "consumed";
  return <div className="assistant-input-receipt" data-input-status={item.status}>
    <ConversationMessage className="assistant-user-message" collapse={!ongoing} savedOpen={reading?.get(`${readingKey}:message`, false)}
      onOpenChange={open => reading?.save(`${readingKey}:message`, open)}><MessageBody content={item} text={item.message}/></ConversationMessage>
    {!ongoing && (item.status !== "completed" || hasDetails) ? <div className="assistant-input-status-line">
      <span>{inputStatusLabels[item.status]}</span>
    </div> : null}
    {hasDetails ? <ReadingDetails reading={reading} readingKey={readingKey} className="assistant-input-details">
      <summary>查看这条要求的结果</summary>
      {item.catalog_references?.map(ref => <CatalogResourceReferenceDetails key={`${ref.resource_id}:${ref.version}`} item={ref}/>)}
      {item.understanding ? <p>{{query:"查询",clarification:"待补充说明",candidate:"尝试方案",effective_modification:"修改要求",adoption:"采用要求",independent_goal:"新要求"}[item.understanding.kind]}：{item.understanding.summary}</p> : null}
      {item.understanding && !item.business_effect && item.understanding.kind === "effective_modification" ? <p>已理解要求，正在核对修改是否生效。</p> : null}
      {item.business_effect ? <p>{({
        created: "已收到修改要求。", queued: "修改已排队。", running: "正在处理修改。",
        applied: "修改已保存。", succeeded: "修改已完成。", failed: "修改未完成。",
        cancelled: "修改已取消。", interrupted: "修改已中断。", result_unknown: "修改结果待核实。",
      } as Record<string, string>)[item.business_effect.status] ?? "这次修改的状态待核实。"}</p> : null}
      {item.reason === "turn_ended_before_input_receipt" ? <p>上一轮已结束，还不能确认是否处理了这条要求。</p>
        : item.reason === "read_original_input_request" ? <p>仍在核对这条修改要求。</p> : null}
    </ReadingDetails> : null}
  </div>;
}

function settledDeviceRefusalOrigin(turn: AssistantConversationTurn, taskScopeId: string | undefined) {
  const failure = turn.result?.business_failure;
  if (turn.status !== "failed" || turn.result?.settled_device_refusal !== true
      || !failure || typeof failure !== "object" || !("task_id" in failure) || failure.task_id !== taskScopeId
      || !("submission_effect" in failure) || failure.submission_effect !== "not_submitted") return undefined;
  const origin = turn.events.find(event => event?.type === "goal_continuation_started" && event.source_kind === "business_event");
  return origin?.type === "goal_continuation_started" ? origin.original_turn_id : undefined;
}

function isRetryableExport(execution: CreationExecutionStatus, jobId: string) {
  return execution.current_stage === "render" && execution.job?.kind === "creation_task_execution"
    && execution.job.id === jobId && !execution.video_ready
    && (execution.job.status === "failed" || execution.job.status === "interrupted");
}

function exportRetryTarget(conversation: AssistantConversation, turn: AssistantConversationTurn) {
  const taskId = conversation.scope_id;
  if (conversation.scope_kind !== "task" || turn.status === "running" || turn.status === "stopped"
    || assistantTurnHasUnknownRequest(turn, taskId) || assistantTurnBudgetBlocked(turn)
    || turn.events.some(event => event.type === "unknown" || event.type === "tool_end" && event.failure?.submission_effect === "unknown")) return null;
  const execution = assistantTaskTurnResult(turn)?.response?.execution_status;
  const original = originalProductionJob(conversation, turn.id);
  if (original && execution?.task_id === taskId && isRetryableExport(execution, original.jobId)) {
    return {taskId, jobId: original.jobId};
  }
  // A settled preflight refusal is not evidence of a new export. Before a new
  // instruction, also verify that no export was actually accepted for this work.
  const lastExport = [...turn.events].reverse().find(event => event.type === "tool_end" && isExportActivity(event.label));
  if (lastExport?.type === "tool_end" && !lastExport.ok && !original && !execution?.job
    && lastExport.failure?.submission_effect === "not_submitted"
    && "stage" in lastExport.failure && lastExport.failure.stage === "execution_preflight"
    && "task_id" in lastExport.failure && lastExport.failure.task_id === taskId) {
    return {taskId, jobId: null};
  }
  return null;
}

function hasSingleRejectedExport(turn: AssistantConversationTurn, taskId: string) {
  const exportEvents = turn.events.filter(event =>
    (event.type === "tool_start" || event.type === "tool_end") && isExportActivity(event.label));
  const end = exportEvents.at(-1);
  if (end?.type !== "tool_end" || end.ok !== false || end.failure?.submission_effect !== "rejected"
    || ("task_id" in end.failure && end.failure.task_id !== taskId)) return false;
  return exportEvents.slice(0, -1).every(event => event.type === "tool_start" && event.tool_id === end.tool_id);
}

function hasExportJobEvidence(turn: AssistantConversationTurn) {
  const result = turn.result;
  const response = result?.response;
  const actions = result?.goal_business_actions;
  return Boolean(result?.execution_action || result?.execution_status || result?.goal_continuation
    || (response && typeof response === "object"
      && (("execution_action" in response && response.execution_action) || ("execution_status" in response && response.execution_status)))
    || (Array.isArray(actions) && actions.some(action => action?.kind === "execution_status"))
    || turn.events.some(event => event.type === "business_result" && event.job_id));
}

function TurnView({ onOpenTurnTrace, append, turn, conversationId, reading, onTransferReply, onCreatePlanFromReply, onOpenEditProposal, onOpenCreationRequest, onOpenResultStage, transferDraftState, onContinue, restoreBlocked, proposalReadBlocked, onReadResult, readingResult, refreshPaused, windowReadError, taskScopeId, taskConversation, outputRecovered = false, productionRecovered = false, latest, inputReceipts = [], retryExport, retryExportPending, retryExportBlocked, trajectory, comparison, renderGoalReceipt }: { onOpenTurnTrace?:(turn:AssistantConversationTurn)=>void; append?:(text:string)=>void; renderGoalReceipt?: (authorizationBlocked: boolean) => ReactNode; conversationId?: string; inputReceipts?: AssistantInputReceipt[]; turn: AssistantConversationTurn; retryExport?: () => void; retryExportPending?: boolean; retryExportBlocked?: string; trajectory?: AgentRunTrajectory | null; reading?: ReadingState; onTransferReply?: (turn: AssistantConversationTurn, replace: boolean) => void; onCreatePlanFromReply?: (turn: AssistantConversationTurn) => void; onOpenEditProposal?: (turn: AssistantConversationTurn) => void; onOpenCreationRequest?: (turn: AssistantConversationTurn) => void; onOpenResultStage?: OpenAssistantResult; transferDraftState: "none" | "draft" | "confirmed"; onContinue: (message: string) => void; restoreBlocked: boolean; proposalReadBlocked: boolean; onReadResult: (turn: AssistantConversationTurn, openProposal?: boolean) => void; readingResult: boolean; refreshPaused: boolean; windowReadError?: string; taskScopeId?: string;
  taskConversation?: AssistantConversation; latest?: boolean; comparison?: ReactNode; outputRecovered?: boolean; productionRecovered?: boolean }) {
  const businessContinuation = turn.events.some(event =>
    event?.type === "goal_continuation_started" && event.source_kind === "business_event");
  const result = turn.result;
  const taskResult = assistantTaskTurnResult(turn);
  const refusalOrigin = settledDeviceRefusalOrigin(turn, taskScopeId);
  const refusalRoot = refusalOrigin ? taskConversation?.turns.find(candidate => candidate.id === refusalOrigin) : undefined;
  // A child refusal only describes that attempt. The original goal owns the
  // combined result and may still need to check a previously accepted job.
  const confirmedDeviceRefusal = refusalRoot && taskConversation
    && assistantSavedEditDeviceState(taskConversation, refusalRoot) === "explicit"
    && !assistantTurnHasUnknownRequest(refusalRoot, taskScopeId);
  const unconfirmedDeviceReply = Boolean(refusalOrigin && !confirmedDeviceRefusal);
  const [locationNotice, setLocationNotice] = useState<string | null>(null);
  const [replaceDraft, setReplaceDraft] = useState(false);
  const continuation = taskResult?.continuation;
  const job = taskResult?.response?.media_job;
  const request = taskResult?.response?.edit_request;
  const toolSummary = scriptToolSummary(taskResult?.response?.script_tool);
  const scriptWindow = assistantTurnScriptWindowRequest(turn, taskScopeId);
  const windowSummary = scriptWindowSummary(scriptWindow);
  const windowInputMismatch = taskResult?.response?.script_window_request && !scriptWindow;
  const storyboard = taskResult?.response?.storyboard_regeneration;
  const storyboardSummary = storyboardRegenerationSummary(storyboard);
  const segment = taskResult?.response?.segment_revision;
  const segmentSummary = segment?.revision ? segmentRevisionStatus(segment.revision)
    : segment?.failure?.submission_effect === 'not_submitted' ? '本段修改未提交'
      : segment?.failure?.submission_effect === 'rejected' ? '本段修改已被拒绝'
        : segment ? '本段修改结果尚未知；请先查询原请求' : null;
  const restore=taskResult?.response?.timeline_restore;
  const appliedEdit = taskResult?.response?.timeline_action === 'apply' && request?.phase === 'apply'
    && request.status === 'recorded' ? request.result : null;
  const budgetBlocked = assistantTurnBudgetBlocked(turn);
  const unknownRequest = assistantTurnHasUnknownRequest(turn, taskScopeId)
    || (result?.kind === "failure" && result.submission_effect === "unknown");
  const editDeviceState = taskConversation && assistantSavedEditDeviceState(taskConversation, turn);
  const earlierDeviceReply = Boolean(editDeviceState && (!unknownRequest || editDeviceState === "stopped"));
  const originalGoal = result?.awaiting_device_for_edit ? assistantTurnGoalRefreshState(turn) : null;
  const checkingDeviceRefusal = originalGoal?.status === "waiting_unknown" && taskConversation
    && originalGoal.conversation_id === taskConversation.id && originalGoal.workspace_id === taskConversation.workspace_id
    && originalGoal.task_id === taskScopeId && taskConversation.turns.some(child =>
      child.id === originalGoal.current_turn_id && settledDeviceRefusalOrigin(child, taskScopeId) === turn.id);
  // An unknown result stops the current device guidance, but cannot make
  // the saved reply's earlier readiness assessment current again.
  const showDeviceReplyAsHistory = Boolean(editDeviceState || checkingDeviceRefusal);
  const editReadiness = appliedEdit && "execution_readiness" in appliedEdit ? appliedEdit.execution_readiness : null;
  const savedReadiness = restore?.receipt?.status === 'applied' ? restore.receipt.execution_readiness : editReadiness;
  const savedReadinessMessage = editExecutionReadinessMessage(savedReadiness);
  const editOperation = appliedEdit && "operation" in appliedEdit ? appliedEdit.operation : null;
  // A device wait can supersede an inconclusive save-time check. It doesn't clear
  // a restriction recorded for this same saved version.
  const deviceWaitAuthorization = earlierDeviceReply && editDeviceState !== "stopped" && request?.task_id === taskScopeId
    && editOperation && typeof editOperation === "object" && "result_version_id" in editOperation
    && editOperation.result_version_id === result?.awaiting_device_for_edit
    && editReadiness && typeof editReadiness === "object" && "status" in editReadiness && editReadiness.status === "not_ready"
    && (!("reason_code" in editReadiness) || editReadiness.reason_code !== "task_authorization_unverified")
    ? editExecutionReadinessMessage(editReadiness) : null;
  const readinessMessage = !earlierDeviceReply && !unknownRequest ? savedReadinessMessage : null;
  const readinessBlocked = Boolean(readinessMessage && savedReadiness && typeof savedReadiness === "object"
    && "status" in savedReadiness && savedReadiness.status === "not_ready");
  const restoreSummary=restore?.receipt?.status==='applied'?'原修改的撤销或重做已保存为新版本'
    : restore?.receipt?.status==='refused' || restore?.failure?.submission_effect==='rejected'?'原撤销或重做已被拒绝'
      : restore?.failure?.submission_effect==='not_submitted'?'撤销或重做未提交'
        : restore?'撤销或重做结果尚未知；请查询原请求':null;
  const storyboardFailure = storyboard?.kind === "storyboard_regeneration_receipt"
    ? storyboard.receipt.failure_reason : storyboard?.failure.reason;
  const outcomeStatus = continuation?.status ?? job?.status;
  const mediaJobLabel = job && job.status === "queued"
    ? taskMediaJobLabel(job) : null;
  const pendingResult = assistantTurnNeedsResultRefresh(turn, taskScopeId);
  const waitingForOriginal = pendingResult || ["queued", "running", "interrupted"].includes(outcomeStatus ?? "");
  const previewRefused = request?.phase === "preview" && request.task_id === taskScopeId
    && (request.status === "rejected" || request.status === "not_submitted");
  const showMissingCandidate = turn.status === "completed" && !unknownRequest && (!waitingForOriginal || previewRefused)
    && !taskResult?.edit_preview && !taskResult?.response?.edit_preview && !continuation?.actionable;
  const noCandidate = showMissingCandidate && taskResult?.reference_edit_outcome === "no_candidate";
  const noRegisteredCandidate = showMissingCandidate && taskResult?.reference_edit_outcome === "no_registered_candidate";
  const graphicSourceReady = job?.result_kind === "graphic_source" && job.status === "succeeded"
    && job.result && "source_ref" in job.result && "artifact_id" in job.result;
  const graphicSourceSummary = "图片来源已生成，可以继续预览它在视频里的效果；尚未应用到草稿或生成成片。";
  const businessSummary = taskResult ? unknownRequest
    ? "请求结果尚未核实；原请求定位已保留。先查询结果，不重复提交。"
    : graphicSourceReady ? graphicSourceSummary
    : request?.status === "rejected" ? request.phase === "observation"
      ? "本次输出检查已被拒绝；原成片保留。"
      : "本次请求已被拒绝，没有沿该请求继续应用。"
    : outcomeStatus === "confirmed"
      ? continuation?.result_version_id ? savedEditConclusion : "已收到采用决定，保存结果仍待核实。"
      : outcomeStatus === "rejected" ? "修改方案已放弃，当前草稿保持不变。"
        : outcomeStatus === "cancelled" ? "后台处理已取消，未据此应用修改。"
          : outcomeStatus === "stale" || outcomeStatus === "expired" ? job?.result_kind === "observation"
            ? "原输出检查已失效，仅保留历史；请按当前条件重新检查。"
            : "原修改结果已过期，仅保留为历史，不能沿旧版本应用。"
            : outcomeStatus === "stopped" ? "本轮接续已停止，原结果仅保留为历史。"
              : outcomeStatus === "failed" ? "后台处理未完成；请查看实际原因，当前草稿未因此改变。"
                : outcomeStatus === "queued" ? "预览已安排，正在等待后台处理；尚未生成预览或应用修改。"
                  : outcomeStatus === "running" ? "后台正在准备预览；当前草稿尚未改变。"
                    : outcomeStatus === "interrupted" ? "后台处理已中断，等待明确决定；没有自动重试。"
                      : canOpenTurnProposal(turn, taskScopeId) ? previewConclusion
                        : request?.status === "not_submitted" ? "请求没有提交；请处理具体原因后明确再试。"
                          : null : null;
  const executionStatusLabels: Record<string, string> = {
    queued: "已排队", running: "后台处理中", succeeded: "已完成", failed: "失败",
    cancelled: "已取消", interrupted: "中断等待继续",
  };
  const billingFailureSummary = turn.status === "failed" && result?.failure_cause === "model_billing_required"
    && !turn.assistant_text.trim() && !result.submission_effect && !result.request_id && !result.error
    && !result.goal_business_actions && !result.goal_continuation && !result.response
    && !unknownRequest && !waitingForOriginal && !turn.events.some(event => event.type === "unknown")
    ? "模型服务因账户计费问题拒绝了这次请求。请到服务商平台核对余额和付费状态。" : null;
  const budgetFailureSummary = budgetBlocked
    ? result?.budget_block_reason === "rate_unavailable"
      ? "暂时无法核对当前模型的价格，付费步骤已暂停。请核对模型价格，或选择价格可核对的模型后再继续。"
      : result?.budget_block_reason === "limit_exceeded"
        ? "本次创作的剩余额度不足以覆盖这一步，付费步骤已暂停。请核对本次创作的费用上限和用量后再继续。"
        : "本次费用上限不足或暂时无法核实费用，付费步骤已暂停。请核对费用设置和用量后再继续。"
    : null;
  const mediaAuthorizationFailure = taskScopeId && !waitingForOriginal && assistantTurnMediaEditAuthorizationRefused(turn)
    ? "无法访问原素材，这次修改未保存。请到设置核对素材目录后再试。" : null;
  const knownFailureSummary = mediaAuthorizationFailure ?? billingFailureSummary;
  const resultSummary = windowInputMismatch ? null : windowSummary ?? restoreSummary ?? segmentSummary ?? businessSummary ?? storyboardSummary ?? toolSummary ?? (result?.kind === "plan_preview"
    ? (result.plan_preview as Record<string, unknown> | undefined)?.confirmable === true
      ? "方案已检查，可查看页面中的方案卡后决定是否创建。"
      : "方案检查已返回阻断项；请按页面中的真实原因处理。"
    : result?.kind === "creation_request"
      ? "制作目标已保存；打开创作目标可读取当前方案与任务。"
    : result?.kind === "material_result"
      ? `${result.scope === "segment" ? "当前片段" : "整条素材"}标签已回读${result.changed === true ? "，内容有变化。" : result.changed === false ? "，内容没有变化。" : "。"}`
      : result?.kind === "task_turn"
        ? [result.topic_candidates === true ? "已生成选题候选" : null,
          result.timeline_action === "apply" && !showDeviceReplyAsHistory ? "修改已保存，可撤销；成片尚未重新生成" : result.timeline_action === "undo" ? "已整体撤销上一步编辑" : result.timeline_action === "redo" ? "已重做上一步编辑" : result.timeline_action === "reject" ? "已取消待确认修改" : null,
          typeof result.script_draft === "string" ? "文案草稿已保存" : null,
          typeof result.execution_action === "string" ? `已提交${result.execution_action === "start" ? "开始制作" : result.execution_action === "resume" ? "继续制作" : "取消制作"}${typeof result.execution_status === "string" ? `（作业${executionStatusLabels[result.execution_status] ?? "状态待核实"}）` : ""}` : null,
          result.edit_preview === true ? "已生成待确认修改提案" : noRegisteredCandidate ? "本轮可确认的修改候选有 0 个。" : null].filter(Boolean).join("；") || null
        : result?.kind === "failure" && !productionRecovered && !outputRecovered
          ? confirmedDeviceRefusal ? "电脑还未准备好，制作没有提交。" : knownFailureSummary
          : null);
  const showKnownFailure = knownFailureSummary !== null && knownFailureSummary === resultSummary;
  const otherResultNeedsAttention = pendingResult || unknownRequest || Boolean(windowReadError
    || segment?.failure || segment?.revision?.adoption?.reason || restore?.failure || restore?.receipt?.failure || storyboardFailure
    || scriptWindow?.failure || job?.failure_reason && job.status !== "cancelled" || job?.repair_action
    || job?.resource_wait?.context === "pending_request")
    || ["failed", "interrupted", "rejected"].includes(outcomeStatus ?? "");
  const resultNeedsAttention = otherResultNeedsAttention || readinessBlocked;
  const completedEditReply = !otherResultNeedsAttention && !businessSummary
    && (completedAudioReplyMatchesReceipt(turn) || (taskScopeId && completedLocalEditReplyMatchesReceipt(turn, taskScopeId)));
  const resultSummaryRepeated = Boolean(resultSummary && turn.assistant_text.includes(resultSummary));
  const repeatedTimelineSave = continuation?.status === "confirmed" && Boolean(continuation.result_version_id)
    && /(?:已保存|已落到当前时间线)/.test(turn.assistant_text) && !resultNeedsAttention;
  const showResultSummary = !resultSummaryRepeated && !repeatedTimelineSave;
  const location = taskScopeId && !windowInputMismatch ? savedResultLocation(turn, taskScopeId) : null;
  const originalJob = onOpenResultStage && taskConversation ? originalProductionJob(taskConversation, turn.id) : null;
  const savedStage = location?.stage ?? null;
  const resultStage = onOpenResultStage ? savedStage : null;
  const resultTarget = location?.stage === "montage" ? location.target : undefined;
  const verifiedApply = appliedEdit && location && (location.stage === "montage" || location.stage === "narration")
    && (location.stage !== "montage" || !location.workspaceId || location.workspaceId === taskConversation?.workspace_id);
  const savedConclusion = !unknownRequest && !showDeviceReplyAsHistory && Boolean(
    continuation?.status === "confirmed" && continuation.result_version_id && continuation.task_id === taskScopeId
    || verifiedApply && !completedEditReply && !otherResultNeedsAttention && !taskResult?.response?.execution_action,
  );
  const projectEditConclusion = Boolean(taskScopeId && (savedConclusion || unknownRequest || canOpenTurnProposal(turn, taskScopeId, taskConversation?.workspace_id)));
  const rawReply = unconfirmedDeviceReply ? "" : readableAssistantReply(turn);
  const cleanReply = (text: string) => {
    const cleaned = cleanEditReply(text, projectEditConclusion);
    const normalized = displaySavedReadiness(cleaned, savedReadiness, savedReadinessMessage);
    // The verified export blocker is rendered alongside the saved conclusion.
    return projectEditConclusion && savedReadinessMessage && normalized !== cleaned
      ? cleanEditReply(normalized.slice(0, -savedReadinessMessage.length), true) : normalized;
  };
  const savedReply = cleanReply(rawReply);
  const readinessAlreadyVisible = Boolean(readinessMessage && savedReply.includes(readinessMessage));
  const readingTurn = {...turn, assistant_text: savedReply};
  const blocks = turnBlocks(readingTurn, continuation?.event_id, inputReceipts)
    .map(block => block.kind === "text" ? {...block, text: cleanReply(block.text)} : block)
    .filter(block => block.kind !== "text" || Boolean(block.text) && !noCandidate && !showDeviceReplyAsHistory && !unconfirmedDeviceReply);
  const tools = blocks.flatMap(block => block.kind === "tools" ? block.tools : []);
  const unknownSubmission = tools.some(tool => tool.failure?.submission_effect === "unknown");
  const unknownTool = unknownSubmission || tools.some(tool => tool.state === "unreturned");
  const hasUnknownNotice = blocks.some(block => block.kind === "notice" && block.state === "unknown");
  const hasErrorNotice = blocks.some(block => block.kind === "notice" && block.state === "error");
  // A continuation already exposes its original-result query on the parent goal.
  const resultUnknown = Boolean(unknownRequest || (hasUnknownNotice || unknownSubmission && !businessContinuation)
    && !savedConclusion && !outputRecovered && !productionRecovered);
  const canContinue = (turn.status === "failed" || turn.status === "stopped")
    && Boolean(turn.user_message.trim()) && !waitingForOriginal && !resultUnknown && !unknownTool
    && !savedStage && !productionRecovered && !outputRecovered;
  const queryResult = resultUnknown || !savedConclusion && waitingForOriginal && (turn.status !== "running" || refreshPaused);
  const owner = taskScopeId && taskConversation ? {taskId: taskScopeId, workspaceId: taskConversation.workspace_id} : null;
  const preview = taskResult?.response?.edit_preview;
  const proposal = Boolean(owner && onOpenEditProposal && !resultUnknown
    && canOpenTurnProposal(turn, owner.taskId, owner.workspaceId));
  const proposalData = proposal && owner ? proposalCardData(preview, owner) : null;
  const proposalId = turnProposalId(turn);
  const proposalStatus = continuation?.status ?? preview?.proposal?.status;
  const settledProposal = owner && proposalId && !resultUnknown && !proposal && request?.phase !== "observation"
    && job?.result_kind !== "observation" && request?.status !== "rejected"
    && (!preview?.proposal || preview.proposal.task_id === owner.taskId && preview.proposal.workspace_id === owner.workspaceId)
    && (continuation ? continuation.task_id === owner.taskId : Boolean(preview?.proposal))
    && (proposalStatus !== "confirmed" || location || cardIdentity(continuation?.result_version_id))
    ? proposalCardData({proposal: {id: proposalId, task_id: owner.taskId, workspace_id: owner.workspaceId,
      status: proposalStatus === "stale" ? "expired" : proposalStatus}}, owner) : null;
  const reviewProposal = () => onReadResult(turn, true);
  const proposalCoversSummary = Boolean(proposal || settledProposal && !resultNeedsAttention);
  const displayFailure = !proposal && !noCandidate && !showDeviceReplyAsHistory && !unconfirmedDeviceReply
    && !outputRecovered && !productionRecovered && !confirmedDeviceRefusal && !savedStage
    && (resultUnknown || budgetBlocked || !waitingForOriginal && !unknownTool
      && (turn.status === "failed" || turn.status === "stopped" || hasErrorNotice));
  const exportRefusal = displayFailure && turn.status === "failed" && taskScopeId && !resultUnknown && !unknownTool
    && !readinessMessage && !resultSummary && !businessContinuation && !retryExport && !originalJob
    && (!result?.failure_cause || result.failure_cause === "unknown"
      || result.kind === "failure" && result.failure_cause === "tool_failed")
    && (result?.submission_effect == null || result.submission_effect === "rejected")
    && !hasExportJobEvidence(turn) && hasSingleRejectedExport(turn, taskScopeId)
    ? "这次导出请求没有获准。请查看本轮操作。" : null;
  const failure = displayFailure ? failureCardData({
    message: publicFailureReason(result?.kind === "failure" ? result.message : null)
      ?? tools.map(tool => publicFailureReason(tool.failure?.reason)).find(Boolean),
    cause: result?.failure_cause === "model_billing_required" && !billingFailureSummary ? undefined : result?.failure_cause,
    knownReason: resultUnknown ? windowSummary ?? restoreSummary : knownFailureSummary
      ?? (scriptWindow?.status === "rejected" || scriptWindow?.status === "not_submitted" ? windowSummary : null)
      ?? (businessContinuation && !turn.user_message.trim() ? "未能继续完成原要求。" : null)
      ?? exportRefusal,
    budgetReason: budgetFailureSummary, unknown: resultUnknown,
    stopped: turn.status === "stopped", retained: turn.status === "stopped" || businessContinuation ? "已保存的内容仍保留。" : undefined,
  }) : null;
  const primaryAction = proposal && !proposalData
    ? <Button type="button" disabled={proposalReadBlocked || readingResult} onClick={reviewProposal}>{readingResult ? "正在查询…" : "查看并应用方案"}</Button>
    : queryResult && !failure && !proposal ? <Button type="button" disabled={readingResult} onClick={() => onReadResult(turn)}>{readingResult ? "正在查询…" : resultUnknown ? "查询原操作结果" : "查看处理进度"}</Button>
    : !resultUnknown && retryExport ? <Button type="button" disabled={Boolean(retryExportBlocked) || retryExportPending} title={retryExportBlocked} onClick={retryExport}>
      {retryExportPending ? "正在检查导出条件…" : "继续导出"}</Button>
    : null;
  const visibleResultNotes = [showResultSummary ? resultSummary : null, readinessMessage].filter(Boolean).join("\n");
  const finalTool = tools.at(-1);
  const conclusion = failure || proposal ? null : turn.status === "stopped" ? {message: "本轮已停止。已保存的内容仍保留。"}
    : turn.status === "failed" && outputRecovered ? {message: "本轮回复曾中断。成片已生成，助手抽查已完成。"}
    : turn.status === "failed" && productionRecovered ? {message: "本轮回复曾中断。成片已生成，本轮尚无完整的助手抽查结论。"}
    : budgetBlocked || resultSummary || noCandidate || showDeviceReplyAsHistory || unconfirmedDeviceReply ? null
    : resultUnknown ? {message: "这次请求的结果仍待核实。"}
    : hasErrorNotice ? {message: "这轮回复未能完成。", alert: true}
    : turn.status === "failed" ? {message: businessContinuation ? "未能继续完成原要求。已保存的内容仍保留。" : "这轮回复未能完成。", alert: true}
    : turn.status !== "running" && finalTool?.failure?.submission_effect === "rejected"
      ? {message: "这次操作未获允许。", alert: true}
      : null;
  const questions = latest && onOpenCreationRequest && taskConversation?.scope_kind === "home" && result?.kind === "creation_request"
    ? clarificationQuestions(result.response, result.creation_request_id, taskConversation.workspace_id) : [];
  const receipt = <>
    {questions.length && onOpenCreationRequest ? <AssistantClarificationCard questions={questions} onOpen={() => onOpenCreationRequest(turn)}/> : null}
    {failure ? <AssistantFailureCard data={failure}
      recovery={canContinue && !restoreBlocked
        ? <Button type="button" variant="outline" onClick={() => onContinue(turn.user_message)}>恢复到输入框</Button>
        : null}
      action={queryResult ? {label: readingResult ? "正在查询…" : "查询原操作结果", working: readingResult,
        run: () => { if (!readingResult) onReadResult(turn); }} : originalJob ? {label: "查看本次制作", opensDialog: true,
        run: trigger => setLocationNotice(onOpenResultStage?.("original-job", turn, trigger) ?? null)} : undefined}/> : null}
    {append && proposalData && preview && proposalData.state==="proposed" && <CandidateMedia key={proposalData.id} preview={preview}/>}
    {proposalData ? <AssistantProposalCard data={proposalData} onReview={reviewProposal} busy={proposalReadBlocked || readingResult}/> : proposal ? <p>{previewConclusion}</p> : null}
    {settledProposal && !savedConclusion && settledProposal.state !== "proposed" ? <AssistantProposalCard data={settledProposal}
      onResult={resultStage === "montage" ? () => setLocationNotice(onOpenResultStage?.(resultStage, turn) ?? null) : undefined}/> : null}
    {completedEditReply && location && resultStage && !resultUnknown && !proposal ? <Button type="button"
      onClick={() => setLocationNotice(onOpenResultStage?.(resultStage, turn) ?? null)}>{resultTarget ? timelineEditTargetLabel(resultTarget) : resultStageLabels[resultStage]}</Button> : null}
    {savedConclusion || location && !completedEditReply && !settledProposal && !resultUnknown && !proposal ? <AssistantResultCard data={{kind: !location || location.stage === "montage" ? "version" : location.stage,
      title: savedConclusion ? savedEditConclusion : savedStage === "montage" ? "剪辑版本已保存" : savedStage === "script" ? "文案草稿已保存" : "配音已保存",
      action: resultStage ? {label: resultTarget ? timelineEditTargetLabel(resultTarget)
        : resultStage === "montage" && continuation?.status === "confirmed" ? "查看版本" : resultStageLabels[resultStage],
        open: () => setLocationNotice(onOpenResultStage?.(resultStage, turn) ?? null)} : undefined}}/> : null}
    {!resultUnknown && !proposal && !failure ? comparison : null}
    {windowInputMismatch ? <p role="alert">这次文案结果与当前作品或要求不符，未更新本轮结果。</p> : null}
    {noCandidate ? <>
      <p role="status">本轮未生成可确认的修改候选。</p>
      {savedReply ? <ReadingDetails reading={reading} readingKey={`${turn.id}:original-reply`}>
        <summary>查看助手原回复</summary>
        <div className="assistant-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{savedReply}</ReactMarkdown></div>
      </ReadingDetails> : null}
    </> : null}
    {resultSummary && !savedConclusion && !resultUnknown && !completedEditReply && !failure && !proposalCoversSummary && !comparison && !questions.length ? <div className="assistant-turn-result">
      {showResultSummary ? <p className="assistant-result-summary" role={showKnownFailure ? "alert" : undefined}>{resultSummary}</p> : null}
      {scriptWindow && (scriptWindow.status === "saved" || scriptWindow.status === "confirmed") && scriptWindow.total_count != null
        ? <p>{scriptWindow.status === "confirmed" ? "完整采用" : "当前已存"} {scriptWindow.total_count} 段。</p> : null}
      {windowReadError ? <p role="alert">暂时无法确认文案是否保存，请重新查询。</p> : null}
      {segment?.revision?.adoption?.reason ? <p>{segmentAdoptionReason(segment.revision.adoption.reason)}</p> : null}
      {readinessMessage && !readinessAlreadyVisible ? <p>{readinessMessage}</p> : null}
      {mediaJobLabel ? <p>{mediaJobLabel}</p> : null}
    </div> : null}
    {job?.resource_wait ? <ResourceWaitReceipt receipt={job.resource_wait} reading={reading}
      readingKey={`${turn.id}:resource:${job.resource_wait.observation_id}:${job.resource_wait.context}`}/> : null}
    {(savedConclusion || completedEditReply) && readinessMessage && readinessBlocked && !readinessAlreadyVisible
      ? <p role="status">{readinessMessage}</p> : null}
    {resultUnknown && windowReadError ? <p role="alert">暂时无法查看原操作，请重新查询。</p> : null}
    {resultUnknown && graphicSourceReady ? <p>已生成可供预览的图片。</p> : null}
    {resultUnknown && toolSummary ? <p>{toolSummary}</p> : null}
    {!questions.length && onOpenCreationRequest && turn.status !== "running" && result?.kind === "creation_request" && typeof result.creation_request_id === "string" ? <Button variant="ghost" className="assistant-text-action" type="button" disabled={proposalReadBlocked} onClick={() => onOpenCreationRequest(turn)}>查看这次创作目标</Button> : null}
    {!savedConclusion && earlierDeviceReply && (editDeviceState === "waiting" || editDeviceState === "explicit" || deviceWaitAuthorization) ? <p>修改已保存，成片尚未更新。</p> : null}
    {!savedConclusion && checkingDeviceRefusal ? <p>修改已保存。</p> : null}
    {deviceWaitAuthorization ? <p role="status">{deviceWaitAuthorization}</p> : null}
    {renderGoalReceipt?.(Boolean(deviceWaitAuthorization))}
    {showDeviceReplyAsHistory && savedReply ? <ReadingDetails reading={reading} readingKey={`${turn.id}:before-stopping`}>
      <summary>{editDeviceState === "stopped" ? "查看停止前的回复" : editDeviceState === "ready" ? "查看设备准备前的回复" : "查看保存时的回复"}</summary>
      <div className="assistant-markdown"><ReactMarkdown remarkPlugins={[remarkGfm]}>{savedReply}</ReactMarkdown></div>
    </ReadingDetails> : null}
  </>;
  const privateMessages = returnedFailureText(turn);
  const textBlocks = blocks.filter(block=>block.kind==="text");
  const finalBlocks = textBlocks.filter(block=>block.final);
  const lastTool = blocks.map(block => block.kind).lastIndexOf("tools");
  const replyBlocks = finalBlocks.length ? finalBlocks : append && lastTool >= 0
    ? blocks.slice(lastTool + 1).filter(block => block.kind === "text") : textBlocks;
  const followUps = append && turn.status==="completed" && !failure && !resultUnknown && Array.isArray(turn.follow_up_questions)
    ? turn.follow_up_questions.map(question=>cardText(question,240)).filter((q): q is string=>Boolean(q)) : [];
  const copyText = [...replyBlocks.flatMap((block, index) => !hasPrivateExecutionText(block.text)
    && !privateMessages.some(message => block.text.includes(message))
    && !(result?.kind === "creation_task_adopted" && index === replyBlocks.length - 1 && assistantTurnGoalRefreshState(turn))
    ? [block.text.trim()] : []), savedConclusion ? savedEditConclusion : null].filter(Boolean).join("\n\n");
  return <article className="assistant-persisted-turn" data-turn-status={turn.status} data-turn-id={turn.id}>
    {turn.user_message.trim() ? <ConversationMessage className="assistant-user-message" savedOpen={reading?.get(`${turn.id}:user`, false)} onOpenChange={open => reading?.save(`${turn.id}:user`, open)}><MessageBody content={turn} text={turn.user_message}/></ConversationMessage> : null}
    {(turn.turn_pdf || turn.turn_video) && conversationId ? <div className="assistant-reference-attached" aria-label="本轮资料出处">
      {turn.turn_pdf ? <TurnPdfPreview attachment={turn.turn_pdf} conversationId={conversationId} turnId={turn.id}/> : null}
      {turn.turn_video ? <TurnVideoPreview attachment={turn.turn_video} conversationId={conversationId} turnId={turn.id}/> : null}
    </div> : null}
    {turn.catalog_references?.map(ref => <CatalogResourceReferenceDetails key={`${ref.resource_id}:${ref.version}`} item={ref}/>)}
    {turn.skill_usage?.length ? <ul className="assistant-inline-receipts" aria-label="本轮制作技能">
      {turn.skill_usage.map(skill => <li key={`${skill.skill_name}:${skill.version}`} title={skill.version}>
        {skill.label} · {displaySkillVersion(skill.version)} · {skill.status === "read" ? "已读取方法" : skill.status === "pending" ? "等待读取" : "本轮未读取"}
      </li>)}
    </ul> : null}
    {businessContinuation && !refusalOrigin && turn.status !== "running" ? <p className="assistant-stream-status">继续完成原要求</p> : null}
    <TurnContent ordered={Boolean(append || finalBlocks.length)} turn={readingTurn} blocks={blocks} reading={reading}
      visibleResultNotes={visibleResultNotes} receipt={receipt} conclusion={conclusion} trajectory={failure || proposalData || location || comparison ? null : trajectory}/>
    <div className="assistant-result-actions">
      {primaryAction}
      {originalJob && !resultUnknown && !failure ? <Button variant="ghost" className="assistant-text-action" type="button" aria-haspopup="dialog"
        onClick={event => setLocationNotice(onOpenResultStage?.("original-job", turn, event.currentTarget) ?? null)}>查看本次制作</Button> : null}
    </div>
    {latest && turn.status === "completed" && !failure && !proposal && !resultUnknown && !comparison && !questions.length && savedReply
      && (onCreatePlanFromReply || onTransferReply && transferDraftState !== "confirmed") ? <div className="assistant-next-actions">
        {onTransferReply && transferDraftState !== "confirmed" ? <Button variant="outline" type="button" onClick={() => {
          if (transferDraftState === "draft") setReplaceDraft(true);
          else onTransferReply({...turn, assistant_text: savedReply}, false);
        }}>{transferDraftState === "draft" ? "替换当前草稿并带入回复" : "带入文案草稿"}</Button> : null}
        {onCreatePlanFromReply ? <Button variant="outline" type="button" onClick={() => onCreatePlanFromReply({...turn, assistant_text: savedReply})}>带入新任务文案</Button> : null}
      </div> : null}
    {replaceDraft && onTransferReply ? <HomeCardDialog kind="confirmation" title="替换待确认文案" onClose={() => setReplaceDraft(false)}
      footer={<><Button variant="ghost" type="button" data-card-cancel onClick={() => setReplaceDraft(false)}>取消</Button><Button type="button" onClick={() => {
        setReplaceDraft(false);
        if (transferDraftState === "draft") onTransferReply({...turn, assistant_text: savedReply}, true);
      }}>确认替换并带入回复</Button></>}><p>这会覆盖当前待确认文案。</p></HomeCardDialog> : null}
    {locationNotice && (resultStage || originalJob) ? <p className="assistant-stream-status" role="status">{locationNotice}</p> : null}
    {turn.status !== "running" && !resultUnknown && !noCandidate && !showDeviceReplyAsHistory && (copyText || append && tools.length > 0) ? <footer className="assistant-turn-footer">
      {copyText && <CopyReply text={copyText}/>}
      {turn.status === "completed" && taskResult?.reply_only && !unknownRequest && !waitingForOriginal
        && !continuation && !job && !taskResult.response?.execution_action
        ? <span className="assistant-card-meta" title="未启动制作">仅文字回复</span> : null}
      {append && <TurnTrail onOpenTurnTrace={onOpenTurnTrace} turn={turn} blocks={blocks}/>}
    </footer> : null}
    {append && [...new Set(followUps)].map(question=><Button className="chat-follow" type="button" key={question}
      variant="ghost" onClick={()=>append(question)}>{question}</Button>)}
  </article>;
}

export function AssistantConversationPanel({
  productionMode, onProductionModeChange, onOpenTurnTrace, state, input, onInput, onSend, onSendLocalEdit, onConversationChange, onTransferReply, onCreatePlanFromReply, onOpenEditProposal, onOpenCreationRequest, onOpenResultStage, transferDraftState = "none", busy, configured, inputLabel = "对话要求", compact = false, autoFocus = false, legacyHistory, composerActions, materialUsage, taskModel = false, taskModelAvailable = true, taskModelMember,
}: {
  productionMode?: Mode;
  onProductionModeChange?: (mode: Mode) => void;
  onOpenTurnTrace?: (turn: AssistantConversationTurn) => void;
  state: Conversation;
  input: string;
  onInput: (value: string) => void;
  onSend: (text: string, model?: TaskLlmSendAttempt) => Promise<void>;
  onSendLocalEdit?: (text: string) => Promise<void>;
  onConversationChange?: () => void;
  onTransferReply?: (turn: AssistantConversationTurn, replace: boolean) => void;
  onCreatePlanFromReply?: (turn: AssistantConversationTurn) => void;
  onOpenEditProposal?: (turn: AssistantConversationTurn) => void; onOpenCreationRequest?: (turn: AssistantConversationTurn) => void;
  onOpenResultStage?: OpenAssistantResult;
  transferDraftState?: "none" | "draft" | "confirmed";
  busy: boolean;
  configured: boolean;
  scopeLabel: string;
  inputLabel?: string;
  placeholder?: string;
  compact?: boolean;
  autoFocus?: boolean;
  legacyHistory?: ReactNode;
  composerActions?: ReactNode;
  taskModel?: boolean;
  taskModelAvailable?: boolean;
  taskModelMember?: string | null;
  materialUsage?: MaterialUsageContext;
}) {
  const referenceStatus = useAssistantReferenceStatus();
  const selection = useAssistantSelection();
  const referenceCount = selection?.items.length ?? 0;
  const staleTimelineReference = materialUsage && selection?.items.some(item =>
    "task_id" in item && item.task_id === materialUsage.taskId && item.version !== materialUsage.versionId);
  const [sendingInput,setSendingInput]=useState(false);
  const workspaceId = state.conversation?.workspace_id;
  const [dialog, setDialog] = useState<"preferences" | "usage" | null>(null);
  const [manualCompaction, setManualCompaction] = useState(false);
  const [capabilityRead, setCapabilityRead] = useState<{
    status: "loading" | "unavailable";
  } | { status: "ready"; workspaceId?: string; member?: string | null; capabilities: Awaited<ReturnType<typeof getAssistantCapabilities>> }>({status: "loading"});
  const [capabilityAttempt, setCapabilityAttempt] = useState(0);
  const capabilities = capabilityRead.status === "ready" && capabilityRead.workspaceId === workspaceId && capabilityRead.member === taskModelMember ? capabilityRead.capabilities : null;
  const [error, setError] = useState<string | null>(null);
  const [composing, setComposing] = useState(false);
  const [menuClosedFor, setMenuClosedFor] = useState<string | null>(null);
  const [skillMenuOpen, setSkillMenuOpen] = useState(false);
  const [activeCommand, setActiveCommand] = useState(0);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [referencePickerOpen, setReferencePickerOpen] = useState(false);
  const panelRef = useRef<HTMLElement>(null);
  const [headerSlot, setHeaderSlot] = useState<HTMLElement | null>(null);
  const historyRef = useRef<HTMLDivElement>(null);
  const restoredHistoryId = useRef<string | null>(null);
  const followBottom = useRef(true);
  const [showJumpToLatest, setShowJumpToLatest] = useState(false);
  const entryRef = useRef<HTMLFormElement>(null);
  const [menuMaxHeight, setMenuMaxHeight] = useState(248);
  const [focus, setFocus] = useState<HTMLElement | null>(null);
  const editor = useRef<EditorView | null>(null);
  const [browse,setBrowse] = useState(false);
  const [documentDraft,setDocumentDraft] = useState<ReturnType<typeof serializeDocument> | null>(null);
  const [readingResultTurn, setReadingResultTurn] = useState<string | null>(null);
  const resultReadRevision = useRef(0);
  const [stoppingTurn, setStoppingTurn] = useState<string | null>(null);
  const diagnosticsId = useId();
  useLayoutEffect(() => {
    const pane = panelRef.current?.closest("[data-conversation-pane]");
    setHeaderSlot(pane?.querySelector<HTMLElement>("[data-assistant-header-actions]") ?? null);
  }, []);
  const conversation = state.conversation;
  const model = useTaskLlmConnection(conversation, taskModel, state.refresh, taskModelMember,
    capabilities?.default_llm, taskModelAvailable);
  const workspaceModel = model.workspaceModel;
  const [usedColdDefault, setUsedColdDefault] = useState<string | null>(null);
  const coldDefault = model.selected?.connection_id === "default" && workspaceModel?.configured !== true
    ? JSON.stringify([model.preferenceScope, model.selected.revision]) : null;
  const needsDefaultCheck = coldDefault !== null && (!configured || coldDefault === usedColdDefault);
  const capacityBinding = model.original?.connection ?? model.selected ?? (
    !model.selectionBlocked && !model.blocked && workspaceModel?.revision
      ? { connection_id: "default" as const, provider: workspaceModel.provider, model: workspaceModel.model,
        revision: workspaceModel.revision } : undefined);
  const modifiedEnter = model.preferences.sendKey === "mod-enter";
  const shortcut = modifiedEnter ? "⌘ / Ctrl + Enter" : "Enter";
  useEffect(() => setDialog(null), [conversation?.id, model.preferenceScope]);
  const closeDialog = () => {
    setDialog(null);
    focus?.focus();
  };
  const conversationId = conversation?.id;
  const structured = taskModel && conversation?.scope_kind === "task";
  // Standalone hosts without a selection provider cannot authorize or restore inline objects.
  const editorReady = structured && Boolean(taskModelMember && selection);
  const draftScope = JSON.stringify(["chat-positions",workspaceId,taskModelMember,conversation?.scope_id,conversationId]);
  const references = selection?.items ?? [];
  const positions = structured && documentDraft?.message === input ? documentDraft.positions : [];
  const [unresolved,setUnresolved]=useState(false);
  const invalidInline = (editorReady && unresolved) || positions.some(pos => !references.some(item => identity(item) === pos.key));
  const attached = references.filter(item => !positions.some(pos => identity(item) === pos.key));
  const target = references.find(item => "task_id" in item && item.task_id === conversation?.scope_id);
  const latestTurn = assistantLatestWorkTurn(conversation);
  const agentRunId = assistantTurnAgentRunId(latestTurn);
  const [agentRunTrajectory, setAgentRunTrajectory] = useState<{id: string; trajectory: AgentRunTrajectory} | null>(null);
  useEffect(() => {
    if (!conversationId || !agentRunId) {
      setAgentRunTrajectory(null);
      return;
    }
    let active = true;
    void getAgentRunTrajectory(agentRunId).then(value => {
      if (active) setAgentRunTrajectory({id: agentRunId, trajectory: value});
    }).catch(() => {
      if (active) setAgentRunTrajectory(null);
    });
    return () => { active = false; };
  }, [conversationId, agentRunId, latestTurn?.updated_at]);
  useLayoutEffect(() => {
    resultReadRevision.current += 1;
    setReadingResultTurn(null);
    if (!state.loading) return;
    setError(null);
    setHistoryOpen(false);
    setReferencePickerOpen(false);
    setComposing(false);
  }, [conversationId, state.loading]);
  const readTurnResult = async (turn: AssistantConversationTurn, openProposal = false) => {
    const id = conversation?.id;
    if (!id) return;
    const read = ++resultReadRevision.current;
    setReadingResultTurn(turn.id);
    setError(null);
    try {
      const fresh = await (assistantTurnScriptWindowRequest(turn, conversation?.scope_kind === "task" ? conversation.scope_id : undefined) ? state.refresh(turn.id) : state.refresh());
      if (!fresh || fresh.id !== id || read !== resultReadRevision.current || !state.isCurrentConversation(id)
          || fresh.workspace_id !== conversation.workspace_id || fresh.scope_id !== conversation.scope_id) return;
      const updated = fresh.turns.find(item => item.id === turn.id);
      if (openProposal && updated && canOpenTurnProposal(updated, fresh.scope_id, fresh.workspace_id) && turnProposalId(updated) === turnProposalId(turn)
          && !assistantTurnHasUnknownRequest(updated, fresh.scope_id)) onOpenEditProposal?.(updated);
      if (!updated || updated.result?.awaiting_device_for_edit !== turn.result?.awaiting_device_for_edit) return;
      const device = assistantSavedEditDeviceState(fresh, updated);
      return device !== null && device !== "stopped";
    } catch {
      if (read === resultReadRevision.current && state.isCurrentConversation(id)) setError("暂时无法查询本轮结果。请重新查询原请求。");
    } finally { if (read === resultReadRevision.current) setReadingResultTurn(null); }
  };
  const reading: ReadingState = {
    get: (key, fallback) => state.historyExpandedDetails?.current.get(conversation?.id ?? "")?.get(key) ?? fallback,
    save: (key, open) => {
      if (!conversation || !state.historyExpandedDetails) return;
      let expanded = state.historyExpandedDetails.current.get(conversation.id);
      if (!expanded) { expanded = new Map(); state.historyExpandedDetails.current.set(conversation.id, expanded); }
      expanded.set(key, open);
    },
  };
  const runningTurn = assistantRunningTurn(conversation);
  const currentRunning = Boolean(runningTurn);
  const lastTurnId = runningTurn?.id;
  const stopping = Boolean(lastTurnId && stoppingTurn === lastTurnId);
  async function stopCurrentTurn() {
    if (!lastTurnId || stopping) return;
    setError(null);
    setStoppingTurn(lastTurnId);
    try { await state.stop(); }
    catch {
      if (conversationId && state.isCurrentConversation(conversationId)) {
        setError("暂时无法确认本轮是否已停止。请查看这轮的状态。");
      }
    } finally { setStoppingTurn(current => current === lastTurnId ? null : current); }
  }
  const compacting = manualCompaction || conversation?.turns.some(turn => turn.status === "running" && isAssistantCompactionTurn(turn)) === true;
  const turns = (conversation?.turns ?? []).filter(turn => !isAssistantCompactionTurn(turn));
  const topicOwner = conversation?.scope_kind === "task" ? {taskId: conversation.scope_id, workspaceId: conversation.workspace_id} : null;
  const comparisons = new Map(turns.flatMap(turn => {
    const value = assistantTaskTurnResult(turn)?.response?.topic_candidates;
    const topics = topicOwner && turn.status === "completed" && !assistantTurnHasUnknownRequest(turn, topicOwner.taskId)
      ? topicCardData(value, topicOwner) : null;
    return topics ? [[turn.id, topics] as const] : [];
  }));
  const latestComparison = Array.from(comparisons.keys()).at(-1);
  const soleReference = referenceCount === 1 ? selection?.items[0] : undefined;
  let emptySuggestion: { label: string; draft: string } | undefined;
  if (!turns.length && conversation && !state.loading && !input && !busy && configured
      && !referenceStatus.pending && !referenceStatus.reason) {
    if (soleReference?.kind === "material" && selection?.version !== undefined) {
      const subject = soleReference.selection.scope === "segment" ? "这段素材" : "这条素材";
      emptySuggestion = {
        label: `核对${subject}`,
        draft: `请核对${subject}已有的信息，说明还缺什么。`,
      };
    } else if (conversation.scope_kind === "task" && !referenceCount) {
      emptySuggestion = {
        label: "查看当前作品进度",
        draft: "当前作品做到哪一步了？继续制作还缺什么？",
      };
    }
  }
  // Task conversation projections may include the original creation handoff.
  const creationContexts = (conversation as (Conversation["conversation"] & {
    creation_contexts?: { conversation_id: string; turns: AssistantConversationTurn[] }[];
  }) | null)?.creation_contexts ?? [];
  // The receipt identifies its original turn. Collapse repeated projections by
  // input ID without inferring a new turn or a business completion from the text.
  const inputs = new Map<string, { item: AssistantInputReceipt; owner: string }>();
  for (const turn of turns) for (const event of turn.events) {
    if (event.type !== "assistant_input") continue;
    const previous = inputs.get(event.input_id);
    if (!previous || previous.item.updated_at <= event.updated_at) inputs.set(event.input_id, {
      item: event, owner: turns.some(candidate => candidate.id === event.target_turn_id) ? event.target_turn_id : turn.id,
    });
  }
  const inputsByTurn = new Map<string, AssistantInputReceipt[]>();
  for (const turn of turns) {
    // A follow-up already shown as its own user turn should not repeat the
    // original queue entry. The backend binds it by ID, not by message text.
    const locator = turn.result?.conversation_input;
    if (turn.user_message.trim() && locator && typeof locator === "object" && "input_id" in locator
      && typeof locator.input_id === "string" && "target_turn_id" in locator
      && inputs.get(locator.input_id)?.item.target_turn_id === locator.target_turn_id) inputs.delete(locator.input_id);
  }
  const queuedInputs = [...inputs.values()].map(entry => entry.item).filter(item => item.status === "accepted")
    .sort((first, second) => first.created_at.localeCompare(second.created_at));
  for (const {item, owner} of inputs.values()) {
    if (item.status === "accepted" || item.status === "withdrawn") continue;
    const owned = inputsByTurn.get(owner) ?? [];
    owned.push(item);
    inputsByTurn.set(owner, owned);
  }
  const goalProgress = assistantConversationGoal(conversation);
  const attachmentTurnRunning = currentRunning && Boolean(runningTurn?.turn_pdf || runningTurn?.turn_video
    || selection?.items.some(item => item.kind === "turn_pdf" || item.kind === "turn_video"));
  const lastWorkEvent = runningTurn && [...runningTurn.events].reverse().find(event =>
    event.type === "tool_start" || event.type === "tool_end" || event.type === "confirmation_wait"
    || event.type === "unknown" || event.type === "error" || event.type === "agent_end");
  const canDeliverQueuedInput = Boolean(runningTurn && !runningTurn.id.startsWith("pending-") && !compacting && !stopping
    && lastWorkEvent?.type !== "confirmation_wait" && lastWorkEvent?.type !== "unknown"
    && lastWorkEvent?.type !== "error" && lastWorkEvent?.type !== "agent_end");
  const acceptsQueuedInput = canDeliverQueuedInput && !attachmentTurnRunning;
  const appendReferenceVersion = selection === null && !conversation?.selected_reference
    ? conversation?.reference_version : selection?.version;
  const sendBusy = (busy || currentRunning || compacting) && !acceptsQueuedInput;
  const historyContent = JSON.stringify(turns.map(turn => [turn.id, turn.status, turn.updated_at, turn.assistant_text,
    turn.events.length, inputsByTurn.get(turn.id), assistantTaskTurnResult(turn)?.continuation, assistantTaskTurnResult(turn)?.response?.media_job?.status,
    assistantTaskTurnResult(turn)?.response?.media_job?.resource_wait,
    assistantTaskTurnResult(turn)?.response?.edit_request?.status, assistantTaskTurnResult(turn)?.response?.execution_status,
    assistantTurnScriptWindowRequest(turn),
    turn.result?.goal_continuation]));
  const latestHistoryContent = useRef(historyContent);
  latestHistoryContent.current = historyContent;
  const isLocalCommand = input.trim().startsWith("/");
  const inputDisabled = state.loading || !conversation;
  const commandDisabled = inputDisabled || busy || currentRunning || compacting || composing || !capabilities;
  const sendLabel = acceptsQueuedInput && !isLocalCommand ? "排队发送" : sendBusy && !isLocalCommand ? "正在处理" : "发送";
  const modelAwaitingRead = Boolean(model.original) && (!busy || !acceptsQueuedInput);
  const restoreBlocked = busy || currentRunning || inputDisabled || composing || sendingInput
    || Boolean(model.original || model.blocked || state.inputRecovery || input || state.draftText || conversation?.draft_text
      || conversation?.selected_reference || referenceCount || referenceStatus.pending || referenceStatus.reason || referenceStatus.attachmentUploading);
  const canSendWithModel = model.selected ? model.ready && taskModelAvailable : configured;
  const canSendLocally = Boolean(onSendLocalEdit) && conversation?.scope_kind === "task" && !canSendWithModel
    && !model.selected && !currentRunning && referenceCount === 0;
  // Appending uses the admitted turn's saved context, not a new model connection.
  const canSendText = acceptsQueuedInput || canSendWithModel || canSendLocally;
  const checkingDefault = needsDefaultCheck || (taskModel && taskModelAvailable && configured && !model.selected
    && (!capabilities || capabilities.default_llm === null));
  const localOnly = canSendLocally && !model.requiresSelectionConfirmation;
  const selectionBlocked = !acceptsQueuedInput && !localOnly && (model.selectionBlocked || checkingDefault);
  const selectionReason = checkingDefault ? capabilityRead.status === "loading" ? "正在核对默认模型。" : "暂时无法核对默认模型，草稿已保留。"
    : model.overrideIncompatible ? "请移除当前引用或改用工作区默认模型。"
    : model.selectionChecking ? "正在核对所选模型。" : "请重新选择本轮模型，或在对话偏好中修改默认模型。";
  const textSendBlocked = invalidInline || selectionBlocked || Boolean(state.inputRecovery) || model.blocked || modelAwaitingRead || inputDisabled
    || composing || sendingInput || attachmentTurnRunning || (acceptsQueuedInput && appendReferenceVersion === undefined)
    || sendBusy || referenceStatus.pending || Boolean(referenceStatus.reason) || staleTimelineReference;
  const sendDisabled = !input.trim() || (isLocalCommand ? commandDisabled : textSendBlocked || !canSendText);
  const retryTarget = conversation && latestTurn ? exportRetryTarget(conversation, latestTurn) : null;
  const retryExportBlocked = input !== "" || referenceCount > 0 ? "请先处理当前草稿和引用。"
    : textSendBlocked || !canSendWithModel ? "对话暂时不能发送，请先核对发送条件。" : undefined;
  const retryScope = retryTarget && conversation && latestTurn ? JSON.stringify([conversation.id, latestTurn.id, retryTarget.jobId]) : null;
  const retryScopeRef = useRef<string | null>(null);
  retryScopeRef.current = retryExportBlocked ? null : retryScope;
  const retryInFlight = useRef<string | null>(null);
  const [checkingExport, setCheckingExport] = useState<string | null>(null);
  async function retryCurrentExport() {
    if (!retryTarget || !retryScope || retryScopeRef.current !== retryScope || retryInFlight.current === retryScope) return;
    retryInFlight.current = retryScope;
    setCheckingExport(retryScope);
    setError(null);
    try {
      const [execution, preview] = await Promise.all([getCreationExecution(retryTarget.taskId), previewCreationExecution(retryTarget.taskId)]);
      if (retryScopeRef.current !== retryScope) return;
      if (execution.task_id !== retryTarget.taskId || preview.task_id !== retryTarget.taskId || !preview.requirements.can_continue
        || (retryTarget.jobId ? !isRetryableExport(execution, retryTarget.jobId) : Boolean(execution.job) || execution.video_ready)) {
        setError("暂时不能继续导出。请在作品中查看最新的制作状态和条件。");
        return;
      }
      await submit(undefined, "继续导出");
    } catch {
      if (retryScopeRef.current === retryScope) setError("暂时无法核对导出条件。这次没有开始导出，请重新检查。");
    } finally {
      if (retryInFlight.current === retryScope) retryInFlight.current = null;
      setCheckingExport(current => current === retryScope ? null : current);
    }
  }
  const showLocalEditStatus = canSendLocally && !textSendBlocked && !isLocalCommand;
  const sendReason = state.currentConversationLoadFailed ? "请先重新读取当前对话"
    : state.loading || !conversation ? "正在恢复对话"
    : invalidInline ? "请移除或重新选择失效的句中引用"
    : state.inputRecovery && !isLocalCommand ? "请先查询上一条追加要求"
    : modelAwaitingRead && !isLocalCommand ? "请先核对上一条发送"
    : model.blocked && !isLocalCommand ? "无法保留原发送记录，请先重新打开对话"
    : model.connectionUnavailable && !isLocalCommand ? "请重新选择模型"
    : selectionBlocked && !isLocalCommand ? selectionReason
    : model.selected && !canSendWithModel && !isLocalCommand ? "请核对本轮模型，或明确选择默认连接"
    : composing ? "中文组合输入中，请先完成输入"
    : !input.trim() ? "先填写对话要求"
      : !isLocalCommand && staleTimelineReference ? "引用来自较早的作品版本，请移除或重新引用"
      : attachmentTurnRunning ? "含本地附件的首轮结束后，可另发要求"
      : compacting ? "正在整理对话。可以继续编辑草稿，整理后再发送"
        : acceptsQueuedInput ? "回车将这条消息排队"
        : sendBusy ? "本轮正在处理，请稍后再发送"
          : isLocalCommand ? capabilityRead.status === "unavailable" ? "请重新读取可用命令"
            : !capabilities ? "正在读取可用命令" : "Enter 执行本地会话操作；无效命令不会发送给模型"
            : referenceStatus.pending ? "正在保存或核验引用"
              : referenceStatus.reason ? "引用当前不可用，请重新查看或取消引用"
                : !canSendText ? "请先配置对话服务"
              : `${shortcut} 发送，Shift+Enter 换行`;
  const commandHelp = useMemo(() => capabilities?.application_commands ?? [], [capabilities]);
  const commands = useMemo(() => commandHelp.map(syntax => ({ syntax, name: syntax.split(/\s/)[0], ...commandDescriptions[syntax.split(/\s/)[0]] })).filter(item => item.title), [commandHelp]);
  const commandToken = /^\s*\/[^\s]*$/.test(input);
  const commandQuery = input.trim().slice(1).toLowerCase();
  const menuOpen = !state.loading && (skillMenuOpen || ((commandToken || isLocalCommand && !capabilities) && menuClosedFor !== input));
  const { choices: skills, error: skillCatalogError, loading: skillsLoading } = useAssistantSkillChoices(menuOpen && Boolean(selection));
  const skillDisabled = !selection || state.loading || !conversation || composing || referenceStatus.attachmentUploading;
  const filteredCommands = skillMenuOpen ? [] : commands.filter(item => `${item.name} ${item.title} ${item.description} ${item.syntax}`.toLowerCase().includes(commandQuery));
  const filteredSkills = skills.filter(item => skillMenuOpen || `${item.name} ${item.label}`.toLowerCase().includes(commandQuery));
  const choices = [
    ...filteredCommands.map(item => ({ type: "command" as const, item })),
    ...filteredSkills.map(item => ({ type: "skill" as const, item })),
  ];
  useEffect(() => { setSkillMenuOpen(false); }, [conversationId]);
  useEffect(() => {
    setMenuClosedFor(null);
  }, [conversationId, input]);
  useEffect(() => { setActiveCommand(0); }, [conversationId, input, skillMenuOpen]);
  useEffect(() => {
    if (!menuOpen) return;
    const resize = () => setMenuMaxHeight(Math.max(46, Math.min(248, (entryRef.current?.getBoundingClientRect().top ?? 294) - 70)));
    const close = (event: PointerEvent) => { if (!entryRef.current?.contains(event.target as Node)) { setMenuClosedFor(input); setSkillMenuOpen(false); } };
    resize(); window.addEventListener("resize", resize); document.addEventListener("pointerdown", close);
    return () => { window.removeEventListener("resize", resize); document.removeEventListener("pointerdown", close); };
  }, [menuOpen, input]);
  useEffect(() => {
    entryRef.current?.querySelector('[aria-selected="true"]')?.scrollIntoView?.({ block: "nearest" });
  }, [activeCommand]);
  useLayoutEffect(() => {
    const node = historyRef.current;
    const id = conversation?.id;
    if (!node || !id || state.loading) return;
    restoredHistoryId.current = null;
    const position = state.historyScrollPositions?.current.get(id);
    const contentAtEntry = latestHistoryContent.current;
    const previousAnchor = node.style.overflowAnchor;
    const readingGestures = ["wheel", "pointerdown", "keydown"] as const;
    let anchorFrame: number | undefined;
    let anchorTimeout: number | undefined;
    let anchoringObserver: ResizeObserver | undefined;
    let restored = false;
    const restoreBrowserAnchoring = () => {
      if (!anchoringObserver) return;
      anchoringObserver.disconnect();
      anchoringObserver = undefined;
      if (anchorFrame !== undefined) window.cancelAnimationFrame(anchorFrame);
      if (anchorTimeout !== undefined) window.clearTimeout(anchorTimeout);
      readingGestures.forEach(event => node.removeEventListener(event, restoreBrowserAnchoring));
      node.style.overflowAnchor = previousAnchor;
    };
    const frame = window.requestAnimationFrame(() => {
      const transcript = node.querySelector<HTMLElement>(".assistant-transcript");
      if (transcript && position !== undefined && state.historyFollowBottom?.current.get(id) !== true) {
        // The saved offset already includes fold controls that can reappear
        // above the reader after the message layout has been measured.
        const originalHeight = transcript.scrollHeight;
        node.style.overflowAnchor = "none";
        anchoringObserver = new ResizeObserver(() => {
          if (transcript.scrollHeight === originalHeight) return;
          if (anchorFrame !== undefined) window.cancelAnimationFrame(anchorFrame);
          anchorFrame = window.requestAnimationFrame(restoreBrowserAnchoring);
        });
        anchoringObserver.observe(transcript);
        // Short messages may never change the measured height.
        anchorTimeout = window.setTimeout(restoreBrowserAnchoring, historyAnchoringRestoreLimitMs);
        readingGestures.forEach(event => node.addEventListener(event, restoreBrowserAnchoring));
      }
      node.scrollTop = position ?? Math.max(0, node.scrollHeight - node.clientHeight);
      followBottom.current = state.historyFollowBottom?.current.get(id) ?? isNearBottom(node);
      setShowJumpToLatest(!isNearBottom(node));
      if (latestHistoryContent.current !== contentAtEntry && followBottom.current) {
        node.scrollTop = Math.max(0, node.scrollHeight - node.clientHeight);
      }
      restoredHistoryId.current = id;
      restored = true;
    });
    return () => {
      window.cancelAnimationFrame(frame);
      restoreBrowserAnchoring();
      if (node.dataset.conversationId !== id) return;
      if (restored) {
        state.historyScrollPositions?.current.set(id, node.scrollTop);
        state.historyFollowBottom?.current.set(id, followBottom.current);
      }
      let expanded = state.historyExpandedDetails?.current.get(id);
      if (!expanded && state.historyExpandedDetails) { expanded = new Map(); state.historyExpandedDetails.current.set(id, expanded); }
      node.querySelectorAll<HTMLDetailsElement>("details[data-reading-key]:not(.assistant-inline-completed)").forEach(detail => {
        expanded?.set(detail.dataset.readingKey!, detail.open);
      });
    };
  }, [conversation?.id, state.loading, state.historyScrollPositions, state.historyExpandedDetails, state.historyFollowBottom]);

  useLayoutEffect(() => {
    const id = conversation?.id;
    const node = historyRef.current;
    if (!node || !id || state.loading || restoredHistoryId.current !== id) return;
    const frame = window.requestAnimationFrame(() => {
      if (node.dataset.conversationId !== id || restoredHistoryId.current !== id) return;
      if (selectingWithin(node) || node.querySelector("details:focus-within")) followBottom.current=false;
      if (followBottom.current) {
        node.scrollTop = Math.max(0, node.scrollHeight - node.clientHeight);
        state.historyScrollPositions?.current.set(id, node.scrollTop);
      }
      setShowJumpToLatest(!isNearBottom(node));
    });
    return () => window.cancelAnimationFrame(frame);
  }, [conversation?.id, state.loading, historyContent, state.historyScrollPositions]);

  function chooseSkill(item: AssistantSkillChoice) {
    if (skillDisabled || !selection) return;
    if (item.reason || !item.version) { setError("暂时无法引用此技能。请重新选择。"); return; }
    selection.select([{ kind: "skill", skill_name: item.name, version: item.version, label: item.label }], true);
    setSkillMenuOpen(false);
    setMenuClosedFor(input);
    if (commandToken) onInput("");
    setError(null);
    focus?.focus();
  }

  function chooseEntry(index: number) {
    const choice = choices[index];
    if (!choice) return;
    if (choice.type === "skill") { chooseSkill(choice.item); return; }
    if (commandDisabled) return;
    const item = choice.item;
    setMenuClosedFor(input);
    if (item.name === "/name") onInput("/name ");
    else if (item.name === "/resume") setHistoryOpen(true);
    else if (item.name === "/help") { onInput("/"); setMenuClosedFor(null); }
    else void submit(undefined, item.name);
    focus?.focus();
  }

  useEffect(() => {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => {
      controller.abort();
      setCapabilityRead({status: "unavailable"});
    }, commandReadTimeoutMs);
    void getAssistantCapabilities(controller.signal).then(capabilities => {
      if (!controller.signal.aborted) setCapabilityRead({status: "ready", workspaceId, member: taskModelMember, capabilities});
    }, () => {
      if (!controller.signal.aborted) setCapabilityRead({status: "unavailable"});
    }).finally(() => window.clearTimeout(timeout));
    return () => {
      window.clearTimeout(timeout);
      controller.abort();
    };
  }, [capabilityAttempt, workspaceId, taskModelMember]);

  useEffect(() => {
    const refreshDefault = () => {
      setCapabilityRead({status: "loading"});
      setCapabilityAttempt(attempt => attempt + 1);
    };
    window.addEventListener("focus", refreshDefault);
    return () => window.removeEventListener("focus", refreshDefault);
  }, []);

  function retryCommandRead() {
    setCapabilityRead({status: "loading"});
    setCapabilityAttempt(attempt => attempt + 1);
    focus?.focus();
  }
  useLayoutEffect(() => {
    if (!(focus instanceof HTMLTextAreaElement)) return;
    const resize = () => {
      // CSS owns the min/max height; recalculate wrapping when the panel narrows.
      focus.style.height = "0px";
      focus.style.height = `${focus.scrollHeight}px`;
    };
    resize();
    let width = focus.getBoundingClientRect().width;
    const observer = new ResizeObserver(() => {
      const nextWidth = focus.getBoundingClientRect().width;
      if (nextWidth === width) return;
      width = nextWidth;
      resize();
    });
    observer.observe(focus);
    return () => observer.disconnect();
  }, [input, focus]);
  useEffect(() => {
    if (autoFocus && !state.loading && conversationId) focus?.focus();
  }, [autoFocus, conversationId, focus, state.loading]);

  function appendDraft(value: string) {
    const view = editor.current;
    if (!view) { onInput(input ? input + "\n" + value : value); focus?.focus(); return; }
    const end = view.state.doc.content.size;
    view.dispatch(view.state.tr.insertText(end ? "\n"+value : value,end));
    view.focus();
  }

  async function submit(event?: FormEvent, commandText?: string, previewOnly = false) {
    event?.preventDefault();
    const text = (commandText ?? input).trim();
    if (!text || composing || compacting) return;
    const localCommand = text.startsWith("/");
    const namedSkill = localCommand ? skills.find(item => `/${item.name}` === text) : undefined;
    if (namedSkill) { chooseSkill(namedSkill); return; }
    if (localCommand && !capabilities) { setMenuClosedFor(null); return; }
    if (state.loading || !conversation || sendingInput || attachmentTurnRunning || sendBusy) { setError(sendReason); return; }
    if (!localCommand && (state.inputRecovery || modelAwaitingRead || model.blocked || selectionBlocked)) return;
    if (!localCommand && !canSendText) { setError(sendReason); return; }
    if (localCommand && (busy || currentRunning)) { setError(localCommand ? "本轮运行中，可继续编辑草稿；停止后再执行。" : sendReason); return; }
    if (localCommand) {
      const [command, ...rest] = text.split(/\s+/);
      const value = rest.join(" ").trim();
      try {
        if (!commands.some(item => item.name === command)) {
          setError("此命令格式不正确或当前不可用，没有发送给模型。");
        } else if (command === "/new" && !value) {
          const next = await state.createNew();
          onConversationChange?.();
          onInput(next.draft_text);
          setError(null);
        } else if (command === "/name" && value) {
          const conversationId = conversation?.id;
          const renamed = await state.rename(value);
          if (conversationId && state.isCurrentConversation(conversationId)) onInput(renamed.draft_text);
          setError(null);
        } else if (command === "/resume" && !value) {
          await state.loadList();
          setHistoryOpen(true);
        } else if (command === "/resume" && value) {
          const resumed = await state.resume(value);
          onConversationChange?.();
          onInput(resumed.draft_text);
          setError(null);
        } else if (command === "/help" && !value) { onInput("/"); setMenuClosedFor(null); setError(null); }
        else setError("此命令格式不正确或当前不可用，没有发送给模型。");
      } catch {
        setError(command === "/name" ? "名称没有保存，请重试。"
          : command === "/new" ? "暂时无法创建对话，当前对话仍保留。" : "暂时无法打开所选对话，请重新选择。");
      }
      focus?.focus();
      return;
    }
    if (referenceStatus.pending || referenceStatus.reason || staleTimelineReference || invalidInline) {
      setError(sendReason);
      return;
    }
    const view = editor.current;
    if (previewOnly && (!target || !structured || !canSendWithModel || acceptsQueuedInput)) return;
    let content: AssistantTurnContent | undefined;
    if (structured && commandText === undefined && (references.length || positions.length)) {
      const draft = view ? serializeDocument(view.state.doc,references) :
        {message:input,content_parts:[{type:"text" as const,text}],invalid:false};
      if (draft.invalid || draft.message.trim() !== text || view?.composing) return;
      content = {selected_references:[...references],content_parts:draft.content_parts,
        ...(previewOnly ? {execution_mode:"preview_only"} : {})};
    }
    const dispatch = (message:string,attempt?:TaskLlmSendAttempt) => {
      const send = () => attempt ? onSend(message,attempt) : onSend(message);
      return content ? state.sendWithContent(content,send) : send();
    };
    setError(null);
    try {
      if (acceptsQueuedInput) {
        if (appendReferenceVersion === undefined) { setError("暂时无法核对本次引用，请稍后发送。"); return; }
        setSendingInput(true);
        const result = await (content ? state.sendInput(text, "follow_up", appendReferenceVersion, content)
          : state.sendInput(text, "follow_up", appendReferenceVersion));
        if (result?.status === "not_submitted" && conversationId && state.isCurrentConversation(conversationId)) {
          setError(appendRejectedFeedback);
        }
      } else if (model.selected) {
        const attempt = model.attempt();
        if (!attempt) { setError(sendReason); return; }
        if (!coldDefault) await dispatch(text, attempt);
        else {
          // A bound task bypasses the host’s implicit first-send reservation.
          // Only a dispatched request can consume the provisional check.
          let recheck = false;
          try {
            await dispatch(text, {
              ...attempt,
              dispatch(id, version) {
                recheck = attempt.dispatch(id, version);
                return recheck;
              },
              settle(outcome) {
                if (outcome !== "accepted") recheck = false;
                attempt.settle(outcome);
              },
            });
          } finally {
            if (recheck && attempt.isCurrent()) {
              setUsedColdDefault(coldDefault);
              setCapabilityRead({status: "loading"});
              setCapabilityAttempt(value => value + 1);
            }
          }
        }
      } else if (canSendLocally && onSendLocalEdit) await onSendLocalEdit(text);
      else {
        const confirm = model.captureImplicitSelection();
        if (confirm) await state.sendWithImplicitSelection(() => dispatch(text), confirm);
        else await dispatch(text);
      }
      if (event || commandText === undefined) focus?.focus();
    } catch (cause) {
      const refusal = localEditValidationFeedback(cause)
        ?? (canSendLocally && isLocalEditNotResolved(cause) ? localEditNotResolvedMessage : null);
      if (refusal) {
        if (conversationId && state.isCurrentConversation(conversationId)) {
          setError(refusal);
          focus?.focus();
        }
      } else setError("暂时无法确认本次发送。请先查看当前对话中的结果。");
    }
    finally { setSendingInput(false); }
  }

  async function queryOriginalAppend() {
    const result = await state.queryPendingInput();
    if (result === "not_submitted" && conversationId && state.isCurrentConversation(conversationId)) {
      setError("已确认上一条追加要求没有提交。可核对当前草稿后发送。");
    }
  }

  async function leavePendingAppendInHistory() {
    try {
      const next = await state.createNew();
      if (!state.isCurrentConversation(next.id)) return;
      onConversationChange?.();
      onInput(next.draft_text);
      setError(null);
    } catch {
      if (conversationId && state.isCurrentConversation(conversationId)) {
        setError("暂时无法另开对话，原草稿和待查记录仍保留。");
      }
    }
  }

  function keyDown(event: KeyboardEvent<HTMLTextAreaElement> | globalThis.KeyboardEvent) {
    const native = "nativeEvent" in event ? event.nativeEvent : event;
    if (composing || native.isComposing || native.keyCode === 229) return;
    if (menuOpen) {
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); setMenuClosedFor(input); setSkillMenuOpen(false); return; }
      if (["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key) && choices.length) {
        event.preventDefault();
        setActiveCommand(index => event.key === "Home" ? 0 : event.key === "End" ? choices.length - 1 : (index + (event.key === "ArrowDown" ? 1 : -1) + choices.length) % choices.length);
        return;
      }
      if ((event.key === "Enter" || event.key === "Tab") && !event.shiftKey) {
        if (!choices.length && event.key === "Tab") return;
        event.preventDefault();
        if (choices.length) chooseEntry(activeCommand);
        else if (!skillMenuOpen && !structured) void submit();
        return;
      }
    }
    if (event.key !== "Enter" || event.shiftKey || event.altKey) return;
    if (modifiedEnter && !event.metaKey && !event.ctrlKey) return;
    event.preventDefault();
    void submit();
  }

  if (state.loading && conversation) return <section ref={panelRef} className={`assistant-conversation-panel${compact ? " is-compact" : ""}`} aria-label="助手对话" data-assistant-loading>
    <p className="assistant-conversation-loading" role="status">正在切换对话…</p>
  </section>;

  const trustedActionError = Object.values(conversationActionFeedback).find(message => message === state.error);
  const emptyConversation = <div className="assistant-empty" aria-label="空对话">
    {emptySuggestion ? <div className="assistant-empty-body"><Button variant="outline" type="button"
      onClick={() => { onInput(emptySuggestion.draft); focus?.focus(); }}>{emptySuggestion.label}</Button></div> : null}
  </div>;
  const sessionTitle = conversation?.title?.trim() || (state.currentConversationLoadFailed ? "当前对话" : "新对话");
  const workActions = isValidElement<{children: ReactNode}>(composerActions) && composerActions.type === Fragment
    ? Children.toArray(composerActions.props.children) : Children.toArray(composerActions);
  const modelPicker = taskModel ? <TaskLlmConnectionPicker combined={editorReady} model={model}
    defaultLlm={capabilities?.default_llm} disabled={state.loading || compacting || currentRunning || Boolean(state.inputRecovery)}
    allowOverride={taskModelAvailable}/> : null;
  const capacity = <AssistantContextUsage key={model.preferenceScope} conversation={model.preferenceScope ? conversation : null}
            binding={capacityBinding}
            bindingUnavailable={checkingDefault || model.selectionBlocked || model.blocked || Boolean(model.original && !currentRunning)}
            busy={busy || currentRunning || sendingInput || Boolean(state.inputRecovery)}
            capacityStyle={model.preferences.capacityStyle} lowCapacityReminder={model.preferences.lowCapacityReminder}
            refreshKey={`${latestTurn?.id}:${latestTurn?.status}:${currentRunning ? "" : latestTurn?.updated_at}:${capabilities?.default_llm?.revision}`}
            onBusyChange={setManualCompaction} onShowUsage={() => setDialog("usage")}/>;
  const actions = <>
{currentRunning && lastTurnId && !lastTurnId.startsWith("pending-") ? <Button variant="ghost" className="assistant-stop" type="button" aria-label={stopping ? "正在请求停止" : "停止本轮"} disabled={stopping} title="停止本轮回复；已提交的业务动作不撤销" onClick={() => void stopCurrentTurn()}><Square aria-hidden="true" size={14}/></Button>
            : null}
          {!currentRunning || input.trim() ? <Tooltip label={sendReason}><Button variant="ghost" className="assistant-send" type="submit" aria-label={sendLabel} aria-description={sendReason} disabled={sendDisabled}><ArrowUp aria-hidden="true" size={16} /></Button></Tooltip> : null}
  </>;
  const headerActions = <>
    {structured && <FindTurn key={draftScope} turns={turns} history={historyRef} pause={()=>{
      followBottom.current=false;
      state.historyFollowBottom?.current.set(conversation.id,false);
    }}/>}
    <AssistantConversationHeaderActions state={state} title={sessionTitle} busy={busy || compacting}
    openPreferences={() => setDialog("preferences")}
    onConversationChange={onConversationChange} onInput={onInput} legacyHistory={legacyHistory}
    historyOpen={historyOpen} onHistoryChange={setHistoryOpen}/></>;
  return <section ref={panelRef} data-chat={structured || undefined} className={`assistant-conversation-panel${compact ? " is-compact" : ""}`} aria-label={`助手对话：${sessionTitle}`}>
    {dialog && <Dialog title={dialog === "usage" ? "对话用量" : "对话偏好"} open onClose={closeDialog}>
      {dialog === "usage" ? conversation && model.preferenceScope &&
        <ConversationUsage key={JSON.stringify([model.preferenceScope, conversation.id])} conversationId={conversation.id}/>
        : <DialogPreferencesPanel model={model} onClose={closeDialog}/>}
    </Dialog>}
    {headerSlot ? createPortal(headerActions, headerSlot) : <div className="assistant-conversation-caption">{headerActions}</div>}
    <div className="assistant-message-scroller">
    <div ref={historyRef} className="assistant-conversation-history" role="region" tabIndex={0} aria-label="持久对话记录" data-conversation-id={conversation?.id}
      onClickCapture={event => {
        if (!conversation || !(event.target instanceof Element)) return;
        const summary = event.target.closest("details > summary");
        const message = event.target.closest(".assistant-message > button[aria-expanded=false]");
        if ((!summary || summary.closest("details")?.open) && !message) return;
        const node = event.currentTarget;
        const id = conversation.id;
        followBottom.current = false;
        state.historyFollowBottom?.current.set(id, false);
        window.requestAnimationFrame(() => {
          if (historyRef.current === node && node.dataset.conversationId === id) setShowJumpToLatest(!isNearBottom(node));
        });
      }}
      onScroll={event => {
        if (!conversation) return;
        const node = event.currentTarget;
        followBottom.current = isNearBottom(node);
        setShowJumpToLatest(!followBottom.current);
        state.historyFollowBottom?.current.set(conversation.id, followBottom.current);
        state.historyScrollPositions?.current.set(conversation.id, node.scrollTop);
      }}>
      {turns.length || creationContexts.length ? <div className="assistant-transcript" role="log" aria-live="polite" aria-relevant="additions">
        {creationContexts.map(context => <ReadingDetails key={`${conversation?.id}:${context.conversation_id}`} reading={reading}
          readingKey={`creation:${context.conversation_id}`}
          className="assistant-creation-context">
          <summary>创建要求与制作记录</summary>
          {context.turns.map(turn => {
            const blocks = turnBlocks(turn);
            return <article key={turn.id} className="assistant-persisted-turn" data-turn-status={turn.status} data-turn-id={turn.id}>
              {turn.user_message ? <ConversationMessage className="assistant-user-message" savedOpen={reading.get(`${turn.id}:user`, false)}
                onOpenChange={open => reading.save(`${turn.id}:user`, open)}><MessageBody content={turn} text={turn.user_message}/></ConversationMessage> : null}
              <TurnContent turn={turn} blocks={blocks} reading={reading}/>
            </article>;
          })}
        </ReadingDetails>)}
        {turns.map((turn) => {
          const savedEdit = conversation && assistantSavedEditDeviceState(conversation, turn);
          const showSavedEdit = savedEdit === "stopped" || Boolean(savedEdit && goalProgress?.root.id === turn.id
            && !assistantTurnHasUnknownRequest(turn, conversation?.scope_id));
          const comparison = comparisons.get(turn.id);
          return <TurnView onOpenTurnTrace={onOpenTurnTrace} append={structured ? appendDraft : undefined} comparison={comparison && topicOwner && conversationId ? <AssistantComparisonCard
            key={comparison.runId} data={comparison} owner={topicOwner} allowChoice={turn.id === latestComparison && !busy && !currentRunning}
            isCurrent={() => state.isCurrentConversation(conversationId)}
            onAdopted={() => window.dispatchEvent(new Event(CREATION_TASKS_CHANGED_EVENT))}/> : undefined} latest={turn === turns.at(-1)} conversationId={conversationId} key={`${conversation?.id}:${turn.id}`} inputReceipts={inputsByTurn.get(turn.id)}
            trajectory={turn.id === latestTurn?.id && agentRunTrajectory?.id === agentRunId ? agentRunTrajectory?.trajectory : null}
            retryExport={turn.id === latestTurn?.id && retryTarget ? () => void retryCurrentExport() : undefined}
            retryExportPending={checkingExport !== null && checkingExport === retryScope} retryExportBlocked={retryExportBlocked} reading={reading} onTransferReply={onTransferReply} onCreatePlanFromReply={onCreatePlanFromReply} onOpenEditProposal={onOpenEditProposal} onOpenCreationRequest={onOpenCreationRequest} onOpenResultStage={onOpenResultStage} transferDraftState={transferDraftState} turn={turn} onContinue={message => { if (!restoreBlocked) { onInput(message); focus?.focus(); } }} proposalReadBlocked={busy || Boolean(currentRunning)} restoreBlocked={restoreBlocked} onReadResult={readTurnResult} readingResult={readingResultTurn === turn.id} taskScopeId={conversation?.scope_kind === "task" ? conversation.scope_id : undefined} taskConversation={conversation ?? undefined} refreshPaused={state.businessRefreshPaused} windowReadError={conversation ? state.scriptWindowReadErrors?.[assistantScriptWindowReadKey(conversation.id, turn)] : undefined}
          renderGoalReceipt={authorizationBlocked => showSavedEdit && conversation && savedEdit ? <SavedEditDeviceProgress status={savedEdit} taskId={conversation.scope_id} authorizationBlocked={authorizationBlocked}
            stop={() => state.stop(turn.id)} read={() => readTurnResult(turn)}/>
            : goalProgress?.root.id === turn.id ? <GoalProgress value={goalProgress} reading={reading} refreshPaused={state.businessRefreshPaused}
            taskScopeId={conversation?.scope_kind === "task" ? conversation.scope_id : undefined}
            onRead={() => void readTurnResult(goalProgress.root)} readingResult={readingResultTurn === goalProgress.root.id}/>
            : conversation?.scope_kind === "task" && turn.user_message.trim()
              ? <HistoricalGoalOutput conversation={conversation} root={turn} reading={reading}/> : null}
          productionRecovered={Boolean(goalProgress?.goal.status === "production_completed" && goalProgress.goal.production_result?.status === "succeeded" && goalProgress.goal.production_result.video_ready && goalProgress.turns.some(item => item.id === turn.id))}
          outputRecovered={Boolean(goalProgress && completedGoalOutput(goalProgress.goal) && goalProgress.turns.some(item => item.id === turn.id))}/>;
        })}
        {!turns.length ? emptyConversation : null}
      </div> : state.currentConversationLoadFailed ? <div className="assistant-empty">
        <div className="assistant-empty-body">
          <p role="alert">暂时无法读取当前对话。</p>
          <Button variant="outline" type="button" disabled={state.loading} onClick={state.reloadCurrentConversation}>重新读取对话</Button>
        </div>
      </div> : state.loading || !conversation ? <p className="assistant-conversation-loading" role="status">正在读取对话…</p>
        : emptyConversation}
    </div>
    {showJumpToLatest && turns.length ? <Button variant="ghost" className="assistant-jump-latest" type="button" aria-label="回到最新回复" title="回到最新回复" onClick={() => { const node = historyRef.current; if (!node || !conversation) return; node.scrollTop = Math.max(0, node.scrollHeight - node.clientHeight); followBottom.current = true; state.historyFollowBottom?.current.set(conversation.id, true); state.historyScrollPositions?.current.set(conversation.id, node.scrollTop); setShowJumpToLatest(false); node.focus({preventScroll:true}); }}><ArrowDown size={16} aria-hidden="true"/></Button> : null}
    </div>
    {referenceStatus.reason ? <div className="assistant-composer-recovery" role="alert">
      {referenceCount > 1
        ? <p>引用核验未通过。请打开下方的本轮引用列表，逐项重新选择或移除。</p>
        : referenceCount === 1
          ? <p>引用核验未通过。固定版本保持原值，请重新查看或取消引用后发送。</p>
          : <p>暂时无法确认引用是否已保存。请重新核对引用。</p>}
      {referenceCount === 1 && !state.loading && !referenceStatus.pending
        ? <Button variant="ghost" type="button" onClick={referenceStatus.cancel}>清除不可用引用</Button>
        : null}
      {referenceStatus.readAgain && !state.loading && !referenceStatus.pending
        ? <Button variant="ghost" type="button" onClick={referenceStatus.readAgain}>重新核对引用</Button>
        : null}
    </div> : null}
    {staleTimelineReference ? <p className="assistant-stream-status assistant-composer-recovery" role="status">引用来自较早的作品版本。请移除或重新引用后发送。</p> : null}
    {state.inputRecovery ? <div className="assistant-composer-recovery">
      <p role="status">{state.inputRecovery === "unconfirmed" ? "还没有查到上一条追加要求的结果。"
        : state.inputRecovery === "unavailable" ? "暂时无法查询上一条追加要求。"
          : "上一条追加要求的结果待确认。"}</p>
      <Button variant="outline" type="button" disabled={state.inputRecovery === "reading"}
        onClick={() => void queryOriginalAppend()}>{state.inputRecovery === "reading" ? "正在查询…" : "查询上一条追加要求"}</Button>
      <Button variant="ghost" type="button" disabled={state.loading || sendingInput || state.inputRecovery === "reading"}
        onClick={() => void leavePendingAppendInHistory()}>保留原草稿并另开对话</Button>
      <p>原草稿和待查记录留在原对话。</p>
    </div> : null}
    {taskModel && (modelAwaitingRead || model.blocked) && !busy ? <div className="assistant-composer-recovery assistant-original-notice">
      <p role="status">{model.blocked ? "无法读取原发送记录。请重新打开对话再核对。"
        : model.readback === "missing" ? "还没有查到原请求的回执，发送结果仍待核对。"
          : model.readback === "unavailable" ? "暂时无法确认原请求及其模型，请再次查询。"
            : "上一条发送的结果待核对，模型选择已保留。"}</p>
      {modelAwaitingRead ? <Button variant="outline" type="button" disabled={model.readback === "reading"}
        onClick={() => void model.queryOriginal()}>{model.readback === "reading" ? "正在查询…" : "查询原发送结果"}</Button> : null}
    </div> : null}
    {selectionBlocked && !model.original && !model.deviceUnavailable && !model.connectionUnavailable ?
      <div className="assistant-composer-recovery" role="status">{selectionReason}
        {checkingDefault ? capabilityRead.status !== "loading" && <Button type="button" variant="ghost"
          onClick={retryCommandRead}>重新读取模型</Button> : !model.overrideIncompatible && !model.selectionChecking ? <Button type="button" variant="ghost"
          onClick={() => setDialog("preferences")}>对话偏好</Button> : null}
      </div> : null}
    {!model.original && (model.deviceUnavailable || model.connectionUnavailable || model.selected && !model.ready) ?
      <p className="assistant-composer-recovery" role="status">{model.deviceUnavailable
        ? "暂时无法核实设备权限，要求未发送。请稍后再试。"
        : model.connectionUnavailable ? <>本轮模型不可用，要求未发送。请重新选择或<a href="/settings?section=model">打开服务设置</a>。</>
          : "请重新核对本轮模型。"}</p> : null}
    {(!configured && !model.selected && !model.original || referenceStatus.pending) ?
      <div className="assistant-composer-status">
        {!configured && !model.selected && !model.original ? <a className="assistant-input-status" href="/settings"
          aria-label={showLocalEditStatus ? "可在本机编辑。打开设置连接文字模型" : "连接文字模型"}
          title={showLocalEditStatus ? "请说明要改的对象和具体改法。" : "在设置中连接对话服务"}>
          <CircleHelp size={14}/>{showLocalEditStatus ? "可在本机编辑" : "对话未连接"}
        </a> : <span className="assistant-input-status" role="status">正在核验引用</span>}
      </div> : null}
    {state.draftError ? <p className="assistant-conversation-error" role="alert">{state.draftError}</p> : null}
    {!state.currentConversationLoadFailed && (error || trustedActionError || state.error && !state.draftError) && !turns.at(-1)?.events.some(event =>
      (event.type === "error" || event.type === "unknown") && event.message.trim() === (error ?? state.error)?.trim())
      ? <div className="assistant-conversation-error" role="alert">
        <AssistantFailureMessage summary={error ?? trustedActionError}/>
        {error === appendRejectedFeedback && referenceStatus.readAgain && !referenceStatus.reason
          ? <Button variant="ghost" type="button" disabled={referenceStatus.pending} onClick={referenceStatus.readAgain}>重新核对引用</Button> : null}
      </div> : null}
    {workActions.length ? <div className="assistant-next-actions" aria-label="作品操作">{workActions}</div> : null}
    <div className="assistant-composer-dock">
    {queuedInputs.length ? <AssistantQueue key={conversationId} items={queuedInputs}
      activeTurnId={canDeliverQueuedInput ? lastTurnId : undefined}
      stoppedTurnIds={new Set(turns.filter(turn => turn.status === "stopped").map(turn => turn.id))}
      changeInput={state.changeQueuedInput} focusComposer={() => focus?.focus()}/> : null}
    {selection ? <ReferenceChips conversationId={conversationId} usage={materialUsage} items={attached} removalDisabled={referenceStatus.attachmentUploading}
      onRemove={item=>{selection.remove(item);focus?.focus();}}/> : null}
    {structured && target && <div className="chat-preview">
      <span>{target.label}</span>
      <Button type="button" variant="ghost" disabled={sendDisabled || !canSendWithModel || isLocalCommand || currentRunning}
        onClick={()=>void submit(undefined,undefined,true)}>仅预览</Button>
    </div>}
    {editorReady && unresolved ? <div className="assistant-composer-recovery" role="alert">未能恢复句中引用，请核对草稿并重新选择对象。
      <Button variant="ghost" type="button" onClick={()=>{
        try { sessionStorage.removeItem(draftScope); }
        catch { setError("引用位置未能清除，请在发送前核对草稿。"); }
        setUnresolved(false); focus?.focus();
      }}>保留为普通文字</Button>
    </div> : invalidInline && <div className="assistant-composer-recovery" role="alert">句中引用已失效。
      <Button variant="ghost" type="button" onClick={()=>{
        const view = editor.current;
        if(!view) return;
        const tr = view.state.tr;
        view.state.doc.forEach((node,offset)=>{
          if(!node.isText && !references.some(item=>identity(item)===identity(node.attrs.item))) {
            const pos=tr.mapping.map(offset);
            tr.delete(pos,pos+1);
          }
        });
        view.dispatch(tr); view.focus();
      }}>移除失效引用</Button>
    </div>}
    <form ref={entryRef} className="assistant-conversation-entry" onSubmit={(event) => void submit(event)}><InputGroup data-composer aria-label="对话输入">
      {menuOpen ? <div className="assistant-slash-menu" style={{ maxHeight: menuMaxHeight }}>
        <div role="listbox" aria-label={skillMenuOpen ? "制作技能" : "对话命令"} id={`${diagnosticsId}-commands`}>
          {choices.map((choice, index) => {
            const Icon = choice.type === "command" ? choice.item.icon : BookOpen;
            const disabled = choice.type === "command" ? commandDisabled : Boolean(skillDisabled || choice.item.reason);
            const label = choice.type === "command" ? choice.item.title : choice.item.label;
            const description = choice.type === "command" ? choice.item.description : choice.item.reason ? "暂时无法引用此技能"
              : `制作技能 · 附入草稿 · ${displaySkillVersion(choice.item.version ?? "")}`;
            return <Button variant="ghost" role="option" id={`${diagnosticsId}-choice-${index}`} aria-selected={activeCommand === index}
              key={`${choice.type}:${choice.item.name}`} type="button" onPointerDown={event => event.preventDefault()}
              onClick={() => chooseEntry(index)} aria-disabled={disabled} disabled={disabled}>
              <Icon size={16}/><span><strong>{label}</strong><small>{description}</small></span><code>{choice.type === "command" ? choice.item.syntax : `/${choice.item.name}`}</code>
            </Button>;
          })}
        </div>
        {!skillMenuOpen && capabilityRead.status === "unavailable" ? <>
          <p role="status">暂时无法读取可用命令，草稿仍保留。</p>
          <Button variant="ghost" type="button" onClick={retryCommandRead}>重新读取可用命令</Button>
        </> : !choices.length ? <p>{skillsLoading ? "正在读取制作技能…" : skillMenuOpen && skillCatalogError ? "技能目录暂不可用，关闭后可重试。"
          : skillMenuOpen || capabilities ? (selection ? "没有匹配的已接通命令或技能" : "没有匹配的已接通命令") : "正在读取可用命令…"}</p> : null}
        {skillCatalogError && !skillMenuOpen ? <p>技能目录暂不可用，关闭后可重试。</p> : null}
        {!skillMenuOpen && (busy || currentRunning) ? <p>本轮运行中，可以编辑草稿，暂不能执行命令。</p> : null}
      </div> : null}
      {editorReady ? <ComposerEditor key={draftScope} view={editor} scope={draftScope} value={input} disabled={inputDisabled}
        label={inputLabel} help={diagnosticsId+"-input-help"} placeholder={acceptsQueuedInput ? "还有什么要补充？" : "写下你的剪辑想法，@ 引用，/ 选技能"}
        controls={menuOpen ? diagnosticsId+"-commands" : undefined}
        active={menuOpen && choices[activeCommand] ? diagnosticsId+"-choice-"+activeCommand : undefined}
        selection={selection} pending={referenceStatus.pending} onInput={value=>{setSkillMenuOpen(false);onInput(value);}}
        onFocusNode={setFocus} onDocument={setDocumentDraft} onKey={keyDown} onCompose={setComposing} onWarning={setError} onUnresolved={setUnresolved}
        onReference={()=>{setBrowse(true);setReferencePickerOpen(true);}}/> :
      <InputGroupTextarea ref={setFocus} autoComplete="off" aria-autocomplete="list" aria-controls={menuOpen ? `${diagnosticsId}-commands` : undefined} aria-activedescendant={menuOpen && choices[activeCommand] ? `${diagnosticsId}-choice-${activeCommand}` : undefined} aria-describedby={`${diagnosticsId}-input-help`} aria-label={inputLabel} value={input} disabled={inputDisabled} onChange={(event) => { setSkillMenuOpen(false); onInput(event.target.value); const caret = event.target.selectionStart; if (caret > 0 && event.target.value[caret - 1] === "@" && !composing) {setBrowse(true);setReferencePickerOpen(true);} }} onCompositionStart={() => setComposing(true)} onCompositionEnd={() => setComposing(false)} onKeyDown={keyDown} placeholder={inputDisabled ? undefined : acceptsQueuedInput ? "还有什么要补充？" : "告诉曜核怎么剪，/ 选技能，@ 引用素材"} rows={1} />}
      {structured ? <ChatToolbar key={"toolbar"+draftScope} mode={productionMode} onModeChange={onProductionModeChange} scope={JSON.stringify([workspaceId,taskModelMember,conversation.scope_id])} conversationId={conversation.id}
        pickerOpen={referencePickerOpen} setPickerOpen={setReferencePickerOpen} browse={browse} setBrowse={setBrowse}
        chooseSkill={()=>{setReferencePickerOpen(false);setSkillMenuOpen(true);setMenuClosedFor(input);focus?.focus();}}
        add={item=>{if(item && editor.current) insertObject(editor.current,item);
          else if(focus instanceof HTMLTextAreaElement && input[focus.selectionStart-1]==="@") {
            onInput(input.slice(0,focus.selectionStart-1)+input.slice(focus.selectionStart));
          }}}
        disabled={inputDisabled} skillDisabled={Boolean(skillDisabled)} append={appendDraft}
        model={modelPicker} capacity={capacity}>
        {actions}
      </ChatToolbar> :
      <div className="assistant-conversation-actions">
        <div className="assistant-input-tools">
          <ReferencePicker key={conversationId} conversationId={conversationId} open={referencePickerOpen} onOpenChange={setReferencePickerOpen} onAdded={()=>{const caret=focus instanceof HTMLTextAreaElement ? focus.selectionStart : input.length;if(caret>0&&input[caret-1]==="@")onInput(input.slice(0,caret-1)+input.slice(caret));else if(input.endsWith("@"))onInput(input.slice(0,-1));focus?.focus();}}/>
          {selection ? <Tooltip label="添加制作技能"><Button type="button" variant="ghost" size="icon" aria-label="添加制作技能"
            aria-expanded={skillMenuOpen} aria-controls={skillMenuOpen ? `${diagnosticsId}-commands` : undefined}
            disabled={skillDisabled} onClick={() => { setSkillMenuOpen(!skillMenuOpen); setMenuClosedFor(input); setReferencePickerOpen(false); focus?.focus(); }}><Slash size={15} aria-hidden/></Button></Tooltip> : null}
          {modelPicker}
        </div>
        <div className="assistant-composer-right">{capacity}{actions}</div>
      </div>}
      <span className="assistant-visually-hidden" id={`${diagnosticsId}-input-help`}>
        {inputDisabled ? sendReason : <>{shortcut} 发送，Shift+Enter 换行；中文组合输入不会发送。{sendDisabled ? model.connectionUnavailable && !isLocalCommand ? null : sendReason : "输入 / 查找命令。"}</>}
      </span>
    </InputGroup></form>
    </div>
  </section>;
}
