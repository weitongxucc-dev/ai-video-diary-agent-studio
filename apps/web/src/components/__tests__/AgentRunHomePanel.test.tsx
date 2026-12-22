import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { AgentRunHomePanel } from "@/components/AgentRunHomePanel";

const { getAgentRunHome, getAgentRunTrajectory, reconcileAgentRun } = vi.hoisted(() => ({
  getAgentRunHome: vi.fn(),
  getAgentRunTrajectory: vi.fn(),
  reconcileAgentRun: vi.fn(),
}));
vi.mock("@/lib/api", () => ({
  getAgentRunHome,
  getAgentRunTrajectory,
  reconcileAgentRun,
  ApiRequestError: class ApiRequestError extends Error { status: number; constructor(status: number) { super(); this.status = status; } },
}));
vi.mock("@/components/HomeCardDialog", () => ({
  HomeCardDialog: ({ title, children }: { title: string; children: ReactNode }) => <div role="dialog" aria-label={title}>{children}</div>,
}));

const card = {
  run_id: "run-1", kind: "creation", source: "conversation", title: "整理访谈片段",
  goal_summary: "整理访谈片段", state: "running", display_state: "进行中", stage: "running", progress: 42,
  needs_user_action: false, waiting_reason: null, created_at: "2026-12-20T00:00:00Z", started_at: "2026-12-20T00:00:00Z",
  finished_at: null, updated_at: "2026-12-20T00:00:00Z", conversation_id: "conversation-1", automation_id: null,
  automation_run_id: null, creation_task_id: "task-1", parent_run_id: null, current_attempt_id: "attempt-1",
  current_step_id: null, current_job_id: "job-1", current_device_request_id: null, current_timeline_version_id: null, attempt_count: 1,
  recovery_count: 0, output_count: 0, failure_summary: null,
};

beforeEach(() => {
  vi.clearAllMocks();
  getAgentRunHome.mockResolvedValue({ groups: { needs_user_decision: [], pending: [], running: [card], recent_completed: [], automation_results: [], failed_unknown: [] } });
  getAgentRunTrajectory.mockResolvedValue({
    reconcile_available: false,
    run: { state: "running", stage: "running", progress: 42, waiting_reason: null },
    attempts: [],
    events: [
      { event_id: "event-1", sequence: 1, event_type: "model.requested", occurred_at: "2026-12-20T00:00:01Z", attempt_id: "attempt-1", step_id: null, status: "requested", summary: {}, references: [] },
      { event_id: "event-2", sequence: 2, event_type: "tool.completed", occurred_at: "2026-12-20T00:00:02Z", attempt_id: "attempt-1", step_id: "step-1", status: "succeeded", summary: {}, references: [] },
    ],
    jobs: [],
    consistency: { status: "ready", label: "进行中", reason: null },
    diagnostics: {
    run_id: "run-1", status: "partial", attempt_count: 1, recovery_count: 0, current_attempt_id: "attempt-1",
    current_attempt_number: 1, resource_wait: null, usage_status_counts: { known: 1, estimated: 0, unknown: 0 }, model_request_count: 1, model_retry_count: 0,
    model_names: ["local-4B"], tool_call_count: 2, tool_failure_count: 0,
    job_count: 1, job_succeeded_count: 0, job_failed_or_unknown_count: 0, output_observed_count: 0,
    timeline_version_count: 0, failure_reasons: [], attempts: [],
    },
  });
});

