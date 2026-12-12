import { fireEvent, render, screen } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import type { CreationTaskMontageClip } from "@/lib/types";
import { VisualEffectsInspector } from "../VisualEffectsInspector";

it("previews the selected shot without saving and makes a separate explicit save available", () => {
  const save = vi.fn(), preview = vi.fn(), draft = vi.fn();
  const clip = { id: "clip-b", locked: false } as CreationTaskMontageClip;
  render(<VisualEffectsInspector clip={clip} allClipIds={["clip-a", "clip-b"]} versionId="version" busy={false}
    onSave={save} onPreview={preview} onDraftChange={draft} />);
  fireEvent.click(screen.getByText("画面与人像"));
  const saturation = screen.getByLabelText("饱和度");
  fireEvent.change(saturation, { target: { value: "1.2" } });
  fireEvent.blur(saturation);
  expect(draft).toHaveBeenCalledOnce();
  expect(save).not.toHaveBeenCalled();
  expect(preview).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "预览当前镜头" }));
  expect(preview).toHaveBeenCalledExactlyOnceWith({
    base_version_id: "version", clip_ids: ["clip-b"],
    effects: expect.objectContaining({ saturation: 1.2 }),
  });
  expect(save).not.toHaveBeenCalled();

  fireEvent.click(screen.getByLabelText("应用同一组参数到全部镜头"));
  expect(screen.getByRole("button", { name: "预览当前镜头" })).toBeDisabled();
  expect(save).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "保存画面草稿" }));
  expect(save).toHaveBeenCalledExactlyOnceWith({
    base_version_id: "version", clip_ids: ["clip-a", "clip-b"],
    effects: expect.objectContaining({ saturation: 1.2 }),
  });
  expect(clip.visual_effects).toBeUndefined();
});

it("keeps geometry, color and fades on the same staged input and validates before previewing", () => {
  const save = vi.fn(), preview = vi.fn();
  const clip = { id: "clip-a", locked: false, visual_effects: {
    exposure: .5, contrast: 1, saturation: 1, temperature: 0,
  } } as CreationTaskMontageClip;
  render(<VisualEffectsInspector clip={clip} allClipIds={["clip-a"]} versionId="version" busy={false}
    onSave={save} onPreview={preview} onDraftChange={vi.fn()} />);
  fireEvent.click(screen.getByText("画面与人像"));
  fireEvent.change(screen.getByLabelText("缩放倍数"), { target: { value: "0.8" } });
  fireEvent.change(screen.getByLabelText("旋转角度（顺时针）"), { target: { value: "30" } });
  fireEvent.change(screen.getByLabelText("水平位置（画幅宽度比例）"), { target: { value: "0.1" } });
  const fade = screen.getByLabelText("淡出至黑场（秒）");
  const previewButton = screen.getByRole("button", { name: "预览当前镜头" });

  fireEvent.change(fade, { target: { value: "" } });
  fireEvent.click(previewButton);
  expect(preview).not.toHaveBeenCalled();
  fireEvent.change(fade, { target: { value: "0.4" } });
  fireEvent.click(previewButton);
  expect(preview).toHaveBeenCalledExactlyOnceWith({
    base_version_id: "version", clip_ids: ["clip-a"],
    effects: expect.objectContaining({ zoom: .8, rotation: 30, offset_x: .1, exposure: .5, fade_out_seconds: .4 }),
  });
  expect(save).not.toHaveBeenCalled();
});
