import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { TaskTurnDiagnostic } from "../creation-task/TaskTurnDiagnostic";
import { taskTurnDiagnosticHref } from "../creation-task/task-turn-diagnostic-location";

const mocks = vi.hoisted(() => ({
  read: vi.fn(),
  details: vi.fn(),
  replace: vi.fn(),
  href: "",
}));
vi.mock("next/navigation", () => ({ useRouter: () => ({replace: mocks.replace}) }));
vi.mock("@/lib/api", () => ({ getAssistantConversation: mocks.read }));
vi.mock("../workbench/context", () => ({
  useWorkspacePage: () => ({active: true}),
  useWorkspaceSearchParams: () => new URL(mocks.href, "http://localhost").searchParams,
}));
vi.mock("../HomeCardDialog", () => ({
  HomeCardDialog: ({ children, onClose }: { children: React.ReactNode; onClose: () => void }) =>
    <section><button type="button" onClick={onClose}>关闭</button>{children}</section>,
}));
vi.mock("../AssistantTurnExecutionRecord", () => ({
  AssistantTurnDiagnostics: ({ turn }: { turn: { id: string } }) => {
    mocks.details(turn.id);
    return <p>原轮次诊断</p>;
  },
}));
vi.mock("../creation-task/TaskJobProgress", () => ({ OriginalJobDetails: () => null }));

const saved = {
  id: "conversation-1", title: "保存的对话", workspace_id: "workspace-1", scope_kind: "task", scope_id: "task-1",
  turns: [{id: "turn-1", sequence: 1, status: "failed", user_message: "原始委托", events: []}],
};

afterEach(() => { cleanup(); vi.resetAllMocks(); });

it("validates the original saved turn without switching the workbench conversation", async () => {
  mocks.href = taskTurnDiagnosticHref("task-1", "conversation-1", "turn-1") + "&refresh=voices";
  mocks.read.mockResolvedValue(saved);
  render(<TaskTurnDiagnostic taskId="task-1" workspaceId="workspace-1"/>);
  expect(await screen.findByRole("heading", {name:"保存的对话 · 第 1 轮"})).toBeVisible();
  expect(screen.getByText("原始委托")).toBeVisible();
  expect(mocks.read).toHaveBeenCalledWith("conversation-1", expect.any(AbortSignal));
  expect(mocks.details).toHaveBeenCalledWith("turn-1");
  fireEvent.click(screen.getByRole("button", {name:"关闭"}));
  expect(mocks.replace).toHaveBeenCalledWith("/tasks/task-1?refresh=voices", {scroll:false});
});

it.each([
  {scope_id:"another-task"},
  {workspace_id:"another-workspace"},
  {turns:[]},
])("does not display or fetch diagnostics for a mismatched target (%o)", async mismatch => {
  mocks.href = taskTurnDiagnosticHref("task-1", "conversation-1", "turn-1");
  mocks.read.mockResolvedValue({...saved, ...mismatch});
  render(<TaskTurnDiagnostic taskId="task-1" workspaceId="workspace-1"/>);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法读取此作品的原轮次");
  expect(screen.queryByText("原始委托")).not.toBeInTheDocument();
  expect(mocks.details).not.toHaveBeenCalled();
  await waitFor(() => expect(mocks.read).toHaveBeenCalledTimes(1));
});
