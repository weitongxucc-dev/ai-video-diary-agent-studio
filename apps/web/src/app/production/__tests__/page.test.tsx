import { render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { CreationTask, ProductionFoundation } from "@/lib/types";

const mocks = vi.hoisted(() => ({
  getProductionFoundation: vi.fn(),
  listCreationTasks: vi.fn(),
}));

vi.mock("next/link", () => ({
  default: ({ children, href, ...props }: React.AnchorHTMLAttributes<HTMLAnchorElement>) => <a href={href} {...props}>{children}</a>,
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children, creationTasks, inspector, workspaceStatus }: { children: React.ReactNode; creationTasks?: CreationTask[]; inspector?: React.ReactNode; workspaceStatus?: { label: string } }) => <><p data-testid="shell-task-states">{creationTasks?.map((task) => `${task.id}:${task.stage_status}`).join(",")}</p><aside data-testid="inspector">{inspector}</aside>{workspaceStatus ? <p>{workspaceStatus.label}</p> : null}<main>{children}</main></>,
}));
vi.mock("@/components/ScheduledTasksWorkspace", () => ({ ScheduledTasksWorkspace: () => <section aria-label="定时任务只读预览">已保存定义只读预览</section> }));
vi.mock("@/components/workbench/WorkbenchCreationDraftForm", () => ({
  WorkbenchCreationDraftForm: ({ draftId, draftStart }: { draftId: string; draftStart: boolean }) =>
    <form aria-label="制作方案" data-draft-id={draftId} data-draft-start={draftStart} />,
}));
vi.mock("@/lib/api.server", () => ({
  getProductionFoundation: mocks.getProductionFoundation,
  listCreationTasks: mocks.listCreationTasks,
}));

import ProductionPage from "@/app/production/page";

function task(stageStatus: CreationTask["stage_status"]): CreationTask {
  return {
    visibility: "private",
    id: `task-${stageStatus}`,
    workspace_id: "workspace-1",
    plan_id: `plan-${stageStatus}`,
    name: `任务 ${stageStatus}`,
    scenario: "短视频",
    stage: "topic",
    stage_status: stageStatus,
    status: stageStatus === "not_started" ? "created" : stageStatus,
    progress: 0,
    recovery_point: "topic",
    selected_topic_id: null,
    confirmed_script_id: null,
    narration_cache_key: null,
    montage_plan_id: null,
    current_timeline_version_id: null,
    timeline_sequence: 0,
    can_undo: false,
    output_ready: false,
    stage_reason: null,
    stage_impact: null,
    stage_repair_action: null,
    stage_retryable: null,
    created_at: "2026-08-30T00:00:00Z",
    updated_at: "2026-08-30T00:00:00Z",
  };
}

const foundation = {
  readiness: {
    ready: true,
    asset_count: 3,
    approved_asset_count: 2,
    approved_segment_count: 4,
    blockers: [],
  },
} as unknown as ProductionFoundation;

