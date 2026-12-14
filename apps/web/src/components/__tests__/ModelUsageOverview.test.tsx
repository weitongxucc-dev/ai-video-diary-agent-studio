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
