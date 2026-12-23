import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { AnchorHTMLAttributes } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AssistantConversation, CreationTask } from "@/lib/types";
import { AssistantConversationContext } from "../AssistantConversationContext";
import { HomeCommandComposer } from "../HomeCommandComposer";
import { useScopedAssistantConversation } from "../useAssistantConversation";
import { CreationWorkbenchEmptyState } from "../workbench/CreationWorkbenchEmptyState";

const mocks = vi.hoisted(() => ({
  useConversation: vi.fn(), setDraftText: vi.fn(), createNew: vi.fn(), beginTurn: vi.fn(),
  sendWorkspace: vi.fn(), sendTask: vi.fn(), sendMaterial: vi.fn(),
  getCurrent: vi.fn(), list: vi.fn(), update: vi.fn(),
}));
vi.mock("next/link", () => ({ default: ({ children, href, ...props }: AnchorHTMLAttributes<HTMLAnchorElement>) => <a href={href} {...props}>{children}</a> }));
vi.mock("@/components/useAssistantConversation", async importOriginal => ({
  ...await importOriginal<typeof import("../useAssistantConversation")>(),
  useAssistantConversation: mocks.useConversation,
}));
vi.mock("@/lib/api", () => ({
  getRuntimeSettings: vi.fn().mockResolvedValue({ status: { llm: { configured: true, provider: "fixture", model: "fixture" } } }),
  getAssistantCapabilities: vi.fn().mockRejectedValue(new Error("controlled fixture")),
  getCurrentAssistantConversation: mocks.getCurrent,
  listAssistantConversations: mocks.list,
  updateAssistantConversation: mocks.update,
  sendWorkspaceAssistantPlanTurn: mocks.sendWorkspace,
  sendCreationTaskAssistantTurn: mocks.sendTask,
  sendMaterialAssistantTurn: mocks.sendMaterial,
}));

function savedConversation(): AssistantConversation {
  return { id: "saved-conversation", workspace_id: "fixture-workspace", scope_kind: "home", scope_id: "home", title: "新对话",
    draft_text: "", draft_version: 0, created_at: "2026-10-09T00:00:00Z", updated_at: "2026-10-09T00:00:00Z", turns: [] };
}
let conversation: AssistantConversation;
let draftText: string;
let loading: boolean;
beforeEach(() => {
  vi.clearAllMocks(); conversation = savedConversation(); draftText = ""; loading = false;
  mocks.useConversation.mockImplementation(() => ({ conversation, conversations: [], loading, error: null, draftText,
    setDraftText: mocks.setDraftText, createNew: mocks.createNew, beginTurn: mocks.beginTurn }));
});
afterEach(cleanup);

function emptyConversation() {
  const history = screen.getByRole("region", { name: "持久对话记录" });
  const empty = within(history).getByLabelText("空对话");
  expect(empty).toBeVisible();
  expect(within(empty).queryByRole("heading")).not.toBeInTheDocument();
  expect(within(empty).queryByText("输入制作目标或编辑要求。")).not.toBeInTheDocument();
  expect(within(history).queryByRole("log")).not.toBeInTheDocument();
  expect(within(history).queryByText("用量与诊断")).not.toBeInTheDocument();
  return empty;
}

