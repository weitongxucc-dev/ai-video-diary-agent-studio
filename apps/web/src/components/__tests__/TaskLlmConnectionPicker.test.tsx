import { useLayoutEffect } from "react";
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
  mocks.list.mockReset().mockResolvedValue({items: [unconfigured, {...minimax, configured:true}]});
  mocks.read.mockReset();
});

afterEach(() => { localStorage.clear(); });

it("keeps a first click made as soon as a newly identified member sees the picker", async () => {
  function View() {
    const model = useTaskLlmConnection(task, true, async () => task);
    useLayoutEffect(() => {
      if (model.scope) screen.getByRole("button", { name: "本轮模型：默认连接" }).click();
    }, [model.scope]);
    return <TaskLlmConnectionPicker model={model} disabled={false} allowOverride />;
  }
  render(<View/>);
  expect(await screen.findByRole("button", {name:"MiniMax"})).toBeEnabled();
  expect(screen.getByRole("button", {name:"本轮模型：默认连接"})).toHaveAttribute("aria-expanded", "true");
});

it("reads the catalog only on request, preserves a choice across a failed read, and requires an explicit default", async () => {
  function View() {
    const model = useTaskLlmConnection(task, true, async () => task);
    return <TaskLlmConnectionPicker model={model} disabled={false} allowOverride />;
  }
  render(<View/>);
  const trigger = await screen.findByRole("button",{name:"本轮模型：默认连接"});
  expect(mocks.list).not.toHaveBeenCalled();
  fireEvent.click(trigger);
  const available = await screen.findByRole("button",{name:"MiniMax"});
  expect(screen.queryByRole("button",{name:/DeepSeek/})).toBeNull();
  expect(screen.getByRole("link",{name:/Kimi.*待配置/})).toHaveAttribute("href", "/settings?section=model");
  expect(available).toBeEnabled();
  fireEvent.click(available);
  const selected = screen.getByRole("button",{name:"本轮模型：MiniMax"});
  mocks.list.mockRejectedValueOnce(new Error("offline"));
  fireEvent.click(selected);
  expect(selected).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(selected);
  expect(await screen.findByRole("button",{name:"重新读取连接"})).toBeVisible();
  expect(screen.getByRole("button",{name:"MiniMax"})).toBeDisabled();
  expect(selected).toBeVisible();
  expect(screen.queryByRole("combobox",{name:"本轮思考强度"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button",{name:/^默认连接/}));
  expect(screen.getByRole("button",{name:"本轮模型：默认连接"})).toBeVisible();
});

it("shows only advertised supported levels and clears the strength when switching connections", async () => {
  const first = {...minimax, configured:true, thinking_levels: ["high", "off", "future-level", "off"]};
  const second = {...deepseek, thinking_levels: ["medium"]};
  mocks.list.mockResolvedValue({items: [first, second]});
  function View() {
    const model = useTaskLlmConnection(task,true,async () => task);
    return <>
      <TaskLlmConnectionPicker model={model} disabled={false} allowOverride />
      <output aria-label="待发送连接">{JSON.stringify(model.attempt()?.connection)}</output>
    </>;
  }
  render(<View/>);
  fireEvent.click(await screen.findByRole("button",{name:"本轮模型：默认连接"}));
  expect(screen.queryByRole("combobox",{name:"本轮思考强度"})).not.toBeInTheDocument();
  fireEvent.click(await screen.findByRole("button",{name:"MiniMax"}));
  const chosen = () => JSON.parse(screen.getByLabelText("待发送连接").textContent!);
  const strengths = screen.getByRole("combobox",{name:"本轮思考强度"});
  expect(Array.from((strengths as HTMLSelectElement).options, option => [option.value, option.label]))
    .toEqual([["","不指定"],["off","关闭"],["high","高"]]);
  expect(strengths).toHaveValue("");
  expect(chosen()).not.toHaveProperty("thinking_level");
  fireEvent.change(strengths,{target:{value:"off"}});
  expect(chosen()).toMatchObject({connection_id:"minimax", revision:"r2", thinking_level:"off"});
  fireEvent.change(strengths,{target:{value:""}});
  expect(chosen()).not.toHaveProperty("thinking_level");
  fireEvent.change(strengths,{target:{value:"high"}});
  expect(screen.getByRole("button",{name:"本轮模型：MiniMax，思考高"})).toHaveAttribute("aria-expanded", "true");
  expect(screen.getByRole("dialog")).not.toHaveTextContent(/MiniMax-M3|deepseek-v4-flash/);
  fireEvent.click(screen.getByRole("button",{name:"DeepSeek"}));
  expect(screen.getByRole("combobox",{name:"本轮思考强度"})).toHaveValue("");
  expect(screen.getByRole("option",{name:"中"})).toBeVisible();
  expect(chosen()).toEqual({connection_id:"deepseek", revision:"r1", model:"deepseek-v4-flash"});
  expect(mocks.read).not.toHaveBeenCalled();
});

it("keeps the old binding through a revision change until the user reselects", async () => {
  const previous = {...minimax, thinking_levels: ["xhigh"]};
  const current = {...minimax, revision:"r3", thinking_levels: ["max"]};
  mocks.list.mockResolvedValueOnce({items:[previous]}).mockResolvedValueOnce({items:[current]});
  const {result} = renderHook(() => useTaskLlmConnection(task,true,async () => task));
  await waitFor(() => expect(result.current.scope).toBeTruthy());
  act(() => result.current.toggle());
  await waitFor(() => expect(result.current.catalog?.status).toBe("ready"));
  act(() => result.current.pick(previous));
  act(() => result.current.pickThinkingLevel("xhigh"));
  const original = result.current.attempt()?.connection;
  expect(original).toMatchObject({revision:"r2",thinking_level:"xhigh"});
  act(() => result.current.toggle());
  await waitFor(() => expect(result.current.catalog?.items[0]?.revision).toBe("r3"));
  expect(result.current.selected).toEqual(original);
  expect(result.current.attempt()).toBeUndefined();
  act(() => result.current.pick(current));
  expect(result.current.thinkingLevels).toEqual(["max"]);
  expect(result.current.attempt()?.connection).toEqual({connection_id:"minimax",revision:"r3",model:"MiniMax-M3"});
});

it("cold-reads the original UUID and exact connection, retaining the guard on 404 or a different revision", async () => {
  const refresh = vi.fn(async (): Promise<AssistantConversation> => ({...task,turns:[{
    id:"turn-a", status:"completed", sequence:1, user_message:"原输入", assistant_text:"已完成",
    result:null, events:[], created_at:"", updated_at:"",
  }]}));
  const withStrength = {...minimax, thinking_levels:["minimal", "medium"]};
  mocks.list.mockResolvedValueOnce({items:[withStrength]});
  const first = renderHook(() => useTaskLlmConnection(task,true,refresh));
  await waitFor(() => expect(first.result.current.scope).toBeTruthy());
  act(() => first.result.current.toggle());
  await waitFor(() => expect(first.result.current.catalog?.status).toBe("ready"));
  act(() => first.result.current.pick(withStrength));
  act(() => first.result.current.pickThinkingLevel("minimal"));
  const attempt = first.result.current.attempt()!;
  expect(attempt.connection).toEqual({connection_id:"minimax",revision:"r2",model:"MiniMax-M3",thinking_level:"minimal"});
  act(() => expect(attempt.dispatch("uuid-original",4)).toBe(true));
  first.unmount();

  const recovered = renderHook(() => useTaskLlmConnection(task,true,refresh));
  await waitFor(() => expect(recovered.result.current.original?.requestId).toBe("uuid-original"));
  expect(recovered.result.current.original?.connection).toEqual(attempt.connection);
  expect(recovered.result.current.attempt()).toBeUndefined();
  mocks.read.mockRejectedValueOnce(new CreationPlanApiError(404,null,"missing"));
  await act(() => recovered.result.current.queryOriginal());
  expect(recovered.result.current.readback).toBe("missing");
  const receipt = {conversation_id:task.id, client_request_id:"uuid-original", expected_draft_version:4,
    request_context:{kind:"task",task_id:task.scope_id,llm_connection:attempt.connection},outcome:"consumed",turn_id:"turn-a"};
  mocks.read.mockResolvedValueOnce({...receipt,request_context:{...receipt.request_context,
    llm_connection:{...attempt.connection,revision:"newer"}}})
    .mockResolvedValueOnce({...receipt,request_context:{...receipt.request_context,
      llm_connection:{...attempt.connection,thinking_level:"medium"}}})
    .mockResolvedValueOnce(receipt);
  await act(() => recovered.result.current.queryOriginal());
  expect(recovered.result.current.original?.requestId).toBe("uuid-original");
  expect(refresh).not.toHaveBeenCalled();
  await act(() => recovered.result.current.queryOriginal());
  expect(recovered.result.current.original?.connection.thinking_level).toBe("minimal");
  expect(refresh).not.toHaveBeenCalled();
  await act(() => recovered.result.current.queryOriginal());
  expect(refresh).toHaveBeenCalledTimes(1);
  expect(recovered.result.current.original).toBeNull();
  expect(recovered.result.current.selected).toBeNull();
  expect(mocks.read.mock.calls.map(([conversationId, requestId])=>[conversationId,requestId]))
    .toEqual(Array(4).fill([task.id,"uuid-original"]));
});

it("clears only the original model lock when saved history proves its request ended", async () => {
  const connection = { connection_id: "deepseek", model: "deepseek-v4-flash", revision: "r1" };
  const key = 'ai-video-diary.task-llm-request.v1:["workspace-a","task-a","conversation-a"]';
  localStorage.setItem(key, JSON.stringify({member: "member-a", requestId: "original", draftVersion: 3, connection}));
  mocks.read.mockResolvedValue({conversation_id: task.id, client_request_id: "original", expected_draft_version: 3,
    request_context: {kind: "task", task_id: task.scope_id, llm_connection: connection}, outcome: "consumed", turn_id: "original-turn"});
  const failed = {id: "other-turn", status: "failed" as const, sequence: 1, user_message: "原要求", assistant_text: "",
    result: null, events: [], created_at: "", updated_at: ""};
  const refresh = vi.fn(async () => task);
  const hook = renderHook(({saved}) => useTaskLlmConnection(saved, true, refresh, "member-a"),
    {initialProps: {saved: {...task, turns: [failed]}}});
  await waitFor(() => expect(mocks.read).toHaveBeenCalledWith(task.id, "original", expect.any(AbortSignal)));
  expect(hook.result.current.original?.requestId).toBe("original");
  hook.rerender({saved: {...task, turns: [failed, {...failed, id: "original-turn", sequence: 2}]}});
  await waitFor(() => expect(hook.result.current.original).toBeNull());
  expect(localStorage.getItem(key)).toBeNull();
  expect(refresh).not.toHaveBeenCalled();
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
