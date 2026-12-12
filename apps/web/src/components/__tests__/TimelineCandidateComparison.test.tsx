import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import * as api from "@/lib/api/timeline-candidates";
import * as preparation from "@/lib/api/device-preparation";
import { CreationPlanApiError } from "@/lib/api/creation-transport";
import { ClipPreviewPreparationPanel } from "../ClipPreviewPreparationPanel";
import { TimelineCandidateComparison } from "../creation-task/TimelineCandidateComparison";

afterEach(() => {
  vi.restoreAllMocks();
  localStorage.clear();
});

it("recovers the exact silent comparison preparation in settings and enables it without submitting a preview", async () => {
  const base = { id: "formal", sequence: 2 };
  const candidate: api.TimelineCandidateDetail = {
    id: "candidate", workspace_id: "local", task_id: "work", base_version_id: base.id, head_version_id: "candidate3",
    version: { id: "candidate3", parent_version_id: base.id, sequence: 3,
      clips: [{ id: "clip", fit_mode: "fill", crop_x: .35, crop_y: .5 }] },
  };
  vi.spyOn(api, "listTimelineCandidates").mockResolvedValue([candidate]);
  vi.spyOn(api, "readTimelineCandidate").mockResolvedValue(candidate);
  vi.spyOn(api, "readLatestTimelineCandidatePreview").mockResolvedValue(null);
  const shape = { task_id: "work", candidate_id: candidate.id, version_id: candidate.version.id, sequence: 3, clip_id: "clip" };
  const rejected = new CreationPlanApiError(503, "clip_preview_preparation_required", "准备当前镜头", null,
    null, null, "not_submitted", { shape, message: "准备当前镜头" });
  const preview = vi.spyOn(api, "submitTimelineCandidatePreview").mockRejectedValue(rejected);
  const scope = "a".repeat(64);
  vi.spyOn(preparation, "getDeviceResourceStatus").mockResolvedValue({
    profile_status: "available", available_operations: ["cpu_render", "cpu_audio"], platform: "darwin",
    preparation_configured: true, cpu_preparation_supported: true, actor_scope: scope, revision: 1,
    media_execution_ready: true, status_endpoint: "/preparations", prepare_endpoint: "/preparations",
    message: "基础档已准备", repair_action: null,
  });
  const queued = { id: "original-work", plan_id: "original-plan", state: "waiting", wait_reason: null };
  const submit = vi.spyOn(preparation, "prepareClipPreviewResources").mockResolvedValue(queued);
  const read = vi.spyOn(preparation, "getDevicePreparation").mockResolvedValue({ ...queued, state: "done" });
  const finalize = vi.spyOn(preparation, "finalizeDevicePreparation").mockResolvedValue({
    ...queued, state: "done", profile_published: true, normal_work_started: false,
  });
  const original = render(<TimelineCandidateComparison taskId="work" base={base} clipId="clip"
    clipNumber={1} currentFormalId={base.id} onAdopted={vi.fn()} />);
  const side = within(await screen.findByRole("region", { name: "候选 A" }));
  const previewButton = await side.findByRole("button", { name: "生成静音预览" });
  await waitFor(() => expect(previewButton).toBeEnabled());
  fireEvent.click(previewButton);
  const start = await side.findByRole("button", { name: "开始准备静音预览" });
  await waitFor(() => expect(start).toBeEnabled());
  fireEvent.click(start);
  await side.findByText("已排队，等待设备。");
  expect(submit).toHaveBeenCalledExactlyOnceWith({ kind: "clip_preview", request_id: expect.any(String), shape }, scope);

  original.unmount();
  render(<ClipPreviewPreparationPanel />);
  const enable = await screen.findByRole("button", { name: "核验并启用短预览档" });
  expect(read).toHaveBeenCalledWith(queued.id, scope);
  fireEvent.click(enable);
  expect(await screen.findByText(/原准备已核验启用/)).toBeVisible();
  expect(finalize).toHaveBeenCalledExactlyOnceWith(queued.id, scope);
  expect(preview).toHaveBeenCalledTimes(1);
  expect(submit).toHaveBeenCalledTimes(1);
});

