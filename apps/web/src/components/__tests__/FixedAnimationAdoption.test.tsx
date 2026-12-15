import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ResourceVisualAdoption } from "../resource-library/ResourceVisualAdoption";

const api = vi.hoisted(() => ({ read: vi.fn(), template: vi.fn(), preview: vi.fn(), confirm: vi.fn(), undo: vi.fn() }));
vi.mock("@/lib/api/creation-tasks", () => ({
  getCreationTaskWorkspace: api.read, previewCreationTaskExactEdit: api.preview, confirmCreationTaskEdit: api.confirm, undoCreationTaskTimeline: api.undo,
}));
vi.mock("@/lib/api/task-media", () => ({ resolveCreationTaskMediaResponse: async (_task: string, response: unknown) => response }));
vi.mock("@/lib/video-template-api", async load => ({
  ...await load<typeof import("@/lib/video-template-api")>(), readVideoTemplateVersion: api.template,
}));
vi.mock("../VisualTemplatePreview", () => ({ VisualTemplatePreview: () => null }));

const visual = {duration_seconds: 2, source: "older-animation", bindings: [], values: {}};
const workspace = {task: {current_timeline_version_id: "timeline-a", timeline_sequence: 1}, montage: {duration_seconds: 10}};
beforeEach(() => {
  vi.resetAllMocks();
  api.read.mockResolvedValue(workspace);
  api.preview.mockResolvedValue({proposal: {id: "proposal-a", summary: "加入动画"}});
  api.confirm.mockResolvedValue({operation: {id: "operation-a", status: "applied"}});
  api.undo.mockResolvedValue({});
});

it("opens the older fixed version read-only, then confirms and undoes through the same work", async () => {
  api.template.mockResolvedValue({id: "animation-a", name: "同名动画", version: 1, settings: {visual}});
  render(<ResourceVisualAdoption taskId="work-a" templatePin={{id: "animation-a", version: 1}} playheadMs={1000} />);
  expect(await screen.findByRole("heading", {name: "同名动画 · 第1版"})).toBeVisible();
  expect(api.template).toHaveBeenCalledExactlyOnceWith("animation-a", 1);
  expect(api.preview).not.toHaveBeenCalled();
  expect(api.confirm).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", {name: "准备采用"}));
  const confirm = await screen.findByRole("button", {name: "确认加入动画"});
  expect(api.preview).toHaveBeenCalledWith("work-a", expect.objectContaining({
    graphic_overlay: expect.objectContaining({template_id: "animation-a", template_version: 1, definition: visual}),
  }), {draftOnly: true});
  expect(api.confirm).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  expect(api.confirm).toHaveBeenCalledExactlyOnceWith("work-a", "proposal-a");
  fireEvent.click(await screen.findByRole("button", {name: "撤销本次采用"}));
  await waitFor(() => expect(api.undo).toHaveBeenCalledWith("work-a", expect.objectContaining({
    target_operation_id: "operation-a", expected_timeline_version_id: "timeline-a",
  })));
});

it("never falls back to a newer version with the same name", async () => {
  api.template.mockResolvedValue({id: "animation-a", name: "同名动画", version: 2, settings: {visual}});
  render(<ResourceVisualAdoption taskId="work-a" templatePin={{id: "animation-a", version: 1}} playheadMs={0} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法读取此资源的固定动画版本");
  expect(screen.getByRole("button", {name: "准备采用"})).toBeDisabled();
  expect(api.preview).not.toHaveBeenCalled();
});
