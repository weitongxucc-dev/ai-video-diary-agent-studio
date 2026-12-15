import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ModelUsageOverview } from "../ModelUsageOverview";

const read = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/creation-transport", () => ({ creationPlanRequest: read }));
afterEach(cleanup);

it("finds text-only replies across saved turns without treating the model call as failed", async () => {
  read.mockImplementation(async (url: string) => {
    const filter = new URL(url, "http://localhost").searchParams.get("failure_reason");
    if (filter !== "reply_only") return { groups: [], details: [], count: 0 };
    return {
      count: 1,
      groups: [{ key: "model-A", attempts: 1, measured: 1, succeeded: 1, latency_samples: 0, tokens: {totalTokens: 97} }],
      details: [{ id: "attempt", provider_usage: {totalTokens: 97}, task: "work", model: "model-A",
        sequence: 3, task_conversation: true, conversation: "chat", turn_id: "turn", status: "succeeded",
        turn_status: "completed", diagnostic_reasons: ["reply_only"] }],
    };
  });
  render(<ModelUsageOverview/>);
  fireEvent.change(screen.getByLabelText("诊断筛选"), { target: {value: "reply_only"} });
  fireEvent.click(await screen.findByText(/模型请求成功/));
  expect(screen.getByText(/回合已结束.*仅回复文字/)).toBeVisible();
  expect(screen.getByRole("link", {name: "打开原作品的第 3 轮"})).toHaveAttribute("href",
    "/tasks/work?diagnostic_conversation=chat&diagnostic_turn=turn");
});

it("shows the original delivery version after an interruption without claiming a completed inspection", async () => {
  read.mockImplementation(async (url: string) => {
    const filter = new URL(url, "http://localhost").searchParams.get("failure_reason");
    if (filter !== "production_recovered") return { groups: [], details: [], count: 0 };
    return {
      count: 1,
      groups: [{ key: "work", attempts: 0, measured: 0, succeeded: 0, latency_samples: 0, tokens: {} }],
      details: [{ id: null, provider_usage: null, diagnostic_only: true, task: "work", sequence: 4,
        task_conversation: true, conversation: "chat", turn_id: "turn", turn_status: "failed",
        production_interruption: {job_id: "job-original", version: 2},
        diagnostic_reasons: ["production_interrupted", "production_recovered", "output_not_checked"] }],
    };
  });
  render(<ModelUsageOverview/>);
  fireEvent.change(screen.getByLabelText("诊断筛选"), {target: {value: "production_recovered"}});
  fireEvent.click(await screen.findByText(/第 4 轮/,{selector: "summary"}));
  expect(screen.getByText(/原制作作业 job-original.*恢复后交付第 2 版/)).toBeVisible();
  expect(screen.getByText(/回合未完成.*尚无完整的助手抽查结论/)).toBeVisible();
  expect(screen.getByRole("link", {name: "打开原作品的第 4 轮"})).toHaveAttribute("href",
    "/tasks/work?diagnostic_conversation=chat&diagnostic_turn=turn");
});
