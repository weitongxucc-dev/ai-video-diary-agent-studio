import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, onTestFinished, vi } from "vitest";

import { taskMediaJobMatchesContext, type SourceClipCutInput } from "@/lib/api/task-media";
import type { CreationTask, TaskMediaJob } from "@/lib/types";
import { clearCpuPreparationAttempt, saveCpuPreparationAttempt } from "../cpu-preparation-attempt";
import { MediaVisibility } from "../ui/media-visibility";
import { JobProgressPanel, RecoveredMediaResult } from "../creation-task/TaskJobProgress";
import { SourceClipCut, SourceClipCutPanel, type SourceClipCutTarget } from "../creation-task/SourceClipCut";

const preparationPath = "/api/device/resource-preparations";
const mediaPath = "/api/creation-tasks/work/media-jobs";
const sourcePath = "/api/creation-tasks/work/media-cut-source?";
const jobPath = `${mediaPath}/cut-job`;
const preparationId = "a".repeat(32);
const actorScope = "b".repeat(64);
const target: SourceClipCutTarget = { taskId: "work", baseVersionId: "base", baseSequence: 12,
  assetId: "source-asset", clipNumber: 2, sourceName: "source.mp4", start: 1.25, end: 4.5 };
const audioCutJob: TaskMediaJob = {
  job_id: "cut-job", status: "queued", result_kind: "media_output", operation: "ffmpeg_execution",
  result_url: jobPath, base_version_id: "base", target_refs: [], input_digest: "digest", created_at: "2026-11-26T00:00:00Z",
  result: null, device_request_id: "cut-device-request", waiting_reason: null, failure_reason: null, repair_action: null, resource_wait: null,
};
const version = { id: "published", sequence: 13 };
const recorded = { id: preparationId, plan_id: "old-plan", state: "done", wait_reason: null, mp4_cut_measurement: "recorded" };
const json = (value: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(value), { status }));
const savedPreparationKey = `yaohe:cpu-preparation:v1:${actorScope}`;
const savedPreparation = { scope: actorScope, workId: preparationId, payload: {
  request_id: "23a3fb3d-8ca3-462e-973b-e92bd4de99b1", kind: "cpu" as const, shape: {
    width_px: 1920, height_px: 1080, frame_rate: 30, duration_seconds: 4, clip_count: 1,
    audio_input_count: 1, sample_rate: 48000, channels: 2, measure_mp4_cut: true,
  },
} };