it("restores the same A and B after reopening even when the candidate list order changes", async () => {
  const base = { id: "formal", sequence: 2 };
  const taskId = "saved-comparison";
  const ids = ["7bbf6ea6-22cb-40cb-bc7c-0f4b3e64070a", "07cc6bc3-e7ec-48c4-99cf-9755df055a90"] as const;
  vi.spyOn(crypto, "randomUUID").mockReturnValueOnce(ids[0]).mockReturnValueOnce(ids[1]);
  const details = ids.map((id, index): api.TimelineCandidateDetail => ({
    id, workspace_id: "local", task_id: taskId, base_version_id: base.id, head_version_id: id + "-head",
    version: { id: id + "-head", parent_version_id: base.id, sequence: 3, clips: [
      { id: "clip", fit_mode: "fill", crop_x: index === 0 ? .2 : .8, crop_y: .5 },
    ] },
  }));
  vi.spyOn(api, "listTimelineCandidates").mockResolvedValueOnce([]).mockResolvedValue([details[1], details[0]]);
  vi.spyOn(api, "forkTimelineCandidate").mockResolvedValueOnce(details[0]).mockResolvedValueOnce(details[1]);
  vi.spyOn(api, "readTimelineCandidate").mockImplementation(async ({ candidateId }) =>
    details.find(candidate => candidate.id === candidateId)!);
  vi.spyOn(api, "readLatestTimelineCandidatePreview").mockResolvedValue(null);
  const comparison = () => <TimelineCandidateComparison taskId={taskId} base={base} clipId="clip"
    clipNumber={1} currentFormalId={base.id} onAdopted={vi.fn()} />;
  const first = render(comparison());
  const side = (name: "A" | "B") => within(screen.getByRole("region", { name: `候选 ${name}` }));
  for (const [name, crop] of [["A", 20], ["B", 80]] as const) {
    const panel = within(await screen.findByRole("region", { name: `候选 ${name}` }));
    fireEvent.click(await panel.findByRole("button", { name: /创建候选/ }));
    expect(await panel.findByLabelText("水平位置（%）")).toHaveValue(crop);
  }

  first.unmount();
  render(comparison());
  await screen.findByRole("region", { name: "候选 A" });
  expect(await side("A").findByLabelText("水平位置（%）")).toHaveValue(20);
  expect(await side("B").findByLabelText("水平位置（%）")).toHaveValue(80);
});

