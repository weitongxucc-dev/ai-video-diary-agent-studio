"use client";
import { useState } from "react";
import { Button } from "./button";

type SourceWindow = {start_ms: number; end_ms: number; preserve_audio: boolean};
export function SourceWindowPicker({duration, disabled, onSelect}: {
  duration: number; disabled: boolean; onSelect: (window: SourceWindow) => void;
}) {
  const [start, setStart] = useState("0");
  const [end, setEnd] = useState(String(Math.floor(duration * 1000) / 1000));
  const [sound, setSound] = useState(true);
  const first = Math.round(Number(start) * 1000), last = Math.round(Number(end) * 1000);
  const valid = start.trim() && end.trim() && first >= 0 && last > first && last <= duration * 1000;
  return <details><summary>选取原片区间</summary>
    <label>开始（秒）<input type="number" min="0" max={duration} step="0.001" value={start} onChange={e=>setStart(e.target.value)}/></label>
    <label>结束（秒）<input type="number" min="0" max={duration} step="0.001" value={end} onChange={e=>setEnd(e.target.value)}/></label>
    <label><input type="checkbox" checked={sound} onChange={e=>setSound(e.target.checked)}/>保留原声</label>
    <Button type="button" disabled={disabled || !valid} onClick={()=>onSelect({start_ms:first,end_ms:last,preserve_audio:sound})}>引用这个区间</Button>
  </details>;
}
