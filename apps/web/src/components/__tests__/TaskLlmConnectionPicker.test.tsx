import { useLayoutEffect, useState } from "react";
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { TaskLlmConnectionPicker } from "../TaskLlmConnectionPicker";
import { DialogPreferencesPanel } from "../DialogPreferencesPanel";
import { Button } from "../ui/button";
import { taskLlmRefusal, taskLlmRejectedBeforeTurn, useTaskLlmConnection } from "../useTaskLlmConnection";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import type { AssistantConversation, TaskLlmConnectionBinding } from "@/lib/types/assistant";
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

const defaultLlm = {
  connection_id: "default" as const, provider: "deepseek", model: "deepseek-v4-flash",
  revision: "a".repeat(64), configured: true, thinking_level: "medium" as const,
  thinking_levels: ["off", "medium", "high"] as const,
};

it("reserves and recovers the shown default even without a supported thinking level", () => {
  const capability = {...defaultLlm, thinking_levels: []};
  const {result, rerender, unmount} = renderHook(({llm}) => useTaskLlmConnection(
    task, true, async () => task, "member-a", llm, true,
  ), {initialProps: {llm: capability}});
  const expected = {connection_id: "default", provider: capability.provider, model: capability.model,
    revision: capability.revision};
  expect(result.current.selected).toEqual(expected);
  const attempt = result.current.attempt()!;
  rerender({llm: {...capability, revision: "b".repeat(64)}});
  expect(attempt.dispatch("stale-default", 4)).toBe(false);
  rerender({llm: capability});
  act(() => expect(result.current.attempt()!.dispatch("original-default", 4)).toBe(true));
  unmount();
  const restored = renderHook(() => useTaskLlmConnection(task, true, async () => task, "member-a",
    {...capability, revision: "b".repeat(64)}, true));
  expect(restored.result.current.original?.connection).toEqual(expected);
  expect(restored.result.current.attempt()).toBeUndefined();
});

it("allows a manual retry after a device refusal only on the same shown default", () => {
  const {result, rerender} = renderHook(({revision}) => useTaskLlmConnection(
    task, true, async () => task, "member-a", {...defaultLlm, revision, thinking_levels: []}, true,
  ), {initialProps: {revision: defaultLlm.revision}});
  const attempt = result.current.attempt()!;
  act(() => expect(attempt.dispatch("refused-default", 4)).toBe(true));
  act(() => attempt.settle("device-unavailable"));
  expect(result.current.attempt()?.connection).toEqual(attempt.connection);
  rerender({revision: "b".repeat(64)});
  expect(result.current.selectionBlocked).toBe(true);
  expect(result.current.requiresSelectionConfirmation).toBe(true);
  expect(result.current.attempt()).toBeUndefined();
  act(() => result.current.pick());
  expect(result.current.attempt()?.connection.revision).toBe("b".repeat(64));
});

it("does not reserve a task model for an independent material send", () => {
  const llm = {...defaultLlm, thinking_levels: []};
  const {result, rerender} = renderHook(({allow}) => useTaskLlmConnection(task, true, async () => task, "member-a", llm, allow),
    {initialProps: {allow: true}});
  expect(result.current.attempt()?.connection).toMatchObject({connection_id: "default", revision: llm.revision});
  rerender({allow: false});
  expect(result.current.canChooseModels).toBe(false);
  expect(result.current.attempt()).toBeUndefined();
  expect(result.current.selectionBlocked).toBe(false);
});

