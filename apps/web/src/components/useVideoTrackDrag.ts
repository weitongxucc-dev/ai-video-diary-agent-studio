import { useEffect, useRef, useState, type PointerEvent } from "react";
import type { CreationTaskExactEditInput, CreationTaskMontage, CreationTaskMontageClip } from "@/lib/types";

type Montage = Pick<CreationTaskMontage, "clips" | "duration_seconds" | "video_tracks" | "audio_timeline">;
type Edit = Extract<CreationTaskExactEditInput, {operation_type:"EditVideoTrack"}>["video_track_edit"];
type Gesture = {
  pointer: number; x: number; y: number; laneLeft: number; width: number;
  edge: "start" | "end" | "move"; version: string; id: string;
};
type Preview = { lane: string; start: number; end: number; error?: string; snapped?: number; edit: Edit };
const ms = (value: number) => Math.round(value * 1000);
const laneOf = (shot: CreationTaskMontageClip) => shot.video_track_id ?? "v1";

export function linkedMoveBlocked(montage: Montage, clip: CreationTaskMontageClip, delta: number) {
  return delta !== 0 && clip.linked_audio_clip_ids?.some(id => {
    const lane = montage.audio_timeline?.tracks.find(track => track.clips.some(sound => sound.id === id));
    const sound = lane?.clips.find(item => item.id === id);
    if (!sound || lane?.locked || sound.locked) return true;
    const start = sound.timeline_start_ms + delta;
    const length = Math.round((sound.source_end_ms - sound.source_start_ms) / (sound.playback_rate ?? 1));
    return start < 0 || start + length > ms(montage.duration_seconds);
  });
}

function propose(montage: Montage, shot: CreationTaskMontageClip, lane: string, gesture: Gesture,
  dx: number, playhead: number, snap: boolean): Preview {
  const duration = ms(montage.duration_seconds);
  const left = ms(shot.timeline_start_seconds), right = ms(shot.timeline_end_seconds);
  const {edge, width} = gesture;
  const shift = Math.round(dx * duration / width);
  let start = edge === "end" ? left : left + shift;
  let end = edge === "start" ? right : right + shift;
  let snapped: number | undefined;
  const others = montage.clips.filter(item => item.id !== shot.id);
  if (snap) {
    let distance = 8 * duration / width;
    let correction = 0;
    const stops = [ms(playhead), 0, duration, ...others.flatMap(item => [ms(item.timeline_start_seconds), ms(item.timeline_end_seconds)])];
    for (const point of stops) {
      for (const current of edge === "move" ? [start, end] : [edge === "start" ? start : end]) {
        const delta = point - current;
        if (Math.abs(delta) >= distance) continue;
        const a = edge === "end" ? start : start + delta, b = edge === "start" ? end : end + delta;
        if (a < 0 || b > duration || (edge !== "move" && (a < left || b > right || b - a < 40))) continue;
        correction = delta;
        distance = Math.abs(delta);
        snapped = point;
      }
    }
    if (edge !== "end") start += correction;
    if (edge !== "start") end += correction;
  }
  const base = {track_id: laneOf(shot), clip_id: shot.id};
  const edit: Edit = edge === "move"
    ? {...base, action:"move", destination_track_id:lane, timeline_start_ms:start}
    : {...base, action:"trim", start_ms:start, end_ms:end};
  let error: string | undefined;
  if (montage.video_tracks?.find(track => track.id === lane)?.locked) error = "目标轨道已锁定";
  else if (edge !== "move" && (start < left || end > right)) error = "请向镜头内侧裁剪";
  else if (edge !== "move" && end - start < 40) error = "至少保留 0.04 秒";
  else if (start < 0 || end > duration) error = "镜头超出作品范围";
  else if (others.some(other => laneOf(other) === lane && ms(other.timeline_start_seconds) < end
    && ms(other.timeline_end_seconds) > start)) error = "此处已有镜头";
  else if (edge !== "move" && shot.linked_audio_clip_ids?.length) error = "请先解除音画关联";
  else if (linkedMoveBlocked(montage, shot, start - left)) error = "关联声音无法移到这里";
  return {lane, start, end, edit, error, snapped};
}

export function useVideoTrackDrag(montage: Montage, version: string | null, disabled: boolean,
  playhead: number, snap: boolean, save: (input: Edit) => unknown) {
  const gesture = useRef<Gesture | null>(null);
  const moved = useRef(false);
  const [preview, setPreview] = useState<Preview>();
  function cancel() {
    gesture.current = null;
    setPreview(undefined);
  }
  useEffect(() => {
    cancel();
    window.addEventListener("blur", cancel);
    return () => window.removeEventListener("blur", cancel);
  }, [version, disabled]);

  function update(event: PointerEvent<HTMLButtonElement>, shot: CreationTaskMontageClip) {
    const g = gesture.current;
    if (!g || g.pointer !== event.pointerId || g.id !== shot.id || g.version !== version || disabled) return;
    const lane = event.currentTarget.parentElement!;
    const bounds = lane.getBoundingClientRect();
    if (bounds.width !== g.width) { cancel(); return; }
    const dx = event.clientX - g.x + g.laneLeft - bounds.left;
    if (g.edge !== "move" && Math.abs(dx) < 4) return;
    if (!moved.current && Math.hypot(dx, event.clientY - g.y) < 4) return;
    moved.current = true;
    let target = laneOf(shot);
    if (g.edge === "move") {
      const rows = lane.parentElement!.parentElement!.querySelectorAll<HTMLElement>("[data-video-track]");
      const row = Array.from(rows).find(item => {
        const box = item.getBoundingClientRect();
        return event.clientY >= box.top && event.clientY < box.bottom;
      });
      if (!row || event.clientX < bounds.left || event.clientX > bounds.right) return;
      target = row.dataset.videoTrack!;
    }
    return propose(montage, shot, target, g, dx, playhead, snap);
  }

  function handlers(shot: CreationTaskMontageClip, locked: boolean) {
    return {
      onPointerDown(event: PointerEvent<HTMLButtonElement>) {
        if (event.button !== 0 || gesture.current) return;
        moved.current = false;
        if (locked || disabled || !version) return;
        const button = event.currentTarget;
        const box = button.getBoundingClientRect();
        const lane = button.parentElement!.getBoundingClientRect();
        if (!lane.width) return;
        const grip = Math.min(8, box.width / 4);
        const edge = event.clientX - box.left <= grip ? "start" : box.right - event.clientX <= grip ? "end" : "move";
        button.setPointerCapture(event.pointerId);
        gesture.current = {pointer:event.pointerId, id:shot.id, version, x:event.clientX, y:event.clientY,
          laneLeft:lane.left, width:lane.width, edge};
      },
      onPointerMove(event: PointerEvent<HTMLButtonElement>) {
        if (gesture.current) setPreview(update(event, shot));
      },
      onPointerUp(event: PointerEvent<HTMLButtonElement>) {
        if (!gesture.current || gesture.current.pointer !== event.pointerId) return;
        const next = update(event, shot);
        cancel();
        if (!next || locked || next.error || (next.lane === laneOf(shot) && next.start === ms(shot.timeline_start_seconds)
          && next.end === ms(shot.timeline_end_seconds))) return;
        save(next.edit);
      },
      onPointerCancel: cancel, onLostPointerCapture: cancel,
      onKeyDown(event: React.KeyboardEvent) { if (event.key === "Escape") cancel(); },
    };
  }
  return {handlers, preview, moved};
}