describe("AgentRunHomePanel", () => {
  it("shows running goals and opens safe diagnostics from the same run", async () => {
    render(<AgentRunHomePanel />);
    expect(await screen.findByRole("heading", { name: "智能运行" })).toBeVisible();
    const item = await screen.findByRole("button", { name: /整理访谈片段/ });
    expect(item).toHaveTextContent("进行中");
    fireEvent.click(item);
    const dialog = await screen.findByRole("dialog", { name: "整理访谈片段" });
    await waitFor(() => expect(within(dialog).getByText("进行中")).toBeVisible());
    expect(within(dialog).queryByText("使用的模型：local-4B")).not.toBeInTheDocument();
    expect(within(dialog).queryByText("工具调用")).not.toBeInTheDocument();
    expect(getAgentRunTrajectory).toHaveBeenCalledWith("run-1");
  });

  it("shows the persisted execution trajectory without exposing internal identifiers", async () => {
    render(<AgentRunHomePanel />);
    fireEvent.click(await screen.findByRole("button", { name: /整理访谈片段/ }));
    const dialog = await screen.findByRole("dialog", { name: "整理访谈片段" });
    await screen.findByRole("tab", { name: "轨迹" });
    fireEvent.click(within(dialog).getByRole("tab", { name: "轨迹" }));
    expect(within(dialog).getByText("开始理解目标")).toBeVisible();
    expect(within(dialog).getByText("完成一次处理")).toBeVisible();
    fireEvent.click(within(dialog).getByText("技术细节"));
    expect(within(dialog).getByText("使用的模型：local-4B")).toBeVisible();
    expect(within(dialog).getByText("工具调用").parentElement).toHaveTextContent("2");
    expect(within(dialog).queryByText("event-1")).not.toBeInTheDocument();
  });

  it("identifies a related run as an automatic continuation without guessing the parent outcome", async () => {
    getAgentRunHome.mockResolvedValueOnce({ groups: { pending: [], running: [{ ...card, parent_run_id: "parent-run" }] } });
    render(<AgentRunHomePanel />);
    const item = await screen.findByRole("button", { name: /整理访谈片段/ });
    expect(item).toHaveTextContent("自动接续");
    fireEvent.click(item);
    const dialog = await screen.findByRole("dialog", { name: "整理访谈片段" });
    expect(await within(dialog).findByText("这是原要求的自动接续。")).toBeVisible();
    expect(within(dialog).queryByText(/上一轮运行完成/)).not.toBeInTheDocument();
    expect(getAgentRunTrajectory).toHaveBeenCalledExactlyOnceWith("run-1");
    expect(reconcileAgentRun).not.toHaveBeenCalled();
  });

  it("does not render before the authenticated home data container is enabled", () => {
    render(<AgentRunHomePanel enabled={false} />);
    expect(screen.queryByRole("region", { name: "智能运行概览" })).not.toBeInTheDocument();
    expect(getAgentRunHome).not.toHaveBeenCalled();
  });

  it("offers a detail retry without losing the selected run", async () => {
    getAgentRunTrajectory.mockRejectedValueOnce(new Error("temporary read failure"));
    render(<AgentRunHomePanel />);
    fireEvent.click(await screen.findByRole("button", { name: /整理访谈片段/ }));
    const dialog = await screen.findByRole("dialog", { name: "整理访谈片段" });
    expect(await within(dialog).findByText("暂时无法读取这次运行的详情。")).toBeVisible();
    fireEvent.click(within(dialog).getByRole("button", { name: "重新读取详情" }));
    await waitFor(() => expect(within(dialog).getByText("进行中")).toBeVisible());
    fireEvent.click(within(dialog).getByRole("tab", { name: "轨迹" }));
    fireEvent.click(within(dialog).getByText("技术细节"));
    expect(within(dialog).getByText("使用的模型：local-4B")).toBeVisible();
    expect(getAgentRunTrajectory).toHaveBeenCalledTimes(2);
    expect(getAgentRunTrajectory).toHaveBeenLastCalledWith("run-1");
  });

  it("shows reconciliation only when the trajectory allows it and refreshes both views after success", async () => {
    getAgentRunHome.mockResolvedValueOnce({ groups: { needs_user_decision: [], pending: [], running: [card], recent_completed: [], automation_results: [], failed_unknown: [] } });
    getAgentRunHome.mockResolvedValueOnce({ groups: { needs_user_decision: [], pending: [], running: [], recent_completed: [{ ...card, state: "succeeded", display_state: "已完成", stage: "done", progress: 100 }], automation_results: [], failed_unknown: [] } });
    getAgentRunTrajectory.mockResolvedValueOnce({
      reconcile_available: true,
      run: { state: "running", stage: "running", progress: 42, waiting_reason: null },
      attempts: [], events: [], jobs: [], consistency: { status: "ready", label: "进行中", reason: null },
      diagnostics: { run_id: "run-1", status: "partial", attempt_count: 1, recovery_count: 0, current_attempt_id: "attempt-1", current_attempt_number: 1, resource_wait: null, usage_status_counts: {}, model_request_count: 0, model_retry_count: 0, model_names: [], tool_call_count: 0, tool_failure_count: 0, job_count: 0, job_succeeded_count: 0, job_failed_or_unknown_count: 0, output_observed_count: 0, timeline_version_count: 0, failure_reasons: [], attempts: [] },
    });
    reconcileAgentRun.mockResolvedValueOnce({
      reconcile_available: false,
      run: { state: "succeeded", stage: "done", progress: 100, waiting_reason: null },
      attempts: [], events: [], jobs: [], consistency: { status: "ready", label: "已完成", reason: null },
      diagnostics: { run_id: "run-1", status: "complete", attempt_count: 1, recovery_count: 0, current_attempt_id: null, current_attempt_number: 1, resource_wait: null, usage_status_counts: {}, model_request_count: 0, model_retry_count: 0, model_names: [], tool_call_count: 0, tool_failure_count: 0, job_count: 0, job_succeeded_count: 0, job_failed_or_unknown_count: 0, output_observed_count: 0, timeline_version_count: 0, failure_reasons: [], attempts: [] },
    });
    render(<AgentRunHomePanel />);
    fireEvent.click(await screen.findByRole("button", { name: /整理访谈片段/ }));
    const dialog = await screen.findByRole("dialog", { name: "整理访谈片段" });
    fireEvent.click(await within(dialog).findByRole("button", { name: "重新核对结果" }));
    await waitFor(() => expect(reconcileAgentRun).toHaveBeenCalledWith("run-1"));
    await waitFor(() => expect(within(dialog).queryByRole("button", { name: "重新核对结果" })).not.toBeInTheDocument());
    expect(within(dialog).getByText("已完成")).toBeVisible();
    expect(getAgentRunHome).toHaveBeenCalledTimes(2);
  });

  it("keeps reconciliation failure in ordinary language and leaves the action available", async () => {
    getAgentRunTrajectory.mockResolvedValueOnce({
      reconcile_available: true,
      run: { state: "running", stage: "running", progress: 42, waiting_reason: null },
      attempts: [], events: [], jobs: [], consistency: { status: "ready", label: "进行中", reason: null },
      diagnostics: { run_id: "run-1", status: "partial", attempt_count: 1, recovery_count: 0, current_attempt_id: "attempt-1", current_attempt_number: 1, resource_wait: null, usage_status_counts: {}, model_request_count: 0, model_retry_count: 0, model_names: [], tool_call_count: 0, tool_failure_count: 0, job_count: 0, job_succeeded_count: 0, job_failed_or_unknown_count: 0, output_observed_count: 0, timeline_version_count: 0, failure_reasons: [], attempts: [] },
    });
    reconcileAgentRun.mockRejectedValueOnce(new Error("raw backend failure"));
    render(<AgentRunHomePanel />);
    fireEvent.click(await screen.findByRole("button", { name: /整理访谈片段/ }));
    const dialog = await screen.findByRole("dialog", { name: "整理访谈片段" });
    fireEvent.click(await within(dialog).findByRole("button", { name: "重新核对结果" }));
    expect(await within(dialog).findByText("暂时无法核对这次运行，请稍后再试。")).toBeVisible();
    expect(within(dialog).getByRole("button", { name: "重新核对结果" })).toBeEnabled();
  });
});