function mockRequests(media: (path: string, init?: RequestInit) => Promise<Response>, receipt = () => json(recorded), source: (init?: RequestInit) => Promise<Response> = () => json({ ready: true })) {
  const fetchMock = vi.fn((path: string, init?: RequestInit) => {
    if (path === preparationPath) return json({ actor_scope: actorScope, cpu_preparation_supported: true,
      preparation_configured: true, profile_status: "available", media_execution_ready: false,
      status_endpoint: preparationPath, prepare_endpoint: preparationPath, message: "已存档", available_operations: [] });
    if (path === `${preparationPath}/${preparationId}`) {
      expect(init?.headers).toMatchObject({ "X-Device-Preparation-Scope": actorScope });
      return receipt();
    }
    if (path.startsWith(sourcePath)) return source(init);
    return media(path, init);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

async function verifyPreparation() {
  if (!localStorage.getItem(savedPreparationKey)) await saveCpuPreparationAttempt(savedPreparation, null);
  await waitFor(() => expect(screen.getByRole("button", { name: "核对截取准备" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "核对截取准备" }));
}


const renderCut = (currentVersionId = target.baseVersionId, onPublished = vi.fn().mockResolvedValue(version.sequence), selected = target) =>
  render(<SourceClipCut target={selected} currentVersionId={currentVersionId} onPublished={onPublished} onJob={vi.fn()} />);

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

it("keeps Enter in a range field from implicitly submitting a verified cut", async () => {
  const requests = mockRequests(() => json({ detail: "unexpected request" }, 500));
  renderCut();
  await verifyPreparation();
  const save = await screen.findByRole("button", { name: "截取并保存" });
  await waitFor(() => expect(save).toBeEnabled());
  expect(fireEvent.keyDown(screen.getByRole("spinbutton", { name: "原片起点（秒）" }), { key: "Enter" })).toBe(false);
  expect(requests.mock.calls.some(([url]) => url.startsWith(mediaPath))).toBe(false);
});

it("checks the latest cut preparation on demand before allowing an explicit save", async () => {
  const saved = JSON.stringify(savedPreparation);
  localStorage.setItem(savedPreparationKey, saved);
  const requests = mockRequests((path, init) => {
    if (path === mediaPath && init?.method === "POST") return json(audioCutJob, 202);
    if (path === jobPath) return json({ ...audioCutJob, status: "cancelled" });
    throw new Error(`Unexpected request ${path}`);
  });
  renderCut();
  const recent = await screen.findByRole("button", { name: "核对截取准备" });
  const input = screen.getByRole("combobox", { name: "截取准备" });
  const save = screen.getByRole("button", { name: "截取并保存" });
  expect(input).toHaveValue(preparationId);
  expect(screen.getByRole("option", { name: /发起时间未记录.*准备设置/ })).toHaveValue(preparationId);
  expect(screen.getByText(/镜头 2 的原片「source\.mp4」/)).toBeVisible();
  expect(screen.getByText(/当前截取 1\.25–4\.5 秒/)).toBeVisible();
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(save).toBeDisabled();
  expect(requests.mock.calls.some(([path]) => path === `${preparationPath}/${preparationId}`)).toBe(false);
  fireEvent.click(recent);
  expect(await screen.findByText(/已核对这次准备/)).toBeVisible();
  expect(input).toHaveValue(preparationId);
  expect(requests).toHaveBeenCalledWith(`${preparationPath}/${preparationId}`, expect.objectContaining({
    headers: expect.objectContaining({ "X-Device-Preparation-Scope": actorScope }),
  }));
  expect(requests.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  expect(localStorage.getItem(savedPreparationKey)).toBe(saved);
  fireEvent.click(save);
  expect(await screen.findByText("已取消这次截取。")).toBeVisible();
  const posts = requests.mock.calls.filter(([, init]) => init?.method === "POST");
  expect(posts).toHaveLength(1);
  expect(posts[0][0]).toBe(mediaPath);
  expect(JSON.parse(posts[0][1]!.body as string)).toMatchObject({ preparation_request_id: preparationId });
});

it("recovers an older cut preparation after a newer receipt cannot be used", async () => {
  const newerId = "c".repeat(32);
  const earlier = { ...savedPreparation, submittedAt: new Date(2026, 11, 15, 12).toISOString() };
  const newer = { ...savedPreparation, workId: newerId, submittedAt: new Date(2026, 11, 16, 12).toISOString(), payload: { ...savedPreparation.payload,
    request_id: "d5f4c852-b615-485e-91f4-005ac9b74e23" } };
  await saveCpuPreparationAttempt(earlier, null);
  await saveCpuPreparationAttempt(newer, earlier);
  const media = vi.fn((path: string) => {
    if (path === `${preparationPath}/${newerId}`) return json({ detail: "unknown /private/fixture" }, 404);
    throw new Error(`Unexpected request ${path}`);
  });
  const requests = mockRequests(media);
  const view = renderCut();
  const check = await screen.findByRole("button", { name: "核对截取准备" });
  const options = screen.getAllByRole("option");
  expect(options).toHaveLength(2);
  expect(options[0]).toHaveTextContent(/发起于 .*2026\/12\/16.*准备设置/);
  expect(options[1]).toHaveTextContent(/发起于 .*2026\/12\/15.*准备设置/);
  fireEvent.click(check);
  expect(await screen.findByRole("alert")).toHaveTextContent("找不到这次截取准备");
  expect(screen.getByRole("alert")).not.toHaveTextContent("/private/fixture");
  fireEvent.change(screen.getByRole("combobox", { name: "截取准备" }), { target: { value: preparationId } });
  fireEvent.click(check);
  expect(await screen.findByText(/已核对这次准备/)).toBeVisible();
  expect(requests).toHaveBeenCalledWith(`${preparationPath}/${preparationId}`, expect.objectContaining({
    headers: expect.objectContaining({ "X-Device-Preparation-Scope": actorScope }),
  }));
  expect(screen.getByRole("button", { name: "截取并保存" })).toBeEnabled();
  expect(requests.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  view.unmount();

  // Correcting a rejected settings draft preserves both earlier lookups in the same record.
  const rejected = { ...savedPreparation, workId: undefined, inputRejected: true, payload: { ...savedPreparation.payload,
    request_id: "80a58c49-24ae-4b63-b0ba-d88be5085006" } };
  await saveCpuPreparationAttempt(rejected, newer);
  await clearCpuPreparationAttempt(rejected);
  renderCut();
  const history = await screen.findByRole("combobox", { name: "截取准备" });
  expect(history.querySelector(`option[value="${preparationId}"]`)).toBeInTheDocument();
  expect(history.querySelector(`option[value="${newerId}"]`)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
});

it.each([
  ["no saved request", null, "还没有可核对的截取准备"],
  ["a mismatched scope", { ...savedPreparation, scope: "c".repeat(64) }, "暂时无法读取本机的截取准备"],
  ["an ordinary CPU preparation", { ...savedPreparation, payload: {
    ...savedPreparation.payload, shape: { ...savedPreparation.payload.shape, measure_mp4_cut: false },
  } }, "还没有可核对的截取准备"],
  ["no acknowledged preparation ID", { ...savedPreparation, workId: undefined }, "还没有可核对的截取准备"],
] as const)("keeps saving unavailable when the recent record has %s", async (_, saved, message) => {
  if (saved) localStorage.setItem(savedPreparationKey, JSON.stringify(saved));
  localStorage.setItem(`yaohe:cpu-preparation:v1:${"c".repeat(64)}`, JSON.stringify({ ...savedPreparation, scope: "c".repeat(64) }));
  const readReceipt = vi.fn(() => json(recorded));
  const media = vi.fn();
  const requests = mockRequests(media, readReceipt);
  renderCut();
  fireEvent.click(await screen.findByRole("button", { name: "核对截取准备" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "核对截取准备" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
  expect(readReceipt).not.toHaveBeenCalled();
  expect(media).not.toHaveBeenCalled();
  expect(requests.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
});

it.each([
  ["in progress", { ...recorded, state: "waiting" }, 200, "这次准备尚未完成"],
  ["missing", { detail: "HTTP 404" }, 404, "找不到这次截取准备"],
  ["a different request", { ...recorded, id: "c".repeat(32) }, 200, "暂时无法核对这次截取准备"],
  ["without a recorded cut measurement", { ...recorded, mp4_cut_measurement: "unknown" }, 200, "暂时无法确认这次准备包含截取测量"],
] as const)("does not fill the cut receipt when the server reports %s", async (_, body, status, message) => {
  localStorage.setItem(savedPreparationKey, JSON.stringify(savedPreparation));
  const source = vi.fn(() => json({ ready: true }));
  const media = vi.fn();
  mockRequests(media, () => json(body, status), source);
  renderCut();
  fireEvent.click(await screen.findByRole("button", { name: "核对截取准备" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
  expect(source).not.toHaveBeenCalled();
  expect(media).not.toHaveBeenCalled();
});

it.each(["scope", "version", "preparation"] as const)("ignores a late cut preparation after the %s changes", async change => {
  localStorage.setItem(savedPreparationKey, JSON.stringify(savedPreparation));
  let finishSource!: (response: Response) => void;
  const source = vi.fn(() => new Promise<Response>(resolve => { finishSource = resolve; }));
  const media = vi.fn();
  const requests = mockRequests(media, undefined, source);
  const view = renderCut();
  fireEvent.click(await screen.findByRole("button", { name: "核对截取准备" }));
  await waitFor(() => expect(source).toHaveBeenCalled());
  if (change === "scope") {
    vi.stubGlobal("fetch", (path: string, init?: RequestInit) => path === preparationPath
      ? json({ actor_scope: "c".repeat(64), cpu_preparation_supported: true, preparation_configured: true,
          profile_status: "available", available_operations: [], media_execution_ready: true,
          status_endpoint: preparationPath, prepare_endpoint: preparationPath, message: "已存档" })
      : requests(path, init));
  } else if (change === "version") {
    view.rerender(<SourceClipCut target={target} currentVersionId="advanced" onJob={vi.fn()} onPublished={vi.fn()} />);
  } else {
    localStorage.setItem(savedPreparationKey, JSON.stringify({ ...savedPreparation, workId: "c".repeat(32) }));
  }
  finishSource(await json({ ready: true }));
  expect(await screen.findByRole("alert")).toHaveTextContent(change === "preparation"
    ? "可用的截取准备已变化" : "当前成员、设备或作品版本已变化");
  expect(screen.queryByText(/已核对这次准备/)).not.toBeInTheDocument();
  if (change !== "version") {
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
  }
  expect(media).not.toHaveBeenCalled();
});

it.each(["rejected", "accepted", "unknown", "timed out"] as const)(
  "keeps the original cut and draft consistent when submission is %s after reopening the panel",
  async outcome => {
    let resolveSubmission!: (response: Response) => void;
    let rejectSubmission!: (cause: Error) => void;
    const submission = new Promise<Response>((resolve, reject) => {
      resolveSubmission = resolve;
      rejectSubmission = reject;
    });
    const storageKey = `yaohe:source-clip-cut:v1:${actorScope}:work`;
    const deadline = new AbortController();
    if (outcome === "timed out") {
      const timeout = vi.spyOn(AbortSignal, "timeout").mockReturnValueOnce(deadline.signal);
      onTestFinished(() => { timeout.mockRestore(); });
    }
    let original: SourceClipCutInput | undefined;
    let canReadReceipt = false;
    const media = vi.fn((path: string, init?: RequestInit) => {
      if (path === mediaPath && init?.method === "POST") {
        original = JSON.parse(init.body as string) as SourceClipCutInput;
        if (outcome === "timed out") {
          const signal = init.signal;
          signal?.addEventListener("abort", () => rejectSubmission(signal.reason), { once: true });
        }
        return submission;
      }
      if (path === `${mediaPath}?request_id=${original?.request_id}`) {
        expect(init?.method ?? "GET").toBe("GET");
        if (canReadReceipt && original) return json({ request_id: original.request_id, items: [audioCutJob], submitted_input: {
          base_version_id: original.base_version_id, asset_id: original.asset_id,
          start_seconds: original.start_seconds, duration_seconds: 1.25, preparation_request_id: preparationId,
        } });
        return json({ detail: "任务媒体作业不存在" }, 404);
      }
      if (path === jobPath) return json({ ...audioCutJob, status: "cancelled" });
      throw new Error(`Unexpected request ${path}`);
    });
    mockRequests(media);
    const panel = (open: boolean) =>
      <SourceClipCutPanel id="source-cut" draftKey="current-cut" open={open} active target={target}
        currentVersionId={target.baseVersionId} onClose={vi.fn()} onKeyDown={vi.fn()} onJob={vi.fn()} onPublished={vi.fn()} />;
    const view = render(panel(true));
    fireEvent.change(await screen.findByRole("spinbutton", { name: "原片起点（秒）" }), { target: { value: "1.5" } });
    fireEvent.change(screen.getByRole("spinbutton", { name: "原片终点（秒）" }), { target: { value: "2.75" } });
    await verifyPreparation();
    await screen.findByText(/已核对这次准备/);
    fireEvent.click(screen.getByRole("button", { name: "截取并保存" }));
    await waitFor(() => expect(original?.request_id).toEqual(expect.any(String)));
    view.rerender(panel(false));
    view.rerender(panel(true));
    expect(await screen.findByText("原片 1.5–2.75 秒")).toBeVisible();
    const lookupOfferedDuringSubmission = screen.queryByRole("button", { name: "按原请求重新提交" });
    const trafficDuringSubmission = media.mock.calls.map(([path]) => path);

    if (outcome === "rejected") {
      resolveSubmission(await json({ detail: "准备回执已失效" }, 409));
      expect(await screen.findByRole("alert")).toHaveTextContent("这次截取没有开始");
      expect(screen.getByRole("spinbutton", { name: "原片起点（秒）" })).toHaveValue(1.5);
      expect(screen.getByRole("spinbutton", { name: "原片终点（秒）" })).toHaveValue(2.75);
      expect(screen.getByRole("combobox", { name: "截取准备" })).toHaveValue(preparationId);
      expect(localStorage.getItem(storageKey)).toBeNull();
    } else if (outcome === "accepted") {
      resolveSubmission(await json(audioCutJob, 202));
      expect(await screen.findByText("已取消这次截取。")).toBeVisible();
      expect(JSON.parse(localStorage.getItem(storageKey)!)).toMatchObject({ jobId: audioCutJob.job_id, input: original });
      fireEvent.click(screen.getByRole("button", { name: "截取另一段" }));
      expect(await screen.findByRole("spinbutton", { name: "原片起点（秒）" })).toHaveValue(target.start);
      expect(screen.getByRole("spinbutton", { name: "原片终点（秒）" })).toHaveValue(target.end);
      expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    } else {
      if (outcome === "timed out") deadline.abort(new DOMException("Request timed out", "TimeoutError"));
      else rejectSubmission(new Error("lost response"));
      expect(await screen.findByText("暂未查到这次截取，请稍后再核对。")).toBeVisible();
      expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
      expect(JSON.parse(localStorage.getItem(storageKey)!)).toMatchObject({ input: original });
      expect(media.mock.calls.filter(([path]) => path === `${mediaPath}?request_id=${original?.request_id}`)).toHaveLength(1);
      if (outcome === "timed out") {
        canReadReceipt = true;
        const lookup = screen.getByRole("button", { name: "核对截取状态" });
        await waitFor(() => expect(lookup).toBeEnabled());
        fireEvent.click(lookup);
        expect(await screen.findByText("已取消这次截取。")).toBeVisible();
        expect(JSON.parse(localStorage.getItem(storageKey)!)).toMatchObject({ jobId: audioCutJob.job_id, input: original });
        expect(media.mock.calls.filter(([path]) => path === `${mediaPath}?request_id=${original?.request_id}`)).toHaveLength(2);
      }
    }

    expect(lookupOfferedDuringSubmission).toBeNull();
    expect(trafficDuringSubmission).toEqual([mediaPath]);
    expect(screen.queryByText(/已核对这次准备/)).not.toBeInTheDocument();
    if (outcome === "rejected" || outcome === "accepted") {
      expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
    }
    expect(media.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  },
);

it("drops expired form inputs and gives an old submitted cut priority on the new version", async () => {
  const requestId = "12345678-1234-4234-8234-123456789abc";
  const oldReceipt = `${mediaPath}?request_id=${requestId}`;
  const original: SourceClipCutInput = { request_id: requestId, base_version_id: target.baseVersionId,
    asset_id: target.assetId, start_seconds: 1.5, end_seconds: 2.5, preparation_request_id: preparationId };
  const traffic = mockRequests((url, options) => {
    expect(options?.method ?? "GET").toBe("GET");
    if (url === oldReceipt) return json({ request_id: requestId, items: [{ ...audioCutJob, status: "cancelled" }],
      submitted_input: { base_version_id: original.base_version_id, asset_id: original.asset_id,
        start_seconds: original.start_seconds, duration_seconds: 1, preparation_request_id: preparationId } });
    if (url === jobPath) return json({ ...audioCutJob, status: "cancelled" });
    throw new Error(`Unexpected request ${url}`);
  });
  const panel = (selected: SourceClipCutTarget, current: string, open = true) =>
    <SourceClipCutPanel id="source-cut" draftKey={selected.baseVersionId} open={open} active target={selected}
      currentVersionId={current} onClose={vi.fn()} onKeyDown={vi.fn()} onJob={vi.fn()} onPublished={vi.fn()} />;
  const view = render(panel(target, target.baseVersionId));
  fireEvent.change(await screen.findByRole("spinbutton", { name: "原片起点（秒）" }), { target: { value: "2" } });

  view.rerender(panel(target, "advanced"));
  expect(screen.getByText("作品版本已变化，请关闭后重新选择镜头。")).toBeVisible();
  expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();

  localStorage.setItem(`yaohe:source-clip-cut:v1:${actorScope}:work`, JSON.stringify({
    input: original, sourceName: target.sourceName, clipNumber: target.clipNumber, baseSequence: target.baseSequence,
  }));
  const advanced = { ...target, baseVersionId: "advanced", baseSequence: 13 };
  view.rerender(panel(advanced, "advanced", false));
  view.rerender(panel(advanced, "advanced"));
  expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  expect(await screen.findByText("已取消这次截取。")).toBeVisible();
  expect(screen.getByText("原片 1.5–2.5 秒")).toBeVisible();
  expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "截取另一段" }));
  expect(await screen.findByRole("spinbutton", { name: "原片起点（秒）" })).toHaveValue(target.start);
  expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
  expect(traffic.mock.calls.filter(([url]) => url === oldReceipt)).toHaveLength(1);
  expect(traffic.mock.calls.every(([, options]) => (options?.method ?? "GET") === "GET")).toBe(true);
});

it.each([
  ["older receipts", { ...recorded, mp4_cut_measurement: undefined }, 200, "暂时无法确认这次准备包含截取测量"],
  ["unselected measurements", { ...recorded, mp4_cut_measurement: "not_requested" }, 200, "未包含截取测量"],
  ["unfinished preparations", { ...recorded, state: "running" }, 200, "准备尚未完成"],
  ["cross-member receipts", { detail: "当前成员无权读取该准备请求" }, 403, "当前成员无法查看"],
])("keeps submission disabled for %s", async (_, body, status, message) => {
  const media = vi.fn();
  mockRequests(media, () => json(body, status));
  renderCut();
  await verifyPreparation();
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
  expect(media).not.toHaveBeenCalled();
});

it("explains missing source probe evidence before any media submission", async () => {
  const media = vi.fn();
  const requests = mockRequests(media, undefined, () => json({ detail: "当前素材缺少有效的设备探测记录。" }, 409));
  renderCut();
  await verifyPreparation();
  expect(await screen.findByRole("alert")).toHaveTextContent("暂时无法确认这段原片可以截取");
  expect(requests).toHaveBeenCalledWith(
    `${sourcePath}base_version_id=base&asset_id=source-asset`, expect.objectContaining({ signal: expect.any(AbortSignal) }));
  expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
  expect(media).not.toHaveBeenCalled();
});

it("lets the member request source detection without starting a cut", async () => {
  const media = vi.fn();
  const source = vi.fn(() => json({ request_id: "original-device-request" }, 202));
  mockRequests(media, undefined, source);
  renderCut();
  const detect = await screen.findByRole("button", { name: "检测截取素材" });
  await waitFor(() => expect(detect).toBeEnabled());
  fireEvent.click(detect);
  expect(await screen.findByText(/已开始检测原片/)).toBeVisible();
  expect(source).toHaveBeenCalledWith(expect.objectContaining({ method: "POST" }));
  expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
  expect(media).not.toHaveBeenCalled();
});

it("plays the original cut from recovered media without requiring a saved dialog attempt", async () => {
  const output = {
    media_job_id: "inner-cut", request_id: "original-request", base_version_id: "base",
    timeline_version_id: "published", output_refs: ["artifact:mp4"], log_path: null,
    output_urls: [`${jobPath}/outputs/1`],
  };
  const fetchMedia = vi.fn(() => Promise.resolve(new Response("mp4", { headers: { "Content-Type": "video/mp4" } })));
  vi.stubGlobal("fetch", fetchMedia);
  vi.stubGlobal("URL", Object.assign(class extends URL {}, {
    createObjectURL: () => "blob:recovered-cut", revokeObjectURL: vi.fn(),
  }));
  const job: TaskMediaJob = { ...audioCutJob, status: "succeeded", result: output };
  const panel = render(<RecoveredMediaResult taskId="work" graphicEditor={null} job={job} result={output} />);
  expect(fetchMedia).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "打开截取文件" }));
  expect(await screen.findByLabelText("已保存的截取片段")).toHaveAttribute("src", "blob:recovered-cut");
  expect(fetchMedia).toHaveBeenCalledWith(`${jobPath}/outputs/1`, expect.objectContaining({ cache: "no-store" }));

  panel.rerender(<RecoveredMediaResult taskId="other" graphicEditor={null} job={job} result={output} />);
  expect(screen.queryByRole("button", { name: "打开截取文件" })).not.toBeInTheDocument();
});

it("plays recovered media in the open details dialog when its source pane is hidden", async () => {
  const output = {
    media_job_id: "inner-cut", request_id: "original-request", base_version_id: "base",
    timeline_version_id: "published", output_refs: ["artifact:mp4"], log_path: null,
    output_urls: [`${jobPath}/outputs/1`],
  };
  const job: TaskMediaJob = { ...audioCutJob, status: "succeeded", result: output };
  const task = { id: "work", current_timeline_version_id: "published", timeline_sequence: 13,
    updated_at: "2026-12-07T00:00:00Z" } as CreationTask;
  vi.stubGlobal("fetch", vi.fn((path: string) => path.endsWith("/outputs/1")
    ? Promise.resolve(new Response("mp4", { headers: { "Content-Type": "video/mp4" } }))
    : json({ task_id: "work", items: [], next_cursor: null, current: null })));
  vi.stubGlobal("URL", Object.assign(class extends URL {}, {
    createObjectURL: () => "blob:visible-recovered-cut", revokeObjectURL: vi.fn(),
  }));

  render(<MediaVisibility visible={false}>
    <JobProgressPanel task={task} taskId="work" refreshToken="saved"
      pendingEditJobId={null} onEditSettled={vi.fn()} showLiveStatus={false}
      graphicEditor={null} mediaJob={null} onCancelMedia={vi.fn()}
      selectedRefs={[]} restoreBusy={false} onRestoreMedia={vi.fn()} recoveredMedia={{ job, result: output }} />
  </MediaVisibility>);
  fireEvent.click(screen.getByRole("button", { name: "运行详情" }));
  fireEvent.click(await screen.findByRole("button", { name: "打开截取文件" }));
  expect(await screen.findByLabelText("已保存的截取片段")).toHaveAttribute("src", "blob:visible-recovered-cut");
});

it("reconciles a lost cut receipt with the same request, then reopens the published output by GET", async () => {
  let original: Record<string, unknown> | undefined;
  let submissions = 0;
  let lookups = 0;
  let canReadReceipt = false;
  let publishedHeadAdvanced = false;
  const media = vi.fn((path: string, init?: RequestInit) => {
    if (path === mediaPath && init?.method === "POST") {
      const input = JSON.parse(init.body as string);
      if (++submissions === 1) {
        original = input;
        return Promise.reject(new Error("lost response"));
      }
      if (publishedHeadAdvanced) return json({ ...audioCutJob, job_id: "next-cut", result_url: `${mediaPath}/next-cut`,
        base_version_id: "advanced" }, 202);
      throw new Error("an unknown original request must not be resubmitted");
    }
    if (path.startsWith(`${mediaPath}?request_id=`)) {
      expect(path).toBe(`${mediaPath}?request_id=${original?.request_id}`);
      expect(init?.method ?? "GET").toBe("GET");
      lookups++;
      if (!canReadReceipt) return json({ detail: "任务媒体作业不存在" }, 404);
      return json({ request_id: original?.request_id, items: [audioCutJob], submitted_input: {
        base_version_id: original?.base_version_id, asset_id: original?.asset_id, start_seconds: 1.25,
        duration_seconds: 1, preparation_request_id: preparationId,
      } });
    }
    if (path === jobPath && publishedHeadAdvanced) return json({ ...audioCutJob, status: "stale" });
    if (path === jobPath) return json({ ...audioCutJob, status: "succeeded", result: {
      request_id: original?.request_id, base_version_id: "base", timeline_version_id: version.id,
      output_refs: ["artifact:mp4"], output_urls: [`${jobPath}/outputs/1`],
    } });
    if (path === `${mediaPath}/next-cut`) return json({ ...audioCutJob, job_id: "next-cut", result_url: path,
      base_version_id: "advanced", status: "queued" });
    if (path === `${jobPath}/outputs/1`) return Promise.resolve(new Response("mp4", { headers: { "Content-Type": "video/mp4" } }));
    throw new Error(`Unexpected request ${path}`);
  });
  mockRequests(media);
  const first = renderCut();
  expect(await screen.findByRole("spinbutton", { name: "原片起点（秒）" })).toHaveValue(1.25);
  expect(screen.getByRole("spinbutton", { name: "原片终点（秒）" })).toHaveValue(4.5);
  await verifyPreparation();
  await screen.findByText(/已核对这次准备/);
  fireEvent.change(screen.getByRole("spinbutton", { name: "原片终点（秒）" }), { target: { value: "5" } });
  expect(screen.getByRole("button", { name: "截取并保存" })).toBeDisabled();
  fireEvent.change(screen.getByRole("spinbutton", { name: "原片终点（秒）" }), { target: { value: "2.25" } });
  fireEvent.click(screen.getByRole("button", { name: "截取并保存" }));
  expect(await screen.findByText("还不能确认这次截取是否已经开始。")).toBeVisible();
  expect(original).toEqual({ request_id: expect.any(String), base_version_id: "base", asset_id: "source-asset",
    start_seconds: 1.25, end_seconds: 2.25, preparation_request_id: preparationId });
  const lookup = screen.getByRole("button", { name: "核对截取状态" });
  await waitFor(() => expect(lookup).toBeEnabled());
  fireEvent.click(lookup);
  await screen.findByText("暂未查到这次截取，请稍后再核对。");
  expect(screen.queryByRole("button", { name: "按原请求重新提交" })).not.toBeInTheDocument();
  expect(lookups).toBe(1);
  expect(submissions).toBe(1);
  first.unmount();
  canReadReceipt = true;

  const onPublished = vi.fn().mockResolvedValue(version.sequence);
  const second = renderCut(version.id, onPublished);
  expect(submissions).toBe(1);
  await screen.findByText(/MP4 已保存.*第 13 版/);
  expect(onPublished).toHaveBeenCalledExactlyOnceWith(version.id, expect.any(AbortSignal));
  expect(submissions).toBe(1);
  expect(lookups).toBe(2);
  second.unmount();

  const changed = renderCut("unrelated-version", vi.fn().mockResolvedValue(null));
  expect(await screen.findByRole("alert")).toHaveTextContent("当前作品版本与截取结果不一致");
  expect(screen.queryByRole("button", { name: "打开截取文件" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "截取另一段" })).not.toBeInTheDocument();
  changed.unmount();

  const revokeObjectURL = vi.fn();
  vi.stubGlobal("URL", Object.assign(class extends URL {}, { createObjectURL: () => "blob:original-cut", revokeObjectURL }));
  const reopened = renderCut(version.id);
  const open = await screen.findByRole("button", { name: "打开截取文件" });
  expect(submissions).toBe(1);
  expect(media.mock.calls.some(([path]) => path.endsWith("/outputs/1"))).toBe(false);
  fireEvent.click(open);
  const video = await screen.findByLabelText("已保存的截取片段");
  expect(video).toHaveAttribute("src", "blob:original-cut");
  expect(video).toHaveAttribute("controls");
  expect(video).not.toHaveAttribute("autoplay");
  expect(screen.getByRole("link", { name: "下载 MP4" })).toHaveAttribute("href", "blob:original-cut");
  publishedHeadAdvanced = true;
  reopened.rerender(<SourceClipCut target={target} currentVersionId="advanced" onJob={vi.fn()} onPublished={onPublished} />);
  expect(video).not.toBeInTheDocument();
  expect(revokeObjectURL).toHaveBeenCalledWith("blob:original-cut");
  reopened.unmount();

  const advanced = { ...target, baseVersionId: "advanced", baseSequence: 14, clipNumber: 3,
    assetId: "next-source", sourceName: "next.mp4", start: 2, end: 3 };
  renderCut(advanced.baseVersionId, vi.fn().mockResolvedValue(null), advanced);
  expect(await screen.findByText(/截取文件已保存到第 13 版，当前作品版本已变化/)).toBeInTheDocument();
  expect(screen.queryByLabelText("已保存的截取片段")).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "打开截取文件" })).not.toBeInTheDocument();
  expect(media.mock.calls.filter(([path]) => path.endsWith("/outputs/1"))).toHaveLength(1);
  fireEvent.click(screen.getByRole("button", { name: "截取另一段" }));
  expect(await screen.findByText("镜头 3 · next.mp4 · 作品第 14 版")).toBeInTheDocument();
  expect(submissions).toBe(1);
  await verifyPreparation();
  await screen.findByText(/已核对这次准备/);
  fireEvent.click(screen.getByRole("button", { name: "截取并保存" }));
  await waitFor(() => expect(submissions).toBe(2));
  const nextPost = media.mock.calls.filter(([path]) => path === mediaPath).at(-1)![1];
  const nextInput = JSON.parse(nextPost?.body as string);
  expect(nextInput).toEqual({ request_id: expect.any(String), base_version_id: "advanced", asset_id: "next-source",
    start_seconds: 2, end_seconds: 3, preparation_request_id: preparationId });
  expect(nextInput.request_id).not.toBe(original?.request_id);
});

it.each(["existing job", "failed read", "different input", "different version", "different member"])(
  "reads the original cut without resubmitting when the context has %s", async scenario => {
    const request = "12345678-1234-4234-8234-123456789abc";
    const input: SourceClipCutInput = { request_id: request, base_version_id: "base", asset_id: target.assetId,
      start_seconds: 1.25, end_seconds: 2.25, preparation_request_id: preparationId };
    localStorage.setItem(`yaohe:source-clip-cut:v1:${actorScope}:work`, JSON.stringify({ input,
      sourceName: target.sourceName, clipNumber: target.clipNumber, baseSequence: target.baseSequence }));
    let lookups = 0;
    const media = vi.fn((path: string) => {
      if (path === `${mediaPath}?request_id=${request}`) {
        if (++lookups === 1 || scenario === "different version" || scenario === "different member") {
          return json({ detail: "任务媒体作业不存在" }, 404);
        }
        if (scenario === "failed read") return json({ detail: "截取服务暂不可用" }, 503);
        return json({ request_id: request, items: [audioCutJob], submitted_input: {
          base_version_id: "base", asset_id: input.asset_id, start_seconds: 1.25,
          duration_seconds: scenario === "different input" ? 1.5 : 1, preparation_request_id: preparationId,
        } });
      }
      if (path === jobPath) return json({ ...audioCutJob, status: "cancelled" });
      throw new Error(`Unexpected request ${path}`);
    });
    const originalFetch = mockRequests(media);
    const view = renderCut();
    await screen.findByText("暂未查到这次截取，请稍后再核对。");
    if (scenario === "different member") {
      vi.stubGlobal("fetch", (path: string, init?: RequestInit) => path === preparationPath
        ? originalFetch(path, init).then(async response => json({ ...await response.json(), actor_scope: "d".repeat(64) }))
        : originalFetch(path, init));
    }
    if (scenario === "different version") {
      view.rerender(<SourceClipCut target={{ ...target, baseVersionId: "advanced", baseSequence: 13 }} currentVersionId="advanced" onJob={vi.fn()} onPublished={vi.fn()} />);
    }
    const lookup = screen.getByRole("button", { name: "核对截取状态" });
    await waitFor(() => expect(lookup).toBeEnabled());
    fireEvent.click(lookup);
    if (scenario === "existing job") await screen.findByText("已取消这次截取。");
    else if (scenario === "different version") await screen.findByText("暂未查到这次截取，请稍后再核对。");
    else await screen.findByRole("alert");
    expect(lookups).toBe(scenario === "different member" ? 1 : 2);
    expect(media.mock.calls.some(([path]) => path === mediaPath)).toBe(false);
    expect(screen.queryByRole("button", { name: "按原请求重新提交" })).not.toBeInTheDocument();
  },
);

it("keeps an unverified original receipt when its job is stale", async () => {
  const media = vi.fn((path: string) => {
    if (path === mediaPath) return json(audioCutJob, 202);
    if (path === jobPath) return json({ ...audioCutJob, status: "stale" });
    throw new Error(`Unexpected request ${path}`);
  });
  mockRequests(media);
  const first = renderCut();
  await verifyPreparation();
  await screen.findByText(/已核对这次准备/);
  fireEvent.click(screen.getByRole("button", { name: "截取并保存" }));
  await screen.findByText("原版本、素材或设备准备已失效。请重新核对。");
  first.unmount();
  renderCut("advanced", vi.fn().mockResolvedValue(null), { ...target, baseVersionId: "advanced", baseSequence: 13 });
  await screen.findByText("原版本、素材或设备准备已失效。请重新核对。");
  expect(screen.queryByRole("button", { name: "截取另一段" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "打开截取文件" })).not.toBeInTheDocument();
  expect(media.mock.calls.filter(([path]) => path === mediaPath)).toHaveLength(1);
});

it.each([
  { name: "verified history", parent: "base", recovery: true },
  { name: "a success receipt racing with a head change", parent: "base", currentResult: true, recovery: true },
  { name: "wrong parent", parent: "unrelated", error: "截取结果与作品历史版本不一致" },
  { name: "unavailable history", error: "暂时无法核对这次截取的状态" },
  { name: "wrong request", parent: "base", wrongRequest: true, error: "暂时无法核对这次截取的状态" },
])("checks a first observation of a completed cut with $name", async ({ parent, currentResult, recovery, wrongRequest, error }) => {
  let requestId: string | undefined;
  let completed = false;
  const detailPath = `/api/creation-tasks/work/timeline/versions/${version.id}`;
  const media = vi.fn((path: string, init?: RequestInit) => {
    if (path === mediaPath && init?.method === "POST") {
      requestId = JSON.parse(init.body as string).request_id;
      return json(audioCutJob, 202);
    }
    if (path === jobPath) {
      if (!completed) return json(audioCutJob);
      const publication = { request_id: wrongRequest ? "other-request" : requestId, base_version_id: "base", timeline_version_id: version.id };
      if (currentResult) return json({ ...audioCutJob, status: "succeeded", result: {
        ...publication, output_refs: ["artifact:mp4"], output_urls: [`${jobPath}/outputs/1`],
      } });
      return json({ ...audioCutJob, status: "stale", published_version: publication });
    }
    if (path === detailPath) return parent
      ? json({ task_id: "work", version: { ...version, parent_version_id: parent, is_current: false } })
      : json({ detail: "无法读取历史版本" }, 409);
    throw new Error(`Unexpected request ${path}`);
  });
  mockRequests(media);
  const first = renderCut();
  await verifyPreparation();
  await screen.findByText(/已核对这次准备/);
  fireEvent.click(screen.getByRole("button", { name: "截取并保存" }));
  await screen.findByRole("button", { name: "取消截取" });
  first.unmount();
  const key = `yaohe:source-clip-cut:v1:${actorScope}:work`;
  const pending = localStorage.getItem(key);
  expect(JSON.parse(pending!)).toMatchObject({ jobId: audioCutJob.job_id });
  expect(JSON.parse(pending!)).not.toHaveProperty("observedPublication");

  completed = true;
  const advanced = { ...target, baseVersionId: "advanced", baseSequence: 14, clipNumber: 3, sourceName: "next.mp4" };
  const onPublished = vi.fn().mockResolvedValue(null);
  renderCut(advanced.baseVersionId, onPublished, advanced);
  if (recovery) {
    expect(await screen.findByText(/截取文件已保存到第 13 版，当前作品版本已变化/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "截取另一段" }));
    expect(await screen.findByText("镜头 3 · next.mp4 · 作品第 14 版")).toBeInTheDocument();
  } else {
    expect(await screen.findByRole("alert")).toHaveTextContent(error!);
    expect(screen.queryByRole("button", { name: "截取另一段" })).not.toBeInTheDocument();
    expect(localStorage.getItem(key)).toBe(pending);
  }
  expect(onPublished).toHaveBeenCalledTimes(currentResult ? 1 : 0);
  expect(screen.queryByRole("button", { name: "打开截取文件" })).not.toBeInTheDocument();
  expect(media.mock.calls.filter(([path]) => path === detailPath)).toHaveLength(wrongRequest ? 0 : 1);
  expect(media.mock.calls.filter(([path]) => path === mediaPath)).toHaveLength(1);
  expect(media.mock.calls.some(([path]) => path.includes("/outputs/"))).toBe(false);
});

it("offers explicit recovery on a failed job with the original identity", async () => {
  const media = vi.fn((path: string, init?: RequestInit) => {
    if (path === mediaPath && init?.method === "POST") return json(audioCutJob, 202);
    if (path === jobPath) return json({ ...audioCutJob, status: "failed", failure_reason: "cut_failed", repair_action: "Service error /private/fixture" });
    if (path === `${jobPath}/retry` && init?.method === "POST") return json(audioCutJob, 202);
    throw new Error(`Unexpected request ${path}`);
  });
  mockRequests(media);
  renderCut();
  await verifyPreparation();
  await screen.findByText(/已核对这次准备/);
  fireEvent.click(screen.getByRole("button", { name: "截取并保存" }));
  const retry = await screen.findByRole("button", { name: "重试这次截取" });
  expect(screen.getByRole("status")).toHaveTextContent("截取未完成。请先核对原片是否还能打开。");
  expect(screen.queryByText(/cut_failed|\/private\/fixture/)).not.toBeInTheDocument();
  expect(media.mock.calls.some(([path]) => path.endsWith("/retry"))).toBe(false);
  fireEvent.click(retry);
  await waitFor(() => expect(media).toHaveBeenCalledWith(`${jobPath}/retry`, expect.objectContaining({ method: "POST" })));
  expect(media.mock.calls.filter(([path]) => path === mediaPath)).toHaveLength(1);
  expect(screen.queryByRole("button", { name: "打开截取文件" })).not.toBeInTheDocument();
});

it("associates a published media job only with its result version", () => {
  const saved: TaskMediaJob = { ...audioCutJob, status: "succeeded", result: {
    request_id: "request", base_version_id: "base", media_job_id: "inner", timeline_version_id: "published", output_refs: ["artifact:mp4"], log_path: null,
  } };
  expect(taskMediaJobMatchesContext(audioCutJob, "base", [])).toBe(true);
  expect(taskMediaJobMatchesContext(saved, "published", [])).toBe(true);
  expect(taskMediaJobMatchesContext(saved, "base", [])).toBe(false);
  expect(taskMediaJobMatchesContext(saved, "other", [])).toBe(false);
});
