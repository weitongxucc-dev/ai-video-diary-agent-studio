/**
 * 首页真实数据容器的身份与请求时序：
 * 切成员后旧身份的响应不能落到页面上，重试必须用当前选择的天数。
 * 全部使用受控的假接口，不连真实服务、不读真实数据。
 */
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { HomeAggregation } from "@/lib/types";

const api = vi.hoisted(() => ({
  getHomeDashboard: vi.fn(),
  listCreationTasks: vi.fn(),
  getProductionFoundation: vi.fn(),
  getMaterialLibraryInsights: vi.fn(),
  getProductionMaterials: vi.fn(),
}));
const identity = vi.hoisted(() => ({ state: { token: "tok-a" as string | null, ready: true } }));
const rerenderRef = vi.hoisted(() => ({ current: null as null | (() => void) }));
vi.mock("@/lib/api", () => api);

// 模拟既有身份钩子：令牌状态由用例控制，refresh 重新收敛一次
// （真实实现会重新读 localStorage），页面只消费 token/ready/refresh。
vi.mock("@/hooks/useLocalMemberIdentity", () => ({
  useLocalMemberIdentity: () => ({
    token: identity.state.token ?? window.localStorage.getItem("ai-video-diary-local-member-token"),
    ready: identity.state.ready,
    role: null,
    error: null,
    refresh: () => {
      identity.state = {
        token: window.localStorage.getItem("ai-video-diary-local-member-token") ?? identity.state.token,
        ready: true,
      };
      rerenderRef.current?.();
    },
  }),
}));

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), refresh: vi.fn() }), useSearchParams: () => new URLSearchParams() }));

import { HomeDashboardLive } from "@/components/HomeWorkspace";
import { WorkspacePageContext } from "@/components/workbench/context";

const meta = { scope: "caller_visible" as const, source: "creation_task", as_of: "2026-10-04T00:00:00Z" };

function payload(days: 7 | 30, title: string): HomeAggregation {
  return {
    days,
    counts: [{ key: "visible_assets", label: "可见素材", value: days === 7 ? 7 : 30, meta }],
    trend: { days, points: [], meta },
    device_queue: { counts: { "job.ready": 2 }, records_total: 2, running: null, queued: null, meta },
    storage: { directory_state: "ready", bound_to_current_workspace: true, bound_to_another_workspace: false, configured_path_changed: false, capacity: null, meta },
    entries: {
      queue: [{ task_id: "task-a", title, stage: "montage", status: "running", updated_at: "2026-10-04T00:00:00Z" }],
      todos: [], works: [], meta,
    },
    unknown: [],
  };
}

beforeEach(() => {
  api.getHomeDashboard.mockReset();
  api.listCreationTasks.mockReset().mockResolvedValue({ items: [], total_count: 0 });
  api.getProductionFoundation.mockReset().mockResolvedValue(null);
  api.getMaterialLibraryInsights.mockReset().mockResolvedValue(null);
  api.getProductionMaterials.mockReset().mockResolvedValue({ assets: [], total_count: 0 });
  identity.state = { token: "tok-a", ready: true };
  window.localStorage.clear();
  // 页面会读真实的 localStorage 令牌与钩子身份比对，令牌保持一致。
  window.localStorage.setItem("ai-video-diary-local-member-token", identity.state.token ?? "tok-a");
});

