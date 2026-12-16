import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LocalMemberRole } from "@/lib/local-member-auth";

const identity = vi.hoisted(() => ({
  role: null as LocalMemberRole | null,
  ready: true,
  error: null as string | null,
  refresh: vi.fn(),
}));

const api = vi.hoisted(() => ({ listLocalMembers: vi.fn() }));
const formal = vi.hoisted(() => ({ readIdentity: vi.fn(), subscribe: vi.fn() }));
vi.mock("@/lib/api/companion", () => ({ readCompanionContext: formal.readIdentity }));
vi.mock("@/lib/supabase/client", () => ({ createClient: () => ({ auth: { onAuthStateChange: formal.subscribe } }) }));

vi.mock("@/components/AppShell", () => ({ AppShell: ({ children }: { children: ReactNode }) => <div data-testid="app-shell">{children}</div> }));
vi.mock("@/lib/api", () => ({ ...api, membersErrorMessage: vi.fn((c: unknown) => (c instanceof Error ? c.message : "成员操作失败")) }));
vi.mock("@/hooks/useLocalMemberIdentity", () => ({
  useLocalMemberIdentity: () => ({ token: "tok", role: identity.role, ready: identity.ready, error: identity.error, refresh: identity.refresh }),
}));

import MembersPage from "@/app/members/page";

const owner = { member_id: "m-1", name: "本机创作者", role: "owner" as const, created_at: "2026-09-01T00:00:00Z" };
const member = { member_id: "m-2", name: "小王", role: "member" as const, created_at: "2026-09-02T00:00:00Z" };

/** owner 专属控件：加成员 / 改角色 / 移除 / 邀请码。member 一个都不该看见。 */
const OWNER_CONTROLS = [
  { name: "button", text: "添加成员" },
  { name: "button", text: "移除" },
  { name: "button", text: /管理成员 / },
  { name: "button", text: "设为所有者" },
  { name: "button", text: "设为成员" },
  { name: "button", text: "生成邀请码" },
];

beforeEach(() => {
  vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "local");
  formal.subscribe.mockReset().mockReturnValue({ data: { subscription: { unsubscribe: vi.fn() } } });
  formal.readIdentity.mockReset();
  identity.role = null;
  identity.ready = true;
  identity.error = null;
  identity.refresh.mockReset();
  api.listLocalMembers.mockReset();
  api.listLocalMembers.mockResolvedValue({ members: [owner, member] });
});

afterEach(() => {
  vi.unstubAllEnvs();
  vi.unstubAllGlobals();
});

describe("members page renders by real identity", () => {
  it("a member sees NO owner-only controls (the controls that would 403)", async () => {
    identity.role = "member";
    render(<MembersPage />);
    await screen.findByText("小王");
    for (const control of OWNER_CONTROLS) {
      expect(screen.queryByRole(control.name as "button", { name: control.text })).not.toBeInTheDocument();
    }
    expect(screen.queryByLabelText("所有者操作")).not.toBeInTheDocument();
    // 成员列表本身照常可读
    expect(screen.getByText("本机创作者")).toBeInTheDocument();
  });

  it("an owner still sees the owner-only controls (wiring must not strip them)", async () => {
    identity.role = "owner";
    render(<MembersPage />);
    await screen.findByText("小王");
    expect(screen.getByRole("button", { name: "添加成员" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "生成邀请码" })).toBeInTheDocument();
    expect(screen.getByLabelText("所有者操作")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: /管理成员 / })).toHaveLength(2);
    fireEvent.click(screen.getByRole("button", { name: "管理成员 本机创作者" }));
    expect(screen.getByRole("button", { name: "移除" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "设为成员" })).toBeDisabled();
    fireEvent.keyDown(document, { key: "Escape" });
    fireEvent.click(screen.getByRole("button", { name: "管理成员 小王" }));
    expect(screen.getByRole("button", { name: "移除" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "设为所有者" })).toBeEnabled();
  });

  it("renders no identity UI while identity is still loading (no owner flash on first paint)", async () => {
    identity.role = null;
    identity.ready = false;
    render(<MembersPage />);
    expect(screen.getByRole("status")).toHaveTextContent("正在确认身份");
    expect(screen.getByTestId("app-shell")).toContainElement(screen.getByRole("status"));
    expect(api.listLocalMembers).not.toHaveBeenCalled();
    // 加载中：既不闪 owner 控件，也不渲染成员列表
    for (const control of OWNER_CONTROLS) {
      expect(screen.queryByRole(control.name as "button", { name: control.text })).not.toBeInTheDocument();
    }
    expect(screen.queryByText("小王")).not.toBeInTheDocument();
  });

  it("shows an honest error and withholds controls when identity lookup fails", async () => {
    identity.role = null;
    identity.ready = true;
    identity.error = "internal-fixture-error";
    const { rerender } = render(<MembersPage />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("暂时无法确认本机成员");
    expect(alert).not.toHaveTextContent("internal-fixture-error");
    expect(screen.getByTestId("app-shell")).toContainElement(alert);
    expect(api.listLocalMembers).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "重试" }));
    expect(identity.refresh).toHaveBeenCalledTimes(1);
    for (const control of OWNER_CONTROLS) {
      expect(screen.queryByRole(control.name as "button", { name: control.text })).not.toBeInTheDocument();
    }
    identity.error = null;
    identity.role = "member";
    rerender(<MembersPage />);
    await screen.findByText("小王");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getAllByTestId("app-shell")).toHaveLength(1);
  });

  it("keeps the join panel available to a member (joining is not an owner-only action)", async () => {
    identity.role = "member";
    render(<MembersPage />);
    await screen.findByText("小王");
    expect(screen.getByRole("button", { name: "加入" })).toBeInTheDocument();
  });

  it("falls back to the read-only view when the role is unknown but loading succeeded", async () => {
    identity.role = null;
    identity.ready = true;
    render(<MembersPage />);
    await waitFor(() => expect(screen.getByText("小王")).toBeInTheDocument());
    expect(screen.getByRole("button", { name: "加入" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "添加成员" })).not.toBeInTheDocument();
  });
});

