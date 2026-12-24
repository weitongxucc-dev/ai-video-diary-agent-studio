"use client";

import { useEffect, useRef, useState } from "react";
import { getCreationTaskNarrationWaveform, getCreationTaskMediaJob, resolveCreationTaskMediaResponse } from "@/lib/api/task-media";
import type { CreationTaskMontage, TaskMediaResultMap } from "@/lib/types";
import ui from "./VideoEditor.module.css";

type Waveform = TaskMediaResultMap["waveform"];

export function NarrationWaveformTrack({ versionId, taskId, narrationCacheKey: cacheKey, clips, cues, durationSeconds, selectedId, onSelect }: {
  versionId: string | null; taskId: string; narrationCacheKey: string | null; clips: CreationTaskMontage["clips"]; cues: CreationTaskMontage["cues"];
  durationSeconds: number; selectedId: string | null; onSelect: (id: string) => void;
}) {
  const [result, setResult] = useState<{ key: string; waveform?: Waveform; error?: string } | null>(null);
  const [retry, setRetry] = useState(0);
  const key = JSON.stringify([taskId, versionId, cacheKey]);
  const pending = useRef<{key: string; id: string} | null>(null);
  useEffect(() => {
    if (!cacheKey) return;
    const controller = new AbortController();
    const response = pending.current?.key === key
      ? getCreationTaskMediaJob(taskId, pending.current.id, controller.signal)
      : getCreationTaskNarrationWaveform(taskId, controller.signal);
    response.then(value => resolveCreationTaskMediaResponse(taskId, value, "waveform", {
      signal: controller.signal, baseVersionId: versionId,
      onUpdate: job => {
        pending.current = ["failed", "cancelled", "stale"].includes(job.status) ? null : {key, id:job.job_id};
      },
    })).then(waveform => {
      if (controller.signal.aborted) return;
      pending.current = null;
      setResult({ key, waveform });
    }).catch(() => { if (!controller.signal.aborted) setResult({ key, error: "波形读取失败" }); });
    return () => controller.abort();
  }, [taskId, versionId, cacheKey, key, retry]);
  if (!cacheKey) return null;
  const current = result?.key === key ? result : null;
  const waveform = current?.waveform;
  return <div className={ui.track} aria-label="真实配音波形">
    <span><span aria-hidden className={ui.trackNumber}>A1</span>配音</span>
    <div className={ui.narrationLane}>{waveform ? clips.map(clip => {
      const cue = cues.find(item => item.id === clip.cue_id);
      const start = clip.timeline_start_seconds;
      const duration = clip.timeline_end_seconds - start;
      const first = Math.floor(start / waveform.seconds_per_peak);
      const last = Math.min(waveform.peaks.length, Math.ceil((start + duration) / waveform.seconds_per_peak));
      const path = waveform.peaks.slice(first, last).map((peak, index) => {
        const x = Math.max(0, (first + index) * waveform.seconds_per_peak - start);
        return `M${x},${12 - peak * 11}V${12 + peak * 11}`;
      }).join(" ");
      return <button className={ui.waveformClip} key={clip.id} type="button" style={{ left: `${start / durationSeconds * 100}%`, width: `${duration / durationSeconds * 100}%` }}
        title={cue?.text} aria-label={`定位配音：${cue?.text ?? "镜头配音"}`} aria-pressed={selectedId === clip.id} onClick={() => onSelect(clip.id)}>
        <svg aria-hidden viewBox={`0 0 ${duration} 24`} preserveAspectRatio="none"><path d={path} vectorEffect="non-scaling-stroke" /></svg>
      </button>;
    }) : current?.error ? <button type="button" onClick={() => { setResult(null); setRetry(value => value + 1); }}>波形读取失败 · 重试</button>
      : <span role="status">正在读取音频波形…</span>}</div>
  </div>;
}