it("reserves the exact default effort even before the optional catalog opens", () => {
  const capability = {...defaultLlm, thinking_levels: [...defaultLlm.thinking_levels]};
  const {result, rerender} = renderHook(({revision}) => useTaskLlmConnection(
    task, true, async () => task, "member-a", {...capability, revision}, true,
  ), {initialProps: {revision: capability.revision}});
  expect(result.current.thinkingLevels).toEqual(["off", "medium", "high"]);
  act(() => result.current.pickThinkingLevel("high"));
  const attempt = result.current.attempt()!;
  expect(attempt.connection).toEqual({connection_id: "default", provider: "deepseek", model: "deepseek-v4-flash",
    revision: capability.revision, thinking_level: "high"});
  act(() => expect(attempt.dispatch("uuid-default", 4)).toBe(true));
  rerender({revision: "b".repeat(64)});
  expect(result.current.original?.connection).toEqual(attempt.connection);
  expect(result.current.attempt()).toBeUndefined();
  expect(mocks.list).not.toHaveBeenCalled();
});

it("uses saved personal choices only for the intended member, workspace and permitted task", async () => {
  const {result, rerender} = renderHook(({conversation, member, allow}) => useTaskLlmConnection(
    conversation, true, async () => conversation, member, null, allow,
  ), {initialProps: {conversation: task, member: "member-a", allow: true}});
  act(() => result.current.load());
  await waitFor(() => expect(result.current.options.some(item => item.model === minimax.model)).toBe(true));
  const option = result.current.options.find(item => item.model === minimax.model)!;
  act(() => expect(result.current.savePreferences({...result.current.preferences, defaultModel: option.key,
    sendKey: "mod-enter"})).toBe(true));
  expect(result.current.selected?.model).toBe(minimax.model);
  rerender({conversation: task, member: "member-a", allow: false});
  expect(result.current.selected).toBeNull();
  expect(result.current.selectionBlocked).toBe(false);
  rerender({conversation: task, member: "member-b", allow: true});
  expect(result.current.preferences.sendKey).toBe("enter");
  expect(result.current.selected).toBeNull();
  rerender({conversation: {...task, workspace_id: "workspace-b"}, member: "member-a", allow: true});
  expect(result.current.preferences.sendKey).toBe("enter");
  expect(result.current.selectionBlocked).toBe(false);
  rerender({conversation: task, member: "member-a", allow: true});
  expect(result.current.preferences.sendKey).toBe("mod-enter");
  expect(result.current.preferences.defaultModel).toBe(option.key);
});

it("requires a deliberate choice after unreadable preferences only where model overrides are permitted", () => {
  const key = 'ai-video-diary.dialog-preferences.v1:["workspace-a","member-a"]';
  localStorage.setItem(key, "unreadable");
  const {result, rerender} = renderHook(({allow}) => useTaskLlmConnection(task, true, async () => task, "member-a", null, allow),
    {initialProps: {allow:true}});
  expect(result.current.preferenceError).toBe("read");
  expect(result.current.selectionBlocked).toBe(true);
  expect(localStorage.getItem(key)).toBe("unreadable");
  rerender({allow:false});
  expect(result.current.selectionBlocked).toBe(false);
  rerender({allow:true});
  act(() => result.current.pick());
  expect(result.current.selectionBlocked).toBe(false);
  expect(result.current.selected).toBeNull();
});

it("does not auto-send a saved model whose connection has not been confirmed", async () => {
  const {result} = renderHook(() => useTaskLlmConnection(task, true, async () => task, "member-a", null, true));
  act(() => result.current.load());
  await waitFor(() => expect(result.current.catalog?.status).toBe("ready"));
  const key = result.current.options[0].key;
  act(() => expect(result.current.savePreferences({...result.current.preferences, defaultModel: key})).toBe(true));
  mocks.list.mockResolvedValue({items: [minimax]});
  act(() => result.current.load());
  await waitFor(() => expect(result.current.options[0]?.configured).toBeNull());
  expect(result.current.selected).toBeNull();
  expect(result.current.selectionBlocked).toBe(true);
  expect(result.current.attempt()).toBeUndefined();
  act(() => result.current.pick(result.current.options[0]));
  expect(result.current.attempt()?.connection.model).toBe(minimax.model);
});

