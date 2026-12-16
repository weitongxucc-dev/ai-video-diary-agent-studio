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
import { invitationProgressKey, type InvitationProgress } from "../invitation-progress";

const owner: CompanionContext = {
  member_id: "owner-a", device_id: "device-a", workspace_id: "owner-space-a",
  name: "主账号甲", role: "owner", accessToken: "test-bearer",
};
const target = "2bda8c96-7805-43ee-bdb9-294c235a2594";
const inviteId = "487d01e1-10b9-4043-9dbc-727afbb46a29";
const newerInviteId = "19e96891-a2da-44b8-b415-32fd6d41961b";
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

function swapWindowInvitation(progress: InvitationProgress, notify = true) {
  const key = invitationProgressKey(owner);
  const newValue = JSON.stringify(progress);
  localStorage.setItem(key, newValue);
  if (notify) window.dispatchEvent(new StorageEvent("storage", { key, newValue, storageArea: localStorage }));
}

function issuedInvitation(id = inviteId, name = "剪辑伙伴", expiresAt = receipt().expires_at): InvitationProgress {
  return { step: "issued", name, id, expiresAt };
}

let restoreLocks: () => void;
beforeEach(() => {
  window.localStorage.clear();
  const locks = new Set<string>();
  const locksDescriptor = Object.getOwnPropertyDescriptor(navigator, "locks");
  Object.defineProperty(navigator, "locks", { configurable: true, value: {
    request: vi.fn(async (key: string, _options: LockOptions, callback: (lock: Lock | null) => unknown) => {
      if (locks.has(key)) return callback(null);
      locks.add(key);
      try { return await callback({ name: key, mode: "exclusive" }); }
      finally { locks.delete(key); }
    }),
  } });
  restoreLocks = () => {
    if (locksDescriptor) Object.defineProperty(navigator, "locks", locksDescriptor);
    else Reflect.deleteProperty(navigator, "locks");
  };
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
  restoreLocks();
  vi.restoreAllMocks();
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
  const stored = localStorage.getItem(invitationProgressKey(owner));
  expect(stored).toBeTruthy();
  expect(stored).not.toMatch(/fixture|test-bearer|data:image|token/);
  expect(stored).not.toContain(token);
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
  expect(screen.getByRole("textbox")).toHaveValue("剪辑伙伴");
  fireEvent.click(screen.getByRole("button", { name: "为此空间生成邀请" }));
  await waitFor(() => expect(screen.getByRole("alert")).toHaveTextContent("无法确认邀请是否已签发"));
  expect(screen.queryByRole("button", { name: /生成.*邀请/ })).not.toBeInTheDocument();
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

it("records the original reservation before sending and blocks re-entry while its response is still outstanding", async () => {
  let loseResponse!: (error: Error) => void;
  fetchRequest.mockImplementationOnce(() => {
    expect(JSON.parse(localStorage.getItem(invitationProgressKey(owner))!)).toMatchObject({ step: "reserving" });
    return new Promise((_resolve, reject) => { loseResponse = reject; });
  });
  await submitInvitation();
  await waitFor(() => expect(fetchRequest).toHaveBeenCalledTimes(1));
  cleanup();
  render(<FormalMembersPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法确认成员空间是否已预留");
  await act(async () => loseResponse(new Error("connection dropped after sending")));
  expect(screen.queryByRole("button", { name: "生成设备邀请" })).not.toBeInTheDocument();
  expect(fetchRequest).toHaveBeenCalledTimes(1);
});

it("retains the guard for the first owner across a switch and re-entry after an unknown issue", async () => {
  fetchRequest.mockResolvedValueOnce(Response.json({ workspace_id: target }, { status: 201 }));
  fetchRequest.mockImplementationOnce(async () => {
    expect(JSON.parse(localStorage.getItem(invitationProgressKey(owner))!)).toMatchObject({ step: "issuing", target });
    throw new Error("connection dropped after sending");
  });
  await submitInvitation();
  expect(await screen.findByRole("alert")).toHaveTextContent("无法确认邀请是否已签发");
  const other = { ...owner, member_id: "owner-b", name: "主账号乙" };
  mocks.read.mockResolvedValue(other);
  await act(async () => mocks.authChange?.("SIGNED_IN", { user: { id: other.member_id } }));
  expect(await screen.findByRole("textbox", { name: "成员空间名称" })).toHaveValue("");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  mocks.read.mockResolvedValue(owner);
  await act(async () => mocks.authChange?.("SIGNED_IN", { user: { id: owner.member_id } }));
  expect(await screen.findByRole("alert")).toHaveTextContent("无法确认邀请是否已签发");
  cleanup();
  render(<FormalMembersPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法确认邀请是否已签发");
  expect(screen.queryByRole("button", { name: /生成.*邀请/ })).not.toBeInTheDocument();
  expect(fetchRequest.mock.calls.map(([url]) => url)).toEqual([spaceUrl, inviteUrl]);
});

it("on re-entry recovers the confirmed reservation after a rejected issue without reserving again", async () => {
  fetchRequest.mockResolvedValueOnce(Response.json({ workspace_id: target }, { status: 201 }))
    .mockResolvedValueOnce(Response.json({ detail: "fixture" }, { status: 409 }))
    .mockResolvedValueOnce(Response.json(receipt(), { status: 201 }));
  await submitInvitation();
  expect(await screen.findByRole("alert")).toHaveTextContent("可以在已预留的空间中重试");
  cleanup();
  render(<FormalMembersPage />);
  fireEvent.click(await screen.findByRole("button", { name: "为此空间生成邀请" }));
  expect(await screen.findByRole("img")).toBeVisible();
  expect(fetchRequest.mock.calls.map(([url]) => url)).toEqual([spaceUrl, inviteUrl, inviteUrl]);
  expect(fetchRequest.mock.calls[2][1]?.body).toBe(JSON.stringify({ target_workspace_id: target }));
  cleanup();
  render(<FormalMembersPage />);
  expect(await screen.findByText(/重开后无法找回二维码/)).toBeVisible();
  expect(screen.queryByRole("img")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /生成.*邀请/ })).not.toBeInTheDocument();
  expect(fetchRequest).toHaveBeenCalledTimes(3);
});

it("does not send a reservation if the local guard cannot be stored", async () => {
  const store = Storage.prototype.setItem;
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(function (this: Storage, key, value) {
    if (key === invitationProgressKey(owner)) throw new DOMException("storage full", "QuotaExceededError");
    store.call(this, key, value);
  });
  await submitInvitation();
  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法核对本机邀请记录");
  expect(fetchRequest).not.toHaveBeenCalled();
});

it.each([true, false])("never revokes a replacement invitation from the original confirmation (storage event: %s)", async notify => {
  swapWindowInvitation(issuedInvitation(), false);
  render(<FormalMembersPage />);
  fireEvent.click(await screen.findByRole("button", { name: "撤销邀请" }));
  expect(await screen.findByRole("alertdialog", { name: "撤销「剪辑伙伴」的邀请？" })).toBeVisible();
  const confirm = screen.getByRole("button", { name: "确认撤销邀请" });

  await act(async () => swapWindowInvitation(issuedInvitation(newerInviteId, "新成员"), notify));
  if (!notify) {
    await act(async () => fireEvent.click(confirm));
    expect(await screen.findByRole("alert")).toHaveTextContent("邀请记录已变化");
  }
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(await screen.findByRole("heading", { name: "新成员" })).toBeVisible();
  expect(fetchRequest).not.toHaveBeenCalled();
  expect(screen.queryByText("邀请已撤销。")).not.toBeInTheDocument();

  fetchRequest.mockResolvedValueOnce(Response.json({ id: newerInviteId, revoked: true }));
  await confirmRevocation();
  expect(await screen.findByText("邀请已撤销。")).toBeVisible();
  expect(fetchRequest).toHaveBeenCalledExactlyOnceWith(`${inviteUrl}/${newerInviteId}`, expect.objectContaining({ method: "DELETE" }));
});

it("does not clear a replacement invite while moving past an expired one", async () => {
  swapWindowInvitation(issuedInvitation(inviteId, "旧邀请", new Date(Date.now() - 1000).toISOString()), false);
  render(<FormalMembersPage />);
  const next = await screen.findByRole("button", { name: "邀请另一位成员" });
  let releaseIdentity!: () => void;
  mocks.read.mockImplementationOnce(() => new Promise(resolve => { releaseIdentity = () => resolve(owner); }));
  fireEvent.click(next);
  expect(releaseIdentity).toBeTypeOf("function");
  const replacement = issuedInvitation(newerInviteId, "新成员");
  swapWindowInvitation(replacement, false);
  await act(async () => releaseIdentity());

  expect(await screen.findByRole("alert")).toHaveTextContent("邀请记录已变化");
  expect(screen.getByRole("heading", { name: "新成员" })).toBeVisible();
  expect(JSON.parse(localStorage.getItem(invitationProgressKey(owner))!)).toEqual(replacement);
  expect(screen.queryByRole("textbox", { name: "成员空间名称" })).not.toBeInTheDocument();
  expect(fetchRequest).not.toHaveBeenCalled();
});

it("does not send an invitation automatically after expiration or issue one with another window's reserved space", async () => {
  swapWindowInvitation(issuedInvitation(inviteId, "旧邀请", new Date(Date.now() - 1000).toISOString()), false);
  render(<FormalMembersPage />);
  fireEvent.click(await screen.findByRole("button", { name: "邀请另一位成员" }));
  fireEvent.change(await screen.findByRole("textbox", { name: "成员空间名称" }), { target: { value: "另一位成员" } });
  expect(fetchRequest).not.toHaveBeenCalled();

  const replacement = { step: "reserved", name: "已预留的新成员", target } as const;
  swapWindowInvitation(replacement, false);
  fireEvent.click(screen.getByRole("button", { name: "生成设备邀请" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("邀请记录已变化");
  expect(screen.getByRole("textbox")).toHaveValue(replacement.name);
  expect(fetchRequest).not.toHaveBeenCalled();

  fetchRequest.mockResolvedValueOnce(Response.json({ ...receipt(), id: newerInviteId }, { status: 201 }));
  fireEvent.click(screen.getByRole("button", { name: "为此空间生成邀请" }));
  expect(await screen.findByRole("img")).toBeVisible();
  expect(fetchRequest).toHaveBeenCalledExactlyOnceWith(inviteUrl, expect.objectContaining({
    method: "POST", body: JSON.stringify({ target_workspace_id: target }),
  }));
});
