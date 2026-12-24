"use client";

import type { ReactNode } from "react";
import type { CreationTaskMontage, CreationTaskSubtitleTrack } from "@/lib/types";
import { Button } from "./ui/button";
import ui from "./VideoEditor.module.css";

export function SubtitleTimelineTrack({ track, montage, selectedCueId, onSelect, onEdit, toggle, showSelection = true }: {
  showSelection?: boolean;
  toggle?: ReactNode;
  track?: CreationTaskSubtitleTrack; montage: Pick<CreationTaskMontage, "clips" | "duration_seconds">; selectedCueId: string | null;
  onSelect: (cueId: string, time: number) => void; onEdit?: (cueId: string) => void;
}) {
  const cues = track?.cues.filter(cue => cue.start_seconds >= 0 && cue.start_seconds < montage.duration_seconds);
  const selected = cues?.find(cue => cue.id === selectedCueId);
  return <>
    <div className={ui.track}><span><span className={ui.trackNumber} aria-hidden>{track?.language === "en-US" ? "EN" : "T1"}</span>{track?.language === "en-US" ? "英文" : "字幕"}{toggle}</span>
      <div className={ui.subtitleLane} lang={track?.language}>{cues?.map(cue => (
      <button title={cue.text} key={cue.id} type="button" style={{ left: `${cue.start_seconds / montage.duration_seconds * 100}%`, width: `${(cue.end_seconds - cue.start_seconds) / montage.duration_seconds * 100}%` }}
        data-review={cue.needs_review === true} aria-label={`定位字幕：${cue.text}${cue.needs_review === true ? " · 待核对" : ""}`} aria-pressed={selected?.id === cue.id} onClick={() => onSelect(cue.id, cue.start_seconds)}>
        <span className={ui.timelineCaption}>{cue.needs_review === true ? "待核对 · " : ""}{cue.text}</span>
      </button>
    ))}</div></div>
    {selected && showSelection ? <div className={ui.timelineSelection} aria-label="所选字幕内容"><span>{selected.text}</span>{onEdit ? <Button variant="ghost" onClick={() => onEdit(selected.id)}>编辑字幕</Button> : null}</div> : null}
  </>;
}
