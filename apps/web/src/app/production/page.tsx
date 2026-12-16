import Link from "next/link";
import { redirect } from "next/navigation";
import {
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  Clock3,
  Film,
  FolderKanban,
  LoaderCircle,
  Plus,
  Settings2,
} from "lucide-react";
import { AppShell } from "@/components/AppShell";
import draftStyles from "@/components/CreateProductionTaskForm.module.css";
import { WorkbenchCreationDraftForm } from "@/components/workbench/WorkbenchCreationDraftForm";
import { CreationWorkbenchEmptyState } from "@/components/workbench/CreationWorkbenchEmptyState";
import { findCreationStarter } from "@/components/workbench/creation-starters";
import { WorkspaceRoute } from "@/components/workbench/WorkspaceRoute";
import { MemberTemplateDraft } from "@/components/MemberTemplates";
import { isLocalAuthMode } from "@/lib/auth/routing";
import { initialVideoDraftHref, NEW_VIDEO_HREF } from "@/lib/preflight-draft-url";
import { ScheduledTasksWorkspace } from "@/components/ScheduledTasksWorkspace";
import { getProductionFoundation, listCreationTasks, listVideoTemplates } from "@/lib/api.server";
import { creationTaskShortStatus, creationTaskStatusPresentation } from "@/lib/creation-task-status";
import type { CreationTask, ProductionFoundation } from "@/lib/types";

export const dynamic = "force-dynamic";

async function loadFoundation(): Promise<ProductionFoundation | null> {
  return getProductionFoundation().catch(() => null);
}

async function loadCreationTasks(): Promise<CreationTask[] | null> {
  return listCreationTasks()
    .then((response) => response.items)
    .catch(() => null);
}

function displayTaskText(value?: string | null) {
  return (value || "")
    .replace(/\bb-?roll\b/gi, "补充画面")
    .replace(/\bbatch\b/gi, "创作任务")
    .replace(/批次/g, "创作任务")
    .replace(/\bepisode\b/gi, "内容")
    .replace(/\bagent\b/gi, "智能助手")
    .replace(/\bprovider\b/gi, "服务")
    .replace(/混剪/g, "视频剪辑")
    .replace(/\bSRT\s+字幕/gi, "字幕");
}

function CreationTaskRow({ task, query = "", checkEditAccess = false }: { task: CreationTask; query?: string; checkEditAccess?: boolean }) {
  const taskState = creationTaskStatusPresentation(
    task.stage_status,
    task.stage,
  );
  const TaskStateIcon =
    taskState.tone === "success"
      ? CheckCircle2
      : taskState.tone === "running"
        ? LoaderCircle
        : taskState.tone === "warning" || taskState.tone === "danger"
          ? AlertCircle
          : Clock3;
  return (
    <Link className="queue-row" href={`/tasks/${encodeURIComponent(task.id)}${query}`} aria-label={`打开 ${displayTaskText(task.name)}`}>
      <div className={`queue-row__state status-${taskState.tone}`}>
        <TaskStateIcon size={17} />
      </div>
      <div className="queue-row__main">
        <div className="queue-row__title">
          <strong>{displayTaskText(task.name)}</strong>
          <span className={`status-${taskState.tone}`}>{creationTaskShortStatus(task.stage_status, task.stage)}</span>
        </div>
        {checkEditAccess && task.visibility === "shared" ? <small>共享作品 · 编辑权限待确认</small> : null}

      </div>
      <span className="queue-row__open" aria-hidden><ArrowRight size={16}/></span>
    </Link>
  );
}