describe("assistant empty conversation entry context", () => {
  const availableConversation = { configured: true, reserve: vi.fn() };
  it.each(["/", "/settings", "/profiles", "/members", "/knowledge", "/sources", "/library", "/templates", "/history", "/health", "/production", "/unknown"])("keeps a concise empty conversation on %s without navigation or business actions", (pathname) => {
    render(<HomeCommandComposer pageContext={{ pathname }} />);
    const empty = emptyConversation();
    expect(within(empty).queryByRole("button")).not.toBeInTheDocument();
    const input = screen.getByRole("textbox", { name: "制作要求" });
    expect(input).toHaveValue("");
    expect(input).toBeEnabled();
    expect(screen.getAllByRole("textbox")).toEqual([input]);
    expect(mocks.useConversation).toHaveBeenLastCalledWith({ scope_kind: "home", scope_id: "home" });
    expect(screen.queryByRole("navigation", { name: "当前页面建议入口" })).not.toBeInTheDocument();
    expect(mocks.createNew).not.toHaveBeenCalled(); expect(mocks.beginTurn).not.toHaveBeenCalled();
    expect(mocks.sendWorkspace).not.toHaveBeenCalled(); expect(mocks.setDraftText).not.toHaveBeenCalled();
  });

  it.each(["topic", "script", "narration", "montage", "review"])("retains the task target at stage %s without inserting an unsolicited draft", (stage) => {
    conversation = { ...conversation, scope_kind: "task", scope_id: "task-fixture" };
    render(<HomeCommandComposer task={{ id: "task-fixture", stage, name: "fixture" } as CreationTask} sendAccess={availableConversation} />);
    const empty = emptyConversation();
    expect(within(empty).getByRole("button", { name: "查看当前作品进度" })).toBeEnabled();
    expect(screen.getByRole("button", {name: /^历史对话：/})).toBeVisible();
    expect(mocks.useConversation).toHaveBeenLastCalledWith({ scope_kind: "task", scope_id: "task-fixture" });
    const input = screen.getByRole("textbox", { name: "任务对话要求" });
    expect(input).toHaveValue("");
    expect(input).toBeEnabled();
    expect(mocks.setDraftText).not.toHaveBeenCalled(); expect(mocks.beginTurn).not.toHaveBeenCalled();
    expect(mocks.sendTask).not.toHaveBeenCalled();
  });

  it("fills the current task draft only after clicking its progress shortcut", () => {
    conversation = { ...conversation, scope_kind: "task", scope_id: "task-fixture" };
    render(<HomeCommandComposer task={{ id: "task-fixture", stage: "montage", name: "fixture" } as CreationTask} sendAccess={availableConversation} />);
    const shortcut = within(emptyConversation()).getByRole("button", { name: "查看当前作品进度" });
    expect(mocks.setDraftText).not.toHaveBeenCalled();
    fireEvent.click(shortcut);
    expect(mocks.setDraftText).toHaveBeenCalledExactlyOnceWith("当前作品做到哪一步了？继续制作还缺什么？");
    expect(screen.getByRole("textbox", { name: "任务对话要求" })).toHaveFocus();
    expect(mocks.createNew).not.toHaveBeenCalled();
    expect(mocks.beginTurn).not.toHaveBeenCalled();
    expect(mocks.sendTask).not.toHaveBeenCalled();
  });

  it("fills the only input from a new-video example without starting work or changing routes", async () => {
    const draftId = "12345678-1234-4123-8123-123456789abc";
    const saved = { ...conversation, scope_id: `draft:${draftId}` };
    const manualHref = `/production?new=1&draft_id=${draftId}&draft_start=1&mode=manual`;

    mocks.getCurrent.mockResolvedValue(saved);
    mocks.list.mockResolvedValue({ items: [saved] });
    mocks.update.mockImplementation(async (_id, update: { draft_text: string }) => ({
      ...saved, draft_text: update.draft_text, draft_version: 1,
    }));

    function Workbench() {
      const state = useScopedAssistantConversation({ scope_kind: "home", scope_id: saved.scope_id });
      const assistant = {
        ...state,
        setDraftText: (value: string) => { mocks.setDraftText(value); state.setDraftText(value); },
        createNew: mocks.createNew, beginTurn: mocks.beginTurn,
      };
      mocks.useConversation.mockReturnValue(assistant);

      return <AssistantConversationContext.Provider value={assistant}>
        <HomeCommandComposer pageContext={{ pathname: "/production" }} />
        <CreationWorkbenchEmptyState draftId={draftId} manualHref={manualHref} />
      </AssistantConversationContext.Provider>;
    }

    const originalLocation = window.location.href;
    render(<Workbench/>);
    await screen.findByLabelText("空对话");
    const empty = emptyConversation();
    expect(within(empty).queryByRole("button")).not.toBeInTheDocument();
    const input = screen.getByRole("textbox", { name: "制作要求" });
    expect(screen.getAllByRole("textbox")).toEqual([input]);
    expect(input).toHaveValue("");
    const examples = screen.getByRole("region", { name: "新建视频工作区" });
    expect(within(examples).getByRole("link", { name: "手动填写制作要求" })).toHaveAttribute("href", manualHref);
    expect(mocks.setDraftText).not.toHaveBeenCalled();

    fireEvent.click(within(examples).getByRole("button", { name: /活动现场回顾/ }));
    expect(input).toHaveValue("基于活动现场素材剪一条 30 秒节奏紧凑的活动回顾短视频");
    expect(mocks.setDraftText).toHaveBeenCalledTimes(1);
    await waitFor(() => expect(mocks.update).toHaveBeenCalledWith(saved.id, expect.objectContaining({
      draft_text: "基于活动现场素材剪一条 30 秒节奏紧凑的活动回顾短视频", expected_draft_version: 0,
    }), expect.anything()));
    expect(window.location.href).toBe(originalLocation);
    expect(mocks.createNew).not.toHaveBeenCalled();
    expect(mocks.beginTurn).not.toHaveBeenCalled();
    expect(mocks.sendWorkspace).not.toHaveBeenCalled();
    expect(mocks.sendTask).not.toHaveBeenCalled();
    expect(mocks.sendMaterial).not.toHaveBeenCalled();
  });

  it("keeps a selected material as context without changing its labels or sending a turn", () => {
    const onResult = vi.fn();
    render(<HomeCommandComposer materialContext={{ selection: { scope: "asset", asset_id: "fixture-asset" }, label: "整条素材", onResult }} />);
    expect(screen.queryByRole("button", { name: "把我的标签改成产品演示" })).not.toBeInTheDocument();
    expect(mocks.setDraftText).not.toHaveBeenCalled(); expect(mocks.sendMaterial).not.toHaveBeenCalled();
    expect(onResult).not.toHaveBeenCalled();
  });

  it("keeps the same home conversation binding and draft across page navigation", () => {
    draftText = "保留这条未发送的要求";
    const view = render(<HomeCommandComposer pageContext={{ pathname: "/settings" }} />);
    view.rerender(<HomeCommandComposer pageContext={{ pathname: "/profiles" }} />);
    expect(screen.getByRole("textbox", { name: "制作要求" })).toHaveValue(draftText);
    for (const [binding] of mocks.useConversation.mock.calls) expect(binding).toEqual({ scope_kind: "home", scope_id: "home" });
    expect(mocks.setDraftText).not.toHaveBeenCalled(); expect(mocks.createNew).not.toHaveBeenCalled();
    expect(screen.queryByRole("navigation", { name: "当前页面建议入口" })).not.toBeInTheDocument();
  });

  it("keeps existing Markdown history across navigation without repeating welcome entries", () => {
    conversation.turns = [{ id: "saved-turn", sequence: 1, user_message: "已发送", assistant_text: "已保存 **答复**", status: "completed",
      created_at: "2026-10-09T00:00:00Z", updated_at: "2026-10-09T00:00:00Z", events: [], result: null }];
    const view = render(<HomeCommandComposer pageContext={{ pathname: "/settings" }} />);
    view.rerender(<HomeCommandComposer pageContext={{ pathname: "/members" }} />);
    expect(screen.getByText("答复").tagName).toBe("STRONG");
    expect(screen.queryByLabelText("空对话")).not.toBeInTheDocument();
    const history = screen.getByRole("region", { name: "持久对话记录" });
    expect(within(history).queryByText("用量与诊断")).not.toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "当前页面建议入口" })).not.toBeInTheDocument();
    expect(screen.queryByText("点击建议只填入草稿，发送后才处理。")).not.toBeInTheDocument();
    expect(mocks.createNew).not.toHaveBeenCalled(); expect(mocks.setDraftText).not.toHaveBeenCalled();
  });

  it("waits for conversation restoration before showing actionable suggestions", () => {
    loading = true; render(<HomeCommandComposer pageContext={{ pathname: "/" }} />);
    expect(screen.queryByRole("textbox", { name: "制作要求" })).not.toBeInTheDocument();
    expect(screen.getByRole("status")).toBeVisible();
    expect(screen.queryByLabelText("空对话")).not.toBeInTheDocument();
    expect(mocks.beginTurn).not.toHaveBeenCalled();
  });
});