it("keeps the temporary model across settings changes and only resets it after acceptance", async () => {
  mocks.list.mockResolvedValue({items: [{...minimax, configured:true}, deepseek]});
  const {result} = renderHook(() => useTaskLlmConnection(task, true, async () => task, "member-a", null, true));
  act(() => result.current.load());
  await waitFor(() => expect(result.current.catalog?.status).toBe("ready"));
  const [temporary, saved] = result.current.options;
  act(() => result.current.pick(temporary));
  const rejected = result.current.attempt()!;
  act(() => expect(rejected.dispatch("rejected", 4)).toBe(true));
  act(() => expect(result.current.savePreferences({...result.current.preferences, defaultModel: saved.key})).toBe(true));
  expect(result.current.original?.connection.model).toBe(temporary.model);
  act(() => rejected.settle("model-not-used"));
  expect(result.current.selected?.model).toBe(temporary.model);
  const accepted = result.current.attempt()!;
  act(() => expect(accepted.dispatch("accepted", 4)).toBe(true));
  act(() => accepted.settle("accepted"));
  expect(result.current.selected?.model).toBe(saved.model);
  act(() => result.current.pick());
  const acknowledge = result.current.captureImplicitSelection()!;
  expect(result.current.selected).toBeNull();
  act(acknowledge);
  expect(result.current.selected?.model).toBe(saved.model);
});

it("lets the user dispatch a fresh request with the same binding after device access could not be checked", async () => {
  mocks.list.mockResolvedValue({items: [{...minimax, configured: true, thinking_levels: ["off", "high"]}]});
  const {result} = renderHook(() => useTaskLlmConnection(task, true, async () => task, "member-a"));
  act(() => result.current.load());
  await waitFor(() => expect(result.current.catalog?.status).toBe("ready"));
  act(() => result.current.pick(result.current.options[0]));
  act(() => result.current.pickThinkingLevel("high"));
  const first = result.current.attempt()!;
  expect(first.connection).toEqual({connection_id: "minimax", revision: "r2", model: "MiniMax-M3", thinking_level: "high"});
  act(() => expect(first.dispatch("first-device-check", 4)).toBe(true));
  const error = new CreationPlanApiError(503, "llm_device_access_unavailable", "", null, null, null, "not_submitted");
  expect(taskLlmRejectedBeforeTurn(error, false)).toBe(true);
  const refusal = taskLlmRefusal(error, false);
  expect(refusal).toBe("device-unavailable");
  act(() => first.settle(refusal!));

  expect(result.current.deviceUnavailable).toBe(true);
  expect(result.current.original).toBeNull();
  expect(result.current.ready).toBe(true);
  expect(result.current.selectionBlocked).toBe(false);
  expect(result.current.selected).toEqual(first.connection);
  expect(mocks.read).not.toHaveBeenCalled();
  expect(mocks.list).toHaveBeenCalledTimes(1);

  const retry = result.current.attempt()!;
  expect(result.current.original).toBeNull();
  expect(retry.connection).toEqual(first.connection);
  act(() => expect(retry.dispatch("second-device-check", 5)).toBe(true));
  expect(result.current.original).toMatchObject({requestId: "second-device-check", draftVersion: 5, connection: first.connection});
  expect(result.current.deviceUnavailable).toBe(false);
  expect(result.current.attempt()).toBeUndefined();
  act(() => first.settle("device-unavailable"));
  expect(result.current.original?.requestId).toBe("second-device-check");
});

