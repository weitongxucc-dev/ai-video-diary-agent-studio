import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { AssistantAgentRunStatusSlot, publicAgentRunStatus } from "@/components/AssistantAgentRunStatusSlot";
import type { AgentRunTrajectory } from "@/lib/types/agent-runs";

function trajectory(state: string, progress = 0): AgentRunTrajectory {
  return {
    reconcile_available: false,
    run: { state, stage: "internal-stage", progress, waiting_reason: "internal-reason" },
    attempts: [], events: [], jobs: [],
    consistency: { status: "ready", label: "已核对", reason: null },
    diagnostics: {
      run_id: "run-1", status: "partial", attempt_count: 1, recovery_count: 0,
      current_attempt_id: "attempt-1", current_attempt_number: 1, resource_wait: null,
      usage_status_counts: {}, model_request_count: 0, model_retry_count: 0, model_names: [],
      tool_call_count: 0, tool_failure_count: 0, job_count: 0, job_succeeded_count: 0,
      job_failed_or_unknown_count: 0, output_observed_count: 0, timeline_version_count: 0,
      failure_reasons: [], attempts: [],
    },
  };
}

describe("AssistantAgentRunStatusSlot", () => {
  it.each([
    ["running", "正在处理"],
    ["retrying", "正在重试"],
    ["waiting_user", "等你决定"],
    ["waiting_resource", "等待资源"],
    ["succeeded", "已完成"],
    ["failed", "本轮未完成"],
    ["cancelled", "已停止"],
  ])("maps %s to a public label", (state, label) => {
    expect(publicAgentRunStatus(trajectory(state)).label).toBe(label);
  });

  it("shows factual progress and hides internal stage and reason", () => {
    render(<AssistantAgentRunStatusSlot trajectory={trajectory("running", 42)} />);
    expect(screen.getByRole("status")).toHaveTextContent("正在处理");
    expect(screen.getByRole("status")).toHaveTextContent("42%");
    expect(screen.queryByText("internal-stage")).not.toBeInTheDocument();
    expect(screen.queryByText("internal-reason")).not.toBeInTheDocument();
  });

  it("shows progress while a real retry state is active", () => {
    render(<AssistantAgentRunStatusSlot trajectory={trajectory("retrying", 58)} />);
    expect(screen.getByRole("status")).toHaveTextContent("正在重试");
    expect(screen.getByRole("status")).toHaveTextContent("58%");
  });

  it("does not render when the run projection is unavailable", () => {
    const { container } = render(<AssistantAgentRunStatusSlot trajectory={null} />);
    expect(container).toBeEmptyDOMElement();
  });
});
