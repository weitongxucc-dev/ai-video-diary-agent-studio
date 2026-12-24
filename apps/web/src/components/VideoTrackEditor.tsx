"use client";

import { useState, type ReactNode } from "react";
import { ArrowDown, ArrowUp, Eye, EyeOff, Lock, Unlock, Magnet, ListPlus, Scissors, Trash2 } from "lucide-react";
import type { CreationTaskExactEditInput, CreationTaskMontage, CreationTaskMontageClip } from "@/lib/types";
import { AppSelect, AppSelectOption } from "./AppSelect";
import { IconButton } from "./ui/icon-button";
import { linkedMoveBlocked, useVideoTrackDrag } from "./useVideoTrackDrag";
import ui from "./VideoEditor.module.css";
import styles from "./VideoTrackEditor.module.css";

type Montage = Pick<CreationTaskMontage, "clips" | "duration_seconds" | "video_tracks" | "audio_timeline">;
type Track = NonNullable<Montage["video_tracks"]>[number];
type TrackEdit = Extract<CreationTaskExactEditInput, { operation_type: "EditVideoTrack" }>["video_track_edit"];

type Props = {
  montage: Montage;
  playhead: number;
  snapping: boolean;
  draftPending?: boolean;
  versionId: string | null;
  busy: boolean;
  selectedClipId: string | null;
  onSelectClip: (clip: CreationTaskMontageClip) => void;
  renderThumbnail: (clip: CreationTaskMontageClip) => ReactNode;
  formatTime: (seconds: number) => string;
  onPreview?: (input: CreationTaskExactEditInput) => unknown;
  onDraftChange?: () => void;
};

const defaultTracks: Track[] = [
  {id: "v1", name: "视频 1", visible: true, locked: false},
  {id: "v2", name: "视频 2", visible: true, locked: false},
];
const trackFor = (clip: CreationTaskMontageClip) => clip.video_track_id ?? "v1";
const ms = (seconds: number) => Math.round(seconds * 1000);

export function VideoTrackTools({montage, playhead, selectedClipId, busy, versionId, snapping, toggleSnap, onPreview, draftPending}:
  Omit<Props, "onSelectClip" | "renderThumbnail" | "formatTime"> & {toggleSnap: () => void}) {
  const tracks = montage.video_tracks;
  if (!tracks || !onPreview) return null;
  const next = ["v2", "v3", "v4", "v5", "v6"].find(id => !tracks.some(track => track.id === id));
  const disabled = busy || !versionId || draftPending;
  const shot = montage.clips.find(item => item.id === selectedClipId);
  const at = ms(playhead);
  const canSplit = shot && !shot.locked && !shot.linked_audio_clip_ids?.length &&
    tracks.some(track => track.id === trackFor(shot) && !track.locked) &&
    at - ms(shot.timeline_start_seconds) >= 40 && ms(shot.timeline_end_seconds) - at >= 40;
  return <div className={styles.tools} role="group" aria-label="镜头剪辑">
    <IconButton label="在播放头切开镜头" disabled={disabled || !canSplit}
      onClick={() => shot && onPreview({operation_type:"SplitClip",clip_id:shot.id,split_time_seconds:at/1000})}><Scissors/></IconButton>
    <IconButton label="自动吸附" aria-pressed={snapping} description="拖动时对齐播放头和镜头边缘" onClick={toggleSnap}><Magnet/></IconButton>
    <IconButton label="添加视频轨" disabled={disabled || !next || tracks.length >= 6}
      onClick={() => next && onPreview({operation_type:"EditVideoTrack", video_track_edit:{action:"add",track_id:next}})}><ListPlus/></IconButton>
  </div>;
}