describe("ProductionPage draft entry", () => {
  const draftId = "f8a0f32f-b30b-479c-8f76-61dbd08c2dae";

  it("opens the scoped form for a saved draft addressed without its goal text", async () => {
    mocks.getProductionFoundation.mockResolvedValue(foundation);
    mocks.listCreationTasks.mockResolvedValue({ items: [], total_count: 0 });
    render(await ProductionPage({ searchParams: Promise.resolve({ new: "1", draft_id: draftId }) }));

    const form = screen.getByRole("form", { name: "制作方案" });
    expect(form).toHaveAttribute("data-draft-id", draftId);
    expect(form).toHaveAttribute("data-draft-start", "false");
  });

  it("keeps a fresh draft without inputs at the assistant-first entry", async () => {
    mocks.getProductionFoundation.mockResolvedValue(foundation);
    mocks.listCreationTasks.mockResolvedValue({ items: [], total_count: 0 });
    render(await ProductionPage({ searchParams: Promise.resolve({ new: "1", draft_id: draftId, draft_start: "1" }) }));

    const start = screen.getByRole("region", { name: "新建视频工作区" });
    const link = within(start).getByRole("link", { name: "手动填写制作要求" });
    expect(screen.queryByRole("form", { name: "制作方案" })).not.toBeInTheDocument();
    const params = new URL(link.getAttribute("href")!, "http://local").searchParams;
    expect(params.get("draft_id")).toBe(draftId);
    expect(params.get("draft_start")).toBe("1");
    expect(params.get("mode")).toBe("manual");
  });

  it("opens the existing production form when the fresh draft explicitly chooses manual entry", async () => {
    mocks.getProductionFoundation.mockResolvedValue(foundation);
    mocks.listCreationTasks.mockResolvedValue({ items: [], total_count: 0 });
    render(await ProductionPage({ searchParams: Promise.resolve({ new: "1", draft_id: draftId, draft_start: "1", mode: "manual" }) }));

    const form = screen.getByRole("form", { name: "制作方案" });
    expect(form).toHaveAttribute("data-draft-id", draftId);
    expect(form).toHaveAttribute("data-draft-start", "true");
  });
});

describe("ProductionPage default CreationTask projection", () => {
  it("keeps a failed task read distinct from an empty list and unknown counts", async () => {
    mocks.getProductionFoundation.mockResolvedValue(foundation);
    mocks.listCreationTasks.mockRejectedValueOnce(new Error("offline"));
    render(await ProductionPage({ searchParams: Promise.resolve({}) }));
    expect(screen.getByRole("alert")).toHaveTextContent("任务列表未能读取");
    expect(screen.queryByText("还没有创作任务")).not.toBeInTheDocument();
    expect(within(screen.getByTestId("inspector")).getByText("已创建任务").parentElement).toHaveTextContent("—");
    expect(screen.getByRole("link", { name: "重试" })).toHaveAttribute("href", "/production");
  });
  it("routes the automations URL to its workspace without implying that production has started", async () => {
    mocks.getProductionFoundation.mockResolvedValue(null);
    mocks.listCreationTasks.mockResolvedValue({ items: [], total_count: 0 });
    render(await ProductionPage({ searchParams: Promise.resolve({ view: "automations" }) }));
    expect(screen.getByRole("region", { name: "定时任务只读预览" })).toBeInTheDocument();
    expect(screen.getByText("定时安排到期建立运行，逐次确认后沿创作任务继续")).toBeInTheDocument();
    expect(screen.queryByText("无法打开创作任务")).not.toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "开始制作" })).not.toBeInTheDocument();
  });

  it("keeps each task stage distinct in the default list and inspector counts", async () => {
    mocks.getProductionFoundation.mockResolvedValue(foundation);
    mocks.listCreationTasks.mockResolvedValue({
      items: (["not_started", "running", "waiting_for_user", "completed", "failed"] satisfies CreationTask["stage_status"][]).map(task),
      total_count: 5,
    });

    render(await ProductionPage({ searchParams: Promise.resolve({}) }));

    expect(screen.getByTestId("shell-task-states")).toHaveTextContent("task-not_started:not_started");
    expect(screen.getAllByText("正在处理")).not.toHaveLength(0);
    expect(screen.getAllByText("等待确认")).not.toHaveLength(0);
    expect(screen.getAllByText("已完成")).not.toHaveLength(0);
    expect(screen.getAllByText("需要处理")).not.toHaveLength(0);
    expect(screen.getByRole("link", { name: "打开 任务 completed" })).toHaveAttribute("href", "/tasks/task-completed");

    const inspector = within(screen.getByTestId("inspector"));
    for (const label of ["等待开始", "正在处理", "等待确认", "已完成", "需要处理"]) {
      expect(inspector.getByText(label).parentElement).toHaveTextContent(`${label}1`);
    }
  });
});
