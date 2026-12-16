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
import type { DeviceMember } from "../device-members";
import { memberRevocationKey } from "../member-revocation-progress";

const owner: CompanionContext = {
  member_id: "9aeb34b5-3afd-415f-8841-be7fb21c1c55", device_id: "device-a", workspace_id: "owner-space-a",
  name: "主账号甲", role: "owner", accessToken: "test-bearer",
};
const target = "2bda8c96-7805-43ee-bdb9-294c235a2594";
const inviteId = "487d01e1-10b9-4043-9dbc-727afbb46a29";
const newerInviteId = "19e96891-a2da-44b8-b415-32fd6d41961b";
const token = "a".repeat(64);
const endpoint = "https://192.0.2.1:12345";
const inviteUrl = "/api/device-invites";
const spaceUrl = "/api/device-member-spaces";
const rosterUrl = "/api/device-members";
const rosterRequest = vi.fn<typeof fetch>();
const rosterOwner = { member_id: owner.member_id, name: "当前设备主账号", role: "owner", revision: "owner-revision" } as const;
const member = { member_id: "7948c04a-6c6a-4cc3-a6be-2408b797251e", name: "剪辑成员", role: "member", revision: "member-revision" } as const;
const revokeUrl = `${rosterUrl}/${member.member_id}/revoke`;

function rosterResponse(items: DeviceMember[] = [rosterOwner, member]) {
  return Response.json({ items });
}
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
  rosterRequest.mockReset().mockImplementation(async () => rosterResponse([rosterOwner]));
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) => (
    input.toString().startsWith(rosterUrl) ? rosterRequest(input, init) : fetchRequest(input, init)
  ));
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
  const other = { ...owner, member_id: "f30bf832-dc88-4a98-9d9b-2740af6108e4", name: "主账号乙", accessToken: "other-fixture" };
  rosterRequest.mockImplementation(async (_input, init) => rosterResponse([{
    ...rosterOwner,
    ...(new Headers(init?.headers).get("Authorization") === "Bearer other-fixture" ? { member_id: other.member_id, name: "另一设备主账号" } : {}),
  }]));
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

async function openMemberConfirmation() {
  fireEvent.click(await screen.findByRole("button", { name: "移除剪辑成员的设备访问" }));
  return screen.findByRole("button", { name: "确认移除设备访问" });
}

it("confirms the exact joined member and sends only that member's current grant revision", async () => {
  rosterRequest.mockResolvedValueOnce(rosterResponse()).mockResolvedValueOnce(rosterResponse())
    .mockResolvedValueOnce(Response.json({ member_id: member.member_id, revoked: true }))
    .mockResolvedValueOnce(rosterResponse([rosterOwner]));
  render(<FormalMembersPage />);
  const confirm = await openMemberConfirmation();
  expect(await screen.findByRole("alertdialog", { name: "移除「剪辑成员」的设备访问？" })).toHaveTextContent(
    "该账号将不能继续使用此设备。已保存的内容会保留。该账号目前无法自行重新加入",
  );
  expect(screen.queryByText(member.member_id)).not.toBeInTheDocument();
  await act(async () => fireEvent.click(confirm));
  expect(await screen.findByText("剪辑成员的设备访问已移除。")).toBeVisible();
  expect(screen.queryByRole("button", { name: "移除剪辑成员的设备访问" })).not.toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "设备邀请" })).toBeVisible();
  expect(rosterRequest).toHaveBeenNthCalledWith(3, revokeUrl, expect.objectContaining({
    method: "POST", body: JSON.stringify({ revision: member.revision }),
    headers: expect.objectContaining({ "X-Workspace-Id": owner.workspace_id, Authorization: "Bearer test-bearer" }),
  }));
  expect(rosterRequest.mock.calls.map(([url, init]) => [url, init?.method])).toEqual([
    [rosterUrl, "GET"], [rosterUrl, "GET"], [revokeUrl, "POST"], [rosterUrl, "GET"],
  ]);
});

it("closes the old confirmation without submitting when the member's grant has changed", async () => {
  rosterRequest.mockResolvedValueOnce(rosterResponse())
    .mockResolvedValueOnce(rosterResponse([rosterOwner, { ...member, revision: "new-grant" }]));
  render(<FormalMembersPage />);
  const confirm = await openMemberConfirmation();
  await act(async () => fireEvent.click(confirm));
  expect(await screen.findByRole("alert")).toHaveTextContent("成员信息已变化");
  expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  expect(rosterRequest.mock.calls.map(([, init]) => init?.method)).toEqual(["GET", "GET"]);
});

