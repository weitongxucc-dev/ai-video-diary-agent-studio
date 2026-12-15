import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { ResourceVisualAdoption, ResourceVisualPreview } from "../resource-library/ResourceVisualAdoption";
import type { CatalogResource } from "../EditorResourceLibraryPanel";
import { VideoTemplateRequestError } from "@/lib/video-template-api";

const api = vi.hoisted(() => ({ scope: vi.fn(), read: vi.fn(), template: vi.fn(), preview: vi.fn(), resolve: vi.fn(), confirm: vi.fn(), undo: vi.fn() }));
vi.mock("@/lib/preflight-draft", async load => ({
  ...await load<typeof import("@/lib/preflight-draft")>(), readPreflightDraftScope: api.scope,
}));
vi.mock("@/lib/api/creation-tasks", () => ({ getCreationTaskWorkspace: api.read, previewCreationTaskExactEdit: api.preview, confirmCreationTaskEdit: api.confirm, undoCreationTaskTimeline: api.undo }));
vi.mock("@/lib/api/task-media", () => ({ resolveCreationTaskMediaResponse: api.resolve }));
vi.mock("@/lib/video-template-api", async (load) => ({
  ...await load<typeof import("@/lib/video-template-api")>(),
  readVideoTemplateVersion: api.template,
}));
vi.mock("../VisualTemplatePreview", () => ({ VisualTemplatePreview: () => null }));
const resource: CatalogResource = { id: "openfilm:transition-glitch", category_id: "transitions", version: 2, name: "信号故障", status: "connected", resource_type: "css_transition", preview: { kind: "html" }, provenance: [], entrypoints: [], runtime_requirements: { engine: "openfilm-html-v1", adapter: "original-css-overlay", template_id: "builtin_visual_openfilm-transition-glitch", template_version: 1 } };
const visual = { engine: "openfilm-html-v1", category: "reaction", width: 384, height: 216, duration_seconds: .6, source: "original-css-host", values: {}, bindings: [], dependencies: [], provenance: [{ path: "transition/glitch/overlay.css", source_sha256: "original-digest" }] };
const workspace = { task: { id: "task", workspace_id: "local", current_timeline_version_id: "v1", timeline_sequence: 1 }, montage: { duration_seconds: 4, aspect_ratio: "9:16" } };
const nameCard: CatalogResource = {
  ...resource, id: "template:lower-corporate", category_id: "templates", version: 1, name: "人物名片·商务",
  resource_type: "visual_template",
  runtime_requirements: { engine: "openfilm-html-v1", template_id: "builtin_visual_lower-corporate", template_version: 1 },
};
const nameCardVisual = {
  ...visual, width: 1200, height: 300, duration_seconds: 4, source: "original-name-card",
  bindings: [
    { key: "name", kind: "text", target: ".t1", default: "Lin Xiao" },
    { key: "role", kind: "text", target: ".t2", default: "Product Director" },
    { key: "accent", kind: "variable", target: "--accent", default: "#3b82f6" },
    { key: "font", kind: "variable", target: "--font", default: "" },
  ],
  values: Object.freeze({ role: "", accent: "#11aabb" }),
};
beforeEach(() => {
  vi.resetAllMocks();
  localStorage.clear();
  api.scope.mockResolvedValue({ memberId: "member-a", workspaceId: "local" });
  api.read.mockResolvedValue(workspace);
  api.template.mockResolvedValue({ id: "builtin_visual_openfilm-transition-glitch", version: 1, settings: { visual } });
  api.preview.mockResolvedValue({ proposal: { id: "p1", summary: "加入信号故障" } });
  api.resolve.mockImplementation(async (_task, response) => response);
  api.confirm.mockResolvedValue({ operation: { id: "op", status: "applied" } });
  api.undo.mockResolvedValue({});
});

it("adopts the fixed CSS template at the selected time and canvas ratio through preview/confirm, then undoes its operation", async () => {
  render(<ResourceVisualAdoption taskId="task" resource={resource} playheadMs={1000} />);
  await waitFor(() => expect(screen.getByRole("button", { name: "准备采用" })).toBeEnabled());
  expect(api.template).toHaveBeenCalledWith("builtin_visual_openfilm-transition-glitch", 1);
  expect(api.preview).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "准备采用" }));
  const confirm = await screen.findByRole("button", { name: "确认加入动画" });
  expect(api.preview).toHaveBeenCalledWith("task", { operation_type: "EditGraphicOverlay", overlay_action: "add",
    expected_timeline_version_id: "v1", expected_timeline_sequence: 1, graphic_overlay: expect.objectContaining({
    name: "信号故障 · v2", template_id: "builtin_visual_openfilm-transition-glitch", template_version: 1,
    start_seconds: 1, end_seconds: 1.6, width: 1, x: .5, y: .5,
    definition: { ...visual, height: 683 },
  }) }, { draftOnly: true });
  expect(api.confirm).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  fireEvent.click(await screen.findByRole("button", { name: "撤销本次采用" }));
  await waitFor(() => expect(api.undo).toHaveBeenCalledWith("task", expect.objectContaining({ target_operation_id: "op", expected_timeline_version_id: "v1", expected_timeline_sequence: 1 })));
});

