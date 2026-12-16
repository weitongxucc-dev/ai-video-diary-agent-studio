import { chooseSelectValue } from "./select-interaction";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ScheduledTasksWorkspace } from "../ScheduledTasksWorkspace";
import type { Automation,AutomationRun } from "@/lib/automation-api";
import * as api from "@/lib/automation-api";
import { listScheduledTasks } from "@/lib/api";
vi.mock("@/lib/api",()=>({listScheduledTasks:vi.fn()}));
vi.mock("@/lib/automation-api",()=>({getAutomationOptions:vi.fn(),listAutomations:vi.fn(),createAutomation:vi.fn(),reviseAutomation:vi.fn(),pauseAutomation:vi.fn(),listAutomationRuns:vi.fn(),retryAutomationRun:vi.fn(),previewAutomationRun:vi.fn(),confirmAutomationRun:vi.fn(),syncAutomationRunSources:vi.fn()}));
const automation=(overrides:Partial<Automation>={}):Automation=>({id:"a",workspace_id:"ws",member_id:"member",name:"夜间记录",goal:"梳理真实知识",template_id:"template",template_version:2,trigger:{cadence:"daily",timezone:"Asia/Shanghai",start_local:"2026-10-10T22:00:00",window_start:"22:00",window_end:"07:00"},source_scope:{connector_ids:[],knowledge_ids:["knowledge"],material_asset_ids:[]},revision:3,paused:false,status:"waiting_review",next_due_at:"2026-10-11T14:00:00Z",created_at:"2026-10-10T14:00:00Z",updated_at:"2026-10-10T14:00:00Z",confirmation_policy:{topic:"required",plan:"required",script:"required",make:"required",publish:"required"},...overrides});
const run=(overrides:Partial<AutomationRun>={}):AutomationRun=>({id:"run",automation_id:"a",automation_revision:2,due_at:"2026-10-10T14:00:00Z",due_key:"2026-10-10",definition:automation({revision:2}),input_snapshot:{source_run_ids:["sync-real"]},state:"waiting_review",stage:"plan",reason_code:"plan_confirmation_required",reason:"本次方案等待确认",repair_action:"核对本次来源",plan_id:null,task_id:null,job_id:null,confirmation:{},execution:{},revision:1,updated_at:"2026-10-10T14:00:00Z",...overrides});
beforeEach(()=>{vi.clearAllMocks();vi.mocked(api.listAutomations).mockResolvedValue({items:[automation()],total_count:1});vi.mocked(api.getAutomationOptions).mockResolvedValue({templates:[{id:"template",version:2,name:"真实模板"}],connectors:[{id:"connector",label:"RSS",status:"configured"}],knowledge:[{id:"knowledge",label:"已授权知识",version:"v1"}],materials:[{id:"asset",label:"原片.mp4",version:"2026-10-10T10:00:00Z"}],driver:{running:true,error:null}});vi.mocked(api.listAutomationRuns).mockResolvedValue({items:[run()],total_count:1});vi.mocked(listScheduledTasks).mockResolvedValue({tasks:[],total_count:0});});

it("shows the last day's real schedule even when the month spans six calendar rows", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2026, 4, 1, 12));
  try {
    vi.mocked(api.listAutomations).mockResolvedValue({
      items: [automation({ name: "月底安排", next_due_at: new Date(2026, 4, 31, 23, 5).toISOString() })],
      total_count: 1,
    });
    render(<ScheduledTasksWorkspace />);
    const calendar = within(screen.getByRole("region", { name: "排期日历" }));
    fireEvent.click(calendar.getByRole("button", { name: "月" }));
    expect(calendar.getByText("2026年5月")).toBeVisible();
    const event = await calendar.findByRole("button", { name: "月底安排，2026年5月31日，23:05", exact: true });
    expect(event).toHaveTextContent(/^月底安排$/);
    fireEvent.click(event);
    expect(screen.getByRole("dialog", { name: "定时任务详情" })).toBeVisible();
    expect(api.listAutomationRuns).toHaveBeenCalledWith("a");
    expect(screen.getByText(/暂停后不建立新运行/)).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

it("keeps a date-only arrangement in its month cell without assigning it a time", async () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2026, 4, 19, 12));
  try {
    vi.mocked(api.listAutomations).mockResolvedValue({
      items: [
        automation({ id: "date-only", name: "日期已定", next_due_at: "2026-05-19" }),
        automation({ id: "unknown-date", name: "没有后续触发", next_due_at: null }),
      ],
      total_count: 2,
    });
    render(<ScheduledTasksWorkspace />);
    await screen.findByText("共 2 项安排");
    const calendar = within(screen.getByRole("region", { name: "排期日历" }));
    expect(calendar.queryByRole("button", { name: /日期已定/ })).not.toBeInTheDocument();
    fireEvent.click(calendar.getByRole("button", { name: "月" }));
    expect(calendar.queryByRole("button", { name: /没有后续触发/ })).not.toBeInTheDocument();
    fireEvent.click(calendar.getByRole("button", { name: "日期已定，2026年5月19日，时间待定", exact: true }));
    const detail = within(screen.getByRole("dialog", { name: "定时任务详情" }));
    expect(detail.getByRole("heading", { name: "日期已定" })).toBeVisible();
    expect(api.listAutomationRuns).toHaveBeenCalledWith("date-only");
  } finally {
    vi.useRealTimers();
  }
});