it("recovers a failed formal identity read without opening the local roster", async () => {
  vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "supabase");
  formal.readIdentity.mockRejectedValueOnce(new Error("internal-fixture-error"))
    .mockResolvedValue({
      member_id: "00000000-0000-4000-a000-000000000001", device_id: "device-a", workspace_id: "workspace-a",
      name: "正式主账号", role: "owner", accessToken: "fixture-only",
    });
  vi.stubGlobal("fetch", vi.fn(async (path: string) => {
    expect(path).toBe("/api/device-members");
    return Response.json({ items: [{
      member_id: "00000000-0000-4000-a000-000000000001", name: null, role: "owner", revision: "2026-12-16T00:00:00Z",
    }] });
  }));
  render(<MembersPage />);

  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法确认当前成员身份");
  expect(screen.queryByText("internal-fixture-error")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "重新读取身份" }));
  const membersPage = within(screen.getByRole("region", { name: "成员与空间" }));
  expect(await membersPage.findByText("正式主账号")).toBeVisible();
  expect(membersPage.queryByRole("alert")).not.toBeInTheDocument();
  expect(membersPage.getByRole("heading", { name: "设备成员名册" })).toBeVisible();
  expect(await membersPage.findByText("当前账号")).toBeVisible();
  expect(api.listLocalMembers).not.toHaveBeenCalled();
  expect(membersPage.queryByText("本机创作者")).not.toBeInTheDocument();
  expect(membersPage.queryByText("小王")).not.toBeInTheDocument();
  expect(membersPage.queryByRole("button", { name: /添加成员|管理成员|移除|加入/ })).not.toBeInTheDocument();
});

it("ignores a late formal identity after the verified account changes", async () => {
  vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "supabase");
  let resolveOld!: (value: { member_id: string; name: string; role: "owner" }) => void;
  formal.readIdentity.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve; }))
    .mockResolvedValueOnce({ member_id: "account-b", name: "正式成员B", role: "member" });
  render(<MembersPage />);

  const authChanged = formal.subscribe.mock.calls[0][0];
  act(() => authChanged("SIGNED_IN", { user: { id: "account-b" } }));
  expect(await screen.findByText("正式成员B")).toBeInTheDocument();
  await act(async () => { resolveOld({ member_id: "account-a", name: "旧主账号", role: "owner" }); });
  expect(screen.queryByText("旧主账号")).not.toBeInTheDocument();
  expect(screen.getByText("正式成员B")).toBeInTheDocument();
  expect(api.listLocalMembers).not.toHaveBeenCalled();
});
