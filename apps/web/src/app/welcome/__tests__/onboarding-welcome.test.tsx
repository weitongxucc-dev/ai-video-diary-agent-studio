import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import WelcomePage from "../page";
const mock = vi.hoisted(() => ({ local: false, identity: vi.fn(), preflight: vi.fn(), complete:vi.fn(), replace:vi.fn(), refresh:vi.fn() }));
vi.mock("@/lib/auth/routing", () => ({ isLocalAuthMode: () => mock.local }));
vi.mock("@/lib/local-member-auth", () => ({ ensureLocalMemberIdentity: mock.identity }));
vi.mock("next/navigation", () => ({useRouter: () => ({replace:mock.replace,refresh:mock.refresh})}));
vi.mock("@/lib/api/runtime", () => ({completeOnboarding:mock.complete, getSetupPreflight:mock.preflight}));
vi.mock("@/components/voice-sampling", () => ({VoiceSamplingSetup:()=>null}));
vi.mock("@/components/material-library/MaterialDiscoveryPanel", () => ({MaterialDiscoveryPanel:()=>null}));
beforeEach(() => { vi.clearAllMocks(); localStorage.clear(); mock.local = false; });
it.each([false, true])("all-skip initializes the trusted workspace before navigating (local=%s)", async local => {
  mock.local = local;
  mock.identity.mockResolvedValue({member_id: "member-b", onboarding_complete: false});
  mock.complete.mockResolvedValue({workspace_id:"workspace",completed:true});
  render(<WelcomePage />);
  fireEvent.click(await screen.findByRole("checkbox"));
  fireEvent.click(screen.getByRole("button",{name:"全部跳过，开始使用"}));
  await waitFor(() => expect(mock.replace).toHaveBeenCalledWith("/"));
  expect(mock.complete).toHaveBeenCalledOnce();
});
it("a failed initialization cannot be skipped or attributed to a missing disk", async () => {
  mock.complete.mockRejectedValue(new Error("HTTP 503 /private/drive"));
  render(<WelcomePage />);
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button",{name:"全部跳过，开始使用"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("请稍后重试");
  expect(screen.getByRole("alert")).not.toHaveTextContent(/存储位置|磁盘/);
  expect(screen.queryByText(/HTTP|private/)).toBeNull();
  expect(mock.replace).not.toHaveBeenCalled();
});

it("resumes this member's step, preserves it after a failed finish, and clears only their own progress on skip", async () => {
  mock.local = true;
  mock.identity.mockResolvedValue({member_id: "member-b", onboarding_complete: false});
  mock.preflight.mockResolvedValue({overall: "ready"});
  mock.complete.mockRejectedValueOnce(new Error("HTTP 503 /private/drive")).mockResolvedValue({workspace_id: "local", completed: true});
  const key = "welcome-step:local:member-b";
  localStorage.setItem("welcome-step:local:owner", "person");
  const first = render(<WelcomePage />);
  fireEvent.click(await screen.findByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", {name: "开始设置"}));
  await waitFor(() => expect(localStorage.getItem(key)).toBe("materials"));
  fireEvent.click(screen.getByRole("button", {name: "我的声音"}));
  expect(localStorage.getItem(key)).toBe("voice");
  first.unmount();

  render(<WelcomePage />);
  expect(await screen.findByRole("button", {name: "继续设置人物"})).toBeVisible();
  expect(mock.preflight).toHaveBeenCalledWith("workspace");
  expect(mock.complete).not.toHaveBeenCalled();
  const skip = screen.getByRole("button", {name: "跳过剩余设置，开始使用"});
  fireEvent.click(skip);
  expect(await screen.findByRole("alert")).toHaveTextContent("请稍后重试");
  expect(screen.getByRole("alert")).not.toHaveTextContent(/存储位置|磁盘/);
  expect(screen.queryByText(/HTTP|private/)).toBeNull();
  expect(localStorage.getItem(key)).toBe("voice");
  expect(mock.replace).not.toHaveBeenCalled();
  fireEvent.click(skip);
  await waitFor(() => expect(mock.replace).toHaveBeenCalledWith("/"));
  expect(localStorage.getItem(key)).toBeNull();
  expect(localStorage.getItem("welcome-step:local:owner")).toBe("person");
});

it("keeps an unfinished local step when the storage preflight blocks recovery", async () => {
  mock.local = true;
  mock.identity.mockResolvedValue({member_id: "member-b", onboarding_complete: false});
  mock.preflight.mockResolvedValue({overall: "blocked", checks: [{required: true, summary: "原磁盘不可用 /private/drive"}]});
  localStorage.setItem("welcome-step:local:member-b", "voice");
  render(<WelcomePage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("检查原磁盘");
  expect(screen.queryByText(/private/)).toBeNull();
  expect(screen.queryByRole("button", {name: "继续设置人物"})).not.toBeInTheDocument();
  expect(localStorage.getItem("welcome-step:local:member-b")).toBe("voice");
  expect(mock.complete).not.toHaveBeenCalled();
});

it("initializes the formal workspace before entering its optional setup", async () => {
  mock.complete.mockResolvedValue({workspace_id: "workspace", completed: true});
  render(<WelcomePage />);
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", {name: "开始设置"}));
  await screen.findByRole("button", {name: "继续"});
  expect(mock.complete).toHaveBeenCalledOnce();
  expect(mock.preflight).not.toHaveBeenCalled();
});

it("身份核对中断时仅重读原进度，不把读取失败当成新成员或磁盘问题", async () => {
  mock.local = true;
  mock.identity.mockRejectedValueOnce(new Error("HTTP 503 /private/drive"))
    .mockResolvedValueOnce({member_id: "member-b", onboarding_complete: false});
  render(<WelcomePage />);
  expect(await screen.findByRole("alert")).not.toHaveTextContent(/磁盘|存储|HTTP|private/);
  expect(screen.queryByRole("checkbox")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "重新检查" }));
  expect(await screen.findByRole("checkbox")).not.toBeChecked();
  expect(mock.complete).not.toHaveBeenCalled();
  expect(mock.preflight).not.toHaveBeenCalled();
});

it("重新核对发现已完成设置时直接返回工作区，不再次要求同意", async () => {
  mock.local = true;
  mock.identity.mockRejectedValueOnce(new Error("offline"))
    .mockResolvedValueOnce({member_id: "member-b", onboarding_complete: true});
  render(<WelcomePage />);
  fireEvent.click(await screen.findByRole("button", { name: "重新检查" }));
  await waitFor(() => expect(mock.replace).toHaveBeenCalledWith("/"));
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(mock.complete).not.toHaveBeenCalled();
});
