"use client";

import { useEffect, useRef, useState } from "react";
import { getAssistantTurnVideoAvailability, getAssistantVideoProbe, submitAssistantTurnVideo } from "@/lib/api/assistant";
import type { AssistantVideoProbe } from "@/lib/types/assistant";
import { Button } from "./button";

const active = (state: AssistantVideoProbe["state"]) =>
  state === "waiting" || state === "blocked" || state === "granted" || state === "yield_requested";

export function TurnVideoPicker({ conversationId, referenceVersion, pending, onAttach, onSaved }: {
  conversationId: string;
  referenceVersion: number;
  pending: boolean;
  onAttach: (probeId: string) => Promise<void>;
  onSaved: () => void;
}) {
  const [availability, setAvailability] = useState<{available: boolean; reason: string | null} | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [source, setSource] = useState<string | null>(null);
  const [duration, setDuration] = useState(0);
  const [start, setStart] = useState("0");
  const [end, setEnd] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [probe, setProbe] = useState<AssistantVideoProbe | null>(null);
  const controller = useRef<AbortController | null>(null);
  const attempt = useRef<{key: string; id: string} | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const player = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const life = new AbortController();
    controller.current = life;
    void getAssistantTurnVideoAvailability(conversationId, life.signal)
      .then(result => {
        if (!life.signal.aborted) {
          setAvailability(result);
          setProbe(result.probe);
        }
      })
      .catch(() => {
        if (!life.signal.aborted) setAvailability({available: false, reason: "暂时无法核对视频附件能力。"});
      });
    return () => life.abort();
  }, [conversationId]);
  useEffect(() => {
    if (!file) return;
    const url = URL.createObjectURL(file);
    setSource(url);
    return () => URL.revokeObjectURL(url);
  }, [file]);
  function choose(next: File) {
    if (!next.size || next.size > 4 * 1024 * 1024 || !/\.mp4$/i.test(next.name)) {
      setError("请选择不超过 4 MiB 的 MP4 文件。");
      return;
    }
    setFile(next);
    setSource(null);
    setStart("0");
    setEnd("");
    setDuration(0);
    setError(null);
    attempt.current = null;
  }
  async function withStatus(action: (signal: AbortSignal) => Promise<void>) {
    const signal = controller.current?.signal;
    if (!signal || signal.aborted || saving || pending) return;
    setSaving(true);
    setError(null);
    try {
      await action(signal);
    } catch (cause) {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : "视频尚未添加，请检查后重试。");
    } finally {
      if (!signal.aborted) setSaving(false);
    }
  }
  async function finish(result: AssistantVideoProbe, signal: AbortSignal) {
    if (signal.aborted) return;
    setProbe(result);
    if (result.state === "done" || result.state === "attached") {
      await onAttach(result.id);
      if (!signal.aborted) onSaved();
    } else if (!active(result.state)) {
      attempt.current = null;
    }
  }
  function submit() {
    if (!file) return;
    const startMs = Math.round(Number(start) * 1000);
    const endMs = Math.round(Number(end) * 1000);
    if (!Number.isSafeInteger(startMs) || !Number.isSafeInteger(endMs)
        || startMs < 0 || endMs <= startMs || endMs > duration || endMs - startMs > 10_000) {
      setError("请选择原片内大于 0 且不超过 10 秒的范围。");
      return;
    }
    player.current?.pause();
    const key = `${referenceVersion}:${startMs}:${endMs}`;
    const id = attempt.current?.key === key ? attempt.current.id : crypto.randomUUID();
    attempt.current = {key, id};
    void withStatus(async signal => {
      let result = await submitAssistantTurnVideo(conversationId, file, referenceVersion,
        {start_ms: startMs, end_ms: endMs}, id, signal);
      for (let reads = 0; reads < 8 && active(result.state) && !signal.aborted; reads++) {
        setProbe(result);
        await new Promise(resolve => setTimeout(resolve, 500));
        if (!signal.aborted) result = await getAssistantVideoProbe(conversationId, id, signal);
      }
      await finish(result, signal);
    });
  }
  const waiting = probe && active(probe.state);
  return <div className="grid gap-1">
    <input ref={input} type="file" accept="video/mp4,.mp4" hidden onChange={event => {
      const next = event.currentTarget.files?.[0];
      event.currentTarget.value = "";
      if (next) choose(next);
    }}/>
    <Button type="button" variant="ghost" disabled={!availability?.available || pending || saving || Boolean(waiting)} onClick={() => input.current?.click()}>
      选择本地视频 · 仅本轮使用
    </Button>
    {availability?.reason ? <p>{availability.reason}</p> : null}
    {probe ? <div>
      <p>{probe.filename} · {probe.start_ms / 1000}–{probe.end_ms / 1000} 秒</p>
      {waiting ? <><p role="status">{probe.state === "blocked" ? "当前设备条件尚未满足，原核验请求已保留。" : "视频轨核验尚未完成。"}</p>
        <Button type="button" variant="ghost" disabled={saving || pending} onClick={() => void withStatus(async signal => {
          const current = await getAssistantVideoProbe(conversationId, probe.id, signal);
          if (!signal.aborted) setProbe(current);
        })}>刷新视频核验状态</Button></> : null}
      {probe.state === "done" || probe.state === "attached" ? <Button type="button" variant="ghost" disabled={saving || pending}
        onClick={() => void withStatus(signal => finish(probe, signal))}>添加已核验片段</Button> : null}
      {probe.state === "failed" ? <p role="alert">{probe.reason === "video_track_invalid"
        ? "无法核验这份视频的轨道或所选范围。可重新选择。" : "视频核验未完成。可重试原片或重新选择。"}</p> : null}
      {probe.state === "superseded" ? <p role="alert">草稿引用已更新，请重新选择片段。</p> : null}
      {probe.state === "cancelled" ? <p>视频核验已取消。</p> : null}
    </div> : null}
    {file && source ? <>
      <p className="break-words">{file.name}</p>
      <video key={source} ref={player} src={source} controls playsInline preload="metadata" width={320} height={180}
        style={{ width: "100%", height: "auto", maxHeight: 144 }}
        onError={() => { setDuration(0); setError("当前浏览器无法预览该视频。"); }}
        onLoadedMetadata={event => {
          const ms = Math.floor(event.currentTarget.duration * 1000);
          if (!Number.isSafeInteger(ms) || ms <= 0 || ms > 30_000) {
            setError("请选择不超过 30 秒的短片。");
            return;
          }
          setDuration(ms);
          setEnd(String(Math.min(ms, 10_000) / 1000));
        }}/>
      <p>可先播放并选范围，添加时由本机重新核验。</p>
      <div className="flex flex-wrap items-center gap-2">
        <label>起点（秒） <input className="w-20" type="number" min={0} max={duration / 1000} step={0.001} value={start} onChange={event => setStart(event.target.value)}/></label>
        <Button type="button" variant="ghost" onClick={() => setStart(String(Math.floor((player.current?.currentTime ?? 0) * 1000) / 1000))}>用当前起点</Button>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label>终点（秒） <input className="w-20" type="number" min={0} max={duration / 1000} step={0.001} value={end} onChange={event => setEnd(event.target.value)}/></label>
        <Button type="button" variant="ghost" onClick={() => setEnd(String(Math.floor((player.current?.currentTime ?? 0) * 1000) / 1000))}>用当前终点</Button>
      </div>
      <Button type="button" variant="ghost" disabled={!duration || pending || saving || Boolean(waiting)} onClick={submit}>
        添加所选片段
      </Button>
    </> : null}
    {saving ? <p role="status">正在核验原片和范围…</p> : null}
    {error ? <p role="alert">{error}</p> : null}
  </div>;
}