it.each([
  {code: "llm_connection_unavailable", effect: "not_submitted", started: false},
  {code: "llm_device_access_unavailable", effect: "unknown", started: false},
  {code: "llm_device_access_unavailable", effect: "not_submitted", started: true},
] as const)("blocks a new attempt for $code with $effect and started=$started", async ({code, effect, started}) => {
  const {result} = renderHook(() => useTaskLlmConnection(task, true, async () => task, "member-a"));
  act(() => result.current.load());
  await waitFor(() => expect(result.current.catalog?.status).toBe("ready"));
  act(() => result.current.pick(result.current.options[0]));
  const first = result.current.attempt()!;
  act(() => expect(first.dispatch("original", 4)).toBe(true));
  const error = new CreationPlanApiError(503, code, "", null, null, null, effect);
  const refusal = taskLlmRefusal(error, started);
  if (taskLlmRejectedBeforeTurn(error, started)) {
    expect(refusal).toBe("connection-unavailable");
    act(() => first.settle(refusal!));
    expect(result.current.original).toBeNull();
    expect(result.current.selectionBlocked).toBe(true);
  } else {
    expect(refusal).toBeNull();
    expect(result.current.original?.requestId).toBe("original");
  }
  expect(result.current.deviceUnavailable).toBe(false);
  expect(result.current.attempt()).toBeUndefined();
});

it("cancels preference edits, preserves them after failed storage, and restores hidden controls", async () => {
  function View() {
    const [open, setOpen] = useState(false);
    const model = useTaskLlmConnection(task, true, async () => task, "member-a", null, true);
    return <>
      <Button type="button" onClick={() => setOpen(true)}>打开对话偏好</Button>
      <TaskLlmConnectionPicker model={model} disabled={false} allowOverride />
      {open ? <DialogPreferencesPanel model={model} onClose={() => setOpen(false)}/> : null}
    </>;
  }
  const view = render(<View/>);
  const open = () => fireEvent.click(screen.getByRole("button", {name:"打开对话偏好"}));
  open();
  expect(await screen.findByRole("checkbox", {name:/MiniMax-M3/})).toBeEnabled();
  fireEvent.click(screen.getByRole("checkbox", {name:"显示模型名称"}));
  fireEvent.click(screen.getByRole("button", {name:"取消"}));
  expect(screen.getByRole("button", {name:"本轮模型：默认连接"})).toBeVisible();
  open();
  fireEvent.click(screen.getByRole("checkbox", {name:"显示模型名称"}));
  fireEvent.click(screen.getByRole("checkbox", {name:"显示思考强度"}));
  const write = vi.spyOn(Storage.prototype, "setItem").mockImplementationOnce(() => { throw new DOMException("storage full", "QuotaExceededError"); });
  try {
    fireEvent.click(screen.getByRole("button", {name:"保存"}));
    expect(screen.getByRole("alert")).toHaveTextContent("偏好未能保存");
    expect(screen.getByRole("checkbox", {name:"显示模型名称"})).not.toBeChecked();
    expect(screen.getByRole("button", {name:"本轮模型：默认连接"})).toBeVisible();
  } finally { write.mockRestore(); }
  fireEvent.click(screen.getByRole("button", {name:"保存"}));
  expect(screen.queryByRole("button", {name:"本轮模型：默认连接"})).toBeNull();
  view.unmount();
  render(<View/>);
  expect(screen.queryByRole("button", {name:"本轮模型：默认连接"})).toBeNull();
  open();
  const region = screen.getByRole("region", {name:"对话偏好"});
  expect(within(region).getByRole("checkbox", {name:"显示模型名称"})).not.toBeChecked();
  expect(within(region).getByRole("checkbox", {name:"显示思考强度"})).not.toBeChecked();
  fireEvent.click(within(region).getByRole("button", {name:"恢复默认"}));
  fireEvent.click(within(region).getByRole("button", {name:"保存"}));
  expect(screen.getByRole("button", {name:"本轮模型：默认连接"})).toBeVisible();
});

