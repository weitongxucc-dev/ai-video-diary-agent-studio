"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { HomeCardDialog } from "@/components/HomeCardDialog";
import { Button } from "@/components/ui/button";
import { readCompanionContext, type CompanionIdentity } from "@/lib/api/companion";
import { DeviceAccountRequestError } from "./device-account-request";
import { listDeviceMembers, revokeDeviceMember, type DeviceMember, type DeviceMemberGrant } from "./device-members";
import {
  MemberRevocationProgressError, memberRevocationKey, readMemberRevocation, withMemberRevocation,
} from "./member-revocation-progress";
import styles from "./DeviceMemberRoster.module.css";

type RosterAction =
  | { kind: "remove"; member: DeviceMember }
  | { kind: "finish-waiting"; grant: DeviceMemberGrant };

function matchesGrant(member: DeviceMemberGrant | undefined, grant: DeviceMemberGrant) {
  return member?.member_id === grant.member_id && member.revision === grant.revision;
}

function displayName(member: DeviceMember) {
  return member.name?.trim() || (member.role === "owner" ? "当前账号" : "未命名成员");
}

function nameIsUnambiguous(member: DeviceMember, roster: DeviceMember[]) {
  return roster.filter(item => item.role === "member" && displayName(item) === displayName(member)).length === 1;
}

function rosterError(cause: unknown) {
  if (cause instanceof DeviceAccountRequestError) {
    if (cause.status === 401) return "登录已失效，请重新登录后读取成员名册。";
    if (cause.status === 403) return "当前账号无法查看此设备的成员名册。";
    if (cause.status === 404) return "此设备暂时无法提供成员名册。请确认桌面版本和服务状态。";
  }
  return "暂时无法读取此设备的成员名册，请重新读取。";
}