it("saves two shots on one candidate and adopts the reviewed pair with one replayable confirmation", async () => {
  const base = { id: "v12", sequence: 12 };
  const details = ["a", "b"].map((id): api.TimelineCandidateDetail => ({
    id, workspace_id: "local", task_id: "work", base_version_id: base.id, head_version_id: `${id}13`,
    version: { id: `${id}13`, parent_version_id: base.id, sequence: 13, clips: [
      { id: "clip", fit_mode: "fill", crop_x: id === "a" ? .35 : .8, crop_y: .5 },
      { id: "clip-2", fit_mode: "fill", crop_x: .5, crop_y: .5 },
    ] },
  }));
  const first = { ...details[1].version, id: "b14", sequence: 14, parent_version_id: "b13",
    clips: [details[1].version.clips[0], { ...details[1].version.clips[1], crop_x: .65 }] };
  const secondVersion = { ...first, id: "b15", sequence: 15, parent_version_id: "b14",
    clips: [{ ...first.clips[0], crop_x: .8, crop_y: .4 }, first.clips[1]] };
  const binding = { task_id: "work", candidate_id: "b", candidate_version_id: "b15", candidate_sequence: 15,
    base_version_id: base.id, base_sequence: base.sequence, all_crops: true as const };
  const selection: Extract<api.TimelineCandidateAdoptionSelection, { all_crops: true }> = {
    ...binding, selection_digest: "digest", changes: [
    { clip_id: "clip", clip_number: 1, before: { fit_mode: "fill", crop_x: .5, crop_y: .5 },
      after: { fit_mode: "fill", crop_x: .8, crop_y: .4 } },
    { clip_id: "clip-2", clip_number: 2, before: { fit_mode: "fill", crop_x: .5, crop_y: .5 },
      after: { fit_mode: "fill", crop_x: .65, crop_y: .5 } },
  ] };
  const result = { ...binding, changes: selection.changes,
    result_version_id: "formal13", result_sequence: 13, operation_id: "operation" };
  vi.spyOn(api, "listTimelineCandidates").mockResolvedValue(details);
  vi.spyOn(api, "readTimelineCandidate").mockImplementation(async ({ candidateId }) => details.find(d => d.id === candidateId)!);
  vi.spyOn(api, "readLatestTimelineCandidatePreview").mockResolvedValue(null);
  const save = vi.spyOn(api, "saveTimelineCandidateCrop")
    .mockResolvedValueOnce({ savedVersion: first, headVersionId: first.id })
    .mockResolvedValueOnce({ savedVersion: secondVersion, headVersionId: secondVersion.id });
  const prepare = vi.spyOn(api, "prepareTimelineCandidateAdoption").mockResolvedValue(selection);
  const confirm = vi.spyOn(api, "confirmTimelineCandidateAdoption")
    .mockRejectedValueOnce(new Error("连接中断，查询原结果。"))
    .mockResolvedValueOnce(result);
  const onAdopted = vi.fn().mockResolvedValue(undefined);
  render(<TimelineCandidateComparison taskId="work" base={base} clipId="clip" clipNumber={2}
    currentFormalId={base.id} onAdopted={onAdopted} />);

  const second = within(await screen.findByRole("region", { name: "候选 B" }));
  const switchShot = await second.findByRole("combobox", { name: "编辑镜头" });
  const saveCrop = () => second.getByRole("button", { name: "保存候选裁切" });
  fireEvent.change(switchShot, { target: { value: "clip-2" } });
  fireEvent.change(second.getByLabelText("水平位置（%）"), { target: { value: "65" } });
  expect(switchShot).toBeDisabled();
  fireEvent.click(saveCrop());
  await second.findByText("候选版本 #14 · 已保存");
  fireEvent.change(switchShot, { target: { value: "clip" } });
  fireEvent.change(second.getByLabelText("垂直位置（%）"), { target: { value: "40" } });
  fireEvent.click(saveCrop());
  await second.findByText("候选版本 #15 · 已保存");
  expect(save.mock.calls.map(([, candidate, edit]) => [candidate.head_version_id, edit.clip_id])).toEqual([
    ["b13", "clip-2"], ["b14", "clip"],
  ]);
  const choose = () => second.findByRole("button", { name: "采用候选 B" });
  fireEvent.click(await choose());
  let form = within(await second.findByRole("form", { name: "确认采用候选 B" }));
  expect(form.getByText(/采用后.*80%/)).toBeInTheDocument();
  expect(form.getByText(/采用后.*65%/)).toBeInTheDocument();
  expect(prepare).toHaveBeenCalledWith({ taskId: "work", candidateId: "b" },
    { ...details[1], head_version_id: "b15", version: secondVersion }, base);
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.click(form.getByRole("button", { name: "取消" }));
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.click(await choose());
  form = within(await second.findByRole("form", { name: "确认采用候选 B" }));
  fireEvent.click(form.getByRole("button", { name: "确认采用候选 B" }));
  expect(await second.findByRole("alert")).toHaveTextContent("连接中断");
  expect(onAdopted).not.toHaveBeenCalled();
  fireEvent.click(form.getByRole("button", { name: "确认采用候选 B" }));
  await waitFor(() => expect(onAdopted).toHaveBeenCalledExactlyOnceWith(result));
  expect(confirm.mock.calls[0]).toEqual([selection, expect.any(String)]);
  expect(confirm.mock.calls[1]).toEqual(confirm.mock.calls[0]);
  expect(within(screen.getByRole("region", { name: "候选 A" })).getByLabelText("水平位置（%）")).toHaveValue(35);
  expect(second.getByRole("status")).toHaveTextContent("已采用为正式第 13 版");
});

