import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { chooseSelectValue } from "@/components/__tests__/select-interaction";
import { ApiRequestError } from "@/lib/api/transport";
import type { LlmConnection } from "@/lib/api/llm-connections";
import { LlmConnectionSettings } from "../LlmConnectionSettings";

const fixture = vi.hoisted(() => ({
  list: vi.fn(),
  update: vi.fn(),
  models: vi.fn(),
  token: "member-a",
  onMemberChange: null as (() => void) | null,
}));

vi.mock("@/lib/api/llm-connections", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/api/llm-connections")>(),
  listLlmConnections: fixture.list,
  readLlmConnectionModels: fixture.models,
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

  it("reads the saved DeepSeek directory on click and only saves when explicitly asked", async () => {
    const directory = { connection_id: "deepseek", revision: deepseek.revision };
    fixture.models.mockRejectedValueOnce(new Error("private directory diagnostic"))
      .mockResolvedValueOnce({ ...directory, models: [
        "deepseek-directory-model", ...Array.from({ length: 10 }, (_, index) => `deepseek-example-${index}`),
      ] })
      .mockResolvedValueOnce({ ...directory, models: ["deepseek-directory-replacement"] });
    fixture.update.mockResolvedValue({ items: [{ ...deepseek, model: "deepseek-directory-model" }] });
    render(<LlmConnectionSettings />);
    await screen.findByText("DeepSeek", { exact: true });
    edit("DeepSeek");
    const panel = within(screen.getByRole("dialog", { name: "编辑 DeepSeek 连接" }));
    const model = panel.getByLabelText("额外连接模型");
    fireEvent.click(panel.getByText("手动填写模型", { selector: "summary" }));
    const manual = panel.getByLabelText("模型名称");
    fireEvent.change(manual, { target: { value: "deepseek-manual-draft" } });
    const key = panel.getByLabelText("连接密钥");
    fireEvent.change(key, { target: { value: "unsaved-synthetic-key" } });
    expect(fixture.models).not.toHaveBeenCalled();

    fireEvent.click(panel.getByRole("button", { name: "读取模型目录" }));
    expect(await panel.findByRole("alert")).toHaveTextContent("当前填写和选择已保留");
    expect(panel.queryByText(/private directory diagnostic/)).toBeNull();
    expect(fixture.models).toHaveBeenCalledExactlyOnceWith(deepseek, expect.any(AbortSignal));
    expect(model).toHaveAttribute("data-selected-value", "deepseek-manual-draft");
    expect(key).toHaveValue("unsaved-synthetic-key");
    expect(manual).toHaveValue("deepseek-manual-draft");
    expect(fixture.update).not.toHaveBeenCalled();

    fireEvent.click(panel.getByRole("button", { name: "重新读取模型目录" }));
    await panel.findByText("DeepSeek 模型目录已读取。模型能否使用，以实际对话为准。");
    expect(model).toHaveAttribute("data-selected-value", "deepseek-manual-draft");
    expect(key).toHaveValue("unsaved-synthetic-key");
    expect(manual).toHaveValue("deepseek-manual-draft");
    const search = panel.getByLabelText("搜索模型目录");
    fireEvent.change(search, { target: { value: "missing" } });
    expect(panel.getByText("目录中没有匹配的模型。")).toBeVisible();
    fireEvent.change(search, { target: { value: "directory-model" } });
    await chooseSelectValue(model, "deepseek-directory-model");
    expect(model).toHaveAttribute("data-selected-value", "deepseek-directory-model");

    fireEvent.click(panel.getByRole("button", { name: "重新读取模型目录" }));
    await waitFor(() => expect(panel.queryByLabelText("搜索模型目录")).not.toBeInTheDocument());
    expect(model).toHaveAttribute("data-selected-value", "deepseek-directory-model");
    expect(fixture.update).not.toHaveBeenCalled();
    expect(providerRow("DeepSeek").getByText(/deepseek-flash/)).toBeVisible();

    fireEvent.click(panel.getByRole("button", { name: "保存额外连接" }));
    await screen.findByText("额外连接已保存。");
    expect(fixture.update).toHaveBeenCalledExactlyOnceWith({
      action: "save", provider: "deepseek", model: "deepseek-directory-model",
      expected_revision: deepseek.revision, api_key: "unsaved-synthetic-key",
    }, expect.any(AbortSignal));
  });

  it("reads the saved MiniMax directory on click using the official preset", async () => {
    fixture.list.mockResolvedValue({ items: [minimax] });
    fixture.models.mockResolvedValue({
      connection_id: "minimax", revision: minimax.revision, models: ["MiniMax-directory-model"],
    });
    render(<LlmConnectionSettings />);
    await screen.findByText("MiniMax", { exact: true });
    edit("MiniMax");
    const panel = within(screen.getByRole("dialog", { name: "编辑 MiniMax 连接" }));
    expect(panel.getByText("从 MiniMax 读取模型目录，不会发送作品内容或启动对话。")).toBeVisible();
    expect(fixture.models).not.toHaveBeenCalled();
    fireEvent.click(panel.getByRole("button", { name: "读取模型目录" }));

    await panel.findByText("MiniMax 模型目录已读取。模型能否使用，以实际对话为准。");
    expect(fixture.models).toHaveBeenCalledExactlyOnceWith(minimax, expect.any(AbortSignal));
    await chooseSelectValue(panel.getByLabelText("额外连接模型"), "MiniMax-directory-model");
    expect(panel.getByLabelText("额外连接模型")).toHaveAttribute("data-selected-value", "MiniMax-directory-model");
    expect(fixture.update).not.toHaveBeenCalled();
  });

  it("keeps presets available at an unsupported MiniMax address without offering a directory request", async () => {
    fixture.list.mockResolvedValue({ items: [{ ...minimax, base_url: "https://api.minimax.io/v1" }] });
    render(<LlmConnectionSettings />);
    await screen.findByText("MiniMax", { exact: true });
    edit("MiniMax");
    const panel = within(screen.getByRole("dialog", { name: "编辑 MiniMax 连接" }));
    expect(panel.getByText(/当前 MiniMax 连接地址暂不支持读取模型目录/)).toBeVisible();
    expect(panel.queryByRole("button", { name: "读取模型目录" })).toBeNull();
    expect(panel.getByLabelText("额外连接模型")).toBeEnabled();
    expect(fixture.models).not.toHaveBeenCalled();
  });

  it("discards a late directory when switching members instead of populating the new connection", async () => {
    const late = deferred<{ models: string[]; connection_id: string; revision: string }>();
    const newer = { ...deepseek, model: "deepseek-v4-pro", revision: "new-revision" };
    fixture.models.mockReturnValueOnce(late.promise);
    fixture.list.mockResolvedValueOnce({ items: [deepseek, minimax] }).mockResolvedValue({ items: [newer] });
    render(<LlmConnectionSettings />);
    await screen.findByText("DeepSeek", { exact: true });
    edit("DeepSeek");
    fireEvent.click(screen.getByRole("button", { name: "读取模型目录" }));
    const signal = fixture.models.mock.calls[0][1] as AbortSignal;

    act(() => {
      fixture.token = "member-b";
      fixture.onMemberChange?.();
    });
    await waitFor(() => expect(providerRow("DeepSeek").getByText(/deepseek-v4-pro/)).toBeVisible());
    expect(signal.aborted).toBe(true);
    edit("DeepSeek");
    await act(async () => { late.resolve({ models: ["old-member-model"], connection_id: "deepseek", revision: deepseek.revision }); });
    expect(screen.getByRole("button", { name: "读取模型目录" })).toBeEnabled();
    expect(screen.queryByText(/模型目录已读取|old-member-model/)).toBeNull();
    expect(screen.getByLabelText("额外连接模型")).toHaveAttribute("data-selected-value", newer.model);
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
