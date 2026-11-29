import { WorkspaceRoute } from "@/components/workbench/WorkspaceRoute";
import { MemberTemplateLibrary } from "@/components/MemberTemplates";
import { isLocalAuthMode } from "@/lib/auth/routing";
import { getContentTemplates, listVideoTemplates } from "@/lib/api.server";
import type { ContentTemplate, VideoTemplate } from "@/lib/types";

export const dynamic = "force-dynamic";

async function loadTemplates(): Promise<{ templates: VideoTemplate[]; catalog: ContentTemplate[]; offline: boolean }> {
  try {
    const [response, catalog] = await Promise.all([listVideoTemplates(), getContentTemplates()]);
    return { templates: response.items, catalog: catalog.templates, offline: false };
  } catch {
    return { templates: [], catalog: [], offline: true };
  }
}

export default async function TemplatesPage() {
  if (isLocalAuthMode()) return <WorkspaceRoute label="视频模板"><MemberTemplateLibrary /></WorkspaceRoute>;
  const state = await loadTemplates();
  return <WorkspaceRoute label="视频模板"><MemberTemplateLibrary initial={state} /></WorkspaceRoute>;
}