it("generates the full audible preview only on request and keeps it available when selecting another shot", async () => {
  const base = { id: "v12", sequence: 12 };
  const candidate: api.TimelineCandidateDetail = {
    id: "a", workspace_id: "local", task_id: "work", base_version_id: base.id, head_version_id: "a13",
    version: { id: "a13", parent_version_id: base.id, sequence: 13, clips: [
      { id: "clip", fit_mode: "fill", crop_x: .35, crop_y: .5 },
      { id: "clip-2", fit_mode: "fill", crop_x: .8, crop_y: .5 },
    ] },
  };
  const result: api.TimelineCandidatePreview = {
    task_id: "work", candidate_id: "a", version_id: "a13", job_id: "job-a", clip_id: null,
    whole_candidate: true, clip_count: 2, status: "succeeded", silent: false,
    result_url: "/result", video_url: "/result/video", width_px: 1920, height_px: 1080,
    timeline_start_seconds: 0, timeline_end_seconds: 3, source_start_seconds: null, source_end_seconds: null,
    waiting_reason: null, failure_reason: null,
  };
  vi.spyOn(api, "listTimelineCandidates").mockResolvedValue([candidate]);
  vi.spyOn(api, "readTimelineCandidate").mockResolvedValue(candidate);
  const latest = vi.spyOn(api, "readLatestTimelineCandidatePreview").mockResolvedValue(null);
  const latestWhole = vi.spyOn(api, "readLatestWholeTimelineCandidatePreview").mockResolvedValue(null);
  const submit = vi.spyOn(api, "submitTimelineCandidatePreview").mockResolvedValue(result);
  const download = vi.spyOn(api, "readTimelineCandidatePreviewVideo");
  render(<TimelineCandidateComparison taskId="work" base={base} clipId="clip" clipNumber={1}
    currentFormalId={base.id} onAdopted={vi.fn()} />);
  const side = within(await screen.findByRole("region", { name: "候选 A" }));
  const scope = await side.findByRole("combobox", { name: "预览范围" });
  fireEvent.change(scope, { target: { value: "candidate" } });
  const start = side.getByRole("button", { name: "生成整段有声预览" });
  await waitFor(() => expect(start).toBeEnabled());
  expect(latestWhole).toHaveBeenLastCalledWith({ taskId: "work", candidateId: "a" }, candidate.version, expect.any(AbortSignal));
  expect(submit).not.toHaveBeenCalled();
  expect(side.queryByRole("button", { name: "生成静音预览" })).toBeNull();
  fireEvent.click(start);
  expect(await side.findByRole("status")).toHaveTextContent("整段 0.00–3.00 秒 · 2 个镜头 · 含当前音轨");
  expect(submit).toHaveBeenCalledWith({ taskId: "work", candidateId: "a" }, candidate, null, expect.any(String), true);
  fireEvent.change(side.getByRole("combobox", { name: "编辑镜头" }), { target: { value: "clip-2" } });
  expect(side.getByRole("button", { name: "打开整段预览" })).toBeEnabled();
  expect(download).not.toHaveBeenCalled();
  fireEvent.change(scope, { target: { value: "clip" } });
  expect(await side.findByRole("button", { name: "生成静音预览" })).toBeInTheDocument();
  expect(latest).toHaveBeenLastCalledWith({ taskId: "work", candidateId: "a" }, candidate.version, "clip-2", expect.any(AbortSignal));
});

