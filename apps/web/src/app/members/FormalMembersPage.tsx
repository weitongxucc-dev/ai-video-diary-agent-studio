"use client";

import { Fragment, useEffect, useState } from "react";
import { AppShell } from "@/components/AppShell";
import { Button } from "@/components/ui/button";
import { readCompanionContext, type CompanionIdentity } from "@/lib/api/companion";
import { createClient } from "@/lib/supabase/client";
import { DeviceInvitationManagement } from "./DeviceInvitationManagement";
import { DeviceMemberRoster } from "./DeviceMemberRoster";

type IdentityState =
  | { status: "loading" | "unavailable" | "signed_out" }
  | { status: "ready"; identity: CompanionIdentity; scope: AbortSignal; revision: number };

export function FormalMembersPage() {
  const [state, setState] = useState<IdentityState>({ status: "loading" });
  const [retry, setRetry] = useState(0);

  useEffect(() => {
    let revision = 0;
    let currentMember: string | null = null;
    let scope: AbortController | undefined;
    let unsubscribe: (() => void) | undefined;
    function readIdentity() {
      scope?.abort();
      const request = ++revision;
      setState({ status: "loading" });
      void readCompanionContext().then(({ member_id, device_id, workspace_id, name, role }) => {
        if (request !== revision) return;
        currentMember = member_id;
        scope = new AbortController();
        setState({ status: "ready", identity: { member_id, device_id, workspace_id, name, role }, scope: scope.signal, revision: request });
      }, () => {
        if (request === revision) setState({ status: "unavailable" });
      });
    }

    try {
      const { data } = createClient().auth.onAuthStateChange((event, session) => {
        if (event === "INITIAL_SESSION") return;
        if (event === "SIGNED_OUT") {
          ++revision;
          scope?.abort();
          currentMember = null;
          setState({ status: "signed_out" });
        } else if (session && session.user.id !== currentMember) {
          const request = ++revision;
          scope?.abort();
          currentMember = null;
          setState({ status: "loading" });
          queueMicrotask(() => { if (request === revision) readIdentity(); });
        }
      });
      unsubscribe = () => data.subscription.unsubscribe();
      readIdentity();
    } catch {
      setState({ status: "unavailable" });
    }
    return () => { ++revision; scope?.abort(); unsubscribe?.(); };
  }, [retry]);

  return (
    <AppShell>
      <section className="workspace-main" aria-labelledby="formal-members-title">
        <h1 id="formal-members-title">成员与空间</h1>
        {state.status === "loading" ? <p role="status">正在确认当前成员身份…</p> : null}
        {state.status === "unavailable" ? <>
          <p role="alert">暂时无法确认当前成员身份。请重新读取。</p>
          <Button type="button" onClick={() => setRetry(value => value + 1)}>重新读取身份</Button>
        </> : null}
        {state.status === "signed_out" ? <p><a href="/signin">重新登录</a>后可查看成员身份。</p> : null}
        {state.status === "ready" ? <>
          <p>当前身份：<strong>{state.identity.name ?? "已确认账号"}</strong> · {state.identity.role === "owner" ? "设备主账号" : "设备成员"}</p>
          {state.identity.role === "owner" ? <Fragment key={state.revision}>
            <DeviceMemberRoster identity={state.identity} scope={state.scope} />
            <DeviceInvitationManagement identity={state.identity} scope={state.scope} />
          </Fragment> : null}
        </> : null}
      </section>
    </AppShell>
  );
}
