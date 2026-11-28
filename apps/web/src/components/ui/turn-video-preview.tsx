"use client";

import { useEffect, useRef, useState } from "react";
import { Film, X } from "lucide-react";
import type { AssistantTurnVideoReference } from "@/lib/types/assistant";
import { getAssistantTurnVideo } from "@/lib/api/assistant";
import { Button } from "./button";
import { Popover, PopoverClose, PopoverContent, PopoverTitle, PopoverTrigger } from "./popover";

function pauseAtEnd(video: HTMLVideoElement, end: number) {
  if (video.currentTime < end || video.paused) return;
  video.pause();
  if (video.currentTime > end) video.currentTime = end;
}

export function TurnVideoPreview({ attachment, conversationId, turnId }: {
  attachment: AssistantTurnVideoReference;
  conversationId: string;
  turnId?: string;
}) {
  const [open, setOpen] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [source, setSource] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [playing, setPlaying] = useState(false);
  const player = useRef<HTMLVideoElement>(null);
  const start = attachment.start_ms / 1000;
  const end = attachment.end_ms / 1000;
  const range = `${start}–${end} 秒`;
  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    let objectUrl: string | undefined;
    setSource(null);
    setError(null);
    setPlaying(false);
    void getAssistantTurnVideo(conversationId, attachment.attachment_id, turnId, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      objectUrl = URL.createObjectURL(blob);
      setSource(objectUrl);
    }).catch(cause => {
      if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : "视频暂不可读取。");
    });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [attachment.attachment_id, attempt, conversationId, open, turnId]);
  useEffect(() => {
    const video = player.current;
    if (!open || !playing || !video) return;
    let frame = 0;
    function check() {
      if (!video || video.paused) return;
      pauseAtEnd(video, end);
      if (!video.paused) frame = requestAnimationFrame(check);
    }
    frame = requestAnimationFrame(check);
    return () => {
      cancelAnimationFrame(frame);
      video.pause();
    };
  }, [end, open, playing]);
  function togglePlayback() {
    const video = player.current;
    if (!video) return;
    if (!video.paused) { video.pause(); return; }
    if (video.currentTime < start || video.currentTime >= end) video.currentTime = start;
    void video.play().catch(() => setError("当前浏览器无法播放这份视频。"));
  }
  return <Popover open={open} onOpenChange={next => {
    if (!next) player.current?.pause();
    setOpen(next);
  }}>
    <PopoverTrigger render={<Button variant="ghost" type="button"/>} className="assistant-reference-open"
      title={`预览视频：${attachment.label} · ${range}`} aria-label={`预览视频：${attachment.label}，${range}，仅本轮使用`}>
      <Film size={16} aria-hidden/><span>{attachment.label} · {range} · 仅本轮使用</span>
    </PopoverTrigger>
    <PopoverContent className="assistant-reference-popover">
      <div className="assistant-reference-heading">
        <PopoverTitle>{attachment.label}</PopoverTitle>
        <PopoverClose render={<Button variant="ghost" size="icon" type="button"/>} aria-label="关闭视频预览"><X size={16}/></PopoverClose>
      </div>
      <p>{range} · 仅本轮使用</p>
      <p>已核验文件和视频轨。画面、音频内容和语义未分析。</p>
      {error ? <div><p role="alert">{error}</p><Button type="button" variant="ghost" onClick={() => setAttempt(value => value + 1)}>重试预览</Button></div>
        : source ? <>
          <video ref={player} src={`${source}#t=${start},${end}`} width={attachment.width} height={attachment.height}
            style={{ width: "100%", height: "auto", maxHeight: 176 }} playsInline preload="metadata"
            onLoadedMetadata={event => {
              const video = event.currentTarget;
              if (!Number.isFinite(video.duration) || video.duration < end) {
                setError("当前浏览器无法定位到这段已选范围。");
              } else {
                video.currentTime = start;
              }
            }}
            onTimeUpdate={event => pauseAtEnd(event.currentTarget, end)}
            onPlay={() => setPlaying(true)} onPause={event => {
              if (event.currentTarget.currentTime > end) event.currentTarget.currentTime = end;
              setPlaying(false);
            }} onEnded={() => setPlaying(false)}
            onError={() => setError("当前浏览器无法播放这份视频。")}/>
          <Button type="button" variant="ghost" onClick={togglePlayback}>{playing ? "暂停片段" : "播放所选片段"}</Button>
        </> : <p role="status">正在读取视频…</p>}
    </PopoverContent>
  </Popover>;
}
