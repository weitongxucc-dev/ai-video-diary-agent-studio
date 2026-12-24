import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { CreationTaskWorkspace } from "@/lib/types";
import { NarrationWaveformTrack } from "../NarrationWaveformTrack";


afterEach(() => vi.unstubAllGlobals());

const workspace = {
  task: { id: "task", narration_cache_key: "audio-one" },
  montage: {
    duration_seconds: 4,
    clips: [{ id: "clip-two", cue_id: "cue-two", timeline_start_seconds: 1, timeline_end_seconds: 2 }],
    cues: [{ id: "cue-two", text: "接口特写" }],
  },
} as CreationTaskWorkspace;

it("draws the corresponding audio range and selects its shot; never keeps old peaks after audio changes", async () => {
  const fetcher = vi.fn().mockResolvedValue(Response.json({ source_id: "source", duration_seconds: 2, seconds_per_peak: .5, peaks: [0, 0, .5, 1] }));
  vi.stubGlobal("fetch", fetcher);
  const select = vi.fn();
  const view = render(<NarrationWaveformTrack versionId="v1" durationSeconds={workspace.montage!.duration_seconds} taskId={workspace.task.id} narrationCacheKey={workspace.task.narration_cache_key} clips={workspace.montage!.clips} cues={workspace.montage!.cues} selectedId="clip-two" onSelect={select} />);
  const button = await screen.findByRole("button", { name: "定位配音：接口特写" });
  expect(button.getAttribute("aria-pressed")).toBe("true");
  expect(button).toHaveStyle({left:"25%",width:"25%"});
  expect(button.querySelector("path")?.getAttribute("d")).toBe("M0,6.5V17.5 M0.5,1V23");
  fireEvent.click(button);
  expect(select).toHaveBeenCalledWith("clip-two");
  fetcher.mockImplementation(() => new Promise(() => {}));
  view.rerender(<NarrationWaveformTrack versionId="v1" durationSeconds={workspace.montage!.duration_seconds} taskId={workspace.task.id} narrationCacheKey="audio-two" clips={workspace.montage!.clips} cues={workspace.montage!.cues} selectedId={null} onSelect={select} />);
  expect(screen.queryByRole("button", { name: "定位配音：接口特写" })).toBeNull();
  expect(screen.getByRole("status").textContent).toContain("正在读取");
});

it("shows a retry action on a failed read instead of invented waveform data", async () => {
  vi.stubGlobal("fetch", vi.fn().mockImplementation(async () => new Response(null,{status:503})));
  render(<NarrationWaveformTrack versionId="v1" durationSeconds={workspace.montage!.duration_seconds} taskId={workspace.task.id} narrationCacheKey={workspace.task.narration_cache_key} clips={workspace.montage!.clips} cues={workspace.montage!.cues} selectedId={null} onSelect={() => {}} />);
  const retry = await screen.findByRole("button", { name: "波形读取失败 · 重试" });
  expect(document.querySelector("svg")).toBeNull();
  await act(async () => fireEvent.click(retry));
  expect(fetch).toHaveBeenCalledTimes(2);
});

it("reads the original narration job before drawing, and rejects a stale timeline", async () => {
  const receipt = {operation:"narration_waveform", result_kind:"waveform", job_id:"wave-one", status:"succeeded", base_version_id:"v1"};
  const done = {...receipt, result:{seconds_per_peak:.5,peaks:[0,0,.5,1]}};
  const fetcher = vi.fn().mockResolvedValueOnce(Response.json(receipt)).mockResolvedValueOnce(Response.json(done))
    .mockResolvedValueOnce(Response.json(done));
  vi.stubGlobal("fetch",fetcher);
  const lane = (versionId:string) => <NarrationWaveformTrack versionId={versionId} taskId="task" narrationCacheKey="audio-one"
    durationSeconds={4} clips={workspace.montage!.clips} cues={workspace.montage!.cues} selectedId={null} onSelect={vi.fn()} />;
  const view = render(lane("v1"));
  const clip = await screen.findByRole("button", {name:"定位配音：接口特写"});
  expect(clip.querySelector("path")).toHaveAttribute("d","M0,6.5V17.5 M0.5,1V23");
  expect(fetcher.mock.calls[1][0]).toContain("/media-jobs/wave-one");
  view.rerender(lane("v2"));
  expect(await screen.findByRole("button",{name:"波形读取失败 · 重试"})).toBeVisible();
  expect(view.container.querySelector("svg")).toBeNull();
});