describe("首页真实数据容器", () => {
  it("reads only the member dashboard for a docked overview and retries without inventing counts", async () => {
    const dashboard = payload(7, "只应出现在完整首页");
    dashboard.counts.push({ key: "tasks", label: "任务", value: 2, meta });
    dashboard.counts.push({ key: "works", label: "作品记录", value: 0, meta });
    dashboard.counts.push({ key: "voices", label: "声音", value: 5, meta: { ...meta, scope: "workspace" } });
    api.getHomeDashboard.mockRejectedValueOnce(new Error("首页连接失败")).mockResolvedValue(dashboard);
    render(<WorkspacePageContext.Provider value={{ id: "/?mode=panel", href: "/?mode=panel", active: true,
      auxiliary: true, viewState: new Map(), updateShell: vi.fn() }}>
      <HomeDashboardLive />
    </WorkspacePageContext.Provider>);

    const overview = screen.getByRole("region", { name: "当前成员概览" });
    const alert = await within(overview).findByRole("alert");
    expect(alert).toHaveTextContent("首页概览读取失败");
    expect(alert).not.toHaveTextContent("首页连接失败");
    expect(within(overview).queryByText("0")).not.toBeInTheDocument();
    fireEvent.click(within(overview).getByRole("button", { name: "重新读取" }));
    expect((await within(overview).findByText("作品记录")).parentElement).toHaveTextContent("作品记录0");
    expect(within(overview).getByText("可见素材").parentElement).toHaveTextContent("可见素材7");
    expect(within(overview).getByText("任务").parentElement).toHaveTextContent("任务2");
    expect(within(overview).queryByText("声音")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "开始创作" })).not.toBeInTheDocument();
    expect(api.getHomeDashboard).toHaveBeenCalledWith(7);
    expect(api.listCreationTasks).not.toHaveBeenCalled();
    expect(api.getProductionFoundation).not.toHaveBeenCalled();
    expect(api.getMaterialLibraryInsights).not.toHaveBeenCalled();
    expect(api.getProductionMaterials).not.toHaveBeenCalled();
  });

  it("uses real zero-filled range responses and replaces the compact state with a nonzero trend", async () => {
    api.getHomeDashboard.mockImplementation(async (days: 7 | 30) => {
      const data = payload(days, "unused");
      return {
        ...data,
        counts: ["visible_assets", "analysis_ready", "analysis_pending", "knowledge_sources", "voices", "tasks", "works"]
          .map(key => ({ key, label: key === "visible_assets" ? "可见素材" : key, value: key === "visible_assets" && days === 30 ? 2 : 0, meta })),
        trend: { ...data.trend, points: Array.from({ length: days }, (_, index) => ({
          date: new Date(Date.UTC(2026, 9, 9 - days + index + 1)).toISOString().slice(0, 10),
          count: days === 30 && index === days - 1 ? 2 : 0,
        })) },
        entries: { ...data.entries, queue: [] },
      };
    });
    render(<HomeDashboardLive />);
    expect(await screen.findByRole("region", { name: "开始创作" })).toBeInTheDocument();
    const trend = screen.getByRole("tabpanel", { name: "素材接收趋势" });
    expect(within(trend).getByText("这段时间没有素材接收记录")).toBeInTheDocument();
    expect(within(trend).getByText("2026-10-03")).toBeInTheDocument();
    expect(within(trend).getByText("2026-10-09")).toBeInTheDocument();
    expect(within(trend).queryByRole("img")).not.toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "工作空间七项概览" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "30 天" }));
    const chart = await within(trend).findByRole("img", { name: "素材接收趋势" });
    expect(api.getHomeDashboard).toHaveBeenLastCalledWith(30);
    expect(api.getProductionMaterials).toHaveBeenCalledOnce();
    expect(api.listCreationTasks).toHaveBeenCalledOnce();
    expect(chart.querySelectorAll("circle")).toHaveLength(30);
    expect(within(chart).getByLabelText("2026-10-09 接收 2 条")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "开始创作" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "查看内容统计范围" }));
    expect(screen.getByRole("region", { name: "工作空间七项概览" })).toHaveTextContent("2可见素材");
  });

  it("keeps a failed first read distinct from an empty workspace and retries the request", async () => {
    api.getHomeDashboard.mockRejectedValueOnce(new Error("首页连接失败"));
    render(<HomeDashboardLive />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("首页数据读取失败");
    expect(alert).not.toHaveTextContent("首页连接失败");
    expect(screen.queryByRole("region", { name: "开始创作" })).not.toBeInTheDocument();
    expect(screen.queryByText("这段时间没有素材接收记录")).not.toBeInTheDocument();
    api.getHomeDashboard.mockResolvedValue(payload(7, "重读任务"));
    fireEvent.click(screen.getByRole("button", { name: "重新读取" }));
    expect(await screen.findByRole("button", { name: /重读任务/ })).toBeInTheDocument();
    expect(api.getHomeDashboard).toHaveBeenCalledTimes(2);
  });

  it("keeps real recent materials when their refresh fails and clears them when identity changes", async () => {
    const material = { id: "private-a", file_name: "A 的素材.wav", media_type: "audio", updated_at: "2026-10-09T08:00:00Z", user_tags: [] };
    api.getHomeDashboard.mockImplementation(async (days: 7 | 30) => payload(days, "任务"));
    api.getProductionMaterials.mockResolvedValueOnce({ assets: [material], total_count: 1 });
    const { rerender } = render(<HomeDashboardLive />);
    const recent = await screen.findByRole("region", { name: "最近素材" });
    expect(within(recent).getByRole("button", { name: /A 的素材/ })).toBeInTheDocument();
    api.getProductionMaterials.mockRejectedValueOnce(new Error("素材接口 503"));
    fireEvent.click(screen.getByRole("tab", { name: /内容标签与行业/ }));
    const tags = screen.getByRole("tabpanel", { name: "内容标签与行业" });
    fireEvent.click(within(tags).getByRole("button", { name: "重新读取" }));
    expect(await within(recent).findByRole("alert")).toHaveTextContent("最近素材暂未更新");
    expect(within(recent).getByRole("button", { name: /A 的素材/ })).toBeInTheDocument();
    api.getProductionMaterials.mockResolvedValue({ assets: [], total_count: 0 });
    identity.state = { token: "tok-b", ready: true };
    window.localStorage.setItem("ai-video-diary-local-member-token", "tok-b");
    rerender(<HomeDashboardLive />);
    await waitFor(() => expect(screen.queryByText("A 的素材.wav")).not.toBeInTheDocument());
    expect(await screen.findByText("还没有素材，可以去素材库导入")).toBeInTheDocument();
  });

  it("does not send any request before the identity has converged", async () => {
    identity.state = { token: null, ready: false };
    render(<HomeDashboardLive />);
    await act(async () => { await Promise.resolve(); });
    expect(api.getHomeDashboard).not.toHaveBeenCalled();
    expect(api.listCreationTasks).not.toHaveBeenCalled();
    expect(screen.getByRole("status")).toHaveTextContent("正在读取整机概览…");
  });

  it("clears the old identity's content when another tab stores a new token", async () => {
    api.getHomeDashboard.mockImplementation(async (days: 7 | 30) =>
      payload(days, identity.state.token === "tok-b" ? "令牌 B 的任务" : "令牌 A 的任务"));
    const { rerender } = render(<HomeDashboardLive />);
    rerenderRef.current = () => rerender(<HomeDashboardLive />);
    expect(await screen.findByRole("button", { name: /令牌 A 的任务/ })).toBeInTheDocument();
    // 另一个标签页写入新令牌：既有钩子收敛后，旧身份的私有内容必须清掉并按新身份重读。
    window.localStorage.setItem("ai-video-diary-local-member-token", "tok-b");
    window.dispatchEvent(new StorageEvent("storage", { key: "ai-video-diary-local-member-token" }));
    await waitFor(() => expect(screen.getByRole("button", { name: /令牌 B 的任务/ })).toBeInTheDocument());
    expect(screen.queryByRole("button", { name: /令牌 A 的任务/ })).not.toBeInTheDocument();
  });

  it("keeps the loaded page when the window regains focus without a member change", async () => {
    api.getHomeDashboard.mockImplementation(async (days: 7 | 30) => payload(days, "同身份任务"));
    render(<HomeDashboardLive />);
    expect(await screen.findByRole("button", { name: /同身份任务/ })).toBeInTheDocument();
    // 令牌没变：切回窗口不能把首页清空后停住，也不能重复读取。
    window.dispatchEvent(new Event("focus"));
    await act(async () => { await Promise.resolve(); });
    expect(screen.getByRole("button", { name: /同身份任务/ })).toBeInTheDocument();
    expect(api.getHomeDashboard).toHaveBeenCalledTimes(1);
  });

  it("drops a late response that belongs to the previous identity", async () => {
    let releaseFirst: ((value: HomeAggregation) => void) | undefined;
    api.getHomeDashboard
      .mockImplementationOnce(() => new Promise<HomeAggregation>((resolve) => { releaseFirst = resolve; }))
      .mockImplementation(async (days: 7 | 30) => payload(days, "新身份任务"));
    const { rerender } = render(<HomeDashboardLive />);
    // 切成员：旧身份的请求仍在途。
    identity.state = { token: "tok-b", ready: true };
    rerenderRef.current = () => rerender(<HomeDashboardLive />);
    rerender(<HomeDashboardLive />);
    await waitFor(() => expect(screen.getByRole("button", { name: /新身份任务/ })).toBeInTheDocument());
    // 旧身份迟到响应不得把旧标题提交上来。
    releaseFirst?.(payload(7, "旧身份任务"));
    await act(async () => { await Promise.resolve(); await Promise.resolve(); });
    expect(screen.queryByText("旧身份任务")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /新身份任务/ })).toBeInTheDocument();
  });

  it("retries with the currently selected range instead of the first one", async () => {
    api.getHomeDashboard.mockImplementation(async (days: 7 | 30) => payload(days, `${days} 天任务`));
    render(<HomeDashboardLive />);
    await waitFor(() => expect(screen.getByRole("button", { name: /7 天任务/ })).toBeInTheDocument());
    // 切到 30 天后读取失败：重试必须用 30 天，不能退回首次的 7 天。
    api.getHomeDashboard.mockRejectedValueOnce(new Error("读取失败：503"));
    fireEvent.click(screen.getByRole("tab", { name: /素材接收趋势/ }));
    fireEvent.click(screen.getByRole("button", { name: "30 天" }));
    await screen.findByText("部分首页数据读取失败");
    const alert = screen.getByText("部分首页数据读取失败").closest('[role="alert"]') as HTMLElement;
    expect(alert).toHaveTextContent("部分首页数据读取失败");
    expect(alert).toHaveTextContent("暂时无法更新素材接收趋势");
    expect(alert).not.toHaveTextContent("读取失败：503");
    expect(within(alert).queryByText("查看详情")).not.toBeInTheDocument();
    api.getHomeDashboard.mockImplementation(async (days: 7 | 30) => payload(days, `${days} 天任务`));
    fireEvent.click(within(alert).getByRole("button", { name: "重新读取" }));
    await waitFor(() => expect(api.getHomeDashboard).toHaveBeenLastCalledWith(30));
    const board = screen.getByRole("region", { name: "创作任务看板" });
    expect(await within(board).findByRole("button", { name: /30 天任务/ })).toBeInTheDocument();
  });
});
