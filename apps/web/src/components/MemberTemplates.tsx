"use client";

import Link from "next/link";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { isLocalAuthMode } from "@/lib/auth/routing";
import type { VideoTemplate } from "@/lib/types";
import { getContentTemplates } from "@/lib/api";
import { ensureLocalMemberIdentity, readLocalMemberToken } from "@/lib/local-member-auth";
import { readVideoTemplateCatalog, readVideoTemplateVersion, VideoTemplateRequestError } from "@/lib/video-template-api";
import type { CreateProductionTaskFormProps } from "./CreateProductionTaskForm";
import { TemplateLibraryWorkspace } from "./TemplateLibraryWorkspace";
import { WorkbenchCreationDraftForm } from "./workbench/WorkbenchCreationDraftForm";
import { WorkspacePageContext, useWorkspacePage } from "./workbench/context";

function useMemberTemplateRead<T>(visible: boolean, read: () => Promise<T>, initial?: T) {
  const [result, setResult] = useState<T | null>();
  const [status, setStatus] = useState<"checking" | "ready" | "unavailable" | "denied">(initial === undefined ? "checking" : "ready");
  const [attempt, setAttempt] = useState(0);
  const freshFromServer = useRef(initial !== undefined);
  // A retained tab may have lost access while hidden. Disable its previous
  // result before paint, but keep unsaved draft inputs mounted during the read.
  useLayoutEffect(() => {
    if (!visible) {
      freshFromServer.current = false;
      setStatus("checking");
      return;
    }
    if (freshFromServer.current) return;
    setStatus("checking");
    let current = true;
    async function load() {
      // The diagnostic backend treats requests without the browser's member
      // token as the device owner.
      if (isLocalAuthMode() && !readLocalMemberToken()) {
        await ensureLocalMemberIdentity();
        if (!readLocalMemberToken()) throw new Error("无法读取本机成员凭据。");
      }
      return read();
    }
    void load().then(result => {
      if (current) { setResult(result); setStatus("ready"); }
    }, cause => {
      if (!current) return;
      if (cause instanceof VideoTemplateRequestError && [403, 404].includes(cause.status)) {
        setResult(null);
        setStatus("denied");
      } else {
        setStatus("unavailable");
      }
    });
    return () => { current = false; };
  }, [visible, read, attempt]);
  return { value: result === undefined ? initial : result, status, retry: () => setAttempt(value => value + 1) };
}

async function readCatalog() {
  const [versions, catalog] = await Promise.all([readVideoTemplateCatalog(), getContentTemplates()]);
  return { templates: versions, catalog: catalog.templates, offline: false };
}

export function MemberTemplateLibrary({ initial }: { initial?: Awaited<ReturnType<typeof readCatalog>> }) {
  const page = useWorkspacePage();
  const { value, status, retry } = useMemberTemplateRead(!page || page.active || page.auxiliary === true, readCatalog, initial);
  if (status === "denied") return <p role="alert">当前成员无法读取视频模板目录。</p>;
  const locked = status !== "ready";
  return <>
    {status === "checking" && <p role="status">正在读取视频模板…</p>}
    {status === "unavailable" && <section role="alert"><p>暂时无法读取模板目录。</p><button type="button" onClick={retry}>重新读取模板目录</button></section>}
    <div hidden={locked} inert={locked} style={locked ? undefined : { display: "contents" }}>
      {value && <TemplateLibraryWorkspace {...value} offline={locked || value.offline} />}
    </div>
  </>;
}

type DraftProps = Omit<CreateProductionTaskFormProps, "template"> & { templateId?: string; version: number; initial?: VideoTemplate };

export function MemberTemplateDraft({ templateId, version, initial, ...draft }: DraftProps) {
  const valid = Boolean(templateId && Number.isSafeInteger(version) && version > 0);
  const page = useWorkspacePage();
  const visible = page?.active ?? true;
  const read = useCallback(() => readVideoTemplateVersion(templateId!, version), [templateId, version]);
  const { value, status, retry } = useMemberTemplateRead(valid && visible, read, initial);
  const locked = status !== "ready";
  if (!valid || status === "denied")
    return <section role="alert"><p>无法读取所选模板版本，请返回模板页重新选择。</p><Link href="/templates">返回视频模板</Link></section>;
  return <>
    {status === "checking" && <p role="status">正在读取所选模板版本…</p>}
    {status === "unavailable" && <section role="alert"><p>暂时无法核对所选模板版本。</p><button type="button" onClick={retry}>重新读取模板版本</button></section>}
    <div hidden={locked} inert={locked} style={locked ? undefined : { display: "contents" }}>
      {value && <WorkspacePageContext.Provider value={locked && page?.active ? { ...page, active: false } : page}>
        <WorkbenchCreationDraftForm {...draft} template={value} />
      </WorkspacePageContext.Provider>}
    </div>
  </>;
}