export function DeviceMemberRoster({ identity, scope }: { identity: CompanionIdentity; scope: AbortSignal }) {
  const [roster, setRoster] = useState<DeviceMember[] | null>(null);
  const [pending, setPending] = useState<DeviceMemberGrant | null>(null);
  const [progressUnavailable, setProgressUnavailable] = useState(false);
  const [selected, setSelected] = useState<DeviceMember | null>(null);
  const [busy, setBusy] = useState<"reading" | "removing" | null>("reading");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const running = useRef(false);
  const anchor = useRef<HTMLButtonElement | null>(null);

  const run = useCallback(async (action?: RosterAction) => {
    if (scope.aborted || running.current) return;
    running.current = true;
    setBusy("reading");
    setSelected(null);
    setError(null);
    setNotice(null);
    try {
      const context = await readCompanionContext(identity);
      scope.throwIfAborted();
      if (context.role !== "owner") throw new DeviceAccountRequestError("rejected", 403);

      async function readRoster() {
        setBusy("reading");
        const current = await listDeviceMembers(context, scope);
        scope.throwIfAborted();
        setRoster(current);
        return current;
      }

      let saved: DeviceMemberGrant | null;
      try {
        saved = readMemberRevocation(context);
      } catch (cause) {
        if (!action) await readRoster();
        throw cause;
      }
      setPending(saved);
      setProgressUnavailable(false);
      if (!action && !saved) {
        await readRoster();
        return;
      }

      await withMemberRevocation(context, scope, async (original, save) => {
        function remember(value: DeviceMemberGrant | null) {
          save(value);
          setPending(value);
        }

        function reconcile(grant: DeviceMemberGrant, current: DeviceMember[]) {
          const member = current.find(item => item.member_id === grant.member_id);
          if (matchesGrant(member, grant)) return;
          remember(null);
          setNotice(member
            ? "该成员的设备访问记录已变化，请查看当前名册。"
            : "当前名册中已无原成员的设备访问记录。");
        }

        setPending(original);
        const current = await readRoster();
        if (action?.kind === "finish-waiting") {
          if (!original || !matchesGrant(original, action.grant)) {
            setError("待核查的移除已变化，请查看当前名册。");
            return;
          }
          if (!current.some(member => matchesGrant(member, original))) {
            reconcile(original, current);
            return;
          }
          remember(null);
          setNotice("已结束等待。原移除操作仍有可能完成，请勿重复提交该成员的移除。");
          return;
        }
        if (original) {
          reconcile(original, current);
          return;
        }
        if (!action) return;
        const target = action.member;
        const member = current.find(item => item.member_id === target.member_id);
        if (!member || member.role !== "member" || member.revision !== target.revision
          || displayName(member) !== displayName(target) || !nameIsUnambiguous(member, current)) {
          setError("成员信息已变化。请查看当前名册后再选择。");
          return;
        }

        const grant = { member_id: member.member_id, revision: member.revision };
        remember(grant);
        setBusy("removing");
        let revoked: boolean;
        try {
          revoked = await revokeDeviceMember(context, scope, grant);
        } catch (cause) {
          scope.throwIfAborted();
          if (cause instanceof DeviceAccountRequestError && cause.outcome === "rejected") {
            remember(null);
            if (cause.status === 401 || cause.status === 403) throw cause;
            setError("这次移除未生效。请核对当前名册。");
            await readRoster();
            return;
          }
          reconcile(grant, await readRoster());
          return;
        }
        scope.throwIfAborted();
        if (revoked) {
          remember(null);
          setNotice(`${displayName(member)}的设备访问已移除。`);
          await readRoster();
        } else {
          reconcile(grant, await readRoster());
        }
      });
    } catch (cause) {
      if (scope.aborted) return;
      if (cause instanceof MemberRevocationProgressError) {
        setError("暂时无法核对本机的移除记录。请重新读取，确认前请勿再次提交。");
        setProgressUnavailable(true);
      } else {
        setRoster(null);
        setError(rosterError(cause));
      }
    } finally {
      running.current = false;
      if (!scope.aborted) setBusy(null);
    }
  }, [identity, scope]);

  useEffect(() => {
    void run();
    function onStorage(event: StorageEvent) {
      if (event.key !== memberRevocationKey(identity) && event.key !== null) return;
      setSelected(null);
      void run();
    }
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, [identity, run]);

  const hasOtherMembers = roster?.some(member => member.role === "member");
  const hasAmbiguousMembers = roster?.some(member => member.role === "member" && !nameIsUnambiguous(member, roster));
  const pendingMember = pending && roster?.find(member => matchesGrant(member, pending));
  const mayManage = Boolean(roster && !busy && !pending && !progressUnavailable);
  return <section className={styles.roster} aria-labelledby="device-member-roster-heading">
    <h2 id="device-member-roster-heading">设备成员名册</h2>
    {notice ? <p role="status">{notice}</p> : null}
    {error ? <p role="alert">{error}</p> : null}
    {busy ? <p role="status">{busy === "removing" ? "正在移除设备访问…" : "正在核查设备成员…"}</p> : null}
    {pending && !busy ? <p role="status">
      上一次移除结果尚未确认。{pendingMember
        ? `名册显示「${displayName(pendingMember)}」目前仍可访问此设备。原移除操作仍有可能完成。`
        : "其他移除操作暂缓。"}
    </p> : null}
    {roster ? <>
      {!hasOtherMembers ? <p>目前只有主账号拥有此设备的访问权限。</p> : null}
      {hasAmbiguousMembers ? <p>有同名成员，暂无法确认移除对象。</p> : null}
      <ul className={styles.list}>
        {roster.map(member => {
          const name = displayName(member);
          const unambiguous = nameIsUnambiguous(member, roster);
          return <li className={styles.member} key={member.member_id}>
            <span><strong>{name}</strong> · {member.role === "owner" ? "设备主账号" : "设备成员"}</span>
            {member.role === "member" && unambiguous ? <Button type="button" variant="outline" disabled={!mayManage}
              aria-label={`移除${name}的设备访问`}
              onClick={event => { anchor.current = event.currentTarget; setSelected(member); }}>移除设备访问</Button> : null}
          </li>;
        })}
      </ul>
    </> : null}
    <Button type="button" variant="outline" disabled={Boolean(busy)} onClick={() => void run()}
      aria-label={pending ? "重新核查成员名册" : "重新读取成员名册"}>
      {pending ? "重新核查" : "重新读取"}
    </Button>
    {pending && pendingMember && !busy && !progressUnavailable
      ? <Button type="button" variant="ghost" onClick={() => void run({ kind: "finish-waiting", grant: pending })}>
        结束等待，继续管理成员
      </Button> : null}
    {selected && mayManage ? <HomeCardDialog kind="confirmation" title={`移除「${displayName(selected)}」的设备访问？`}
      anchor={anchor} onClose={() => setSelected(null)}
      footer={<><Button type="button" variant="outline" data-card-cancel onClick={() => setSelected(null)}>取消</Button>
        <Button type="button" onClick={() => { setSelected(null); void run({ kind: "remove", member: selected }); }}>确认移除设备访问</Button></>}>
      <p>移除后，该账号将不能继续使用此设备。已保存的内容会保留。该账号目前无法自行重新加入。</p>
    </HomeCardDialog> : null}
  </section>;
}
