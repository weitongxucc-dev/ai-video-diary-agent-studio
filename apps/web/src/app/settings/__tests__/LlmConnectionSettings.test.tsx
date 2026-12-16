import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { chooseSelectValue } from "@/components/__tests__/select-interaction";
import { ApiRequestError } from "@/lib/api/transport";
import type { LlmConnection } from "@/lib/api/llm-connections";
import { LlmConnectionSettings } from "../LlmConnectionSettings";

const fixture = vi.hoisted(() => ({
  list: vi.fn(),
  update: vi.fn(),
  token: "member-a",
  onMemberChange: null as (() => void) | null,
}));

vi.mock("@/lib/api/llm-connections", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api/llm-connections")>(),
  listLlmConnections: fixture.list,
  updateLlmConnection: fixture.update,
}));
vi.mock("@/lib/auth/routing", () => ({ isLocalAuthMode: () => true }));
vi.mock("@/lib/local-member-auth", () => ({
  readLocalMemberToken: () => fixture.token,
  ensureLocalMemberIdentity: vi.fn(),
  subscribeLocalMemberTokenChanges: (callback: () => void) => {
    fixture.onMemberChange = callback;
    return () => { fixture.onMemberChange = null; };
  },
}));

const deepseek: LlmConnection = {
  connection_id: "deepseek", provider: "deepseek", base_url: "https://api.deepseek.com",
  revision: "deepseek-revision", model: "deepseek-flash", configured: true,
};
const minimax: LlmConnection = {
  connection_id: "minimax", provider: "minimax", base_url: "https://api.minimax.cn/v1",
  revision: "minimax-revision", model: "MiniMax-M2.5", configured: null,
};
function providerRow(provider: string) {
  return within(screen.getByText(provider, { exact: true }).closest("li")!);
}

function edit(provider: string) {
  fireEvent.click(providerRow(provider).getByRole("button", { name: `编辑连接 ${provider}` }));
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(accept => { resolve = accept; });
  return { promise, resolve };
}

beforeEach(() => {
  vi.resetAllMocks();
  fixture.token = "member-a";
  fixture.list.mockResolvedValue({ items: [deepseek] });
});

describe("extra connection settings", () => {
  it("adds an explicitly selected model in a second slot and removes only that slot with its own revision", async () => {
    fixture.update.mockResolvedValueOnce({ items: [deepseek, minimax] }).mockResolvedValueOnce({ items: [deepseek] });
    render(<LlmConnectionSettings />);
    await screen.findByText("MiniMax", { exact: true });
    fireEvent.click(providerRow("MiniMax").getByRole("button", { name: "添加连接 MiniMax" }));
    const add = within(screen.getByRole("dialog", { name: "添加 MiniMax 连接" }));
    expect(add.getByRole("button", { name: "保存额外连接" })).toBeDisabled();
    await chooseSelectValue(add.getByLabelText("额外连接模型"), "MiniMax-M2.5");
    fireEvent.change(add.getByLabelText("连接密钥"), { target: { value: "synthetic-key" } });
    fireEvent.click(add.getByRole("button", { name: "保存额外连接" }));
    await screen.findByText("额外连接已保存。");
    expect(fixture.update).toHaveBeenNthCalledWith(1, {
      action: "save", provider: "minimax", model: "MiniMax-M2.5", expected_revision: null,
      base_url: "https://api.minimax.cn/v1", api_key: "synthetic-key",
    }, expect.any(AbortSignal));
    expect(providerRow("MiniMax").getByText(/配置状态待确认/)).toBeVisible();
    expect(providerRow("DeepSeek").getByText(/deepseek-flash/)).toBeVisible();

    fireEvent.click(providerRow("MiniMax").getByRole("button", { name: "移除连接 MiniMax" }));
    expect(fixture.update).toHaveBeenCalledTimes(1);
    const remove = within(screen.getByRole("alertdialog", { name: "移除 MiniMax 连接" }));
    fireEvent.click(remove.getByRole("button", { name: "确认移除" }));
    await screen.findByText("额外连接已移除。");
    expect(fixture.update).toHaveBeenNthCalledWith(2, {
      action: "delete", provider: "minimax", expected_revision: "minimax-revision",
    }, expect.any(AbortSignal));
    expect(providerRow("DeepSeek").getByText(/deepseek-flash/)).toBeVisible();
    expect(providerRow("MiniMax").getByText("尚未添加")).toBeVisible();
  });

  it("keeps inputs after an unknown save and rereads without resubmitting or overwriting a new revision", async () => {
    fixture.update.mockRejectedValue(new Error("private diagnostic from server"));
    fixture.list.mockResolvedValueOnce({ items: [deepseek] }).mockResolvedValueOnce({
      items: [{ ...deepseek, model: "deepseek-v4-pro", revision: "a-different-revision" }],
    });
    render(<LlmConnectionSettings />);
    await screen.findByText("DeepSeek", { exact: true });
    edit("DeepSeek");
    const panel = within(screen.getByRole("dialog", { name: "编辑 DeepSeek 连接" }));
    const save = panel.getByRole("button", { name: "保存额外连接" });
    fireEvent.click(save);
    expect(await panel.findByRole("alert")).toHaveTextContent(/暂时无法确认这次更改是否已保存/);
    expect(panel.getByLabelText("额外连接模型")).toHaveAttribute("data-selected-value", "deepseek-flash");
    expect(panel.queryByText(/private diagnostic/)).toBeNull();
    expect(save).toBeDisabled();
    expect(fixture.update).toHaveBeenCalledExactlyOnceWith({
      action: "save", provider: "deepseek", model: "deepseek-flash", expected_revision: "deepseek-revision",
    }, expect.any(AbortSignal));
    fireEvent.click(panel.getByRole("button", { name: "重新读取额外连接" }));
    await panel.findByText(/连接设置已变化/);
    expect(save).toBeDisabled();
    fireEvent.click(panel.getByRole("button", { name: "关闭" }));
    expect(providerRow("DeepSeek").getByText(/deepseek-v4-pro/)).toBeVisible();
    expect(fixture.update).toHaveBeenCalledTimes(1);
  });

  it("drops a late write result after member changes, and disables writes if the active member is denied", async () => {
    const late = deferred<{ items: LlmConnection[] }>();
    fixture.list.mockResolvedValueOnce({ items: [deepseek] }).mockResolvedValue({ items: [minimax] });
    fixture.update.mockReturnValueOnce(late.promise).mockRejectedValue(new ApiRequestError(403, "private authority detail"));
    render(<LlmConnectionSettings />);
    await screen.findByText("DeepSeek", { exact: true });
    edit("DeepSeek");
    fireEvent.click(screen.getByRole("button", { name: "保存额外连接" }));
    const oldSignal = fixture.update.mock.calls[0][1] as AbortSignal;
    act(() => {
      fixture.token = "member-b";
      fixture.onMemberChange?.();
    });
    await waitFor(() => expect(providerRow("MiniMax").getByText(/配置状态待确认/)).toBeVisible());
    expect(oldSignal.aborted).toBe(true);
    await act(async () => { late.resolve({ items: [deepseek] }); });
    expect(screen.queryByText(/deepseek-flash/)).toBeNull();
    expect(screen.queryByText("额外连接已保存。")).toBeNull();

    edit("MiniMax");
    fireEvent.click(screen.getByRole("button", { name: "保存额外连接" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("当前成员没有管理额外连接的权限。");
    expect(screen.queryByText(/private authority detail/)).toBeNull();
    expect(screen.getByRole("button", { name: "保存额外连接" })).toBeDisabled();
  });
});