it("moves one calendar month at a time from January 31 and across the year", () => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date(2026, 0, 31, 12));
  try {
    render(<ScheduledTasksWorkspace />);
    const calendar = within(screen.getByRole("region", { name: "排期日历" }));
    fireEvent.click(calendar.getByRole("button", { name: "月" }));
    const next = calendar.getByRole("button", { name: "下一周期" });
    const previous = calendar.getByRole("button", { name: "上一周期" });
    expect(calendar.getByText("2026年1月")).toBeVisible();
    fireEvent.click(next);
    expect(calendar.getByText("2026年2月")).toBeVisible();
    fireEvent.click(previous);
    expect(calendar.getByText("2026年1月")).toBeVisible();
    fireEvent.click(previous);
    expect(calendar.getByText("2025年12月")).toBeVisible();
  } finally {
    vi.useRealTimers();
  }
});

async function open(){render(<ScheduledTasksWorkspace/>);fireEvent.click(await screen.findByRole("button",{name:/夜间记录/}));await screen.findByRole("button",{name:/修订 2/});}
it("opens the saved topic and its source without confirming the plan", async () => {
  vi.mocked(api.listAutomationRuns).mockResolvedValue({items:[run({review_available:true,review_attempted:true})],total_count:1});
  vi.mocked(api.previewAutomationRun).mockResolvedValue({
    goal:"核对资料", knowledge_references:[], source_references:[], approved_asset_count:0,
    blockers:[], confirmable:true, preflight_fingerprint:"f".repeat(64),
    topic_review:{
      topics:[{id:"topic-scheduled",title:"演示的三个步骤",angle:"从状态灯讲起",audience:"新成员",outline:["先读状态"],evidence_reference_ids:["knowledge:fixture:v1"]}],
      references:[{reference_id:"knowledge:fixture:v1",title:"授权手册",version_or_identity:"v1",kind:"knowledge"}],
    },
  } as never);
  await open();
  fireEvent.click(screen.getByRole("button",{name:/修订 2/}));
  const dialog=within(screen.getByRole("dialog",{name:"本次执行"}));
  fireEvent.click(dialog.getByRole("button",{name:"打开待审核候选"}));
  expect(await dialog.findByRole("heading",{name:"演示的三个步骤"})).toBeVisible();
  expect(dialog.getByText("来源 授权手册")).toBeVisible();
  expect(api.previewAutomationRun).toHaveBeenCalledWith("run");
  expect(api.retryAutomationRun).not.toHaveBeenCalled();
  expect(api.confirmAutomationRun).not.toHaveBeenCalled();
});

