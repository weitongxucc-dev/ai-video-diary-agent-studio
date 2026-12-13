"use client";

import { useEffect, useRef, useState } from "react";
import { getRuntimeSettings } from "@/lib/api";
import { assistantSendAccess, type AssistantSendAccess } from "@/lib/llm-providers";

type Snapshot = { workspace: string; access: AssistantSendAccess };

export function useAssistantSendAccess(workspace: string | null) {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const current = useRef<{
    workspace: string;
    access: AssistantSendAccess;
    reserved: boolean;
    read: (allowFirstSend: boolean) => void;
  } | null>(null);

  useEffect(() => {
    if (!workspace) return;
    const scope: NonNullable<typeof current.current> = {
      workspace, access: "blocked", reserved: false,
      read(allowFirstSend) {
        void getRuntimeSettings().then(runtime => {
          if (current.current !== scope) return;
          const access = assistantSendAccess(runtime);
          scope.access = !allowFirstSend && access === "first-send" ? "blocked" : access;
          setSnapshot({ workspace, access: scope.access });
        }).catch(() => {
          if (current.current === scope) setSnapshot({ workspace, access: "blocked" });
        });
      },
    };
    current.current = scope;
    setSnapshot(null);
    scope.read(true);
    return () => { current.current = null; };
  }, [workspace]);

  function reserve() {
    const scope = current.current;
    if (!scope || scope.workspace !== workspace || scope.access === "blocked" || scope.reserved) return null;
    const provisional = scope.access === "first-send";
    if (provisional) scope.reserved = true;
    const isCurrent = () => current.current === scope;
    return {
      isCurrent,
      finish(dispatched: boolean) {
        if (!provisional || !isCurrent()) return;
        scope.reserved = false;
        if (!dispatched) return;
        scope.access = "blocked";
        setSnapshot({ workspace: scope.workspace, access: "blocked" });
        scope.read(false);
      },
    };
  }

  return { configured: snapshot?.workspace === workspace && snapshot.access !== "blocked", reserve };
}
