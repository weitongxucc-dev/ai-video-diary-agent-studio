import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ReactNode } from "react";
import { AgentRunHomePanel } from "@/components/AgentRunHomePanel";

const { getAgentRunHome, getAgentRunTrajectory } = vi.hoisted(() => ({
  getAgentRunHome: vi.fn(),
  getAgentRunTrajectory: vi.fn(),
}));
vi.mock("@/lib/api", () => ({ getAgentRunHome, getAgentRunTrajectory }));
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
  getAgentRunTrajectory.mockResolvedValue({ diagnostics: {
    run_id: "run-1", status: "partial", attempt_count: 1, recovery_count: 0, current_attempt_id: "attempt-1",
    current_attempt_number: 1, resource_wait: null, usage_status_counts: { known: 1, estimated: 0, unknown: 0 }, model_request_count: 1, model_retry_count: 0,
    model_names: ["local-4B"], tool_call_count: 2, tool_failure_count: 0,
    job_count: 1, job_succeeded_count: 0, job_failed_or_unknown_count: 0, output_observed_count: 0,
    timeline_version_count: 0, failure_reasons: [], attempts: [],
  } });
});

describe("AgentRunHomePanel", () => {
  it("shows running goals and opens safe diagnostics from the same run", async () => {
    render(<AgentRunHomePanel />);
    expect(await screen.findByRole("heading", { name: "智能运行" })).toBeVisible();
    const item = await screen.findByRole("button", { name: /整理访谈片段/ });
    expect(item).toHaveTextContent("进行中");
    fireEvent.click(item);
    const dialog = await screen.findByRole("dialog", { name: "整理访谈片段" });
    await waitFor(() => expect(within(dialog).getByText("使用的模型：local-4B")).toBeVisible());
    expect(within(dialog).getByText("工具调用").parentElement).toHaveTextContent("2");
    expect(getAgentRunTrajectory).toHaveBeenCalledWith("run-1");
  });

  it("does not render before the authenticated home data container is enabled", () => {
    render(<AgentRunHomePanel enabled={false} />);
    expect(screen.queryByRole("region", { name: "智能运行概览" })).not.toBeInTheDocument();
    expect(getAgentRunHome).not.toHaveBeenCalled();
  });
});
