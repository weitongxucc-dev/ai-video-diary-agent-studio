import { fireEvent, render, screen } from "@testing-library/react";
import { WorkspacePageContext } from "@/components/workbench/context";
import { NEW_VIDEO_HREF } from "@/lib/preflight-draft-url";
import { beforeEach, expect, it, vi } from "vitest";
const mocks = vi.hoisted(() => ({ form: vi.fn(), redirect: vi.fn(), templates: vi.fn() }));
vi.mock("next/navigation", async importOriginal => ({
  ...await importOriginal<typeof import("next/navigation")>(),
  redirect: mocks.redirect,
}));
vi.mock("@/components/AppShell", () => ({ AppShell: ({ children }: { children: React.ReactNode }) => <main>{children}</main> }));
vi.mock("@/components/workbench/WorkspaceRoute", () => ({ WorkspaceRoute: ({ children }: { children: React.ReactNode }) => children }));
vi.mock("@/components/workbench/WorkbenchCreationDraftForm", () => ({ WorkbenchCreationDraftForm: (props: unknown) => { mocks.form(props); return <label>绑定表单<input aria-label="草稿目标" /></label>; } }));
vi.mock("@/lib/api.server", () => ({ getProductionFoundation: vi.fn().mockResolvedValue(null), listCreationTasks: vi.fn().mockResolvedValue({ items: [], total_count: 0 }), listVideoTemplates: mocks.templates }));
import ProductionPage from "@/app/production/page";
const draftId = "12345678-1234-4123-8123-123456789abc";
beforeEach(() => { vi.clearAllMocks(); });
it("binds only the draft UUID and the exact returned template version to the existing form", async () => {
  const template = { id: "fixed-template", version: 3, name: "固定版本" }; mocks.templates.mockResolvedValue({ items: [{ ...template, version: 4 }, template] });
  render(await ProductionPage({ searchParams: Promise.resolve({ new: "1", draft_id: draftId, template_id: template.id, template_version: "3" }) }));
  expect(mocks.form).toHaveBeenCalledWith({ autoFocus: false, initialGoal: "", draftId, draftStart: false, replyOrigin: null, initialKnowledgePin: null, template });
});
it("does not substitute the latest template when the pinned version cannot be read", async () => {
  mocks.templates.mockResolvedValue({ items: [{ id: "fixed-template", version: 4 }] });
  render(await ProductionPage({ searchParams: Promise.resolve({ new: "1", draft_id: draftId, template_id: "fixed-template", template_version: "3" }) }));
  expect(screen.getByRole("alert")).toHaveTextContent("无法读取所选模板版本"); expect(mocks.form).not.toHaveBeenCalled();
});

it("opens the Agent-first empty workbench before the draft form for a plain new-video entry", async () => {
  const entry = new URL(NEW_VIDEO_HREF, "http://localhost");
  const redirectSignal = new Error("NEXT_REDIRECT");
  mocks.redirect.mockImplementationOnce(() => { throw redirectSignal; });
  await expect(ProductionPage({ searchParams: Promise.resolve(Object.fromEntries(entry.searchParams)) })).rejects.toBe(redirectSignal);
  expect(mocks.redirect).toHaveBeenCalledOnce();

  const target = new URL(mocks.redirect.mock.calls[0][0], entry.origin);
  expect(target.pathname).toBe(entry.pathname);
  expect(target.searchParams.get("draft_start")).toBe("1");
  render(await ProductionPage({ searchParams: Promise.resolve(Object.fromEntries(target.searchParams)) }));

  const start = screen.getByRole("region", { name: "新建视频工作区" });
  expect(start).toHaveTextContent("创作示例");
  expect(start).not.toHaveTextContent("在左侧描述目标");
  expect(screen.getByRole("link", { name: "手动填写制作要求" })).toBeVisible();
  expect(screen.queryByText("绑定表单")).not.toBeInTheDocument();
});

it.each([
  ["event-recap", "event-recap"],
  ["missing-starter", null],
])("preserves only known starter %s when allocating the new draft", async (requested, preserved) => {
  const redirectSignal = new Error("NEXT_REDIRECT");
  mocks.redirect.mockImplementationOnce(() => { throw redirectSignal; });
  await expect(ProductionPage({ searchParams: Promise.resolve({ new: "1", starter: requested }) })).rejects.toBe(redirectSignal);
  const target = new URL(mocks.redirect.mock.calls[0][0], "http://localhost");
  expect(target.searchParams.get("starter")).toBe(preserved);
  expect(target.searchParams.has("goal")).toBe(false);
  render(await ProductionPage({ searchParams: Promise.resolve(Object.fromEntries(target.searchParams)) }));

  const manual = new URL(screen.getByRole("link", { name: "手动填写制作要求" }).getAttribute("href")!, target.origin);
  expect(manual.searchParams.get("draft_id")).toBe(target.searchParams.get("draft_id"));
  expect(manual.searchParams.has("starter")).toBe(false);
});