it("invalidates an old proposal when position changes and rejects an interval beyond the work", async () => {
  render(<ResourceVisualAdoption taskId="task" resource={resource} playheadMs={1000} />);
  await waitFor(() => expect(screen.getByRole("button", { name: "准备采用" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "准备采用" }));
  await screen.findByRole("button", { name: "确认加入动画" });
  fireEvent.change(screen.getByLabelText("开始位置（秒）"), { target: { value: "3.8" } });
  expect(screen.queryByRole("button", { name: "确认加入动画" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "准备采用" })).toBeDisabled();
  expect(api.confirm).not.toHaveBeenCalled();
});

it("requires a new preparation after the task head changes", async () => {
  render(<ResourceVisualAdoption taskId="task" resource={resource} playheadMs={1000} />);
  await waitFor(() => expect(screen.getByRole("button", { name: "准备采用" })).toBeEnabled());
  api.read.mockResolvedValue({ ...workspace, task: { ...workspace.task, current_timeline_version_id: "v2", timeline_sequence: 2 } });
  fireEvent.click(screen.getByRole("button", { name: "准备采用" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("作品已更新");
  expect(api.preview).not.toHaveBeenCalled();
});

it.each(["9:16", "16:9"])("saves the visible name card bindings and fixed source version on a %s timeline", async aspectRatio => {
  api.read.mockResolvedValue({ ...workspace, montage: { ...workspace.montage, aspect_ratio: aspectRatio } });
  api.template.mockResolvedValue({ id: "builtin_visual_lower-corporate", version: 1, settings: { visual: nameCardVisual } });
  render(<ResourceVisualAdoption taskId="task" resource={nameCard} playheadMs={0} />);
  const prepare = screen.getByRole("button", { name: "准备采用" });
  await waitFor(() => expect(prepare).toBeEnabled());
  expect(api.template).toHaveBeenCalledWith("builtin_visual_lower-corporate", 1);
  expect(screen.getByText(/保持原比例/)).toBeInTheDocument();
  fireEvent.click(prepare);
  const confirm = await screen.findByRole("button", { name: "确认加入动画" });
  expect(api.preview).toHaveBeenCalledWith("task", expect.objectContaining({
    operation_type: "EditGraphicOverlay", overlay_action: "add",
    graphic_overlay: expect.objectContaining({
      template_id: "builtin_visual_lower-corporate", template_version: 1,
      definition: { ...nameCardVisual, values: { name: "Lin Xiao", role: "", accent: "#11aabb", font: "" } },
      start_seconds: 0, end_seconds: 4, width: .8,
    }),
  }), { draftOnly: true });
  expect(api.confirm).not.toHaveBeenCalled();
  fireEvent.click(confirm);
  expect(await screen.findByText(/已加入动画图层/)).toHaveAttribute("role", "status");
  expect(api.confirm).toHaveBeenCalledWith("task", "p1");
  expect(nameCardVisual.values).toEqual({ role: "", accent: "#11aabb" });
});

it("reports a missing fixed version in the catalog preview", async () => {
  api.template.mockRejectedValue(new VideoTemplateRequestError(404, "private_animation_template_body"));
  render(<ResourceVisualPreview resource={nameCard} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("固定模板版本已不可用");
  expect(screen.queryByText("private_animation_template_body")).not.toBeInTheDocument();
  expect(api.read).not.toHaveBeenCalled();
});

it("does not offer adoption when the read returns another template version", async () => {
  api.template.mockResolvedValue({ id: "builtin_visual_lower-corporate", version: 2, settings: { visual: nameCardVisual } });
  render(<ResourceVisualAdoption taskId="task" resource={nameCard} playheadMs={0} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("无法读取此资源的固定动画版本");
  expect(screen.getByRole("button", { name: "准备采用" })).toBeDisabled();
  expect(screen.queryByRole("button", { name: "确认加入动画" })).not.toBeInTheDocument();
  expect(api.preview).not.toHaveBeenCalled();
});

it.each([
  { online: false, message: "网络未连接" },
  { online: true, message: "暂时无法连接服务" },
])("recovers a failed template read without automatically adopting (online=$online)", async ({ online, message }) => {
  const connection = vi.spyOn(navigator, "onLine", "get").mockReturnValue(online);
  try {
    api.template.mockRejectedValueOnce(new TypeError("Failed to fetch"));
    render(<ResourceVisualAdoption taskId="task" resource={resource} playheadMs={1000} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(screen.getByRole("button", { name: "准备采用" })).toBeDisabled();
    expect(api.preview).not.toHaveBeenCalled();
    expect(api.confirm).not.toHaveBeenCalled();

    connection.mockReturnValue(true);
    fireEvent.click(screen.getByRole("button", { name: "重读资源与作品" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "准备采用" })).toBeEnabled());
    expect(api.read.mock.calls).toEqual([["task"], ["task"]]);
    expect(api.template.mock.calls).toEqual([
      ["builtin_visual_openfilm-transition-glitch", 1], ["builtin_visual_openfilm-transition-glitch", 1],
    ]);
    expect(api.preview).not.toHaveBeenCalled();
    expect(api.confirm).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "准备采用" }));
    const confirm = await screen.findByRole("button", { name: "确认加入动画" });
    connection.mockReturnValue(false);
    fireEvent.click(confirm);
    expect(await screen.findByRole("alert")).toHaveTextContent("网络未连接");
    expect(api.confirm).not.toHaveBeenCalled();

    connection.mockReturnValue(true);
    fireEvent.click(confirm);
    await screen.findByRole("button", { name: "撤销本次采用" });
    expect(api.confirm).toHaveBeenCalledExactlyOnceWith("task", "p1");
  } finally {
    connection.mockRestore();
  }
});

it.each([
  { status: 403, message: "当前成员没有读取权限" },
  { status: 404, message: "固定模板版本已不可用" },
])("explains a fixed template HTTP $status independently of connectivity", async ({ status, message }) => {
  api.template.mockRejectedValueOnce(new VideoTemplateRequestError(status, "request rejected"));
  render(<ResourceVisualAdoption taskId="task" resource={resource} playheadMs={1000} />);
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(screen.queryByRole("button", { name: "重读资源与作品" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "准备采用" })).toBeDisabled();
});

it("adopts a sticker with editable duration and placement while preserving its square source", async () => {
  const sticker: CatalogResource = { ...resource, id: "fluent:sticker-red-heart", name: "爱心 · Fluent", version: 1,
    category_id: "stickers", resource_type: "svg_sticker", preview: { kind: "image", duration_seconds: 3 },
    runtime_requirements: { engine: "openfilm-html-v1", template_id: "builtin_visual_fluent-sticker-red-heart", template_version: 1, width: .22, x: .75, y: .25 } };
  const square = { ...visual, width: 320, height: 320, duration_seconds: 3, source: "original-svg-with-license" };
  api.template.mockResolvedValue({ id: "builtin_visual_fluent-sticker-red-heart", version: 1, settings: { visual: square } });
  render(<ResourceVisualAdoption taskId="task" resource={sticker} playheadMs={1000} />);
  const prepare = screen.getByRole("button", { name: "准备采用" });
  await waitFor(() => expect(prepare).toBeEnabled());
  expect(screen.getByLabelText("宽度（画面 %）")).toHaveValue(22);
  fireEvent.change(screen.getByLabelText("宽度（画面 %）"), { target: { value: "28" } });
  expect(screen.getByLabelText("宽度（画面 %）")).toHaveValue(28);
  fireEvent.change(screen.getByLabelText("显示时长（秒）"), { target: { value: "2" } });
  fireEvent.change(screen.getByLabelText("宽度（画面 %）"), { target: { value: "30" } });
  fireEvent.change(screen.getByLabelText("水平位置（%）"), { target: { value: "60" } });
  fireEvent.change(screen.getByLabelText("垂直位置（%）"), { target: { value: "20" } });
  expect(api.preview).not.toHaveBeenCalled();
  fireEvent.click(prepare);
  expect(screen.getByLabelText("宽度（画面 %）")).toBeDisabled();
  await screen.findByRole("button", { name: "确认加入贴纸" });
  expect(api.preview).toHaveBeenCalledWith("task", expect.objectContaining({ graphic_overlay: expect.objectContaining({
    template_id: "builtin_visual_fluent-sticker-red-heart", start_seconds: 1, end_seconds: 3,
    width: .3, x: .6, y: .2, definition: square,
  }) }), { draftOnly: true });
  fireEvent.change(screen.getByLabelText("宽度（画面 %）"), { target: { value: "105" } });
  expect(screen.queryByRole("button", { name: "确认加入贴纸" })).not.toBeInTheDocument();
  expect(prepare).toBeDisabled();
  fireEvent.change(screen.getByLabelText("宽度（画面 %）"), { target: { value: "25" } });
  fireEvent.click(prepare);
  fireEvent.click(await screen.findByRole("button", { name: "确认加入贴纸" }));
  expect(await screen.findByText(/已加入贴纸图层/)).toHaveAttribute("role", "status");
  expect(api.confirm).toHaveBeenCalledWith("task", "p1");
});
