import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import type { CompanionContext } from "@/lib/api/companion";
import type { CompanionInvitationResult } from "@/lib/directoryPicker";

const mocks = vi.hoisted(() => ({
  read: vi.fn(),
  authChange: null as null | ((event: string, session: unknown) => void),
}));
vi.mock("@/components/AppShell", () => ({ AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main> }));
vi.mock("@/lib/api/companion", () => ({ readCompanionContext: mocks.read }));
vi.mock("@/lib/supabase/client", () => ({
  createClient: () => ({
    auth: {
      onAuthStateChange: (callback: typeof mocks.authChange) => {
        mocks.authChange = callback;
        return { data: { subscription: { unsubscribe: vi.fn() } } };
      },
    },
  }),
}));

import { FormalMembersPage } from "../FormalMembersPage";

const owner: CompanionContext = {
  member_id: "owner-a", device_id: "device-a", workspace_id: "owner-space-a",
  name: "主账号甲", role: "owner", accessToken: "test-bearer",
};
const target = "2bda8c96-7805-43ee-bdb9-294c235a2594";
const inviteId = "487d01e1-10b9-4043-9dbc-727afbb46a29";
const token = "a".repeat(64);
const endpoint = "https://192.0.2.1:12345";
const inviteUrl = "/api/device-invites";
const spaceUrl = "/api/device-member-spaces";
const fetchRequest = vi.fn<typeof fetch>();
type InvitationInput = Pick<CompanionInvitationResult["payload"], "purpose" | "token" | "expires_at" | "workspace_id">;
const nativeCode = vi.fn<(input: InvitationInput) => Promise<CompanionInvitationResult>>();

function receipt() {
  return { id: inviteId, token, expires_at: new Date(Date.now() + 3_600_000).toISOString(), target_workspace_id: target };
}

beforeEach(() => {
  mocks.authChange = null;
  mocks.read.mockReset().mockResolvedValue(owner);
  fetchRequest.mockReset();
  vi.stubGlobal("fetch", fetchRequest);
  nativeCode.mockReset().mockImplementation(async input => ({
    payload: {
      ...input, type: "yaohe-companion", version: 1, device_id: owner.device_id, endpoint,
      tls_ca_pem: "fixture-ca", auth: { supabase_url: "https://example.test", publishable_key: "sb_publishable_fixture" },
    },
    qr_data_url: "data:image/png;base64,cXItZml4dHVyZQ==",
  }));
  vi.stubGlobal("electronAPI", {
    companionStatus: vi.fn().mockResolvedValue({ enabled: true, endpoint, device_id: owner.device_id }),
    companionInvitation: nativeCode,
  });
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function submitInvitation() {
  render(<FormalMembersPage />);
  const name = await screen.findByRole("textbox", { name: "成员空间名称" });
  fireEvent.change(name, { target: { value: " 剪辑伙伴 " } });
  fireEvent.click(screen.getByRole("button", { name: "生成设备邀请" }));
}

async function confirmRevocation(buttonName = "撤销邀请") {
  fireEvent.click(await screen.findByRole("button", { name: buttonName }));
  const confirm = await screen.findByRole("button", { name: "确认撤销邀请" });
  await act(async () => fireEvent.click(confirm));
}

it("uses the reserved space in the actual invite QR and revokes the same unused invite", async () => {
  const invitation = receipt();
  fetchRequest.mockResolvedValueOnce(Response.json({ workspace_id: target }, { status: 201 }))
    .mockResolvedValueOnce(Response.json(invitation, { status: 201 }))
    .mockResolvedValueOnce(Response.json({ id: inviteId, revoked: true }));
  await submitInvitation();
  expect(await screen.findByRole("img", { name: "新成员加入此设备的邀请二维码" })).toBeVisible();
  expect(nativeCode).toHaveBeenCalledWith({ purpose: "invite", token, expires_at: invitation.expires_at, workspace_id: target });
  expect(fetchRequest).toHaveBeenNthCalledWith(1, spaceUrl, expect.objectContaining({
    method: "POST", body: JSON.stringify({ name: "剪辑伙伴" }),
    headers: expect.objectContaining({ "X-Workspace-Id": owner.workspace_id }),
  }));
  expect(fetchRequest).toHaveBeenNthCalledWith(2, inviteUrl, expect.objectContaining({
    method: "POST", body: JSON.stringify({ target_workspace_id: target }),
  }));
  expect(document.body).not.toHaveTextContent(token);
  await confirmRevocation();
  expect(await screen.findByText("邀请已撤销。")).toBeVisible();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  expect(fetchRequest).toHaveBeenNthCalledWith(3, `${inviteUrl}/${inviteId}`, expect.objectContaining({ method: "DELETE" }));
});

it("retains the reserved space after a definite issue failure and never retries an unknown issue", async () => {
  fetchRequest.mockResolvedValueOnce(Response.json({ workspace_id: target }, { status: 201 }))
    .mockResolvedValueOnce(Response.json({ detail: "private database error" }, { status: 409 }))
    .mockRejectedValueOnce(new Error("private network error"));
  await submitInvitation();
  expect(await screen.findByRole("alert")).toHaveTextContent("可以在已预留的空间中重试");
  expect(screen.getByRole("textbox")).toHaveValue(" 剪辑伙伴 ");
  fireEvent.click(screen.getByRole("button", { name: "为此空间生成邀请" }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("无法确认邀请是否已签发"));
  expect(screen.getByRole("button", { name: "为此空间生成邀请" })).toBeDisabled();
  expect(fetchRequest.mock.calls.map(([url]) => url)).toEqual([spaceUrl, inviteUrl, inviteUrl]);
  expect(fetchRequest.mock.calls[2][1]?.body).toBe(JSON.stringify({ target_workspace_id: target }));
  expect(screen.getByRole("alert")).not.toHaveTextContent(/private/);
  expect(nativeCode).not.toHaveBeenCalled();
});

it("retries only QR generation, then reconfirms revocation by the original ID after a lost response", async () => {
  const invitation = receipt();
  fetchRequest.mockResolvedValueOnce(Response.json({ workspace_id: target }, { status: 201 }))
    .mockResolvedValueOnce(Response.json(invitation, { status: 201 }))
    .mockRejectedValueOnce(new Error("response lost"))
    .mockResolvedValueOnce(Response.json({ id: inviteId, revoked: false }));
  nativeCode.mockRejectedValueOnce(new Error("native failure"));
  await submitInvitation();
  expect(await screen.findByRole("alert")).toHaveTextContent("邀请已签发");
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "重新读取邀请二维码" })));
  expect(await screen.findByRole("img")).toBeVisible();
  expect(fetchRequest).toHaveBeenCalledTimes(2);
  await confirmRevocation();
  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法确认邀请是否已撤销");
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  await confirmRevocation("重新撤销原邀请");
  expect(await screen.findByText("邀请已撤销。")).toBeVisible();
  expect(fetchRequest.mock.calls.slice(2).map(([url, request]) => [url, request?.method]))
    .toEqual([[ `${inviteUrl}/${inviteId}`, "DELETE" ], [ `${inviteUrl}/${inviteId}`, "DELETE" ]]);
});