it("keeps a first click made as soon as a newly identified member sees the picker", async () => {
  function View() {
    const model = useTaskLlmConnection(task, true, async () => task);
    useLayoutEffect(() => {
      if (model.scope) screen.getByRole("button", { name: "本轮模型：默认连接" }).click();
    }, [model.scope]);
    return <TaskLlmConnectionPicker model={model} disabled={false} allowOverride />;
  }
  render(<View/>);
  expect(await screen.findByRole("button", {name:/^MiniMax-M3/})).toBeEnabled();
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
  const available = await screen.findByRole("button",{name:/^MiniMax-M3/});
  expect(screen.queryByRole("button",{name:/DeepSeek/})).toBeNull();
  expect(screen.getAllByRole("link")).toHaveLength(1);
  expect(screen.getByRole("link",{name:"管理模型连接"})).toHaveAttribute("href", "/settings?section=model");
  expect(screen.queryByText(/K3.1 Pro|Qwen4-Max|GLM-5.4|Astra|Carbon|待配置/)).not.toBeInTheDocument();
  expect(available).toBeEnabled();
  fireEvent.click(available);
  const selected = screen.getByRole("button",{name:"本轮模型：MiniMax-M3"});
  expect(selected).toHaveAttribute("aria-expanded", "false");
  mocks.list.mockRejectedValueOnce(new Error("offline"));
  fireEvent.click(selected);
  expect(await screen.findByRole("button",{name:"重新读取连接"})).toBeVisible();
  expect(screen.getByRole("button",{name:/^MiniMax-M3/})).toBeDisabled();
  expect(selected).toBeVisible();
  expect(screen.queryByRole("combobox",{name:"本轮思考强度"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button",{name:/^默认连接/}));
  expect(screen.getByRole("button",{name:"本轮模型：默认连接"})).toBeVisible();
});

it("shows workspace model and strength independently and only for the current model", async () => {
  const capability = {...defaultLlm, thinking_levels: [...defaultLlm.thinking_levels]};
  function View() {
    const model = useTaskLlmConnection(task, true, async () => task, undefined, capability);
    return <TaskLlmConnectionPicker model={model} disabled={false} allowOverride defaultLlm={capability}/>;
  }
  render(<View/>);
  const trigger = await screen.findByRole("button", {name: "本轮模型：deepseek-v4-flash"});
  expect(screen.getByRole("button", {name:"本轮思考强度：中"})).toBeVisible();
  fireEvent.click(trigger);
  fireEvent.click(await screen.findByRole("button", {name: /^MiniMax-M3/}));
  expect(trigger).toHaveAccessibleName("本轮模型：MiniMax-M3");
  expect(screen.queryByRole("button", {name:/本轮思考强度/})).not.toBeInTheDocument();
  fireEvent.click(trigger);
  fireEvent.click(screen.getByRole("button", {name: /deepseek-v4-flash.*工作区默认/}));
  expect(trigger).toHaveAccessibleName("本轮模型：deepseek-v4-flash");
  expect(screen.getByRole("button", {name:"本轮思考强度：中"})).toBeVisible();
});

it("lists same-provider models separately and only uses the exact model’s advertised strength", async () => {
  const first = {...minimax, configured:true, thinking_levels: ["low"], models: [
    {id: minimax.model, name: "M3", thinking_levels: ["high", "off", "off"]},
    {id: "MiniMax-M2", name: "M2", thinking_levels: ["medium"]},
  ]} satisfies LlmConnection;
  const second = {...deepseek, thinking_levels: ["low"]};
  mocks.list.mockResolvedValue({items: [first, second]});
  function View() {
    const model = useTaskLlmConnection(task,true,async () => task);
    return <>
      <TaskLlmConnectionPicker model={model} disabled={false} allowOverride />
      <output aria-label="待发送连接">{JSON.stringify(model.attempt()?.connection)}</output>
    </>;
  }
  render(<View/>);
  const trigger = await screen.findByRole("button",{name:"本轮模型：默认连接"});
  fireEvent.click(trigger);
  expect(await screen.findByRole("button",{name:"M3 MiniMax"})).toBeEnabled();
  expect(screen.getByRole("button",{name:"M2 MiniMax"})).toBeEnabled();
  expect(screen.queryByRole("combobox",{name:"本轮思考强度"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button",{name:"M3 MiniMax"}));
  const chosen = () => JSON.parse(screen.getByLabelText("待发送连接").textContent!);
  let effort = screen.getByRole("button",{name:"本轮思考强度：跟随模型"});
  fireEvent.click(effort);
  const strengths = screen.getByRole("combobox",{name:"本轮思考强度"});
  expect(Array.from((strengths as HTMLSelectElement).options, option => [option.value, option.label]))
    .toEqual([["","跟随模型"],["off","关闭"],["high","高"]]);
  expect(strengths).toHaveValue("");
  expect(chosen()).not.toHaveProperty("thinking_level");
  fireEvent.change(strengths,{target:{value:"off"}});
  expect(chosen()).toMatchObject({connection_id:"minimax", revision:"r2", thinking_level:"off"});
  fireEvent.change(strengths,{target:{value:""}});
  expect(chosen()).not.toHaveProperty("thinking_level");
  fireEvent.change(strengths,{target:{value:"high"}});
  expect(effort).toHaveAccessibleName("本轮思考强度：高");
  expect(trigger).toHaveAttribute("aria-expanded", "false");
  fireEvent.click(effort);
  fireEvent.click(trigger);
  fireEvent.click(await screen.findByRole("button",{name:"M2 MiniMax"}));
  effort = screen.getByRole("button",{name:"本轮思考强度：跟随模型"});
  fireEvent.click(effort);
  expect(screen.getByRole("combobox",{name:"本轮思考强度"})).toHaveValue("");
  expect(screen.getByRole("option",{name:"中"})).toBeInTheDocument();
  expect(chosen()).toEqual({connection_id:"minimax",revision:"r2",model:"MiniMax-M2"});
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
  expect(result.current.intendedModel).toMatchObject({model:original?.model, revision:original?.revision});
  expect(result.current.effort).toBe(original?.thinking_level);
  expect(result.current.selected).toBeNull();
  expect(result.current.selectionBlocked).toBe(true);
  expect(result.current.attempt()).toBeUndefined();
  act(() => result.current.pick(current));
  expect(result.current.thinkingLevels).toEqual(["max"]);
  expect(result.current.attempt()?.connection).toEqual({connection_id:"minimax",revision:"r3",model:"MiniMax-M3"});
});

it.each(["extra", "default", "default without a level"] as const)("cold-reads the exact %s binding before clearing the original request", async kind => {
  const refresh = vi.fn(async (): Promise<AssistantConversation> => ({...task,turns:[{
    id:"turn-a", status:"completed", sequence:1, user_message:"原输入", assistant_text:"已完成",
    result:null, events:[], created_at:"", updated_at:"",
  }]}));
  const key = 'ai-video-diary.task-llm-request.v1:["workspace-a","task-a","conversation-a"]';
  const connection: TaskLlmConnectionBinding = kind === "extra"
    ? {connection_id:"minimax", revision:"r2", model:"MiniMax-M3", thinking_level:"minimal"}
    : {connection_id:"default", provider:"anthropic", revision:"a".repeat(64), model:"claude-sonnet-4-6",
      ...(kind === "default" ? {thinking_level:"low" as const} : {})};
  if (kind !== "extra") {
    const record = {member:"member-a", requestId:"uuid-original", draftVersion:4, connection};
    for (const fields of [{provider:undefined}, {model:undefined}, {revision:undefined}, {thinking_level:"broken"}]) {
      const incomplete = JSON.stringify({...record, connection:{...connection, ...fields}});
      localStorage.setItem(key, incomplete);
      const invalid = renderHook(() => useTaskLlmConnection(task,true,refresh,"member-a"));
      expect(invalid.result.current.original).toBeNull();
      expect(invalid.result.current.blocked).toBe(true);
      expect(localStorage.getItem(key)).toBe(incomplete);
      invalid.unmount();
    }
    localStorage.setItem(key, JSON.stringify(record));
  } else {
    const withStrength = {...minimax, thinking_levels:["minimal", "medium"]};
    mocks.list.mockResolvedValueOnce({items:[withStrength]});
    const first = renderHook(() => useTaskLlmConnection(task,true,refresh));
    await waitFor(() => expect(first.result.current.scope).toBeTruthy());
    act(() => first.result.current.toggle());
    await waitFor(() => expect(first.result.current.catalog?.status).toBe("ready"));
    act(() => first.result.current.pick(withStrength));
    act(() => first.result.current.pickThinkingLevel("minimal"));
    const attempt = first.result.current.attempt()!;
    expect(attempt.connection).toStrictEqual(connection);
    act(() => expect(attempt.dispatch("uuid-original",4)).toBe(true));
    first.unmount();
  }
  const originalRecord = localStorage.getItem(key);

  const recovered = renderHook(() => useTaskLlmConnection(task,true,refresh));
  await waitFor(() => expect(recovered.result.current.original?.requestId).toBe("uuid-original"));
  expect(recovered.result.current.original?.connection).toStrictEqual(connection);
  expect(recovered.result.current.attempt()).toBeUndefined();
  mocks.read.mockRejectedValueOnce(new CreationPlanApiError(404,null,"missing"));
  await act(() => recovered.result.current.queryOriginal());
  expect(recovered.result.current.readback).toBe("missing");
  const receipt = {conversation_id:task.id, client_request_id:"uuid-original", expected_draft_version:4,
    request_context:{kind:"task",task_id:task.scope_id,llm_connection:connection},outcome:"consumed",turn_id:"turn-a"};
  for (const other of [
    {...connection, revision:"newer"},
    {...connection, thinking_level:"medium"},
    {...connection, provider:"openrouter"},
  ]) {
    mocks.read.mockResolvedValueOnce({...receipt, request_context:{...receipt.request_context, llm_connection:other}});
    await act(() => recovered.result.current.queryOriginal());
    expect(recovered.result.current.readback).toBe("unavailable");
    expect(recovered.result.current.original?.connection).toStrictEqual(connection);
    expect(localStorage.getItem(key)).toBe(originalRecord);
    expect(refresh).not.toHaveBeenCalled();
  }
  mocks.read.mockResolvedValueOnce(receipt);
  await act(() => recovered.result.current.queryOriginal());
  expect(refresh).toHaveBeenCalledTimes(1);
  expect(recovered.result.current.original).toBeNull();
  expect(recovered.result.current.selected).toBeNull();
  expect(localStorage.getItem(key)).toBeNull();
  expect(mocks.read.mock.calls.map(([conversationId, requestId])=>[conversationId,requestId]))
    .toEqual(Array(5).fill([task.id,"uuid-original"]));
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

it("applies a member's general preferences in home dialogue without applying their model choice", async () => {
  const home = {...task, scope_kind: "home" as const, scope_id: "home"};
  const {result, rerender} = renderHook(({inTask, member}) => useTaskLlmConnection(
    inTask ? task : home, inTask, async () => null, member,
  ), {initialProps: {inTask: true, member: "member-a"}});
  act(() => result.current.load());
  await waitFor(() => expect(result.current.options).toHaveLength(1));
  act(() => expect(result.current.savePreferences({...result.current.preferences, sendKey: "mod-enter",
    capacityStyle: "ring", defaultModel: result.current.options[0].key})).toBe(true));
  expect(result.current.selected?.model).toBe(minimax.model);
  rerender({inTask: false, member: "member-a"});
  expect(result.current.selected).toBeNull();
  expect(result.current.canChooseModels).toBe(false);
  expect(result.current.selectionBlocked).toBe(false);
  expect(result.current.preferences.sendKey).toBe("mod-enter");
  expect(result.current.preferences.capacityStyle).toBe("ring");
  rerender({inTask: false, member: "member-b"});
  expect(result.current.preferences.sendKey).toBe("enter");
  expect(result.current.preferences.capacityStyle).toBe("ring-number");
});

it("reads home preferences using a member verified from the live local session", async () => {
  const home = {...task, scope_kind: "home" as const, scope_id: "home"};
  localStorage.setItem('ai-video-diary.dialog-preferences.v1:["workspace-a","member-a"]',
    JSON.stringify({defaultModel: null, sendKey: "mod-enter", capacityStyle: "ring"}));
  localStorage.setItem("ai-video-diary-local-member-token", "fixture-member-token");
  const {result} = renderHook(() => useTaskLlmConnection(home, false, async () => null));
  await waitFor(() => expect(result.current.preferences.sendKey).toBe("mod-enter"));
  expect(result.current.canChooseModels).toBe(false);
  expect(mocks.list).not.toHaveBeenCalled();
});

it("keeps a temporary binding through an incompatible reference until the user explicitly cancels it", async () => {
  function View({allow}: {allow: boolean}) {
    const model = useTaskLlmConnection(task, true, async () => null, "member-a", null, allow);
    return <>
      <TaskLlmConnectionPicker model={model} disabled={false} allowOverride={allow}/>
      <output aria-label="提交选择">{model.selectionBlocked ? "blocked" : model.attempt()?.connection.model ?? "workspace"}</output>
    </>;
  }
  const view = render(<View allow/>);
  fireEvent.click(screen.getByRole("button", {name:"本轮模型：默认连接"}));
  fireEvent.click(await screen.findByRole("button", {name:/^MiniMax-M3/}));
  const choice = screen.getByLabelText("提交选择");
  expect(choice).toHaveTextContent(minimax.model);
  view.rerender(<View allow={false}/>);
  expect(choice).toHaveTextContent("blocked");
  const cancel = screen.getByRole("button", {name:"改用工作区默认模型"});
  expect(cancel).toBeEnabled();
  view.rerender(<View allow/>);
  expect(choice).toHaveTextContent(minimax.model);
  view.rerender(<View allow={false}/>);
  fireEvent.click(screen.getByRole("button", {name:"改用工作区默认模型"}));
  expect(choice).toHaveTextContent("workspace");
  view.rerender(<View allow/>);
  expect(choice).toHaveTextContent("workspace");
});

it.each([{connection_id:"deepseek"}, "", 1, undefined])("keeps sends blocked for malformed saved default %j", defaultModel => {
  const {result} = renderHook(() => useTaskLlmConnection(task, true, async () => null, "member-a"));
  const key = result.current.preferenceScope!;
  const corrupt = JSON.stringify({...result.current.preferences, defaultModel});
  act(() => {
    localStorage.setItem(key, corrupt);
    window.dispatchEvent(new StorageEvent("storage", {key, newValue:corrupt}));
  });
  expect(result.current.selectionBlocked).toBe(true);
  expect(result.current.selected).toBeNull();
  expect(result.current.attempt()).toBeUndefined();
  expect(localStorage.getItem(key)).toBe(corrupt);
});

it("keeps the read failure after a quota failure and unlocks after successful recovery", () => {
  const key = 'ai-video-diary.dialog-preferences.v1:["workspace-a","member-a"]';
  localStorage.setItem(key, "{");
  const {result} = renderHook(() => useTaskLlmConnection(task, true, async () => null, "member-a"));
  expect(result.current.selectionBlocked).toBe(true);
  const save = vi.spyOn(Storage.prototype, "setItem").mockImplementationOnce(() => {
    throw new DOMException("full", "QuotaExceededError");
  });
  try {
    act(() => expect(result.current.savePreferences({...result.current.preferences, sendKey:"mod-enter"})).toBe(false));
    expect(result.current.preferenceError).toBe("write");
    expect(result.current.preferenceReadFailed).toBe(true);
    expect(result.current.selectionBlocked).toBe(true);
    expect(localStorage.getItem(key)).toBe("{");
  } finally { save.mockRestore(); }
  act(() => expect(result.current.savePreferences({...result.current.preferences, sendKey:"mod-enter"})).toBe(true));
  expect(result.current.preferenceError).toBeNull();
  expect(result.current.selectionBlocked).toBe(false);
  expect(result.current.preferences.sendKey).toBe("mod-enter");
});
