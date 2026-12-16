"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import Image from "next/image";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { Button } from "@/components/ui/button";
import { readCompanionContext, type CompanionIdentity } from "@/lib/api/companion";
import type { CompanionInvitationResult, CompanionStatus } from "@/lib/directoryPicker";
import { DeviceAccountRequestError } from "./device-account-request";
import { issueDeviceInvite, reserveMemberSpace, revokeDeviceInvite, type DeviceInvite } from "./device-invitations";
import {
  InvitationProgressError, invitationProgressKey, readInvitationProgress, withInvitationProgress,
  type InvitationProgress, type IssuedInvitation,
} from "./invitation-progress";
import styles from "./DeviceInvitationManagement.module.css";

type Action = "issue" | "show" | "revoke" | "next";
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

function isRejected(cause: unknown): cause is DeviceAccountRequestError {
  return cause instanceof DeviceAccountRequestError && cause.outcome === "rejected";
}

function canStartAnother(issued: IssuedInvitation) {
  return issued.revocation === "used" || issued.revocation === "revoked" ||
    (!issued.revocation && Date.parse(issued.expiresAt) <= Date.now());
}

const ACTION_LABELS = {
  issue: "正在生成邀请…", show: "正在读取邀请二维码…", revoke: "正在撤销邀请…", next: "正在读取邀请记录…",
};

