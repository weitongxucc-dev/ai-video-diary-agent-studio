import { act, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { publishPendingTimelineDrafts, useClipSplitDraft } from "../creation-task/useManualTimelineDraft";

const scope = JSON.stringify(["work", "task", "member"]);
const report = vi.fn();
const range = "source-range-draft:" + scope;
const split = { clipId: "clip", versionId: "v1", seconds: "1.25", held: false };

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  localStorage.clear();
  report.mockClear();
});

it("reports only scoped blockers on reopen, keeping each until its own hold or discard", () => {
  vi.stubGlobal("electronAPI", { setPendingTimelineDrafts: report });
  localStorage.setItem(range, JSON.stringify({ held: false, input: { private: "never share this" } }));
  publishPendingTimelineDrafts();
  expect(report).toHaveBeenLastCalledWith([scope]);
  const { result } = renderHook(() => useClipSplitDraft(scope));
  act(() => result.current[1](split));
  act(() => result.current[1]({ ...split, held: true }));
  expect(report).toHaveBeenLastCalledWith([scope]);
  localStorage.removeItem(range);
  publishPendingTimelineDrafts();
  expect(report).toHaveBeenLastCalledWith([]);
  act(() => result.current[1](split));
  expect(report).toHaveBeenLastCalledWith([scope]);
  act(() => result.current[1](null));
  expect(report).toHaveBeenLastCalledWith([]);
});

it("keeps unsaved local changes protected when storage fails", () => {
  vi.stubGlobal("electronAPI", { setPendingTimelineDrafts: report });
  const { result } = renderHook(() => useClipSplitDraft(scope));
  vi.spyOn(Storage.prototype, "setItem").mockImplementationOnce(() => { throw new Error("quota"); });
  act(() => result.current[1](split));
  expect(result.current[2]).toBe(true);
  expect(report).toHaveBeenLastCalledWith([scope]);
  act(() => result.current[1](null));
  expect(report).toHaveBeenLastCalledWith([]);
});
