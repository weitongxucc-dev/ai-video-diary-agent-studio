"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { CreationTaskWorkspace } from "@/lib/types";
import { canOpenStage, type WorkspaceView } from "./stage-navigation";

export type EditorPosition = {
  view: WorkspaceView;
  playhead: number;
  audioId: string | null;
  clipId: string | null;
  overlayId: string | null;
  cueId: string | null;
  subtitleTrackId: string | null;
  narrationId: string | null;
  coverSelected: boolean;
};

function readPosition(key: string, workspace: CreationTaskWorkspace): Partial<EditorPosition> | null {
  try {
    const stored = JSON.parse(window.localStorage.getItem(key) ?? "null") as
      (EditorPosition & { versionId: string }) | null;
    if (!stored || stored.versionId !== workspace.task.current_timeline_version_id) return null;
    const track = workspace.subtitle_tracks.find(item => item.id === stored.subtitleTrackId
      && item.timeline_version_id === stored.versionId);
    const montage = workspace.montage;
    return {
      view: canOpenStage(stored.view, workspace) ? stored.view : undefined,
      playhead: typeof stored.playhead === "number" && Number.isFinite(stored.playhead)
        ? Math.max(0, Math.min(stored.playhead, montage?.duration_seconds ?? 0)) : 0,
      audioId: montage?.audio_timeline?.tracks.some(item => item.id === stored.audioId
        || item.clips.some(clip => clip.id === stored.audioId)) ? stored.audioId : null,
      clipId: montage?.clips.some(item => item.id === stored.clipId) ? stored.clipId : null,
      overlayId: montage?.graphic_overlays?.some(item => item.id === stored.overlayId) ? stored.overlayId : null,
      cueId: track?.cues.some(item => item.id === stored.cueId) ? stored.cueId : null,
      subtitleTrackId: track?.id,
      narrationId: workspace.narration?.segments.some(item => item.id === stored.narrationId) ? stored.narrationId : null,
      coverSelected: stored.coverSelected === true && Boolean(workspace.cover_asset || workspace.cover_frame_capability.available),
    };
  } catch {
    // A damaged or unavailable browser preference must not block the editor.
    return null;
  }
}

/** Cold-start view preferences. The loaded workspace still owns every selectable object. */
export function useEditorPosition(
  memberTaskScope: string | null,
  workspace: CreationTaskWorkspace,
  active: boolean,
  position: EditorPosition,
  restore: (position: Partial<EditorPosition>) => void,
) {
  const key = memberTaskScope && `editor-position:${memberTaskScope}`;
  const [loadedKey, setLoadedKey] = useState<string | null>(null);
  const hasFreshPosition = useRef(false);
  const currentRestore = useRef(restore);
  currentRestore.current = restore;
  const versionId = workspace.task.current_timeline_version_id;
  useLayoutEffect(() => {
    if (!key || !versionId || key === loadedKey) return;
    // Member identity can arrive after the user has already navigated or sought.
    if (!hasFreshPosition.current) {
      const saved = readPosition(key, workspace);
      if (saved) currentRestore.current(saved);
    }
    setLoadedKey(key);
  }, [key, loadedKey, versionId, workspace]);

  const snapshot = JSON.stringify({ ...position, versionId });
  useEffect(() => {
    if (!key || loadedKey !== key || !versionId || !active) return;
    try { window.localStorage.setItem(key, snapshot); }
    catch { /* View preferences are optional when browser storage is disabled. */ }
  }, [active, key, loadedKey, snapshot, versionId]);

  return useCallback(() => { hasFreshPosition.current = true; }, []);
}
