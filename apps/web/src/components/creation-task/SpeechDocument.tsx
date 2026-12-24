import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { Play, Scissors, SlidersHorizontal, Undo2 } from "lucide-react";
import type { CreationTaskMontage, CreationTaskSubtitleTrack } from "@/lib/types";
import { HomeCardDialog } from "../HomeCardDialog";
import { IconButton } from "../ui/icon-button";
import { Button } from "../ui/button";
import ui from "../VideoEditor.module.css";

type Cue = CreationTaskSubtitleTrack["cues"][number];

export type SpeechCut = { start: number; end: number; text: string };
export function speechRanges(cuts: SpeechCut[]) {
  const ranges: [number, number][] = [];
  for (const {start, end} of cuts) {
    const last = ranges.at(-1);
    if (last && last[1] === start) last[1] = end;
    else ranges.push([start, end]);
  }
  return ranges;
}
const ms = (seconds: number) => Math.round(seconds * 1000);

function paragraphs(cues: Cue[]) {
  const groups: Cue[][] = [];
  let previous: Cue | undefined;
  for (const cue of cues) {
    if (!previous || previous.speaker !== cue.speaker || cue.start_seconds - previous.end_seconds >= 1
      || groups[groups.length - 1].length >= 6) groups.push([]);
    groups[groups.length - 1].push(cue);
    previous = cue;
  }
  return groups;
}