export default async function ProductionPage({
  searchParams,
}: {
  searchParams?: Promise<{ new?: string; goal?: string; starter?: string; view?: string; mode?: string; visual_template_id?: string; visual_template_version?: string; template_id?: string; template_version?: string; draft_id?: string; draft_start?: string; request_id?: string; knowledge_item_id?: string; knowledge_version?: string; reply_conversation_id?: string; reply_turn_id?: string; reply_request_id?: string }>;
}) {
  const params = searchParams ? await searchParams : {};
  const draftStartHref = initialVideoDraftHref(params);
  if (draftStartHref) redirect(draftStartHref);
  const starter = findCreationStarter(params.starter);
  const [foundation, persistedTasks] = await Promise.all([
    loadFoundation(),
    loadCreationTasks(),
  ]);
  const creationTasks = persistedTasks ?? [];

  if (params.view === "choose-animation-work") {
    const id = params.visual_template_id;
    const rawVersion = params.visual_template_version;
    const valid = typeof id === "string" && id.length > 0 && id.length <= 120
      && typeof rawVersion === "string" && /^[1-9][0-9]*$/.test(rawVersion) && Number.isSafeInteger(Number(rawVersion));
    const pin = valid ? new URLSearchParams({ visual_template_id: id, visual_template_version: rawVersion }).toString() : null;
    const worksWithTimeline = creationTasks.filter(task => task.montage_plan_id && task.current_timeline_version_id);
    return <WorkspaceRoute label="选择作品"><AppShell creationTasks={creationTasks}>
      <div className="modern-queue"><section className="queue-section">
        <header><h1>选择放置动画的作品</h1><Link href="/templates?mode=manage">返回视频模板</Link></header>
        {!pin ? <p role="alert">无法识别所选动画版本，请从视频模板重新选择。</p>
          : persistedTasks === null ? <div role="alert" className="queue-empty">
            <p>暂时无法读取作品。所选动画版本已保留。</p>
            <a href={`/production?view=choose-animation-work&${pin}`}>重新读取作品</a>
          </div> : worksWithTimeline.length ? <>
            <p>打开作品后，再确认是否有权添加动画。</p>
            <div className="queue-list">
              {worksWithTimeline.map(task => <CreationTaskRow key={task.id} task={task} query={`?${pin}`} checkEditAccess />)}
            </div>
          </> : <p>当前可查看的作品都还没有时间线，请先准备视频剪辑。</p>}
      </section></div>
    </AppShell></WorkspaceRoute>;
  }

  if (params.view === "automations") {
    return (
      <WorkspaceRoute label="定时任务工作区">
        <AppShell creationTasks={creationTasks} workspaceStatus={{ label: "定时安排到期建立运行，逐次确认后沿创作任务继续" }}>
          <ScheduledTasksWorkspace />
        </AppShell>
      </WorkspaceRoute>
    );
  }

  if (params.new === "1") {
    if (params.request_id !== undefined) {
      return <WorkspaceRoute label="创作目标"><AppShell creationTasks={creationTasks}>
        <div className="modern-queue"><section>
          <header className={draftStyles.draftHeader}><h1>创作目标</h1><Link href="/production">返回任务列表</Link></header>
          {typeof params.request_id === "string" && /^request_[0-9a-f]{32}$/.test(params.request_id)
            ? <WorkbenchCreationDraftForm key={params.request_id} draftId={params.draft_id} savedRequestId={params.request_id} />
            : <p role="alert">创作目标地址无效。</p>}
        </section></div>
      </AppShell></WorkspaceRoute>;
    }
    const initialGoal = params.goal ?? "";
    const replyValues = [params.reply_conversation_id, params.reply_turn_id, params.reply_request_id];
    const hasReplyOrigin = replyValues.some(Boolean);
    const isUuid = (value: string | undefined): value is string => Boolean(value && /^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value));
    const replyOrigin = replyValues.every(isUuid) ? {
      conversation_id: params.reply_conversation_id!, turn_id: params.reply_turn_id!, request_id: params.reply_request_id!,
    } : null;
    if (!isUuid(params.draft_id)) return <WorkspaceRoute label="新建视频"><AppShell><p role="alert">新建视频地址无效。<Link href={NEW_VIDEO_HREF}>新建视频</Link></p></AppShell></WorkspaceRoute>;
    if (hasReplyOrigin && !replyOrigin) return <WorkspaceRoute label="新建视频"><AppShell><section role="alert"><h1>回复来源无法识别</h1><p>请从已完成的首页回复重新选择。</p></section></AppShell></WorkspaceRoute>;
    let template = null;
    const hasTemplatePin = Boolean(params.template_id || params.template_version);
    if (hasTemplatePin && !isLocalAuthMode()) {
      const templates = await listVideoTemplates().catch(() => null);
      template = templates?.items.find((item) => item.id === params.template_id && item.version === Number(params.template_version)) ?? null;
      if (!template) return <WorkspaceRoute label="新建视频"><AppShell><section role="alert"><p>无法读取所选模板版本，请返回模板页重新选择。</p><Link href="/templates">返回视频模板</Link></section></AppShell></WorkspaceRoute>;
    }
    const initialKnowledgePin = params.knowledge_item_id && params.knowledge_version
      ? { knowledge_item_id: params.knowledge_item_id, version: params.knowledge_version } : null;
    const draftStart = params.draft_start === "1";
    const agentFirst = draftStart && params.mode !== "manual" && !initialGoal && !hasTemplatePin && !initialKnowledgePin && !replyOrigin;
    const draftProps = {
      autoFocus: draftStart && !initialGoal,
      initialGoal,
      initialKnowledgePin,
      draftId: params.draft_id,
      draftStart,
      replyOrigin,
    };
    return (
      <WorkspaceRoute label="新建视频">
        <AppShell creationTasks={creationTasks}>
          {agentFirst ? <CreationWorkbenchEmptyState draftId={params.draft_id} starterId={starter?.id}
              manualHref={`${NEW_VIDEO_HREF}&draft_id=${params.draft_id}&draft_start=1&mode=manual`} /> : <div className="modern-queue">
            <section>
              <header className={draftStyles.draftHeader}>
                <h1>新建视频</h1>
                <Link href="/production">返回任务列表</Link>
              </header>
              {hasTemplatePin
                ? <MemberTemplateDraft key={JSON.stringify([params.draft_id, params.template_id, params.template_version])}
                    templateId={params.template_id} version={Number(params.template_version)} initial={template ?? undefined} {...draftProps} />
                : <WorkbenchCreationDraftForm {...draftProps} template={template} />}
            </section>
          </div>}
        </AppShell>
      </WorkspaceRoute>
    );
  }

  if (!foundation) {
    return (
      <AppShell creationTasks={creationTasks}>
        <div className="production-offline">
          <AlertCircle size={21} />
          <div>
            <h1>无法打开创作任务</h1>
            <p>
              本地生产服务没有返回数据。修复运行环境后，已有任务会自动恢复。
            </p>
          </div>
          <Link href="/health">检查运行情况</Link>
        </div>
      </AppShell>
    );
  }

  const { readiness } = foundation;
  const taskStatusCounts = creationTasks.reduce<
    Record<CreationTask["stage_status"], number>
  >(
    (counts, task) => {
      counts[task.stage_status] += 1;
      return counts;
    },
    {
      not_started: 0,
      running: 0,
      waiting_for_user: 0,
      completed: 0,
      failed: 0,
    },
  );

  const defaultInspector = (
    <div className="queue-inspector">
      <div
        className={`readiness-callout${readiness.ready ? " is-ready" : " is-blocked"}`}
      >
        {readiness.ready ? <CheckCircle2 size={17} /> : <AlertCircle size={17} />}
        <div>
          <strong>{readiness.ready ? "可以开始制作" : "制作基础未就绪"}</strong>
          <span>
            {readiness.ready
              ? "档案、声音、来源和素材已满足门槛。"
              : readiness.blockers[0]?.message}
          </span>
        </div>
      </div>
      <dl className="queue-inspector__facts">
        <div><dt>素材总数</dt><dd>{readiness.asset_count}</dd></div>
        <div><dt>已审核素材</dt><dd>{readiness.approved_asset_count}</dd></div>
        <div><dt>可用片段</dt><dd>{readiness.approved_segment_count}</dd></div>
        <div><dt>已创建任务</dt><dd>{persistedTasks ? creationTasks.length : "—"}</dd></div>
        <div><dt>等待开始</dt><dd>{persistedTasks ? taskStatusCounts.not_started : "—"}</dd></div>
        <div><dt>正在处理</dt><dd>{persistedTasks ? taskStatusCounts.running : "—"}</dd></div>
        <div><dt>等待确认</dt><dd>{persistedTasks ? taskStatusCounts.waiting_for_user : "—"}</dd></div>
        <div><dt>已完成</dt><dd>{persistedTasks ? taskStatusCounts.completed : "—"}</dd></div>
        <div><dt>需要处理</dt><dd>{persistedTasks ? taskStatusCounts.failed : "—"}</dd></div>
      </dl>
      {!readiness.ready ? (
        <div className="queue-blockers">
          <h3>当前阻断</h3>
          {readiness.blockers.map((blocker) => (
            <p key={blocker.code}>{blocker.message}</p>
          ))}
        </div>
      ) : null}
      <div className="queue-inspector__links">
        <Link href="/library">管理素材库 <ArrowRight size={13} /></Link>
        <Link href="/settings">制作设置 <ArrowRight size={13} /></Link>
      </div>
    </div>
  );

  return (
    <AppShell
      creationTasks={creationTasks}
      inspector={defaultInspector}
      inspectorTitle="任务运行情况"
      workspaceStatus={readiness.ready
        ? { label: "工作区已就绪" }
        : { label: "工作区存在阻断" }}
    >
      <div className="modern-queue">
        <section className="queue-section">
          <header>
            <h2>最近任务</h2>
            <Link className="modern-primary-button" href={NEW_VIDEO_HREF}>
              <Plus size={16} />新建视频
            </Link>
          </header>
          {persistedTasks === null ? <div className="queue-empty" role="alert"><AlertCircle size={20}/><div><strong>任务列表未能读取</strong><p>已有任务保留，请重新读取。</p></div><a href="/production">重试</a></div> : creationTasks.length ? (
            <div className="queue-list">
              {creationTasks.map((task) => <CreationTaskRow key={task.id} task={task} />)}
            </div>
          ) : (
            <div className="queue-empty">
              <FolderKanban size={22} />
              <div>
                <strong>还没有创作任务</strong>
                <p>检查当前可用内容后，创建第一个创作任务。</p>
              </div>

            </div>
          )}
        </section>

        <section className="queue-secondary-links">
          <Link href="/library">
            <Film size={16} />
            <span><strong>素材库</strong><small>识别、审核和管理补充画面</small></span>
            <ArrowRight size={14} />
          </Link>
          <Link href="/settings">
            <Settings2 size={16} />
            <span><strong>制作设置</strong><small>品牌、声音、模型与存储</small></span>
            <ArrowRight size={14} />
          </Link>
        </section>
      </div>
    </AppShell>
  );
}