it("keeps the original audible preview's resource check as history when reopening after completion", async () => {
  const base = { id: "formal", sequence: 2 };
  const candidate: api.TimelineCandidateDetail = {
    id: "a", workspace_id: "local", task_id: "work", base_version_id: base.id, head_version_id: "a3",
    version: { id: "a3", parent_version_id: base.id, sequence: 3, clips: [
      { id: "clip", fit_mode: "fill", crop_x: .35, crop_y: .5 },
    ] },
  };
  const waiting: api.TimelineCandidatePreview = {
    task_id: "work", candidate_id: candidate.id, version_id: candidate.version.id, job_id: "original-preview",
    clip_id: "clip", status: "queued", silent: false, result_url: "/result", video_url: null,
    width_px: 1920, height_px: 1080, timeline_start_seconds: 0, timeline_end_seconds: 3,
    source_start_seconds: 0, source_end_seconds: 3, waiting_reason: "resource_busy", failure_reason: null,
    resource_wait: {
      observation_id: "first-check", device_request_id: "original-request", task_id: "work", job_id: "original-preview",
      input_digest: "digest", base_version_id: candidate.version.id, attempt_number: 1, last_grant_generation: null,
      phase: "admission", observation_kind: "first_refused", checked_at: "2026-12-07T15:52:35.649296Z",
      observed_interval_seconds: null, context: "pending_request", admitted: false,
      checks: [{ metric: "available_memory_bytes", unit: "bytes", actual: 6360989696, minimum: 857522176,
        maximum: null, passed: true }],
      summary: "首次检查时，内存压力恢复尚未达到稳定窗口。",
      repair_action: "保留原预览请求，查询该请求的当前状态。",
    },
  };
  const done: api.TimelineCandidatePreview = { ...waiting, status: "succeeded", waiting_reason: null,
    video_url: "/result/video", resource_wait: { ...waiting.resource_wait!, context: "history" } };
  vi.spyOn(api, "listTimelineCandidates").mockResolvedValue([candidate]);
  vi.spyOn(api, "readTimelineCandidate").mockResolvedValue(candidate);
  vi.spyOn(api, "readLatestTimelineCandidatePreview").mockResolvedValueOnce(waiting).mockResolvedValue(done);
  vi.spyOn(api, "readTimelineCandidatePreview").mockResolvedValue(done);
  const submit = vi.spyOn(api, "submitTimelineCandidatePreview");
  const view = () => <TimelineCandidateComparison taskId="work" base={base} clipId="clip" clipNumber={1}
    currentFormalId={base.id} onAdopted={vi.fn()} />;
  const first = render(view());
  const queuedPanel = within(await screen.findByRole("region", { name: "候选 A" }));
  expect((await queuedPanel.findByText("本次预览的首次资源检查")).closest("details")).toHaveAttribute("open");
  expect(queuedPanel.getByText(waiting.resource_wait!.summary)).toBeVisible();
  expect(queuedPanel.getByText(waiting.resource_wait!.repair_action)).toBeVisible();
  expect(queuedPanel.getByText("采样窗口 未知")).toBeVisible();
  expect(queuedPanel.getByText(/可用内存/)).toHaveTextContent(/6,360,989,696.*857,522,176/);
  await waitFor(() => expect(queuedPanel.getByText("历史资源检查")).toBeVisible(), { timeout: 3000 });
  expect(queuedPanel.queryByText(waiting.resource_wait!.repair_action)).not.toBeInTheDocument();
  first.unmount();

  render(view());
  const reopenedPanel = within(await screen.findByRole("region", { name: "候选 A" }));
  const history = await reopenedPanel.findByText("历史资源检查");
  expect(history.closest("details")).not.toHaveAttribute("open");
  expect(history.closest("details")?.querySelector("time")).toHaveAttribute("datetime", waiting.resource_wait!.checked_at);
  expect(reopenedPanel.getByRole("button", { name: "打开预览画面" })).toBeEnabled();
  expect(submit).not.toHaveBeenCalled();
});
