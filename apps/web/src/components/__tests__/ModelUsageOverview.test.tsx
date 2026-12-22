import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import { ModelUsageOverview } from "../ModelUsageOverview";

const read = vi.hoisted(() => vi.fn());
vi.mock("@/lib/api/creation-transport", async importOriginal => ({ ...await importOriginal<typeof import("@/lib/api/creation-transport")>(), creationPlanRequest: read }));
afterEach(cleanup);

it.each([
  {label: "accounted ceiling", accounted: 17, expected: "调用时目标上限 12.5 CNY · 本次预算占用上界 0.000017 CNY"},
  {label: "accounted zero", accounted: 0, expected: "调用时目标上限 12.5 CNY · 本次预算占用上界 0 CNY"},
  {label: "unsettled reservation", accounted: null, expected: "调用时目标上限 12.5 CNY · 本次未结清预留 0.03 CNY"},
  {label: "inconsistent amount", accounted: 17, inconsistent: true, expected: "调用时目标上限 12.5 CNY · 本次预算占用待核对"},
  {label: "amount outside exact number range", accounted: null, limit: Number.MAX_SAFE_INTEGER + 1,
    expected: "调用时目标上限 待核对 · 本次未结清预留 0.03 CNY"},
  {label: "older row", accounted: undefined, expected: ""},
])("shows $label separately from the estimate and billed amount", async ({accounted, inconsistent, limit, expected}) => {
  read.mockResolvedValueOnce({count: 1,
    groups: [{key: "2026-12-16", attempts: 1, measured: 1, succeeded: 1, latency_samples: 0, tokens: {totalTokens: 97}}],
    details: [{id: "attempt", model: "Flash", sequence: 1, status: "succeeded", provider_usage: {totalTokens: 97},
      estimated_usd: accounted === null ? null : 0.01,
      ...(accounted !== undefined ? {budget: {currency: "CNY", limit_micros: limit ?? 12_500_000,
        reserved_micros: 30_000, accounted_micros: accounted, inconsistent: inconsistent ?? false}} : {})}],
  });
  render(<ModelUsageOverview/>);
  fireEvent.click(await screen.findByText(/模型请求成功/));
  const row = screen.getByText(/价目估算/);
  const estimate = accounted === null ? "未提供" : "0.01 USD";
  expect(row).toHaveTextContent(`价目估算 ${estimate} · 账单实收未提供`);
  expect(row.textContent?.split("账单实收未提供")[1]).toBe(expected ? ` · ${expected}` : "");
});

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
  expect(screen.getByText("恢复后交付第 2 版")).toBeVisible();
  expect(screen.getByText("原制作作业 job-original")).not.toBeVisible();
  fireEvent.click(screen.getByText("查看技术诊断"));
  expect(screen.getByText("原制作作业 job-original")).toBeVisible();
  expect(screen.getByText(/回合未完成.*尚无完整的助手抽查结论/)).toBeVisible();
  expect(screen.getByRole("link", {name: "打开原作品的第 4 轮"})).toHaveAttribute("href",
    "/tasks/work?diagnostic_conversation=chat&diagnostic_turn=turn");
});

it("distinguishes same-address connections, leaves older usage unattributed and retries the same filter safely", async () => {
  const digest = "0123456789abcdef0123";
  const keys = [`default:deepseek:${digest}`, `extra:deepseek:${digest}`, digest];
  const totals = [11, 23, 7];
  const selected: string[] = [];
  read.mockImplementation(async (url: string) => {
    const params = new URL(url, "http://localhost").searchParams;
    if (params.get("group_by") !== "connection") return {groups: [], details: [], count: 0};
    const key = params.get("selected");
    if (key) {
      selected.push(key);
      if (selected.length === 1) throw new Error("HTTP 503 qa_private_field");
    }
    const groups = keys.map((k, i) => ({key:k, attempts:1, measured:1, succeeded:1, latency_samples:0,
      tokens:{totalTokens:totals[i]}}));
    const details = groups.filter(g => g.key === key).map(g => ({id:"attempt", sequence:1, model:"Flash",
      status:"succeeded", provider:"deepseek", connection:g.key, provider_usage:g.tokens}));
    return {groups, details, count:details.length};
  });
  render(<ModelUsageOverview/>);
  fireEvent.change(screen.getByLabelText("汇总方式"), {target:{value:"connection"}});
  expect(await screen.findByRole("button", {name:"默认连接 · DeepSeek"})).toBeVisible();
  expect(screen.getByRole("button", {name:"未区分连接"})).toBeVisible();
  fireEvent.click(screen.getByRole("button", {name:"额外连接 · DeepSeek"}));
  expect(await screen.findByRole("alert")).not.toHaveTextContent(/503|qa_private_field/);
  fireEvent.click(screen.getByRole("button", {name:"重新读取"}));
  fireEvent.click(await screen.findByText(/模型请求成功.*23 Token/));
  expect(screen.getByText("连接 额外连接 · DeepSeek")).toBeVisible();
  expect(selected).toEqual([keys[1], keys[1]]);
  expect(document.body).not.toHaveTextContent(digest);
  fireEvent.click(screen.getByRole("button", {name:"未区分连接"}));
  expect(await screen.findByText(/模型请求成功.*7 Token/)).toBeVisible();
  expect(selected.at(-1)).toBe(digest);
});

it("withdraws previous usage and links to workspace settings when access is denied", async () => {
  read.mockResolvedValueOnce({groups:[{key:"2026-12-16",attempts:1,measured:1,succeeded:1,
    latency_samples:0,tokens:{totalTokens:11}}],details:[],count:0})
    .mockRejectedValueOnce(new CreationPlanApiError(403,null,"qa_private_field"));
  render(<ModelUsageOverview/>);
  fireEvent.click(await screen.findByRole("button", {name:"2026-12-16"}));
  expect(await screen.findByRole("link", {name:"核对账号与工作区"})).toHaveAttribute("href", "/settings?section=creators");
  expect(screen.getByRole("alert")).not.toHaveTextContent(/403|qa_private_field/);
  expect(screen.queryByText(/已知总 Token 11/)).toBeNull();
});