export function DeviceInvitationManagement({ identity, scope }: { identity: CompanionIdentity; scope: AbortSignal }) {
  const [host, setHost] = useState<"checking" | "browser" | "unavailable" | "ready">("checking");
  const [hostCheck, setHostCheck] = useState(0);
  const [name, setName] = useState("");
  const [progress, setProgress] = useState<InvitationProgress | null | undefined>(undefined);
  const [journalUnavailable, setJournalUnavailable] = useState(false);
  const [qr, setQr] = useState<{ receipt: DeviceInvite; image?: string } | null>(null);
  const [expiredId, setExpiredId] = useState<string | null>(null);
  const [confirmInviteId, setConfirmInviteId] = useState<string | null>(null);
  const [busy, setBusy] = useState<Action | null>(null);
  const [error, setError] = useState<string | null>(null);
  const running = useRef<Action | null>(null);
  const revokeButton = useRef<HTMLButtonElement>(null);
  const issued = progress?.step === "issued" ? progress : null;
  const activeQr = issued && qr?.receipt.id === issued.id ? qr : null;

  useEffect(() => {
    function read() {
      if (scope.aborted) return;
      try {
        const current = readInvitationProgress(identity);
        setProgress(current);
        setConfirmInviteId(id => current?.step === "issued" && current.id === id && !canStartAnother(current) ? id : null);
        setJournalUnavailable(false);
      } catch {
        setConfirmInviteId(null);
        setJournalUnavailable(true);
      }
    }
    function onStorage(event: StorageEvent) {
      if ((event.key === null || event.key === invitationProgressKey(identity)) && !running.current) read();
    }
    read();
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [identity, scope]);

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

  const expiry = issued?.expiresAt;
  const issuedId = issued?.id;
  useEffect(() => {
    if (!expiry || !issuedId) return;
    const timer = window.setTimeout(() => setExpiredId(issuedId), Math.max(0, Date.parse(expiry) - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expiry, issuedId]);

  const pending = progress?.step === "reserving" || progress?.step === "issuing";
  const canIssue = !journalUnavailable && !issued && !pending && progress !== undefined;
  const expired = issuedId != null && expiredId === issuedId;
  const complete = issued?.revocation === "revoked" || issued?.revocation === "used" || (expired && !issued?.revocation);

  async function perform(...[action, expectedId]: ["issue"] | [Exclude<Action, "issue">, string]) {
    if (scope.aborted || running.current || journalUnavailable) return;
    if (action === "issue" && (!canIssue || (progress === null && !name.trim()))) return;
    if (action !== "issue" && issued?.id !== expectedId) return;

    running.current = action;
    setBusy(action);
    setError(null);
    let makingQr = false;
    try {
      const context = await readCompanionContext(identity);
      if (scope.aborted) return;
      if (context.role !== "owner") {
        setError("当前身份无法管理此设备的邀请。请重新打开成员页核对。");
        return;
      }

      const bridge = invitationBridge();
      const needsQr = action === "issue" || action === "show";
      const endpoint = needsQr && bridge ? hostEndpoint(await bridge.status(), context.device_id) : null;
      if (scope.aborted) return;
      if (needsQr && (!bridge || !endpoint)) {
        setHost("unavailable");
        setError("请在设置中开启这台电脑的手机连接，再重新读取。");
        return;
      }

      const receipt = await withInvitationProgress(context, scope, async (current, save) => {
        function remember(next: InvitationProgress | null) {
          save(next);
          if (!scope.aborted) setProgress(next);
        }

        if (action === "issue") {
          const expectedTarget = progress?.step === "reserved" ? progress.target : undefined;
          if ((current && current.step !== "reserved") || current?.target !== expectedTarget) {
            setProgress(current);
            setError("邀请记录已变化，请核对当前记录后再操作。");
            return;
          }
          const currentName = current?.name ?? name.trim();
          let target = current?.target;
          if (!target) {
            remember({ step: "reserving", name: currentName });
            try {
              target = await reserveMemberSpace(context, scope, currentName);
            } catch (cause) {
              if (!scope.aborted && isRejected(cause)) {
                remember(null);
                setError("成员空间未预留。请确认当前账号和设备状态后重试。");
              }
              return;
            }
            if (scope.aborted) return;
            remember({ step: "reserved", name: currentName, target });
          }
          remember({ step: "issuing", name: currentName, target });
          let receipt: DeviceInvite;
          try {
            receipt = await issueDeviceInvite(context, scope, target);
          } catch (cause) {
            if (!scope.aborted && isRejected(cause)) {
              remember({ step: "reserved", name: currentName, target });
              setError("邀请未签发。可以在已预留的空间中重试。");
            }
            return;
          }
          if (scope.aborted) return;
          remember({ step: "issued", name: currentName, id: receipt.id, expiresAt: receipt.expires_at });
          return receipt;
        }

        if (current?.step !== "issued" || current.id !== expectedId) {
          setProgress(current);
          setError("邀请记录已变化，请核对当前记录。");
          return;
        }
        if (action === "next") {
          if (!canStartAnother(current)) return;
          remember(null);
          setName("");
          setQr(null);
          setExpiredId(null);
          return;
        }
        if (action === "show") {
          if (!current.revocation && !canStartAnother(current)) return activeQr?.receipt;
          setProgress(current);
          return;
        }
        if (canStartAnother(current)) {
          setProgress(current);
          return;
        }
        remember({ ...current, revocation: "unconfirmed" });
        setQr(null);
        try {
          await revokeDeviceInvite(context, scope, current.id);
        } catch (cause) {
          if (!scope.aborted && isRejected(cause) && cause.status === 409) remember({ ...current, revocation: "used" });
          return;
        }
        if (!scope.aborted) remember({ ...current, revocation: "revoked" });
      });

      if (scope.aborted || !receipt || !bridge || !endpoint) return;
      setQr({ receipt });
      makingQr = true;
      if (Date.parse(receipt.expires_at) <= Date.now()) {
        setExpiredId(receipt.id);
        return;
      }
      const result = await bridge.invitation({
        purpose: "invite", token: receipt.token, expires_at: receipt.expires_at, workspace_id: receipt.target_workspace_id,
      });
      if (scope.aborted) return;
      const latest = readInvitationProgress(context);
      if (latest?.step !== "issued" || latest.id !== receipt.id || latest.revocation) return;
      const { payload, qr_data_url: image } = result;
      if (payload.type !== "yaohe-companion" || payload.version !== 1 || payload.purpose !== "invite" ||
          payload.device_id !== context.device_id || payload.endpoint !== endpoint ||
          payload.workspace_id !== receipt.target_workspace_id || payload.token !== receipt.token ||
          payload.expires_at !== receipt.expires_at || !image.startsWith("data:image/png;base64,")) {
        setError("二维码与这份邀请不符。请重新读取这份邀请的二维码。");
        return;
      }
      setQr({ receipt, image });
    } catch (cause) {
      if (scope.aborted) return;
      if (cause instanceof InvitationProgressError) {
        setError("暂时无法核对本机邀请记录。请稍后重新打开此页，确认前请勿重复提交。");
      } else if (makingQr) {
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

  return <section className={styles.panel} aria-labelledby="device-invitations-heading">
    <h2 id="device-invitations-heading">设备邀请</h2>
    {host === "checking" ? <p role="status">正在读取手机连接…</p> : null}
    {host === "browser" ? <p>请在曜核桌面版打开此页管理设备邀请。</p> : null}
    {host === "unavailable" ? <>
      <p>请在<a href="/settings?section=creators">手机连接设置</a>确认这台电脑的连接，再回来读取。</p>
      <Button type="button" variant="outline" onClick={() => setHostCheck(value => value + 1)}>重新读取手机连接</Button>
    </> : null}
    {busy ? <p role="status">{ACTION_LABELS[busy]}</p> : null}
    {error && !pending ? <p role="alert">{error}</p> : null}
    {journalUnavailable ? <p role="alert">无法读取本机邀请记录。请重新打开此页，确认前请勿重复提交。</p> : null}
    {pending && !busy ? <p role="alert">
      {progress.step === "reserving" ? "无法确认成员空间是否已预留。" : "无法确认邀请是否已签发。"}
      本机已保留这次操作的记录。此页无法查回结果，请联系曜核支持核查，确认前请勿重复提交。
    </p> : null}
    {canIssue && host === "ready" ? <form className={styles.form} onSubmit={submit}>
      <p>为新成员预留独立空间，并生成一小时内可用的邀请二维码。请在此页出示二维码，离开后无法从此页找回。</p>
      <label htmlFor="device-invite-space">成员空间名称</label>
      <input id="device-invite-space" value={progress?.name ?? name} maxLength={80} required
        readOnly={Boolean(progress || busy)} onChange={event => setName(event.target.value)} />
      <Button type="submit" disabled={Boolean(busy || !(progress?.name ?? name).trim())}>{progress ? "为此空间生成邀请" : "生成设备邀请"}</Button>
    </form> : null}
    {issued ? <>
      <h3>{issued.name}</h3>
      {issued.revocation === "revoked" ? <p role="status">邀请已撤销。</p> : null}
      {issued.revocation === "used" ? <p role="alert">这份邀请已被使用。撤销邀请无法移除已加入的成员。</p> : null}
      {issued.revocation === "unconfirmed" && !busy ? <p role="alert">暂时无法确认邀请是否已撤销。可再次核对并撤销同一份邀请。</p> : null}
      {expired && !issued.revocation ? <p role="status">邀请已过期。</p> : null}
      {!complete && !issued.revocation ? <>
        {activeQr?.image ? <Image className={styles.code} src={activeQr.image} width={240} height={240} unoptimized alt="新成员加入此设备的邀请二维码" /> : null}
        <p>邀请有效至 <time dateTime={issued.expiresAt}>{new Date(issued.expiresAt).toLocaleString("zh-CN")}</time>。
          {activeQr ? "请让新成员在同一网络用曜核手机版扫描。" : "此页已保留原邀请记录，重开后无法找回二维码。"}
        </p>
        {activeQr && !activeQr.image && host === "ready" ? <Button type="button" disabled={Boolean(busy)} onClick={() => void perform("show", issued.id)}>重新读取邀请二维码</Button> : null}
      </> : null}
      {!complete ? <Button ref={revokeButton} type="button" variant="outline" disabled={Boolean(busy || journalUnavailable)}
        onClick={() => setConfirmInviteId(issued.id)}>{issued.revocation ? "重新撤销原邀请" : "撤销邀请"}</Button> : null}
      {complete ? <Button type="button" variant="outline" disabled={Boolean(busy || journalUnavailable)} onClick={() => void perform("next", issued.id)}>邀请另一位成员</Button> : null}
    </> : null}
    {confirmInviteId && confirmInviteId === issued?.id && !complete && !journalUnavailable ? <HomeCardDialog
      kind="confirmation" title={`撤销「${issued.name}」的邀请？`} anchor={revokeButton} onClose={() => setConfirmInviteId(null)}
      footer={<><Button type="button" variant="outline" data-card-cancel onClick={() => setConfirmInviteId(null)}>取消</Button>
        <Button type="button" onClick={() => { setConfirmInviteId(null); void perform("revoke", confirmInviteId); }}>确认撤销邀请</Button></>}>
      <p>撤销后，这份邀请将无法用于加入设备。已加入的成员仍保有原权限。</p>
    </HomeCardDialog> : null}
  </section>;
}