it("reloads a local member's pinned version using the member session after the owner revokes it", async () => {
  vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "local");
  window.localStorage.setItem("ai-video-diary-local-member-token", "fixture-member-b");
  const requests: string[] = [];
  let revoked = false;
  const fetchMock = vi.fn(async (input: string, init: RequestInit) => {
    requests.push(String(input));
    expect(new Headers(init.headers).get("X-Local-Member-Token")).toBe("fixture-member-b");
    return Response.json(revoked ? { detail: "不可读取" } : { id: "fixed-template", version: 3 }, { status: revoked ? 404 : 200 });
  });
  vi.stubGlobal("fetch", fetchMock);
  try {
    const open = async () => render(await ProductionPage({ searchParams: Promise.resolve({
      new: "1", draft_id: draftId, template_id: "fixed-template", template_version: "3",
    }) }));
    const first = await open();
    await screen.findByText("绑定表单");
    first.unmount();
    revoked = true;
    await open();
    expect(await screen.findByRole("alert")).toHaveTextContent("无法读取所选模板版本");
    expect(screen.queryByText("绑定表单")).toBeNull();
    expect(new Set(requests)).toEqual(new Set(["/api/video-templates/fixed-template?version=3"]));
    expect(mocks.templates).not.toHaveBeenCalled();
  } finally {
    window.localStorage.removeItem("ai-video-diary-local-member-token");
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
  }
});

it("keeps an account draft unavailable while its retained tab rechecks access, then removes the revoked version", async () => {
  const template = { id: "fixed-template", version: 3, name: "固定版本" };
  mocks.templates.mockResolvedValue({ items: [template] });
  let complete!: (response: Response) => void;
  const fetchMock = vi.fn((path: string) => {
    expect(path).toBe("/api/video-templates/fixed-template?version=3");
    return new Promise<Response>(resolve => { complete = resolve; });
  });
  vi.stubGlobal("fetch", fetchMock);
  try {
    const route = await ProductionPage({ searchParams: Promise.resolve({
      new: "1", draft_id: draftId, template_id: template.id, template_version: "3",
    }) });
    const slot = { id: draftId, href: "/production", updateShell: vi.fn(), viewState: new Map() };
    const tab = (active: boolean) => <WorkspacePageContext.Provider value={{ ...slot, active }}>{route}</WorkspacePageContext.Provider>;
    const view = render(tab(true));
    expect(screen.getByText("绑定表单")).toBeVisible();
    expect(fetchMock).not.toHaveBeenCalled();
    view.rerender(tab(false));
    view.rerender(tab(true));
    expect(screen.getByRole("status")).toHaveTextContent("正在读取");
    expect(screen.getByText("绑定表单")).not.toBeVisible();
    expect(screen.getByText("绑定表单").closest("[inert]")).not.toBeNull();
    expect(fetchMock).toHaveBeenCalled();
    complete(Response.json({ detail: "版本不可读" }, { status: 404 }));
    expect(await screen.findByRole("alert")).toHaveTextContent("无法读取所选模板版本");
    expect(screen.queryByText("绑定表单")).toBeNull();
  } finally {
    vi.unstubAllGlobals();
  }
});

it.each([401, 503])("preserves unsaved inputs on a %i response and unlocks after a successful retry", async status => {
  const template = { id: "fixed-template", version: 3, name: "固定版本" };
  mocks.templates.mockResolvedValue({ items: [template] });
  const fetchMock = vi.fn().mockResolvedValueOnce(Response.json({}, { status }))
    .mockResolvedValueOnce(Response.json(template));
  vi.stubGlobal("fetch", fetchMock);
  try {
    const route = await ProductionPage({ searchParams: Promise.resolve({
      new: "1", draft_id: draftId, template_id: template.id, template_version: "3",
    }) });
    const slot = { id: draftId, href: "/production", updateShell: vi.fn(), viewState: new Map() };
    const tab = (active: boolean) => <WorkspacePageContext.Provider value={{ ...slot, active }}>{route}</WorkspacePageContext.Provider>;
    const view = render(tab(true));
    const input = screen.getByRole("textbox", { name: "草稿目标" });
    fireEvent.change(input, { target: { value: "保留尚未保存的目标" } });
    view.rerender(tab(false));
    view.rerender(tab(true));
    const retry = await screen.findByRole("button", { name: "重新读取模板版本" });
    expect(input).toBeInTheDocument();
    expect(input).not.toBeVisible();
    expect(input.closest("[inert]")).not.toBeNull();
    fireEvent.click(retry);
    const restored = await screen.findByRole("textbox", { name: "草稿目标" });
    expect(restored).toHaveValue("保留尚未保存的目标");
    expect(restored.closest("[inert]")).toBeNull();
  } finally {
    vi.unstubAllGlobals();
  }
});