export function SpeechDocument({ track, narration, time, formatTime, hidden, onSeek, onRefine, onListen, edit }: {
  edit?: { cuts: SpeechCut[]; duration: number; blocked: boolean; saving:boolean; change: (cuts: SpeechCut[]) => void;
    apply: (ranges: [number, number][]) => void; pause: () => void };
  track?: CreationTaskSubtitleTrack;
  narration: CreationTaskMontage["cues"];
  time: number;
  formatTime: (seconds: number) => string;
  hidden: boolean;
  onSeek: (seconds: number) => void;
  onRefine?: (cue: Cue) => void;
  onListen?: (range: Pick<Cue, "start_seconds" | "end_seconds">) => void;
}) {
  const groups = useMemo(() => paragraphs(track?.cues ?? []), [track]);
  // Decoding a seek to 4.100 s can return 4.099999. Match the subtitle clock at millisecond precision.
  const cueTime = Math.round(time * 1000) / 1000;
  const active = track?.cues.find(cue => cueTime >= cue.start_seconds && cueTime < cue.end_seconds);
  const [target, setTarget] = useState<Cue | null>(null);
  const [confirming, setConfirming] = useState(false);
  const cuts = edit?.cuts ?? [];
  const ranges = speechRanges(cuts);
  const removed = ranges.reduce((sum, [a,b]) => sum + b - a, 0);
  const tooLong = edit && removed >= ms(edit.duration);
  const previous = useMemo(() => new Map(track?.cues.map((cue,i) => [cue,track.cues[i-1]])), [track]);
  const marked = (start: number) => cuts.some(item => item.start === start);
  function toggle(start: number, end: number, text: string) {
    if (!edit || edit.blocked) return;
    edit.change(marked(start) ? cuts.filter(item => item.start !== start)
      : [...cuts, { start, end, text }].sort((a,b)=>a.start-b.start));
    setTarget(null);
  }
  function gap(cue: Cue) {
    const before = previous.get(cue);
    if (!before) return null;
    const start = ms(before.end_seconds), end = ms(cue.start_seconds);
    if (end - start < 350) return null;
    if (!edit) return <span aria-hidden className={ui.speechPause}>‖</span>;
    const label = `间隔 ${(end-start)/1000} 秒`;
    const skipped = marked(start);
    return <span className={ui.gapTools} onMouseEnter={()=>setTarget(null)}>
      <button type="button" className={ui.speechGap} aria-label={(skipped ? "恢复" : "跳过") + label}
        aria-pressed={skipped} disabled={edit.blocked} onClick={()=>toggle(start,end,label)}>
        {skipped ? <s>{label}</s> : `‖ ${(end-start)/1000} 秒`}</button>
      {onListen && <IconButton label={`试听${label}`} disabled={edit.saving}
        onClick={()=>onListen({start_seconds:start/1000,end_seconds:end/1000})}><Play /></IconButton>}
    </span>;
  }
  function cutButton(cue: Cue | undefined, current: boolean) {
    if (!edit) return null;
    const restore = cue && marked(ms(cue.start_seconds));
    const label = (restore ? "恢复" : "跳过") + (current ? "当前句" : "本句");
    const click = () => cue && toggle(ms(cue.start_seconds),ms(cue.end_seconds),cue.text);
    const icon = restore ? <Undo2/> : <Scissors/>;
    return current ? <IconButton label={label} disabled={!cue || edit.blocked} onClick={click}>{icon}</IconButton>
      : <Button variant="ghost" aria-label={label} disabled={edit.blocked} onClick={click}>{icon}{restore ? "恢复" : "跳过"}</Button>;
  }
  const body = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const root = body.current;
    if (hidden || !active || !root || root.matches(":hover, :focus-within")) return;
    const line = root.querySelector<HTMLElement>('[aria-current="time"]');
    if (line && (line.offsetTop < root.scrollTop || line.offsetTop + line.offsetHeight > root.scrollTop + root.clientHeight)) {
      root.scrollTop = line.offsetTop - root.clientHeight / 3;
    }
  }, [active, hidden]);
  return <section className={ui.speech} hidden={hidden} aria-label="口播文稿">
    <header><h2>口播文稿</h2>{edit && cuts.length ? <>
        <IconButton label="恢复全部跳过内容" disabled={edit.saving} onClick={()=>{edit.change([]);setTarget(null);}}><Undo2/></IconButton>
        <Button variant="ghost" disabled={edit.blocked} onClick={()=>{
        edit.pause(); setTarget(null); setConfirming(true);
      }}>采用剪辑</Button></> : track && <span>{track.cues.length} 句</span>}</header>
    <div ref={body} data-workspace-scroll="speech" onMouseLeave={event => { if (!event.currentTarget.matches(":focus-within")) setTarget(null); }}>
      {groups.length ? groups.map(group => <p key={group[0].id}>{group.map(cue => <Fragment key={cue.id}>
        {gap(cue)}
        <span onMouseEnter={() => setTarget(cue)}
        onFocus={() => setTarget(cue)} onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget)) setTarget(null); }}
        onKeyDown={event => { if (event.key === "Escape") setTarget(null); }}>
        {marked(ms(cue.start_seconds)) ? <s><button type="button" onClick={()=>onSeek(cue.start_seconds)}>{cue.text}</button></s> :
        <button type="button" aria-current={active === cue ? "time" : undefined} onClick={() => onSeek(cue.start_seconds)}>
          {cue.text}
        </button>}{" "}
        {target === cue && (onRefine || onListen || edit) && <span className={ui.sentenceTools}>
          {onListen && <Button variant="ghost" aria-label="试听本句" onClick={() => onListen(cue)}><Play />试听</Button>}
          {cutButton(cue,false)}
          {onRefine && <Button variant="ghost" aria-label="精修本句" onClick={() => onRefine(cue)}><SlidersHorizontal />精修</Button>}
        </span>}
        </span>
      </Fragment>)}</p>) : narration.length ? <p>{narration.map(cue => cue.text).join(" ")}</p>
        : <p className={ui.speechEmpty}>还没有口播文稿。添加字幕后，可以点句子定位画面。</p>}
    </div>
    {track && <footer>
      <time className={ui.monitorTime}>{formatTime(active?.start_seconds ?? time)}</time>
      {onListen && <IconButton label="试听当前句" disabled={!active} onClick={() => active && onListen(active)}><Play /></IconButton>}
      {cutButton(active,true)}
      {onRefine && <IconButton label="精修当前句" disabled={!active} onClick={() => active && onRefine(active)}><SlidersHorizontal /></IconButton>}
    </footer>}
    {edit && confirming && !hidden && <HomeCardDialog kind="confirmation" title="采用文稿剪辑？" onClose={()=>setConfirming(false)}
      footer={<><Button variant="outline" onClick={()=>setConfirming(false)}>返回核对</Button>
        <Button disabled={edit.blocked || tooLong || ranges.length > 100 || !removed} onClick={()=>{
          setConfirming(false); edit.apply(ranges);
        }}>确认剪掉</Button></>}>
      <p>按当前字幕时间剪掉 {removed/1000} 秒，剩余 {(ms(edit.duration)-removed)/1000} 秒。画面、声音、字幕和图文会一起缩短。原素材保留，可撤销。</p>
      <ul>{cuts.map(cut=><li key={cut.start}>{formatTime(cut.start/1000)} – {formatTime(cut.end/1000)}　{cut.text}</li>)}</ul>
      {tooLong && <p role="alert">请至少保留一段内容。</p>}
      {ranges.length > 100 && <p role="alert">一次最多剪掉 100 段，请分次采用。</p>}
    </HomeCardDialog>}
  </section>;
}
