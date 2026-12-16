import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TaskLlmConnectionPicker } from "../TaskLlmConnectionPicker";
import { useTaskLlmConnection } from "../useTaskLlmConnection";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import type { AssistantConversation } from "@/lib/types/assistant";
import type { LlmConnection } from "@/lib/api/llm-connections";

const mocks = vi.hoisted(() => ({
  member: "member-a",
  change: null as (() => void) | null,
  list: vi.fn(),
  read: vi.fn(),
}));
vi.mock("@/lib/auth/routing", async original => ({
  ...await original<typeof import("@/lib/auth/routing")>(),
  isLocalAuthMode: () => true,
}));
vi.mock("@/lib/local-member-auth", async original => ({
  ...await original<typeof import("@/lib/local-member-auth")>(),
  ensureLocalMemberIdentity: async () => ({ member_id: mocks.member }),
  subscribeLocalMemberTokenChanges: (change: () => void) => { mocks.change = change; return () => { mocks.change = null; }; },
}));
vi.mock("@/lib/api/llm-connections", () => ({ listLlmConnections: mocks.list }));
vi.mock("@/lib/api/assistant", () => ({ readAssistantConversationRequest: mocks.read }));

const task: AssistantConversation = {
  id: "conversation-a", workspace_id: "workspace-a", scope_kind:"task", scope_id:"task-a", draft_text: "",
  draft_version: 4, title: "原作品", created_at: "", updated_at: "", turns: [],
};
const deepseek: LlmConnection = {
  connection_id: "deepseek", provider: "deepseek", base_url: "https://api.deepseek.com",
  model: "deepseek-v4-flash", revision: "r1", configured: true,
};
const unconfigured = {...deepseek, model:"needs-key", configured:false};
const minimax: LlmConnection = {
  connection_id: "minimax", provider: "minimax", base_url: "https://api.minimax.io",
  model: "MiniMax-M3", revision: "r2", configured: null,
};

beforeEach(() => {
  localStorage.clear();
  mocks.member = "member-a";
  mocks.list.mockReset().mockResolvedValue({items: [unconfigured, minimax]});
  mocks.read.mockReset();
});

afterEach(() => { localStorage.clear(); });

it("reads the catalog only on request, preserves a choice across a failed read, and requires an explicit default", async () => {
  function View() {
    const model = useTaskLlmConnection(task, true, async () => task);
    return <TaskLlmConnectionPicker model={model} disabled={false} allowOverride />;
  }
  render(<View/>);
  const trigger = await screen.findByRole("button",{name:"本轮模型：默认连接"});
  expect(mocks.list).not.toHaveBeenCalled();
  fireEvent.click(trigger);
  expect(await screen.findByRole("button",{name:/DeepSeek.*连接未配置/})).toBeDisabled();
  const needsCheck=screen.getByRole("button",{name:/MiniMax.*发送时核对/});
  expect(needsCheck).toBeEnabled();
  fireEvent.click(needsCheck);
  const selected = screen.getByRole("button",{name:"本轮模型：MiniMax-M3"});
  mocks.list.mockRejectedValueOnce(new Error("offline"));
  fireEvent.click(selected);
  expect(await screen.findByRole("button",{name:"重新读取连接"})).toBeVisible();
  expect(screen.getByRole("button",{name:/MiniMax.*发送时核对/})).toBeDisabled();
  expect(selected).toBeVisible();
  fireEvent.click(screen.getByRole("button",{name:"默认连接"}));
  expect(screen.getByRole("button",{name:"本轮模型：默认连接"})).toBeVisible();
});

it("cold-reads the original UUID and exact connection, retaining the guard on 404 or a different revision", async () => {
  const refresh = vi.fn(async (): Promise<AssistantConversation> => ({...task,turns:[{
    id:"turn-a", status:"completed", sequence:1, user_message:"原输入", assistant_text:"已完成",
    result:null, events:[], created_at:"", updated_at:"",
  }]}));
  const first = renderHook(() => useTaskLlmConnection(task,true,refresh));
  await waitFor(() => expect(first.result.current.scope).toBeTruthy());
  act(() => first.result.current.toggle());
  await waitFor(() => expect(first.result.current.catalog?.status).toBe("ready"));
  act(() => first.result.current.pick(minimax));
  const attempt = first.result.current.attempt()!;
  expect(attempt.connection).toEqual({connection_id:"minimax",revision:"r2",model:"MiniMax-M3"});
  act(() => expect(attempt.dispatch("uuid-original",4)).toBe(true));
  first.unmount();

  const recovered = renderHook(() => useTaskLlmConnection(task,true,refresh));
  await waitFor(() => expect(recovered.result.current.original?.requestId).toBe("uuid-original"));
  expect(recovered.result.current.attempt()).toBeUndefined();
  mocks.read.mockRejectedValueOnce(new CreationPlanApiError(404,null,"missing"));
  await act(() => recovered.result.current.queryOriginal());
  expect(recovered.result.current.readback).toBe("missing");
  const receipt = {conversation_id:task.id, client_request_id:"uuid-original", expected_draft_version:4,
    request_context:{kind:"task",task_id:task.scope_id,llm_connection:attempt.connection},outcome:"consumed",turn_id:"turn-a"};
  mocks.read.mockResolvedValueOnce({...receipt,request_context:{...receipt.request_context,
    llm_connection:{...attempt.connection,revision:"newer"}}}).mockResolvedValueOnce(receipt);
  await act(() => recovered.result.current.queryOriginal());
  expect(recovered.result.current.original?.requestId).toBe("uuid-original");
  expect(refresh).not.toHaveBeenCalled();
  await act(() => recovered.result.current.queryOriginal());
  expect(refresh).toHaveBeenCalledTimes(1);
  expect(recovered.result.current.original).toBeNull();
  expect(recovered.result.current.selected).toBeNull();
  expect(mocks.read.mock.calls.map(([conversationId, requestId])=>[conversationId,requestId]))
    .toEqual(Array(3).fill([task.id,"uuid-original"]));
});

it("discards an old member's late directory response and never reuses their choice", async () => {
  let resolve!: (value: {items:LlmConnection[]}) => void;
  mocks.list.mockReturnValueOnce(new Promise(done => {resolve=done;}));
  const {result} = renderHook(() => useTaskLlmConnection(task,true,async () => task));
  await waitFor(() => expect(result.current.scope).toContain("member-a"));
  act(() => result.current.toggle());
  const signal: AbortSignal = mocks.list.mock.calls[0][0];
  await act(async () => {
    mocks.member = "member-b";
    mocks.change?.();
    resolve({items:[deepseek]});
  });
  expect(signal.aborted).toBe(true);
  expect(result.current.scope).toContain("member-b");
  expect(result.current.catalog).toBeNull();
  expect(result.current.selected).toBeNull();
  expect(result.current.attempt()).toBeUndefined();
});