export function VideoTrackEditor({ montage, playhead, snapping, draftPending, versionId, busy, selectedClipId, onSelectClip, renderThumbnail, formatTime, onPreview, onDraftChange }: Props) {
  const [open, setOpen] = useState<{ trackId: string; selectedWhenOpened: string | null; followClip: boolean } | null>(null);
  const tracks = montage.video_tracks ?? defaultTracks;
  const selected = montage.clips.find(clip => clip.id === selectedClipId);
  const activeId = open && (!open.followClip && open.selectedWhenOpened === selectedClipId ? open.trackId : selected && trackFor(selected));
  const track = tracks.find(item => item.id === activeId);
  const position = track ? tracks.indexOf(track) : -1;
  const clip = track && selected && trackFor(selected) === track.id ? selected : undefined;
  const disabled = busy || !onPreview || !versionId || Boolean(draftPending);
  const edit = (value: TrackEdit) => onPreview?.({operation_type: "EditVideoTrack", video_track_edit: value});

  const {handlers, preview, moved} = useVideoTrackDrag(montage, versionId, disabled || !montage.video_tracks, playhead, snapping, edit);
  const percent = (value: number) => `${value / ms(montage.duration_seconds) * 100}%`;
  const at = ms(playhead);
  const canTrim = clip && !disabled && !track?.locked && !clip.locked && !clip.linked_audio_clip_ids?.length;
  return <>
    {tracks.slice().reverse().map((item, index) => <div className={ui.track} key={item.id} data-video-track={item.id}>
      <span className={styles.header}>
        <span className={ui.trackNumber} aria-hidden>V{tracks.length - index}</span>
        <button type="button" disabled={!montage.video_tracks} aria-label={`${item.name}轨道设置`}
          aria-expanded={activeId === item.id} onClick={() => setOpen(activeId === item.id ? null : { trackId: item.id, selectedWhenOpened: selectedClipId, followClip: !!selected && trackFor(selected) === item.id })}>
          {item.locked && <Lock aria-hidden />}{!item.visible && <EyeOff aria-hidden />}{item.name}
        </button>
      </span>
      <div className={`${ui.videoLane} ${styles.lane}`} data-visible={item.visible}>
        {montage.clips.map((shot, i) => {
          if (trackFor(shot) !== item.id) return null;
          const name = `镜头 ${i + 1}`;
          const label = `${name}：${formatTime(shot.timeline_start_seconds)}–${formatTime(shot.timeline_end_seconds)}${item.locked || shot.locked ? "，已锁定" : shot.needs_confirmation ? "，待查看" : ""}${item.visible ? "" : "，轨道已隐藏"}`;
          const locked = item.locked || shot.locked;
          const draggable = !locked && !disabled && !!montage.video_tracks;
          return <button {...handlers(shot, locked)} data-editable={draggable} key={shot.id} type="button" className={ui.videoTimelineClip}
            style={{ left: `${shot.timeline_start_seconds / montage.duration_seconds * 100}%`, width: `${(shot.timeline_end_seconds - shot.timeline_start_seconds) / montage.duration_seconds * 100}%` }}
            title={label} aria-label={`定位${label}`} aria-pressed={shot.id === selectedClipId}
            onClick={event => { if (event.detail && moved.current) return; if (open) setOpen({ trackId: item.id, selectedWhenOpened: shot.id, followClip: true }); onSelectClip(shot); }}>
            <span className={ui.timelineThumbnail}>{renderThumbnail(shot)}</span><span className={ui.timelineClipLabel}><span>{name}</span><small>{(shot.timeline_end_seconds - shot.timeline_start_seconds).toFixed(1)}s</small>{item.locked || shot.locked ? <Lock aria-hidden /> : shot.needs_confirmation ? <span className={ui.clipReviewMark} aria-hidden /> : null}</span>
            {draggable && <><span className={styles.grip} aria-hidden/><span className={styles.grip} aria-hidden/></>}
          </button>;
        })}
        {preview?.lane === item.id && <>
          <span className={styles.ghost} data-conflict={!!preview.error} style={{left:percent(Math.max(0, preview.start)),
            width:percent(Math.max(0, Math.min(ms(montage.duration_seconds), preview.end) - Math.max(0,preview.start)))}}>
            <span role="status">{preview.error ?? `${(preview.start/1000).toFixed(3)} – ${(preview.end/1000).toFixed(3)} 秒`}</span>
          </span>
          {preview.snapped !== undefined && <span className={styles.guide} style={{left:percent(preview.snapped)}}/>}
        </>}
      </div>
    </div>)}
    {track && <section className={styles.controls} aria-label={`${track.name}轨道设置`}>
      <div className={styles.actions}>
        <strong>{track.name}</strong>
        <IconButton label={track.visible ? "隐藏视频轨" : "显示视频轨"} disabled={disabled || track.locked}
          onClick={() => edit({action: "visibility", track_id: track.id, visible: !track.visible})}>
          {track.visible ? <Eye/> : <EyeOff/>}
        </IconButton>
        <IconButton label={track.locked ? "解锁视频轨" : "锁定视频轨"} disabled={disabled}
          onClick={() => edit({action: "lock", track_id: track.id, locked: !track.locked})}>
          {track.locked ? <Lock/> : <Unlock/>}
        </IconButton>
        <IconButton label="上移视频轨" disabled={disabled || track.locked || !tracks[position + 1] || tracks[position + 1].locked}
          onClick={() => edit({action: "reorder", track_id: track.id, position: position + 1})}><ArrowUp/></IconButton>
        <IconButton label="下移视频轨" disabled={disabled || track.locked || !tracks[position - 1] || tracks[position - 1].locked}
          onClick={() => edit({action: "reorder", track_id: track.id, position: position - 1})}><ArrowDown/></IconButton>
        {track.id !== "v1" && tracks.length > 1 && !montage.clips.some(c => trackFor(c) === track.id) &&
          <IconButton label="删除空视频轨" disabled={disabled || track.locked}
            onClick={() => edit({action:"remove", track_id:track.id})}><Trash2/></IconButton>}
        {clip && <>
          <button className={ui.button} type="button" disabled={!canTrim || at <= ms(clip.timeline_start_seconds) || ms(clip.timeline_end_seconds) - at < 40}
            onClick={() => edit({action:"trim",track_id:track.id,clip_id:clip.id,start_ms:at,end_ms:ms(clip.timeline_end_seconds)})}>裁掉播放头前的画面</button>
          <button className={ui.button} type="button" disabled={!canTrim || at >= ms(clip.timeline_end_seconds) || at - ms(clip.timeline_start_seconds) < 40}
            onClick={() => edit({action:"trim",track_id:track.id,clip_id:clip.id,start_ms:ms(clip.timeline_start_seconds),end_ms:at})}>裁掉播放头后的画面</button>
        </>}
      </div>
      {clip && <ClipTrackControls key={JSON.stringify([clip.id, track.id, clip.timeline_start_seconds, clip.timeline_end_seconds])} montage={montage} tracks={tracks}
        track={track} clip={clip} disabled={disabled || track.locked || clip.locked} edit={edit} onDraftChange={onDraftChange}/>}
    </section>}
  </>;
}

