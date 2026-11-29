"use client";

import Link from "next/link";
import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { isLocalAuthMode } from "@/lib/auth/routing";
import type { VideoTemplate } from "@/lib/types";
import { getContentTemplates } from "@/lib/api";
import { ensureLocalMemberIdentity, readLocalMemberToken } from "@/lib/local-member-auth";
import { readVideoTemplateCatalog, readVideoTemplateVersion } from "@/lib/video-template-api";
import type { CreateProductionTaskFormProps } from "./CreateProductionTaskForm";
import { TemplateLibraryWorkspace } from "./TemplateLibraryWorkspace";
import { WorkbenchCreationDraftForm } from "./workbench/WorkbenchCreationDraftForm";
import { WorkspacePageContext, useWorkspacePage } from "./workbench/context";

function useMemberTemplateRead<T>(visible: boolean, read: () => Promise<T>, initial?: T) {
  const [result, setResult] = useState<T | null>();
  const [checking, setChecking] = useState(initial === undefined);
  const freshFromServer = useRef(initial !== undefined);
  // A retained tab may have lost access while hidden. Disable its previous
  // result before paint, but keep unsaved draft inputs mounted during the read.
  useLayoutEffect(() => {
    if (!visible) {
      freshFromServer.current = false;
      setChecking(true);
      return;
    }
    if (freshFromServer.current) return;
    setChecking(true);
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
      if (current) { setResult(result); setChecking(false); }
    }, () => {
      if (current) { setResult(null); setChecking(false); }
    });
    return () => { current = false; };
  }, [visible, read, initial]);
  return { value: result === undefined ? initial : result, checking };
}

async function readCatalog() {
  const [versions, catalog] = await Promise.all([readVideoTemplateCatalog(), getContentTemplates()]);
  return { templates: versions, catalog: catalog.templates, offline: false };
}

export function MemberTemplateLibrary({ initial }: { initial?: Awaited<ReturnType<typeof readCatalog>> }) {
  const page = useWorkspacePage();
  const { value, checking } = useMemberTemplateRead(!page || page.active || page.auxiliary === true, readCatalog, initial);
  return <>
    {checking && <p role="status">正在读取视频模板…</p>}
    <div hidden={checking} inert={checking} style={checking ? undefined : { display: "contents" }}>
      {(value || !checking) && <TemplateLibraryWorkspace templates={value?.templates ?? []} catalog={value?.catalog ?? []} offline={checking || !value || value.offline} />}
    </div>
  </>;
}

type DraftProps = Omit<CreateProductionTaskFormProps, "template"> & { templateId?: string; version: number; initial?: VideoTemplate };

export function MemberTemplateDraft({ templateId, version, initial, ...draft }: DraftProps) {
  const valid = Boolean(templateId && Number.isSafeInteger(version) && version > 0);
  const page = useWorkspacePage();
  const visible = page?.active ?? true;
  const read = useCallback(() => readVideoTemplateVersion(templateId!, version), [templateId, version]);
  const { value, checking } = useMemberTemplateRead(valid && visible, read, initial);
  if (!valid || (!checking && !value))
    return <section role="alert"><p>无法读取所选模板版本，请返回模板页重新选择。</p><Link href="/templates">返回视频模板</Link></section>;
  return <>
    {checking && <p role="status">正在读取所选模板版本…</p>}
    <div hidden={checking} inert={checking} style={checking ? undefined : { display: "contents" }}>
      {value && <WorkspacePageContext.Provider value={checking && page?.active ? { ...page, active: false } : page}>
        <WorkbenchCreationDraftForm {...draft} template={value} />
      </WorkspacePageContext.Provider>}
    </div>
  </>;
}
