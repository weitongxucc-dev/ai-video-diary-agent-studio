"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { isLocalAuthMode } from "@/lib/auth/routing";
import { ensureLocalMemberIdentity, readLocalMemberToken, subscribeLocalMemberTokenChanges } from "@/lib/local-member-auth";
import { createClient } from "@/lib/supabase/client";

export function useDialogMember(enabled: boolean, suppliedMember?: string | null, bootstrapLocal = true) {
  const [member, setMember] = useState<string | null>(null);
  const memberRef = useRef<string | null>(null);
  const version = useRef(0);
  const external = suppliedMember !== undefined;
  const externalRef = useRef(external);
  externalRef.current = external;
  const current = enabled ? (external ? suppliedMember : member) : null;
  if ((!enabled || external) && memberRef.current !== current) {
    memberRef.current = current;
    version.current += 1;
  }
  const ownsMember = useCallback((id: string, expectedVersion?: number) =>
    memberRef.current === id && (expectedVersion === undefined || version.current === expectedVersion), []);

  useEffect(() => {
    if (!enabled || external) return;
    let active = true;
    let revision = 0;
    function observe(id: string | null) {
      if (!active) return;
      if (memberRef.current !== id) {
        memberRef.current = id;
        version.current += 1;
      }
      setMember(id);
    }
    let unsubscribe: (() => void) | undefined;
    if (isLocalAuthMode()) {
      let scheduled: number | undefined;
      const readIdentity = () => {
        const attempt = ++revision;
        window.clearTimeout(scheduled);
        observe(null);
        const verify = () => {
          void ensureLocalMemberIdentity().then(identity => {
            if (revision === attempt) observe(identity.member_id);
          }).catch(() => {});
        };
        if (bootstrapLocal) verify();
        // The host initiates anonymous setup outside task dialogue. Let it
        // finish publishing the token before starting a separate identity read.
        else if (readLocalMemberToken()) scheduled = window.setTimeout(verify, 0);
      };
      const unsubscribeToken = subscribeLocalMemberTokenChanges(readIdentity);
      unsubscribe = () => { unsubscribeToken(); window.clearTimeout(scheduled); };
      readIdentity();
    } else {
      try {
        const { data } = createClient().auth.onAuthStateChange((_event, session) => observe(session?.user.id ?? null));
        unsubscribe = () => data.subscription.unsubscribe();
      } catch {
        observe(null);
      }
    }
    return () => {
      active = false;
      unsubscribe?.();
      if (!externalRef.current) {
        memberRef.current = null;
        version.current += 1;
      }
    };
  }, [enabled, external, bootstrapLocal]);

  return { member: current, memberVersion: version.current, ownsMember };
}