function ClipTrackControls({montage, tracks, track, clip, disabled, edit, onDraftChange}: {
  montage: Montage; tracks: Track[]; track: Track; clip: CreationTaskMontageClip; disabled: boolean;
  edit: (input: TrackEdit) => unknown; onDraftChange?: () => void;
}) {
  const [destination, setDestination] = useState(track.id);
  const [start, setStart] = useState(String(clip.timeline_start_seconds));
  const [audioId, setAudioId] = useState("");
  const startMs = ms(Number(start));
  const endMs = startMs + ms(clip.timeline_end_seconds) - ms(clip.timeline_start_seconds);
  const changed = destination !== track.id || startMs !== ms(clip.timeline_start_seconds);
  const conflict = montage.clips.some(other => other.id !== clip.id && trackFor(other) === destination
    && startMs < ms(other.timeline_end_seconds) && endMs > ms(other.timeline_start_seconds));
  const invalidTime = start === "" || !Number.isFinite(startMs) || startMs < 0 || endMs > ms(montage.duration_seconds);
  const target = tracks.find(item => item.id === destination);
  const canMove = !disabled && changed && target && !target.locked && !conflict && !invalidTime;
  const audio = montage.audio_timeline?.tracks.flatMap(lane => lane.clips.map(item => ({lane, item}))) ?? [];
  const linkedIds = clip.linked_audio_clip_ids ?? [];
  const selectedAudio = audio.find(({item}) => item.id === audioId);
  const linked = linkedIds.includes(audioId);
  const delta = startMs - ms(clip.timeline_start_seconds);
  const audioWouldBlockMove = linkedMoveBlocked(montage, clip, delta);
  function linkUnavailable({lane, item}: (typeof audio)[number]) {
    if (lane.locked || item.locked) return true;
    if (linkedIds.includes(item.id)) return false;
    const audioEnd = item.timeline_start_ms + Math.round((item.source_end_ms - item.source_start_ms) / (item.playback_rate ?? 1));
    return item.timeline_start_ms >= ms(clip.timeline_end_seconds) || audioEnd <= ms(clip.timeline_start_seconds)
      || montage.clips.some(other => other.id !== clip.id && other.linked_audio_clip_ids?.includes(item.id));
  }
  const canLink = selectedAudio && !linkUnavailable(selectedAudio);
  return <>
    <form className={styles.actions} aria-label="移动视频镜头" onSubmit={event => {
      event.preventDefault();
      if (canMove && !audioWouldBlockMove) edit({action:"move", track_id:track.id, clip_id:clip.id, destination_track_id:destination, timeline_start_ms:startMs});
    }}>
      <label>目标轨道<AppSelect aria-label="目标视频轨道" value={destination} disabled={disabled} onValueChange={value => {setDestination(value); onDraftChange?.();}}>
        {tracks.map(item => <AppSelectOption key={item.id} value={item.id} disabled={item.locked}>{item.name}</AppSelectOption>)}
      </AppSelect></label>
      <label>镜头起点（秒）<input type="number" min="0" max={(ms(montage.duration_seconds) - ms(clip.timeline_end_seconds) + ms(clip.timeline_start_seconds)) / 1000}
        step="0.001" value={start} disabled={disabled} onChange={event => {setStart(event.target.value); onDraftChange?.();}}/></label>
      <button className={ui.button} type="submit" disabled={!canMove || audioWouldBlockMove}>移动镜头</button>
      {changed && (invalidTime || conflict || audioWouldBlockMove) && <small role="status">{invalidTime ? "镜头必须位于作品时长内。" : conflict ? "目标位置已有镜头。" : "关联音频无法移到此位置。"}</small>}
    </form>
    {audio.length > 0 && <div className={styles.actions}>
      <label>关联音频<AppSelect aria-label="关联音频片段" value={audioId} disabled={disabled} onValueChange={setAudioId}>
        <AppSelectOption value="" disabled>选择声音片段</AppSelectOption>
        {audio.map(({lane, item}) => <AppSelectOption key={item.id} value={item.id} disabled={linkUnavailable({lane, item})}>
          {lane.name} · {item.name} · {item.timeline_start_ms / 1000} 秒{linkedIds.includes(item.id) ? " · 已关联" : ""}
        </AppSelectOption>)}
      </AppSelect></label>
      <button className={ui.button} type="button" disabled={disabled || !canLink}
        onClick={() => edit({action: linked ? "unlink" : "link", track_id:track.id, clip_id:clip.id, audio_clip_id:audioId})}>
        {linked ? "解除关联" : "关联片段"}
      </button>
    </div>}
  </>;
}
