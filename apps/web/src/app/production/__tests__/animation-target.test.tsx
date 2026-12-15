import { render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import ProductionPage from "../page";
import type { CreationTask } from "@/lib/types";

const mocks = vi.hoisted(() => ({ list: vi.fn(), foundation: vi.fn() }));
vi.mock("@/lib/api.server", () => ({ listCreationTasks: mocks.list, getProductionFoundation: mocks.foundation }));
vi.mock("@/components/workbench/WorkspaceRoute", () => ({ WorkspaceRoute: ({children}: {children: React.ReactNode}) => children }));
vi.mock("@/components/AppShell", () => ({ AppShell: ({children}: {children: React.ReactNode}) => children }));

const pin = { view: "choose-animation-work", visual_template_id: "my-old/animation", visual_template_version: "1" };
const source = {
  id: "work-1", name: "目标作品", stage: "montage", stage_status: "completed",
  montage_plan_id: "montage-1", current_timeline_version_id: "timeline-1",
} as CreationTask;

it("carries the exact animation into a selected work that has a timeline", async () => {
  mocks.foundation.mockResolvedValue(null);
  mocks.list.mockResolvedValue({items: [source, {...source, id: "work-2", name: "没有时间线的作品", current_timeline_version_id: null}]});
  render(await ProductionPage({searchParams: Promise.resolve(pin)}));
  expect(screen.getByRole("link", {name: "打开 目标作品"})).toHaveAttribute(
    "href", "/tasks/work-1?visual_template_id=my-old%2Fanimation&visual_template_version=1",
  );
  expect(screen.queryByRole("link", {name: /没有时间线/})).not.toBeInTheDocument();
});

it("keeps the fixed version while retrying the read-only work list", async () => {
  mocks.list.mockRejectedValueOnce(new Error("internal_fixture_read_error"));
  render(await ProductionPage({searchParams: Promise.resolve(pin)}));
  expect(screen.getByRole("alert")).toHaveTextContent("所选动画版本已保留");
  expect(screen.getByRole("link", {name: "重新读取作品"})).toHaveAttribute(
    "href", "/production?view=choose-animation-work&visual_template_id=my-old%2Fanimation&visual_template_version=1",
  );
});

it("keeps a shared work selectable while its editing permission is unknown", async () => {
  mocks.list.mockResolvedValueOnce({ items: [{ ...source, visibility: "shared" }] });
  render(await ProductionPage({ searchParams: Promise.resolve(pin) }));
  expect(screen.getByText("共享作品 · 编辑权限待确认")).toBeVisible();
  expect(screen.getByRole("link", { name: "打开 目标作品" })).toHaveAttribute(
    "href", "/tasks/work-1?visual_template_id=my-old%2Fanimation&visual_template_version=1",
  );
});
