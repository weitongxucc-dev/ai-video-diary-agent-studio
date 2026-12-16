import { fireEvent, render, screen, within } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { TemplateLibraryWorkspace } from "../TemplateLibraryWorkspace";
import type { VideoTemplate } from "@/lib/types";

vi.mock("next/navigation", () => ({ useRouter: () => ({}), useSearchParams: () => new URLSearchParams() }));
vi.mock("@/components/AppShell", () => ({ AppShell: ({children}: {children: React.ReactNode}) => children }));
vi.mock("../VisualTemplatePreview", () => ({ VisualTemplatePreview: () => null }));
vi.mock("../VisualTemplateEditor", () => ({ VisualTemplateLibraryEditor: () => null }));
vi.mock("@/lib/preflight-draft", async load => ({
  ...await load<typeof import("@/lib/preflight-draft")>(),
  readPreflightDraftScope: async () => ({ memberId: "member", workspaceId: "workspace" }),
}));

it("opens the work chooser with the selected older version of a same-name animation", () => {
  const old = {
    id: "anim-1", name: "同名动画", version: 1, origin: "user", visibility: "private",
    settings: {kind: "visual_component", visual: {category: "title", width: 160, height: 90, duration_seconds: 2, provenance: [{license: "MIT"}]}},
  } as unknown as VideoTemplate;
  render(<TemplateLibraryWorkspace offline={false} templates={[old, {...old, version: 2}]} />);
  fireEvent.click(screen.getByRole("button", {name: /版本记录/}));
  fireEvent.click(screen.getByRole("button", {name: /同名动画 · 第1版/}));
  const details = screen.getByRole("dialog", {name: "模板详情"});
  expect(within(details).getByRole("link", {name: "到作品中使用"})).toHaveAttribute(
    "href", "/production?view=choose-animation-work&visual_template_id=anim-1&visual_template_version=1",
  );
});
