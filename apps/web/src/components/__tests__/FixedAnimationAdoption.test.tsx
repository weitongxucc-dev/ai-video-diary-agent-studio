import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ResourceVisualAdoption } from "../resource-library/ResourceVisualAdoption";
import { CreationPlanApiError } from "@/lib/api/creation-transport";

const api = vi.hoisted(() => ({ scope: vi.fn(), receipt: vi.fn(), read: vi.fn(), template: vi.fn(), preview: vi.fn(), confirm: vi.fn(), undo: vi.fn() }));
vi.mock("@/lib/api/creation-transport", async load => ({
  ...await load<typeof import("@/lib/api/creation-transport")>(), creationPlanRequest: api.receipt,
}));
vi.mock("@/lib/preflight-draft", async load => ({
  ...await load<typeof import("@/lib/preflight-draft")>(), readPreflightDraftScope: api.scope,
}));
vi.mock("@/lib/api/creation-tasks", () => ({
  getCreationTaskWorkspace: api.read, previewCreationTaskExactEdit: api.preview, confirmCreationTaskEdit: api.confirm, undoCreationTaskTimeline: api.undo,
}));
vi.mock("@/lib/api/task-media", () => ({ resolveCreationTaskMediaResponse: async (_task: string, response: unknown) => response }));
vi.mock("@/lib/video-template-api", async load => ({
  ...await load<typeof import("@/lib/video-template-api")>(), readVideoTemplateVersion: api.template,
}));
vi.mock("../VisualTemplatePreview", () => ({ VisualTemplatePreview: () => null }));

const visual = {duration_seconds: 2, source: "older-animation", bindings: [], values: {}};
const workspace = {task: {id: "work-a", workspace_id: "local", current_timeline_version_id: "timeline-a", timeline_sequence: 1}, montage: {duration_seconds: 10}};
beforeEach(() => {
  vi.resetAllMocks();
  localStorage.clear();
  api.scope.mockResolvedValue({ memberId: "member-a", workspaceId: "local" });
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
  await waitFor(() => expect(api.confirm).toHaveBeenCalledExactlyOnceWith("work-a", "proposal-a"));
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

it("explains a formal editing denial for a readable shared work", async () => {
  api.read.mockResolvedValue({ ...workspace, task: { ...workspace.task, visibility: "shared" } });
  api.template.mockResolvedValue({ id: "animation-a", name: "共享动画", version: 1, settings: { visual } });
  api.preview.mockRejectedValueOnce(new CreationPlanApiError(403, null, "private_permission_body"));
  render(<ResourceVisualAdoption taskId="work-a" templatePin={{ id: "animation-a", version: 1 }} playheadMs={1000} />);
  await screen.findByRole("heading", { name: "共享动画 · 第1版" });
  fireEvent.click(screen.getByRole("button", { name: "准备采用" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("当前成员没有修改此作品的权限");
  expect(screen.queryByText("private_permission_body")).not.toBeInTheDocument();
  expect(api.preview).toHaveBeenCalledOnce();
  expect(api.confirm).not.toHaveBeenCalled();
});

it("reopens a lost confirmation and checks only its bound proposal and layer before offering undo", async () => {
  api.template.mockResolvedValue({ id: "animation-a", name: "固定动画", version: 1, settings: { visual } });
  api.confirm.mockRejectedValueOnce(new TypeError("connection dropped"));
  const surface = () => <ResourceVisualAdoption taskId="work-a" templatePin={{ id: "animation-a", version: 1 }} playheadMs={1000} />;
  const first = render(surface());
  await screen.findByRole("heading", { name: "固定动画 · 第1版" });
  fireEvent.click(screen.getByRole("button", { name: "准备采用" }));
  fireEvent.click(await screen.findByRole("button", { name: "确认加入动画" }));
  await screen.findByRole("button", { name: "查看这次添加的结果" });
  const layer = api.preview.mock.calls[0][1].graphic_overlay;
  first.unmount();

  api.scope.mockResolvedValue({ memberId: "member-b", workspaceId: "local" });
  const otherMember = render(surface());
  await screen.findByRole("heading", { name: "固定动画 · 第1版" });
  expect(screen.queryByRole("button", { name: "查看这次添加的结果" })).not.toBeInTheDocument();
  otherMember.unmount();

  api.scope.mockResolvedValue({ memberId: "member-a", workspaceId: "local" });
  const current = { ...workspace, task: { ...workspace.task, current_timeline_version_id: "timeline-b", timeline_sequence: 2 },
    montage: { ...workspace.montage, graphic_overlays: [layer] } };
  api.read.mockResolvedValue(current);
  api.receipt.mockResolvedValueOnce({ proposal_id: "proposal-a", base_version_id: "timeline-a", status: "proposed", result: null });
  render(surface());
  fireEvent.click(await screen.findByRole("button", { name: "查看这次添加的结果" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法确认这次添加");
  expect(screen.getByRole("button", { name: "准备采用" })).toBeDisabled();
  expect(screen.queryByRole("button", { name: "确认加入动画" })).not.toBeInTheDocument();

  const operation = { id: "operation-a", operation_type: "EditGraphicOverlay", proposal_id: "proposal-a",
    base_version_id: "timeline-a", result_version_id: "timeline-b", status: "applied", task_id: "work-a", workspace_id: "local" };
  api.receipt.mockResolvedValueOnce({ proposal_id: "proposal-a", base_version_id: "timeline-a", status: "confirmed",
    result: { operation, montage: { ...current.montage, graphic_overlays: [{ ...layer, id: "same-template-other-layer" }] } } });
  fireEvent.click(screen.getByRole("button", { name: "查看这次添加的结果" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法确认这次添加");
  expect(screen.getByRole("button", { name: "准备采用" })).toBeDisabled();

  api.receipt.mockResolvedValueOnce({ proposal_id: "proposal-a", base_version_id: "timeline-a", status: "confirmed",
    result: { operation, montage: current.montage } });
  fireEvent.click(screen.getByRole("button", { name: "查看这次添加的结果" }));
  expect(await screen.findByText("已查到这次添加，原图层在当前作品中。")).toBeVisible();
  expect(await screen.findByRole("button", { name: "撤销本次采用" })).toBeEnabled();
  expect(api.receipt).toHaveBeenCalledTimes(3);
  for (const [path, options] of api.receipt.mock.calls) {
    expect(path).toBe("/api/creation-tasks/work-a/edits/proposal-a/result");
    expect(options.method ?? "GET").toBe("GET");
  }
  expect(api.preview).toHaveBeenCalledOnce();
  expect(api.confirm).toHaveBeenCalledExactlyOnceWith("work-a", "proposal-a");
});
