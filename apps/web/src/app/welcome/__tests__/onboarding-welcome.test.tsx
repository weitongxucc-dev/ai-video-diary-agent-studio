import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import WelcomePage from "../page";
const mock = vi.hoisted(() => ({ local: false, identity: vi.fn(), complete:vi.fn(), replace:vi.fn(), refresh:vi.fn() }));
vi.mock("@/lib/auth/routing", () => ({ isLocalAuthMode: () => mock.local }));
vi.mock("@/lib/local-member-auth", () => ({ ensureLocalMemberIdentity: mock.identity }));
vi.mock("next/navigation", () => ({useRouter: () => ({replace:mock.replace,refresh:mock.refresh})}));
vi.mock("@/lib/api/runtime", () => ({completeOnboarding:mock.complete}));
vi.mock("@/components/voice-sampling", () => ({VoiceSamplingSetup:()=>null}));
vi.mock("@/components/material-library/MaterialDiscoveryPanel", () => ({MaterialDiscoveryPanel:()=>null}));
beforeEach(() => { vi.clearAllMocks(); localStorage.clear(); mock.local = false; });
it("all-skip initializes the trusted workspace before navigating", async () => {
  mock.complete.mockResolvedValue({workspace_id:"workspace",completed:true});
  render(<WelcomePage />);
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button",{name:"全部跳过，开始使用"}));
  await waitFor(() => expect(mock.replace).toHaveBeenCalledWith("/"));
  expect(mock.complete).toHaveBeenCalledOnce();
});
it("a missing data disk cannot be bypassed by skipping optional setup", async () => {
  mock.complete.mockRejectedValue(new Error("请连接原磁盘"));
  render(<WelcomePage />);
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button",{name:"全部跳过，开始使用"}));
  await screen.findByText("请连接原磁盘");
  expect(mock.replace).not.toHaveBeenCalled();
});

it("skips only the current local member's optional setup progress", async () => {
  mock.local = true;
  mock.identity.mockResolvedValue({member_id: "member-b"});
  mock.complete.mockResolvedValue({workspace_id: "local", completed: true});
  localStorage.setItem("welcome-step:local:owner", "voice");
  localStorage.setItem("welcome-step:local:member-b", "person");
  render(<WelcomePage />);
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(screen.getByRole("button", {name: "全部跳过，开始使用"}));
  await waitFor(() => expect(mock.replace).toHaveBeenCalledWith("/"));
  expect(localStorage.getItem("welcome-step:local:owner")).toBe("voice");
  expect(localStorage.getItem("welcome-step:local:member-b")).toBeNull();
});
