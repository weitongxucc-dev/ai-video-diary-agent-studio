"use client";
import { useContext, useEffect, useRef, useState } from "react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { hasPreflightRepairMarker, MissingPreflightDraft, boundedPreflightReturn, PREFLIGHT_RESOURCE_PATHS, readPreflightDraftScope, resolvePreflightRepairContext, sameDraftScope, savePreflightRepairContext, type PreflightRepairContext } from "@/lib/preflight-draft";
import { WorkbenchRegistry, workspacePageId } from "./workbench/context";
import ui from "./CreateProductionTaskForm.module.css";

export function PreflightDraftReturn() {
  const pathname = usePathname();
  const params = useSearchParams();
  const router = useRouter();
  const workbench = useContext(WorkbenchRegistry);
  const raw = params?.get("return_to") ?? null;
  const revision = useRef(0);
  const [context, setContext] = useState<PreflightRepairContext | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    let active = true; const request = ++revision.current;
    setContext(null); setError(null); setPending(false);
    if (!PREFLIGHT_RESOURCE_PATHS.has(pathname ?? "")) return;
    if (raw !== null && !boundedPreflightReturn(raw, window.location.origin)) { setError("返回创作地址无效，没有回退其他草稿。"); return; }
    async function restore() {
      if (raw === null && !hasPreflightRepairMarker(window.sessionStorage)) return;
      const scope = await readPreflightDraftScope();
      if (!active) return;
      const value = resolvePreflightRepairContext(window.sessionStorage, scope, raw, window.location.origin);
      if (value && raw !== null) savePreflightRepairContext(window.sessionStorage, scope, value.target.draftId, value.draft.template);
      setContext(value);
    }
    void restore().catch(cause => {
      if (active) setError(cause instanceof MissingPreflightDraft ? "当前工作区没有这份创作草稿，或原模板版本已不可用。" : "暂时无法读取创作草稿。");
    });
    return () => { active = false; revision.current = request + 1; };
  }, [raw, pathname, retry]);
  if (!PREFLIGHT_RESOURCE_PATHS.has(pathname ?? "") || (!context && !error)) return null;
  async function goBack() {
    setPending(true);
    const request = revision.current;
    try {
      const scope = await readPreflightDraftScope();
      if (request !== revision.current) return;
      if (!context || !sameDraftScope(scope, context.scope)) return setError("成员或工作区已改变，请切回原工作区再打开草稿。");
      const current = resolvePreflightRepairContext(window.sessionStorage, scope, raw, window.location.origin);
      if (!current || current.target.href !== context.target.href) return setError("要返回的草稿已改变，请先核对原草稿。");
      const target = new URL(current.target.href, window.location.origin);
      // Restore the saved inputs and recheck eligibility after the resource changed.
      workbench?.forget(workspacePageId(target.pathname, target.searchParams));
      router.push(current.target.href);
    } catch { if (request === revision.current) setError("暂时无法打开创作草稿。"); }
    finally { if (request === revision.current) setPending(false); }
  }
  return <span className={ui.returnEntry}>
    {error ? <>
      <span role="alert">{error}</span>
      {(raw === null || boundedPreflightReturn(raw, window.location.origin)) &&
        <button type="button" onClick={() => setRetry(value => value + 1)}>重新核对草稿</button>}
    </> : <button type="button" disabled={pending} onClick={() => void goBack()}>返回创作</button>}
  </span>;
}
