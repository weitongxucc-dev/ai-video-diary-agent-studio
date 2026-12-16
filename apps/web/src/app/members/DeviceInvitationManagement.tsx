"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { Button } from "@/components/ui/button";
import Image from "next/image";
import { readCompanionContext, type CompanionIdentity } from "@/lib/api/companion";
import styles from "./DeviceInvitationManagement.module.css";
import type { CompanionInvitationResult, CompanionStatus } from "@/lib/directoryPicker";
import { InvitationRequestError, issueDeviceInvite, reserveMemberSpace, revokeDeviceInvite, type DeviceInvite } from "./device-invitations";

type Action = "issue" | "show" | "revoke";
type InviteState = { receipt: DeviceInvite; image?: string; revocation?: "unconfirmed" | "rejected" | "revoked" };

type DesktopInvitation = (input: {
  purpose: "invite"; token: string; expires_at: string; workspace_id: string;
}) => Promise<CompanionInvitationResult>;

function invitationBridge() {
  const bridge = window.electronAPI;
  if (typeof bridge?.companionStatus !== "function" || typeof bridge.companionInvitation !== "function") return null;
  // The native companion gateway accepts both pair and invite. The shared Web
  // declaration currently describes only the settings page's pairing caller.
  const invitation = bridge.companionInvitation as unknown as DesktopInvitation;
  return { status: bridge.companionStatus, invitation };
}

function hostEndpoint(status: CompanionStatus | null, deviceId: string) {
  return status?.device_id === deviceId && status.enabled && status.endpoint?.startsWith("https://") ? status.endpoint : null;
}

const ACTION_LABELS = { issue: "正在生成邀请…", show: "正在读取邀请二维码…", revoke: "正在撤销邀请…" };