it.each(["lost", "already revoked"] as const)("uses only roster reads to reconcile %s and never attributes success without a receipt", async outcome => {
  rosterRequest.mockResolvedValueOnce(rosterResponse()).mockResolvedValueOnce(rosterResponse());
  if (outcome === "lost") rosterRequest.mockRejectedValueOnce(new Error("fixture stream interrupted"));
  else rosterRequest.mockResolvedValueOnce(Response.json({ member_id: member.member_id, revoked: false }));
  rosterRequest.mockImplementation(async () => rosterResponse());

  render(<FormalMembersPage />);
  const confirm = await openMemberConfirmation();
  await act(async () => fireEvent.click(confirm));
  expect(await screen.findByText(/上一次移除结果尚未确认/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "移除剪辑成员的设备访问" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "核查剪辑成员的设备访问" })).toBeEnabled();
  expect(localStorage.getItem(memberRevocationKey(owner))).toContain(member.revision);

  cleanup();
  render(<FormalMembersPage />);
  expect(await screen.findByText(/上一次移除结果尚未确认/)).toBeVisible();
  rosterRequest.mockResolvedValueOnce(rosterResponse([rosterOwner]));
  fireEvent.click(await screen.findByRole("button", { name: "重新核查成员名册" }));
  expect(await screen.findByText("当前名册中已无原成员的设备访问记录。")).toBeVisible();
  expect(screen.queryByText("剪辑成员的设备访问已移除。")).not.toBeInTheDocument();
  expect(rosterRequest.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  expect(localStorage.getItem(memberRevocationKey(owner))).toBeNull();
});

it("lets the owner end the wait without making the same grant removable and keeps separate members open for checking", async () => {
  const other = { ...member, member_id: target, name: "配音成员", revision: "other-grant" };
  let currentRoster = [rosterOwner, member, other];
  rosterRequest.mockImplementation(async (_path, init) => {
    if (init?.method === "POST") throw new Error("fixture request never reached host");
    return rosterResponse(currentRoster);
  });

  render(<FormalMembersPage />);
  const confirm = await openMemberConfirmation();
  await act(async () => fireEvent.click(confirm));
  expect(await screen.findByText(/剪辑成员.*目前仍可访问此设备.*原移除操作仍有可能完成/)).toBeVisible();
  expect(screen.getByRole("button", { name: "移除配音成员的设备访问" })).toBeDisabled();
  const finish = await screen.findByRole("button", { name: "结束等待，继续管理成员" });
  const beforeFinish = rosterRequest.mock.calls.length;
  fireEvent.click(finish);
  expect(await screen.findByText(/已结束等待/)).toBeVisible();
  expect(rosterRequest.mock.calls.slice(beforeFinish).map(([url, init]) => [url, init?.method]))
    .toEqual([[rosterUrl, "GET"]]);

  cleanup();
  render(<FormalMembersPage />);
  expect(await screen.findByRole("button", { name: "核查剪辑成员的设备访问" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "移除剪辑成员的设备访问" })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "移除配音成员的设备访问" }));
  expect(await screen.findByRole("alertdialog", { name: "移除「配音成员」的设备访问？" })).toBeVisible();
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "确认移除设备访问" })));
  expect(await screen.findByRole("button", { name: "核查配音成员的设备访问" })).toBeEnabled();
  expect(rosterRequest.mock.calls.filter(([, init]) => init?.method === "POST").map(([url]) => url))
    .toEqual([revokeUrl, `${rosterUrl}/${other.member_id}/revoke`]);

  currentRoster = [rosterOwner, { ...member, revision: "new-grant" }, other];
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "核查剪辑成员的设备访问" })));
  expect(await screen.findByText("该成员的设备访问记录已变化，请查看当前名册。")).toBeVisible();
  expect(screen.getByRole("button", { name: "核查配音成员的设备访问" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "移除剪辑成员的设备访问" })).toBeDisabled();
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "结束等待，继续管理成员" })));
  expect(screen.getByRole("button", { name: "移除剪辑成员的设备访问" })).toBeEnabled();
  expect(rosterRequest.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(2);
});

it("reconciles a different finished removal when checking one pending member against the full roster", async () => {
  const waiting = { ...member, member_id: target, name: "配音成员", revision: "waiting" };
  const active = { ...member, member_id: inviteId, name: "拍摄成员", revision: "active" };
  const key = memberRevocationKey(owner);
  localStorage.setItem(key, JSON.stringify([{ ...member, waiting: false }, { ...waiting, waiting: true }]));
  rosterRequest.mockImplementation(async () => rosterResponse([rosterOwner, member, waiting, active]));
  render(<FormalMembersPage />);
  expect(await screen.findByRole("button", { name: "移除拍摄成员的设备访问" })).toBeDisabled();
  rosterRequest.mockResolvedValueOnce(rosterResponse([rosterOwner, member, active]));
  await act(async () => fireEvent.click(screen.getByRole("button", { name: "核查剪辑成员的设备访问" })));
  expect(screen.getByRole("button", { name: "移除拍摄成员的设备访问" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "核查剪辑成员的设备访问" })).toBeEnabled();
  expect(rosterRequest.mock.calls.every(([, init]) => init?.method === "GET")).toBe(true);
});