it("does not report a joined member removed when the original invite has already been accepted", async () => {
  fetchRequest.mockResolvedValueOnce(Response.json({ workspace_id: target }, { status: 201 }))
    .mockResolvedValueOnce(Response.json(receipt(), { status: 201 }))
    .mockResolvedValueOnce(Response.json({ detail: "accepted invite cannot be revoked" }, { status: 409 }));
  await submitInvitation();
  await screen.findByRole("img");
  await confirmRevocation();
  expect(await screen.findByRole("alert")).toHaveTextContent("这份邀请已被使用");
  expect(screen.queryByText("邀请已撤销。")).not.toBeInTheDocument();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  expect(fetchRequest).toHaveBeenCalledTimes(3);
});

it("discards an old invite response after switching accounts and never exposes management to a device member", async () => {
  let resolveInvite!: (response: Response) => void;
  fetchRequest.mockResolvedValueOnce(Response.json({ workspace_id: target }, { status: 201 }))
    .mockReturnValueOnce(new Promise(resolve => { resolveInvite = resolve; }));
  await submitInvitation();
  await waitFor(() => expect(fetchRequest).toHaveBeenCalledTimes(2));
  mocks.read.mockResolvedValue({ ...owner, member_id: "member-b", role: "member", name: "成员乙" });
  await act(async () => mocks.authChange?.("SIGNED_IN", { user: { id: "member-b" } }));
  expect(await screen.findByText("成员乙")).toBeVisible();
  await act(async () => resolveInvite(Response.json(receipt(), { status: 201 })));
  expect(fetchRequest.mock.calls[1][1]?.signal?.aborted).toBe(true);
  expect(nativeCode).not.toHaveBeenCalled();
  expect(screen.queryByRole("heading", { name: "设备邀请" })).not.toBeInTheDocument();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
});