export function DeviceInvitationManagement({ identity, scope }: { identity: CompanionIdentity; scope: AbortSignal }) {
  const [host, setHost] = useState<"checking" | "browser" | "unavailable" | "ready">("checking");
  const [hostCheck, setHostCheck] = useState(0);
  const [name, setName] = useState("");
  const [target, setTarget] = useState<string | null>(null);
  const [invite, setInvite] = useState<InviteState | null>(null);
  const [blocked, setBlocked] = useState(false);
  const [expired, setExpired] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState<string | null>(null);
  const running = useRef<Action | null>(null);
  const revokeButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    const bridge = invitationBridge();
    if (!bridge) {
      setHost("browser");
      return;
    }
    let current = true;
    setHost("checking");
    void bridge.status().then(
      status => { if (current && !scope.aborted) setHost(hostEndpoint(status, identity.device_id) ? "ready" : "unavailable"); },
      () => { if (current && !scope.aborted) setHost("unavailable"); },
    );
    return () => { current = false; };
  }, [hostCheck, identity.device_id, scope]);

  const expiry = invite?.receipt.expires_at;
  useEffect(() => {
    if (!expiry) return;
    const timer = window.setTimeout(() => setExpired(true), Math.max(0, Date.parse(expiry) - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expiry]);

  async function perform(action: Action) {
    if (scope.aborted || running.current) return;
    if (action === "issue" && (blocked || invite || (!target && !name.trim()))) return;
    if (action !== "issue" && (!invite || invite.revocation === "revoked")) return;
    if (action === "show" && invite?.revocation) return;

    running.current = action;
    setBusy(action);
    setError(null);
    let stage: "identity" | "host" | "reserve" | "issue" | "qr" | "revoke" = "identity";
    let receipt = invite?.receipt;
    try {
      const context = await readCompanionContext(identity);
      if (scope.aborted) return;
      if (context.role !== "owner") {
        setError("当前身份无法管理此设备的邀请。请重新打开成员页核对。");
        return;
      }
      if (action === "revoke" && receipt) {
        stage = "revoke";
        setInvite({ receipt, revocation: "unconfirmed" });
        await revokeDeviceInvite(context, scope, receipt.id);
        if (!scope.aborted) setInvite({ receipt, revocation: "revoked" });
        return;
      }

      stage = "host";
      const bridge = invitationBridge();
      const endpoint = bridge ? hostEndpoint(await bridge.status(), context.device_id) : null;
      if (scope.aborted) return;
      if (!bridge || !endpoint) {
        setHost("unavailable");
        setError("请在设置中开启这台电脑的手机连接，再重新读取。");
        return;
      }
      if (action === "issue") {
        let workspace = target;
        if (!workspace) {
          stage = "reserve";
          workspace = await reserveMemberSpace(context, scope, name.trim());
          if (scope.aborted) return;
          setTarget(workspace);
        }
        stage = "issue";
        receipt = await issueDeviceInvite(context, scope, workspace);
        if (scope.aborted) return;
        setInvite({ receipt });
      }

      stage = "qr";
      if (!receipt) return;
      if (Date.parse(receipt.expires_at) <= Date.now()) {
        setExpired(true);
        return;
      }
      const result = await bridge.invitation({
        purpose: "invite", token: receipt.token, expires_at: receipt.expires_at, workspace_id: receipt.target_workspace_id,
      });
      if (scope.aborted) return;
      const { payload, qr_data_url: image } = result;
      if (payload.type !== "yaohe-companion" || payload.version !== 1 || payload.purpose !== "invite" ||
          payload.device_id !== context.device_id || payload.endpoint !== endpoint ||
          payload.workspace_id !== receipt.target_workspace_id || payload.token !== receipt.token ||
          payload.expires_at !== receipt.expires_at || !image.startsWith("data:image/png;base64,")) {
        setError("二维码与这份邀请不符。请重新读取这份邀请的二维码。");
        return;
      }
      setInvite({ receipt, image });
    } catch (cause) {
      if (scope.aborted) return;
      const rejected = cause instanceof InvitationRequestError && cause.outcome === "rejected";
      if (stage === "reserve" || stage === "issue") {
        if (!rejected) setBlocked(true);
        if (stage === "reserve") {
          setError(rejected
            ? "成员空间未预留。请确认当前账号和设备状态后重试。"
            : "无法确认成员空间是否已预留。此页无法查回原操作，请勿重复预留。");
        } else {
          setError(rejected
            ? "邀请未签发。可以在已预留的空间中重试。"
            : "无法确认邀请是否已签发。此页无法查回原操作，请勿重新签发。");
        }
      } else if (stage === "revoke" && receipt) {
        const accepted = rejected && cause.status === 409;
        setInvite({ receipt, revocation: accepted ? "rejected" : "unconfirmed" });
        setError(accepted
          ? "这份邀请已被使用。撤销邀请无法移除已加入的成员。"
          : "暂时无法确认邀请是否已撤销。可再次核对并撤销同一份邀请。");
      } else if (stage === "qr") {
        setError("邀请已签发，暂时无法显示二维码。请重新读取这份邀请的二维码。");
      } else {
        setError("暂时无法确认当前账号或手机连接。请检查后重试。");
      }
    } finally {
      running.current = null;
      if (!scope.aborted) setBusy(null);
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    void perform("issue");
  }

  function newInvitation() {
    setInvite(null);
    setTarget(null);
    setName("");
    setExpired(false);
    setError(null);
  }

  const complete = invite?.revocation === "revoked" || invite?.revocation === "rejected" || (expired && !invite?.revocation);
  return <section className={styles.panel} aria-labelledby="device-invitations-heading">
    <h2 id="device-invitations-heading">设备邀请</h2>
    {host === "checking" ? <p role="status">正在读取手机连接…</p> : null}
    {host === "browser" ? <p>请在曜核桌面版打开此页管理设备邀请。</p> : null}
    {host === "unavailable" ? <>
      <p>请在<a href="/settings?section=creators">手机连接设置</a>确认这台电脑的连接，再回来读取。</p>
      <Button type="button" variant="outline" onClick={() => setHostCheck(value => value + 1)}>重新读取手机连接</Button>
    </> : null}
    {busy ? <p role="status">{ACTION_LABELS[busy]}</p> : null}
    {error ? <p role="alert">{error}</p> : null}
    {!invite && host === "ready" ? <form className={styles.form} onSubmit={submit}>
      <p>为新成员预留独立空间，并生成一小时内可用的邀请二维码。请在此页出示二维码，离开后无法从此页找回。</p>
      <label htmlFor="device-invite-space">成员空间名称</label>
      <input id="device-invite-space" value={name} maxLength={80} required
        readOnly={Boolean(target || busy || blocked)} onChange={event => setName(event.target.value)} />
      <Button type="submit" disabled={Boolean(busy || blocked || !name.trim())}>{target ? "为此空间生成邀请" : "生成设备邀请"}</Button>
    </form> : null}
    {invite ? <>
      <h3>{name}</h3>
      {invite.revocation === "revoked" ? <p role="status">邀请已撤销。</p> : null}
      {expired && !invite.revocation ? <p role="status">邀请已过期。</p> : null}
      {!complete && !invite.revocation ? <>
        {invite.image ? <Image className={styles.code} src={invite.image} width={240} height={240} unoptimized alt="新成员加入此设备的邀请二维码" /> : null}
        <p>邀请有效至 <time dateTime={invite.receipt.expires_at}>{new Date(invite.receipt.expires_at).toLocaleString("zh-CN")}</time>。请让新成员在同一网络用曜核手机版扫描。</p>
        {!invite.image && host === "ready" ? <Button type="button" disabled={Boolean(busy)} onClick={() => void perform("show")}>重新读取邀请二维码</Button> : null}
      </> : null}
      {!complete ? <Button ref={revokeButton} type="button" variant="outline" disabled={Boolean(busy)}
        onClick={() => setConfirm(true)}>{invite.revocation ? "重新撤销原邀请" : "撤销邀请"}</Button> : null}
      {complete ? <Button type="button" variant="outline" onClick={newInvitation}>邀请另一位成员</Button> : null}
    </> : null}
    {confirm ? <HomeCardDialog kind="confirmation" title="撤销这份邀请？" anchor={revokeButton} onClose={() => setConfirm(false)}
      footer={<><Button type="button" variant="outline" data-card-cancel onClick={() => setConfirm(false)}>取消</Button>
        <Button type="button" onClick={() => { setConfirm(false); void perform("revoke"); }}>确认撤销邀请</Button></>}>
      <p>撤销后，这份邀请将无法用于加入设备。已加入的成员仍保有原权限。</p>
    </HomeCardDialog> : null}
  </section>;
}
