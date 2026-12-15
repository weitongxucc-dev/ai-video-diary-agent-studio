"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { isLocalAuthMode } from "@/lib/auth/routing";
import { ensureLocalMemberIdentity } from "@/lib/local-member-auth";
import { completeOnboarding, getSetupPreflight } from "@/lib/api/runtime";

export type Step = "welcome" | "materials" | "voice" | "person" | "preferences";
export const steps: { id: Step; title: string }[] = [
  { id: "welcome", title: "欢迎" }, { id: "materials", title: "素材" },
  { id: "voice", title: "我的声音" }, { id: "person", title: "人物形象" },
  { id: "preferences", title: "偏好" },
];

function savedStep(key: string) {
  const value = localStorage.getItem(key);
  return steps.find(item => item.id !== "welcome" && item.id === value)?.id;
}

function localProgressKey(memberId: string) {
  return `welcome-step:local:${memberId}`;
}

class SetupError extends Error {}
class StorageError extends SetupError {}

async function checkWorkspaceStorage() {
  const result = await getSetupPreflight("workspace");
  if (result.overall !== "ready") {
    throw new StorageError("无法使用工作区存储，请检查原磁盘是否已连接并允许访问。");
  }
}

async function completeWorkspace() {
  const result = await completeOnboarding();
  if (!result.completed) throw new SetupError("工作区尚未完成初始化，请重试。");
  return result.workspace_id;
}

function failure(cause: unknown) {
  return {
    message: cause instanceof SetupError ? cause.message : "暂时无法确认工作区状态，请稍后重试。",
    storage: cause instanceof StorageError,
  };
}

export function useWelcomeSetup() {
  const { replace, refresh } = useRouter();
  const local = isLocalAuthMode();
  const [step, setStep] = useState<Step>("welcome");
  const [restoring, setRestoring] = useState(local);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ReturnType<typeof failure> | null>(null);
  const [restoreAttempt, setRestoreAttempt] = useState(0);
  const [restoreError, setRestoreError] = useState<ReturnType<typeof failure> | null>(null);

  function retryRestore() {
    setRestoring(true);
    setRestoreError(null);
    setRestoreAttempt(value => value + 1);
  }
  const [progressKey, setProgressKey] = useState<string | null>(null);
  const [consent, setConsent] = useState(false);

  useEffect(() => {
    if (!local) return;
    let active = true;
    let returning = false;
    async function restore() {
      const member = await ensureLocalMemberIdentity();
      if (!active) return;
      if (member.onboarding_complete) {
        if (restoreAttempt > 0) {
          replace("/");
          returning = true;
        }
        return;
      }
      const key = localProgressKey(member.member_id);
      const saved = savedStep(key);
      if (!saved) return;
      await checkWorkspaceStorage();
      if (active) {
        setProgressKey(key);
        setConsent(true);
        setStep(saved);
      }
    }
    void restore().catch(cause => { if (active) setRestoreError(failure(cause)); })
      .finally(() => { if (active && !returning) setRestoring(false); });
    return () => { active = false; };
  }, [local, restoreAttempt, replace]);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      let key: string;
      if (local) {
        const member = await ensureLocalMemberIdentity();
        await checkWorkspaceStorage();
        key = localProgressKey(member.member_id);
      } else {
        key = `welcome-step:${await completeWorkspace()}`;
      }
      const next = savedStep(key) ?? "materials";
      if (local) localStorage.setItem(key, next);
      setProgressKey(key);
      setStep(next);
    } catch (cause) { setError(failure(cause)); }
    finally { setBusy(false); }
  }

  function go(next: Step) {
    if (!progressKey || busy) return;
    localStorage.setItem(progressKey, next);
    setStep(next);
  }

  async function finish() {
    setBusy(true);
    setError(null);
    try {
      let key = progressKey;
      if (local) {
        const member = await ensureLocalMemberIdentity();
        const currentKey = localProgressKey(member.member_id);
        if (key && currentKey !== key) throw new SetupError("本机成员已切换，请重新打开首次设置。");
        await completeWorkspace();
        key = currentKey;
      } else if (!key || step === "welcome") {
        key = `welcome-step:${await completeWorkspace()}`;
      }
      localStorage.removeItem(key);
      replace("/");
      refresh();
    } catch (cause) { setError(failure(cause)); }
    finally { setBusy(false); }
  }

  return { step, restoring, retryRestore, restoreError, busy, error, progressKey, consent, setConsent, start, go, finish };
}