it("lets the member change the time after a one-time window was missed", async () => {
  const once=automation({status:"blocked",next_due_at:null});
  once.trigger.cadence="once";
  vi.mocked(api.listAutomations).mockResolvedValue({items:[once],total_count:1});
  vi.mocked(api.listAutomationRuns).mockResolvedValue({
    items:[run({definition:once,state:"blocked",stage:"inputs",reason_code:"outside_window",
      repair_action:"修改安排，明确设置下一次时间"})],total_count:1,
  });
  await open();
  fireEvent.click(screen.getByRole("button",{name:/修订 2/}));
  const dialog=within(screen.getByRole("dialog",{name:"本次执行"}));
  expect(dialog.queryByRole("button",{name:"重试本次输入"})).not.toBeInTheDocument();
  fireEvent.click(dialog.getByRole("button",{name:"修改安排"}));
  expect(screen.getByRole("dialog",{name:"编辑安排"})).toBeVisible();
  expect(api.reviseAutomation).not.toHaveBeenCalled();
});
it("reads real automation entry and filters name and status without executing legacy flags",async()=>{render(<ScheduledTasksWorkspace/>);await screen.findByText("共 1 项安排");expect(screen.queryByText("只读预览 · 尚未接通执行")).not.toBeInTheDocument();fireEvent.change(screen.getByRole("textbox",{name:"搜索自动化"}),{target:{value:"不存在"}});expect(screen.getByText("没有匹配的安排")).toBeInTheDocument();fireEvent.click(screen.getByRole("button",{name:"清除搜索"}));await chooseSelectValue(screen.getByRole("combobox",{name:"自动化状态筛选"}), "paused");expect(screen.getByText("没有匹配的安排")).toBeInTheDocument();expect(listScheduledTasks).not.toHaveBeenCalled();});
it("creates a fixed template and explicit selected scope, keeping unchecked categories empty",async()=>{vi.mocked(api.createAutomation).mockResolvedValue(automation());render(<ScheduledTasksWorkspace/>);fireEvent.click(await screen.findByRole("button",{name:"新建安排"}));fireEvent.change(screen.getByRole("textbox",{name:"名称"}),{target:{value:"每日制作"}});fireEvent.change(screen.getByRole("textbox",{name:"创作目标"}),{target:{value:"根据知识制作视频"}});await chooseSelectValue(screen.getByRole("combobox",{name:"固定模板版本"}), "template|2");fireEvent.click(screen.getByRole("checkbox",{name:"已授权知识"}));fireEvent.click(screen.getByRole("button",{name:"保存安排"}));await waitFor(()=>expect(api.createAutomation).toHaveBeenCalledWith(expect.objectContaining({template_id:"template",template_version:2,source_scope:{connector_ids:[],knowledge_ids:["knowledge"],material_asset_ids:[]}})));expect(api.confirmAutomationRun).not.toHaveBeenCalled();});
it("pauses and reopens with the actual current definition revision",async()=>{vi.mocked(api.pauseAutomation).mockResolvedValue(automation({paused:true,status:"paused",revision:4}));await open();fireEvent.click(screen.getByRole("button",{name:"暂停安排"}));await waitFor(()=>expect(api.pauseAutomation).toHaveBeenCalledWith("a",true,3));vi.mocked(api.listAutomations).mockResolvedValue({items:[automation({paused:true,status:"paused",revision:4})],total_count:1});fireEvent.click(screen.getByRole("button",{name:"刷新自动化"}));fireEvent.click(await screen.findByRole("button",{name:"重新开启"}));await waitFor(()=>expect(api.pauseAutomation).toHaveBeenLastCalledWith("a",false,4));});
it("confirms only the selected occurrence's actual preflight fingerprint and opens persisted task",async()=>{const preview={goal:"真实目标",knowledge_references:[],source_references:[],approved_asset_count:0,blockers:[],confirmable:true,preflight_fingerprint:"f".repeat(64)} as never;vi.mocked(api.previewAutomationRun).mockResolvedValue(preview);vi.mocked(api.confirmAutomationRun).mockImplementation(async()=>{vi.mocked(api.listAutomationRuns).mockResolvedValue({items:[run({task_id:"task-real",plan_id:"plan-real",stage:"topic"})],total_count:1});return {} as never;});await open();fireEvent.click(screen.getByRole("button",{name:/修订 2/}));fireEvent.click(screen.getByRole("button",{name:"预检本次方案"}));fireEvent.click(await screen.findByRole("button",{name:"确认方案并创建任务"}));await waitFor(()=>expect(api.confirmAutomationRun).toHaveBeenCalledWith("run","f".repeat(64)));expect(await screen.findByRole("link",{name:"打开创作任务"})).toHaveAttribute("href","/tasks/task-real");});
it("shows real blocked reason and refuses confirmation for non-confirmable preflight",async()=>{vi.mocked(api.listAutomationRuns).mockResolvedValue({items:[run({state:"blocked",reason:"当前没有模型",repair_action:"配置文字模型"})],total_count:1});vi.mocked(api.previewAutomationRun).mockResolvedValue({goal:"目标",knowledge_references:[],source_references:[],approved_asset_count:0,blockers:[{impact:"资料不足",repair_action:"补充授权资料"}],confirmable:false,preflight_fingerprint:"f".repeat(64)} as never);await open();fireEvent.click(screen.getByRole("button",{name:/修订 2/}));expect(screen.getByText("当前没有模型")).toBeInTheDocument();fireEvent.click(screen.getByRole("button",{name:"预检本次方案"}));expect(await screen.findByRole("button",{name:"确认方案并创建任务"})).toBeDisabled();expect(api.confirmAutomationRun).not.toHaveBeenCalled();});
it("keeps prior rows when refresh fails and reads legacy definitions only when explicitly expanded",async()=>{render(<ScheduledTasksWorkspace/>);await screen.findByRole("button",{name:/夜间记录/});vi.mocked(api.listAutomations).mockRejectedValueOnce(new Error("成员许可已变化"));fireEvent.click(screen.getByRole("button",{name:"刷新自动化"}));expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法更新定时安排");expect(screen.getByRole("button",{name:/夜间记录/})).toBeInTheDocument();fireEvent.click(screen.getByText("旧版安排记录"));await waitFor(()=>expect(listScheduledTasks).toHaveBeenCalledTimes(1));expect(screen.getByText("暂无旧版记录")).toBeInTheDocument();});

it("preserves selected material IDs while filtering a long scope list", async () => {
  const options = await api.getAutomationOptions();
  vi.mocked(api.getAutomationOptions).mockResolvedValue({...options, materials: Array.from({length:12}, (_, index) => ({id:`asset-${index}`, label:`素材 ${index}`, version:"v1"}))});
  vi.mocked(api.createAutomation).mockResolvedValue(automation());
  render(<ScheduledTasksWorkspace/>);
  fireEvent.click(await screen.findByRole("button", {name:"新建安排"}));
  fireEvent.change(screen.getByRole("textbox", {name:"名称"}), {target:{value:"范围筛选"}});
  fireEvent.change(screen.getByRole("textbox", {name:"创作目标"}), {target:{value:"使用所选素材"}});
  await chooseSelectValue(screen.getByRole("combobox", {name:"固定模板版本"}), "template|2");
  fireEvent.click(screen.getByRole("checkbox", {name:"素材 0"}));
  fireEvent.change(screen.getByRole("searchbox", {name:"搜索素材"}), {target:{value:"素材 11"}});
  expect(screen.queryByRole("checkbox", {name:"素材 0"})).not.toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "去导入素材" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", {name:"素材 11"}));
  fireEvent.click(screen.getByRole("button", {name:"保存安排"}));
  await waitFor(() => expect(api.createAutomation).toHaveBeenCalledWith(expect.objectContaining({source_scope:{connector_ids:[],knowledge_ids:[],material_asset_ids:["asset-0","asset-11"]}})));
});

it("links empty source categories to their existing add or import screens", async () => {
  const options = await api.getAutomationOptions();
  vi.mocked(api.getAutomationOptions).mockResolvedValue({ ...options, connectors: [], knowledge: [], materials: [] });

  render(<ScheduledTasksWorkspace />);
  fireEvent.click(await screen.findByRole("button", { name: "新建安排" }));
  const form = within(screen.getByRole("dialog", { name: "新建定时任务" }));
  expect(form.getByRole("link", { name: "去添加信息源" })).toHaveAttribute("href", "/sources");
  expect(form.getByRole("link", { name: "去添加知识资料" })).toHaveAttribute("href", "/sources");
  expect(form.getByRole("link", { name: "去导入素材" })).toHaveAttribute("href", "/library?mode=manage");
  expect(form.queryByRole("checkbox", { name: "原片.mp4" })).not.toBeInTheDocument();
  expect(api.createAutomation).not.toHaveBeenCalled();
});

it("keeps saved arrangements accessible when edit options fail and retries options alone", async () => {
  vi.mocked(api.getAutomationOptions).mockRejectedValueOnce(new Error("private_option_detail"));
  render(<ScheduledTasksWorkspace />);
  const alert = await screen.findByRole("alert");
  expect(alert).toHaveTextContent("已有安排仍可查看");
  expect(alert).not.toHaveTextContent("private_option_detail");
  fireEvent.click(await screen.findByRole("button", {name: /夜间记录/}));
  const detail = screen.getByRole("dialog", {name: "定时任务详情"});
  expect(within(detail).getByRole("heading", {name: "夜间记录"})).toBeVisible();
  expect(within(detail).getByRole("button", {name: "编辑安排"})).toBeDisabled();
  fireEvent.click(within(alert).getByRole("button", {name: "重新读取选项"}));
  await waitFor(() => expect(within(detail).getByRole("button", {name: "编辑安排"})).toBeEnabled());
  expect(api.listAutomations).toHaveBeenCalledTimes(1);
});

it("retries the same arrangement's execution records after a read failure", async () => {
  vi.mocked(api.listAutomationRuns).mockRejectedValueOnce(new Error("private_run_detail"));
  render(<ScheduledTasksWorkspace />);
  fireEvent.click(await screen.findByRole("button", {name: /夜间记录/}));
  const detail = screen.getByRole("dialog", {name: "定时任务详情"});
  const alert = await within(detail).findByRole("alert");
  expect(alert).toHaveTextContent("暂时无法读取本安排的执行记录");
  expect(alert).not.toHaveTextContent("private_run_detail");
  expect(within(detail).queryByText("暂无执行记录")).not.toBeInTheDocument();
  fireEvent.click(within(alert).getByRole("button", {name: "重新读取执行记录"}));
  expect(await within(detail).findByRole("button", {name: /修订 2/})).toBeVisible();
  expect(within(detail).getByRole("heading", {name: "夜间记录"})).toBeVisible();
  expect(api.listAutomationRuns).toHaveBeenLastCalledWith("a");
  expect(api.listAutomations).toHaveBeenCalledTimes(1);
});

it("does not report existing arrangements as available when both initial reads failed", async () => {
  vi.mocked(api.getAutomationOptions).mockRejectedValueOnce(new Error("private_options"));
  vi.mocked(api.listAutomations).mockRejectedValueOnce(new Error("private_list"));
  render(<ScheduledTasksWorkspace />);
  expect(await screen.findByRole("button", {name: "重新读取安排"})).toBeVisible();
  expect(await screen.findByRole("button", {name: "重新读取选项"})).toBeVisible();
  expect(screen.queryByText(/已有安排仍可查看/)).not.toBeInTheDocument();
  expect(screen.queryByText("还没有定时任务")).not.toBeInTheDocument();
});

it("shows understandable old arrangement types without internal fields", async () => {
  vi.mocked(listScheduledTasks).mockResolvedValueOnce({
    tasks: [{id: "private_schedule_id", workspace_id: "ws", task_type: "material_analysis", trigger_mode: "idle",
      target_ref: "private_target", not_before_utc: null, window: null, enabled: true, created_at: "", updated_at: ""}],
    total_count: 1,
  });
  render(<ScheduledTasksWorkspace />);
  fireEvent.click(screen.getByText("旧版安排记录"));
  expect(await screen.findByText("素材分析 · 原定闲时执行")).toBeVisible();
  expect(screen.queryByText(/private_schedule_id|private_target|material_analysis/)).not.toBeInTheDocument();
});

it("keeps a slow list response usable across background refreshes while options keep updating", async () => {
  vi.useFakeTimers();
  try {
    let finish!: (list: Awaited<ReturnType<typeof api.listAutomations>>) => void;
    vi.mocked(api.listAutomations).mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    const view = render(<ScheduledTasksWorkspace />);
    await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
    expect(api.getAutomationOptions).toHaveBeenCalledTimes(2);
    await act(async () => { finish({ items: [automation({ name: "慢速读取的安排" })], total_count: 1 }); });
    expect(screen.getByRole("button", { name: /慢速读取的安排/ })).toBeVisible();
    expect(api.listAutomations).toHaveBeenCalledTimes(1);
    view.unmount();
  } finally {
    vi.useRealTimers();
  }
});
