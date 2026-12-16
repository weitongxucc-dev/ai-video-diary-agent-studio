"use client";

import { createContext, useCallback, useContext, useMemo, useRef, useState, type ReactNode, type SetStateAction } from "react";
import { useSearchParams } from "next/navigation";
import type { AppShellProps } from "../AppShell";
import { NEW_VIDEO_HREF } from "@/lib/preflight-draft-url";

export type WorkspacePage = { id: string; href: string; label: string; content: ReactNode; open: boolean };
export type WorkspacePageSlot = {
  id: string; href: string; active: boolean; auxiliary?: boolean;
  updateShell: (id: string, props: AppShellProps) => void;
  viewState: Map<string, unknown>;
};
export const WorkspacePanelContext = createContext<{
  inspectorOpen: boolean; resourceOpen: boolean; conversationFocused: boolean; revealTaskPanel: () => void;
  resourceInspectorOpen?: boolean;
  openResourceInspector?: (opener?: HTMLElement) => void;
  openQuickInspector?: (opener: HTMLElement) => void;
}>({ inspectorOpen: false, resourceOpen: false, conversationFocused: false, revealTaskPanel: () => {} });
export const WorkbenchRegistry = createContext<{ register: (page: Omit<WorkspacePage, "open">) => void; forget: (id: string) => void } | null>(null);
export const WorkspacePageContext = createContext<WorkspacePageSlot | null>(null);
export const WorkbenchAssistantTargetContext = createContext<AppShellProps["assistantContext"]>(undefined);

export const SOURCE_RANGE_OPENER = "video.source-range-opener";

export const HOME_OVERVIEW_HREF = "/?mode=panel";
export const FULL_HOME_HREF = "/?mode=manage";
export const DEVICE_STATUS_PATH = "/device-status";
export const DEVICE_SETTINGS_HREF = "/settings?section=runtime";
const workspaceResourcePaths = ["/library", "/knowledge", "/profiles", "/templates", "/history", DEVICE_STATUS_PATH];
export const workspaceResourcePageIds = [...workspaceResourcePaths, HOME_OVERVIEW_HREF];
const workResourcePanels = new Map([
  ["/", HOME_OVERVIEW_HREF],
  ["/library", "/library?mode=panel&resource=materials"],
  ["/knowledge", "/knowledge?mode=panel"],
  ["/profiles", "/profiles?mode=panel"],
  ["/templates", "/templates?mode=panel"],
  ["/history", "/history?mode=panel"],
  [DEVICE_STATUS_PATH, `${DEVICE_STATUS_PATH}?mode=panel`],
]);

export function workspaceNavigationHref(href: string, hasActiveWork: boolean) {
  return hasActiveWork ? workResourcePanels.get(href.split("?")[0]) ?? href : href;
}

export function workspaceResourceManageHref(pageId: string) {
  if (pageId === DEVICE_STATUS_PATH) return DEVICE_SETTINGS_HREF;
  return pageId === HOME_OVERVIEW_HREF ? FULL_HOME_HREF : `${pageId}?mode=manage`;
}

export function isWorkResourcePanel(pathname: string, search?: Pick<URLSearchParams, "get"> | null) {
  const mode = search?.get("mode");
  if (mode === "panel") return workResourcePanels.has(pathname);
  // Existing fixed profile references use locate_ref without a mode.
  return !mode && pathname === "/profiles" && Boolean(search?.get("locate_ref")) && !search?.get("task");
}

export function shouldDockWorkspaceResource(pathname: string, search?: Pick<URLSearchParams, "get"> | null) {
  return isWorkResourcePanel(pathname, search)
    || (search?.get("mode") !== "manage" && (pathname === "/library" || pathname === "/knowledge"));
}

export function isCreationDraftRoute(pathname: string, search?: Pick<URLSearchParams, "get"> | null) {
  return pathname === "/production" && search?.get("new") === "1" && !productionWorkspaceId(pathname, search);
}

export function isCreationDraftPage(id: string) {
  return id.startsWith(NEW_VIDEO_HREF);
}

function productionWorkspaceId(pathname: string, search?: Pick<URLSearchParams, "get"> | null) {
  if (pathname !== "/production") return null;
  const view = search?.get("view");
  // One chooser tab. Its registered href retains the exact template and version.
  return view === "automations" || view === "choose-animation-work" ? `/production?view=${view}` : null;
}

export function isWorkbenchManagedPath(pathname: string, search?: Pick<URLSearchParams, "get"> | null) {
  return isCreationDraftRoute(pathname, search) || productionWorkspaceId(pathname, search) !== null || pathname === "/" || workspaceResourcePaths.includes(pathname) || pathname.startsWith("/tasks/");
}

export function useWorkspacePage() { return useContext(WorkspacePageContext); }
/** Unsaved view inputs only; never a task, conversation or media receipt store. */
export function useWorkspaceViewState<T>(key: string, initial: T | (() => T)) {
  const cache = useWorkspacePage()?.viewState;
  const initialValue = useRef(initial);
  initialValue.current = initial;
  const read = () => cache?.has(key) ? cache.get(key) as T : typeof initialValue.current === "function" ? (initialValue.current as () => T)() : initialValue.current;
  const [entry, setEntry] = useState(() => ({ key, value: read() }));
  const value = entry.key === key ? entry.value : read();
  if (entry.key !== key) setEntry({ key, value });
  const setValue = useCallback((next: SetStateAction<T>) => setEntry(previous => {
    const old = previous.key === key ? previous.value : cache?.has(key) ? cache.get(key) as T : typeof initialValue.current === "function" ? (initialValue.current as () => T)() : initialValue.current;
    const value = typeof next === "function" ? (next as (value: T) => T)(old) : next;
    cache?.set(key, value);
    return { key, value };
  }), [cache, key]);
  return [value, setValue] as const;
}
export function useWorkspaceSearchParams() {
  const page = useWorkspacePage();
  const params = useSearchParams();
  // The active page follows the browser URL. A cached page can retain an
  // older href while Next has already navigated to a new query (for example
  // switching `/library?mode=manage` to an Asset Library category). Auxiliary
  // pages still use their own href so a docked resource pane keeps its scope.
  const search = page?.active ? params?.toString() ?? "" : page ? page.href.split("?")[1] ?? "" : params?.toString() ?? "";
  return useMemo(() => new URLSearchParams(search), [search]);
}
export function workspacePageId(pathname: string, search: Pick<URLSearchParams, "get">) {
  if (pathname.startsWith("/tasks/")) return pathname;
  if (pathname === "/" && search.get("mode") === "panel") return HOME_OVERVIEW_HREF;
  if (isCreationDraftRoute(pathname, search)) {
    const id = search.get("draft_id");
    const requestId = search.get("request_id");
    if (id) return `${NEW_VIDEO_HREF}&draft_id=${encodeURIComponent(id)}`;
    return requestId ? `${NEW_VIDEO_HREF}&request_id=${encodeURIComponent(requestId)}` : NEW_VIDEO_HREF;
  }
  return productionWorkspaceId(pathname, search) ?? pathname;
}