it("does not let an old window end the wait for a different grant of the same member", async () => {
  const key = memberRevocationKey(owner);
  localStorage.setItem(key, JSON.stringify({ member_id: member.member_id, revision: member.revision }));
  rosterRequest.mockImplementation(async () => rosterResponse());
  render(<FormalMembersPage />);
  const finish = await screen.findByRole("button", { name: "结束等待，继续管理成员" });

  const replacement = { member_id: member.member_id, revision: "replacement-grant" };
  localStorage.setItem(key, JSON.stringify(replacement));
  rosterRequest.mockResolvedValueOnce(rosterResponse([rosterOwner, { ...member, ...replacement }]));
  fireEvent.click(finish);
  expect(await screen.findByRole("alert")).toHaveTextContent("待核查的移除已变化");
  expect(localStorage.getItem(key)).toBe(JSON.stringify(replacement));
  expect(screen.queryByRole("button", { name: "移除剪辑成员的设备访问" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "核查剪辑成员的设备访问" })).toBeEnabled();
  expect(rosterRequest.mock.calls.every(([, init]) => init?.method === "GET")).toBe(true);
});

it("does not submit a stale confirmation for a grant already being checked in another window", async () => {
  rosterRequest.mockImplementation(async () => rosterResponse());
  render(<FormalMembersPage />);
  const confirm = await openMemberConfirmation();

  const key = memberRevocationKey(owner);
  const outstanding = [{ member_id: member.member_id, revision: member.revision, waiting: false }];
  localStorage.setItem(key, JSON.stringify(outstanding));
  await act(async () => fireEvent.click(confirm));
  expect(await screen.findByRole("button", { name: "核查剪辑成员的设备访问" })).toBeEnabled();
  expect(screen.queryByRole("button", { name: "移除剪辑成员的设备访问" })).not.toBeInTheDocument();
  const other = { ...owner, member_id: target, name: "成员乙", role: "member" as const };
  mocks.read.mockResolvedValue(other);
  await act(async () => mocks.authChange?.("SIGNED_IN", { user: { id: other.member_id } }));
  expect(await screen.findByText("成员乙")).toBeVisible();
  expect(screen.queryByRole("button", { name: "核查剪辑成员的设备访问" })).not.toBeInTheDocument();

  mocks.read.mockResolvedValue(owner);
  await act(async () => mocks.authChange?.("SIGNED_IN", { user: { id: owner.member_id } }));
  expect(await screen.findByRole("button", { name: "核查剪辑成员的设备访问" })).toBeEnabled();
  expect(rosterRequest.mock.calls.every(([, init]) => init?.method === "GET")).toBe(true);
  expect(localStorage.getItem(key)).toBe(JSON.stringify(outstanding));
});

it("keeps the read error distinct from an empty roster and ignores old roster responses after switching to a device member", async () => {
  let returnOld!: (response: Response) => void;
  rosterRequest.mockResolvedValueOnce(Response.json({ detail: "private diagnostic" }, { status: 403 }))
    .mockReturnValueOnce(new Promise(resolve => { returnOld = resolve; }));
  render(<FormalMembersPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("当前账号无法查看此设备的成员名册");
  expect(screen.queryByText(/目前只有主账号/)).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "重新读取成员名册" }));
  await waitFor(() => expect(rosterRequest).toHaveBeenCalledTimes(2));
  const other = { ...owner, member_id: member.member_id, name: "成员乙", role: "member" as const };
  mocks.read.mockResolvedValue(other);
  await act(async () => mocks.authChange?.("SIGNED_IN", { user: { id: other.member_id } }));
  await act(async () => returnOld(rosterResponse()));
  expect(await screen.findByText("成员乙")).toBeVisible();
  expect(screen.queryByRole("heading", { name: "设备成员名册" })).not.toBeInTheDocument();
  expect(screen.queryByText("剪辑成员")).not.toBeInTheDocument();
  expect(rosterRequest).toHaveBeenCalledTimes(2);
});

it("shows same-name members but withholds ambiguous removals", async () => {
  rosterRequest.mockResolvedValueOnce(rosterResponse([
    rosterOwner,
    member,
    { ...member, member_id: "febbef14-6217-4525-acc7-4747f8795cd5", revision: "another-grant" },
  ]));
  render(<FormalMembersPage />);
  expect(await screen.findAllByText("剪辑成员")).toHaveLength(2);
  expect(screen.queryByRole("button", { name: "移除剪辑成员的设备访问" })).not.toBeInTheDocument();
  expect(screen.getByText("有同名成员，暂无法确认移除对象。")).toBeVisible();
  expect(rosterRequest.mock.calls.map(([, init]) => init?.method)).toEqual(["GET"]);
});
