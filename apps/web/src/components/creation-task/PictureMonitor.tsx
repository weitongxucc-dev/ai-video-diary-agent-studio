import { useImperativeHandle, type RefObject, useCallback, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Pause, Play, SkipBack, SkipForward, Volume2, VolumeX } from "lucide-react";
import { apiUrl, listenCreationTaskAudio, resolveCreationTaskMediaResponse } from "@/lib/api";
import type { CreationTaskExactEditInput, CreationTaskMontage } from "@/lib/types";
import { subscribeLocalMemberTokenChanges } from "@/lib/local-member-auth";
import { getCreationTaskMediaJob } from "@/lib/api/task-media";
import { IconButton } from "../ui/icon-button";
import { PictureBox, type Transform } from "./PictureLayout";
import { createMontagePreview } from "./montage-preview";
import ui from "./PictureLayout.module.css";
import editor from "../VideoEditor.module.css";

type Montage = Pick<CreationTaskMontage,"clips"|"picture_spans"|"duration_seconds"|"video_tracks"|"audio_timeline"|"foreground"|"graphic_overlays">;
export type PicturePlayback = { pause:()=>void; listen:(start:number,end:number)=>void };
type Props = {
  playback:RefObject<PicturePlayback|null>; cuts:[number,number][];
  taskId:string; version:string; montage:Montage; ratio:number; time:number; muted:boolean;
  narration?:string; solo:string[]; transport:HTMLDivElement|null; format:(seconds:number)=>string;
  selected?:string|null; editable:boolean; blocked:boolean; snap:boolean; active:boolean;
  select:(id:string)=>boolean; save:(input:CreationTaskExactEditInput)=>void;
  onPlaying:(playing:boolean)=>void; toggleMute:()=>void; position:(seconds:number)=>void; interrupt:()=>void;
};

// A contiguous, untreated narration can seek within its own version-bound recording.
// Gains, effects, gaps and simultaneous sources still require the listening service.
function audioPlan({montage,narration,solo}:Props) {
  const audible = montage.audio_timeline?.tracks.flatMap(track => track.muted || (solo.length && !solo.includes(track.id)) ? [] :
    track.clips.filter(c=>!c.muted).map(clip=>({track,clip}))) ?? [];
  if (!audible.length) return "silent";
  let cursor=0, previousSourceEnd=0;
  for (const {track,clip} of audible) {
    // A copied/reordered passage can follow the recording's natural end, where playback has stopped.
    if (!narration || track !== audible[0].track || track.role!=="narration" || track.gain_db!==0 ||
      clip.source_ref!==narration || clip.timeline_start_ms!==cursor || clip.source_start_ms<previousSourceEnd ||
      clip.gain_db || clip.fade_in_ms || clip.fade_out_ms || clip.gain_points.length || clip.denoise_db ||
      clip.loudness_target_lufs!=null || (clip.playback_rate??1)!==1) return "mix";
    previousSourceEnd=clip.source_end_ms;
    cursor+=clip.source_end_ms-clip.source_start_ms;
  }
  return cursor===Math.round(montage.duration_seconds*1000) ? audible.map(({clip})=>clip) : "mix";
}

export function PictureMonitor(props:Props) {
  const {taskId,version,montage,ratio,time,muted,transport,format,selected,editable,blocked,snap,active,onPlaying}=props;
  const {clips,picture_spans:spans,duration_seconds:duration,foreground,graphic_overlays:graphics}=montage;
  const canvas=useRef<HTMLCanvasElement>(null);
  const engine=useRef<ReturnType<typeof createMontagePreview>|null>(null);
  const clock=useRef(time);
  const published=useRef(time);
  const sound=useRef<HTMLAudioElement|null>(null);
  const controller=useRef<AbortController|null>(null);
  const pendingMix=useRef<string|null>(null);
  const raf=useRef(0);
  const [playing,setPlaying]=useState(false);
  const [retry,setRetry]=useState(0);
  const [status,setStatus]=useState({kind:"loading",message:""});
  const [audioError,setAudioError]=useState(false);
  const [preparing,setPreparing]=useState(false);
  const [visible,setVisible]=useState(true);
  const [identityChanged,setIdentityChanged]=useState(false);
  useLayoutEffect(()=>subscribeLocalMemberTokenChanges(()=>setIdentityChanged(true)),[]);
  const enabled=active && visible && !identityChanged;
  useLayoutEffect(()=>{
    onPlaying(playing);
    return ()=>onPlaying(false);
  },[playing,onPlaying]);
  const plan=audioPlan(props);
  const audio=typeof plan==="string" ? plan : "voice";
  const sourceOffset=useRef(0);
  const soloKey=JSON.stringify(props.solo);
  const latest=useRef(props);
  useLayoutEffect(()=>{latest.current=props;});
  const stop=useCallback(()=>{
    controller.current?.abort(); controller.current=null;
    cancelAnimationFrame(raf.current);
    sound.current?.pause();
    setPreparing(false); setPlaying(false);
  },[]);
  const pause=useCallback(()=>{
    if (sound.current && !sound.current.paused && !sound.current.seeking) {
      clock.current=Math.min(latest.current.montage.duration_seconds,sound.current.currentTime-sourceOffset.current);
    }
    stop();
    engine.current?.render(clock.current,false);
    published.current=clock.current;
    latest.current.position(clock.current);
  },[stop]);
  useLayoutEffect(()=>{
    const visibility=()=>setVisible(!document.hidden);
    visibility();
    document.addEventListener("visibilitychange",visibility);
    return ()=>document.removeEventListener("visibilitychange",visibility);
  },[]);
  useLayoutEffect(()=>{
    if(!enabled || !canvas.current || !spans) return;
    const taskUrl = `/api/creation-tasks/${encodeURIComponent(taskId)}`;
    const expectedVersion = `expected_version_id=${encodeURIComponent(version)}`;
    const view=createMontagePreview({canvas:canvas.current,spans,
      clips:clips.map(c=>({...c,compositing:c.compositing??"replace",layout:c.layout??null})),
      sourceUrl:c=>apiUrl(`${taskUrl}/picture/${encodeURIComponent(c.id)}?${expectedVersion}`),
      foreground:foreground?.version_id === version && foreground.layers.length ? {
        plan:foreground, graphics:graphics ?? [],
        imageUrl:id=>apiUrl(`${taskUrl}/picture-image?overlay_id=${encodeURIComponent(id)}&${expectedVersion}`),
      } : undefined,
      onStatus:(kind,message)=>{if(kind==="error") stop();setStatus({kind,message});}});
    engine.current=view;
    view.render(clock.current,false);
    return ()=>{stop();view.dispose();engine.current=null;};
  },[enabled,clips,spans,foreground,graphics,taskId,version,ratio,retry,stop]);
  useLayoutEffect(()=>{
    setAudioError(false);
    return ()=>{
      stop();
      const player=sound.current;
      if(player) {player.removeAttribute("src");player.load();sound.current=null;}
    };
  },[taskId,version,enabled,audio,soloKey,retry,stop]);
  useLayoutEffect(()=>{pendingMix.current=null;},[taskId,version,soloKey]);
  useLayoutEffect(()=>{if(sound.current) sound.current.muted=muted;},[muted]);
  useLayoutEffect(()=>{
    if(time===published.current) return;
    stop();clock.current=published.current=time;engine.current?.render(time,false);
  },[time,stop]);
  const preview=useCallback((draft?:Transform)=>engine.current?.render(clock.current,false,draft),[]);
  function seek(seconds:number) {
    props.interrupt();
    stop();
    clock.current=published.current=seconds;
    engine.current?.render(seconds,false);
    props.position(seconds);
  }
  useImperativeHandle(props.playback,()=>({pause,listen(start,end) {
    if(!enabled || status.kind==="error") return;
    seek(start);
    void play(end);
  }}));
  async function play(until?:number) {
    if(!engine.current || controller.current) return;
    props.interrupt();setAudioError(false);
    if(clock.current>=duration) seek(0);
    const skip = (seconds:number) => until === undefined ? props.cuts.find(([a,b])=>
      seconds*1000 >= a && seconds*1000 < b)?.[1] : undefined;
    const first = skip(clock.current);
    if(first !== undefined) {
      seek(Math.min(duration,first/1000));
      if(clock.current>=duration) return;
    }
    const request=new AbortController();controller.current=request;
    const start=clock.current;
    let player:HTMLAudioElement|null=null;
    let sourceEnd=Infinity;
    function positionSound(seconds:number) {
      if(!player) return;
      const part = Array.isArray(plan) ? plan.find(clip=>
        clip.timeline_start_ms + clip.source_end_ms - clip.source_start_ms > seconds*1000+1e-6) : undefined;
      sourceOffset.current=part ? (part.source_start_ms-part.timeline_start_ms)/1000 : 0;
      sourceEnd=part ? part.source_end_ms/1000 : Infinity;
      player.currentTime=seconds+sourceOffset.current;
    }
    if(audio!=="silent" && !muted) {
      setPreparing(true);
      try {
        if(!sound.current) {
          let url=`/api/creation-tasks/${encodeURIComponent(taskId)}/narration/audio?expected_version_id=${encodeURIComponent(version)}`;
          if(audio==="mix") {
            const response=pendingMix.current ? await getCreationTaskMediaJob(taskId,pendingMix.current,request.signal) : await listenCreationTaskAudio(taskId,{base_version_id:version,start_seconds:0,end_seconds:duration,solo_track_ids:props.solo});
            if(request.signal.aborted) return;
            const result=await resolveCreationTaskMediaResponse(taskId,response,"audio_listen",{signal:request.signal,baseVersionId:version,
              onUpdate:job=>{if(!request.signal.aborted) pendingMix.current=["failed","cancelled","stale"].includes(job.status)?null:job.job_id;}});
            if(request.signal.aborted) return;
            pendingMix.current=null;
            url=result.audio_url;
          }
          sound.current=new Audio(apiUrl(url));
        }
        player=sound.current;
        player.muted=latest.current.muted;
        positionSound(start);
        const fail=()=>{if(!request.signal.aborted){pause();setAudioError(true);}};
        player.addEventListener("error",fail,{signal:request.signal});
        await player.play();
        if(request.signal.aborted) return;
      } catch {
        if(!request.signal.aborted){stop();setAudioError(true);}
        return;
      }
    }
    let origin=performance.now();
    setPlaying(true);setPreparing(false);
    const tick=()=>{
      if(request.signal.aborted) return;
      let current=player ? player.currentTime-sourceOffset.current : start+(performance.now()-origin)/1000;
      const crossed = player && player.currentTime>=sourceEnd;
      if(crossed) current=sourceEnd-sourceOffset.current;
      if (until !== undefined && current >= until) {
        player?.pause();clock.current=until;pause();return;
      }
      const jump = skip(current);
      if (jump !== undefined || (crossed && current<duration-1e-6)) {
        const target = jump === undefined ? current : Math.min(duration,jump/1000);
        if(player && target<duration) positionSound(target);
        else origin=performance.now()-(target-start)*1000;
        current=target;
      }
      clock.current=Math.min(duration,current);
      if(current>=duration-1e-6 || player?.ended) {
        if(duration-current<.05) {player?.pause();clock.current=duration;}
        else setAudioError(true);
        pause();return;
      }
      engine.current?.render(current,true);
      if(request.signal.aborted) return;
      if(Math.abs(current-published.current)>=1/30) {published.current=current;latest.current.position(current);}
      raf.current=requestAnimationFrame(tick);
    };
    tick();
  }
  const frame=Math.min(Math.floor(time*30+1e-8),(spans?.at(-1)?.end_frame??1)-1);
  const ids=spans?.find(s=>s.start_frame<=frame && frame<s.end_frame)?.clip_ids??[];
  const running=playing || preparing;
  if(identityChanged) return <p role="status">当前成员已更换，请重新打开作品。</p>;
  return <div className={ui.surface}>
    <canvas ref={canvas} width={Math.round(960*Math.min(1,ratio))} height={Math.round(960/Math.max(1,ratio))} aria-label="多轨画面预览"/>
    {editable && !running && status.kind!=="error" && ids.map(id=>{
      const index=clips.findIndex(c=>c.id===id);
      const clip=clips[index];
      const lane=montage.video_tracks?.find(t=>t.id===(clip.video_track_id??"v1"));
      return <PictureBox key={id} clip={clip} canvas={canvas} selected={selected===id} index={index} snap={snap}
        disabled={blocked || clip.locked || !lane?.visible || lane.locked}
        select={()=>props.select(id)} preview={preview} save={props.save}/>;
    })}
    {(status.message || preparing || audioError) && <div className={ui.message} role="status">
      {status.kind==="error" ? status.message : audioError ? "声音暂时无法播放。可重试或静音查看画面。" : preparing ? "正在准备声音…" : status.message}
      {audioError && <button type="button" className={editor.button} onClick={()=>{setAudioError(false);if(!muted) props.toggleMute();}}>静音查看</button>}
      {(status.kind==="error" || audioError) && <button className={editor.button} type="button" onClick={()=>setRetry(n=>n+1)}>重新读取</button>}
    </div>}
    {transport && createPortal(<div className={editor.transport} data-editor-transport role="group" aria-label="多轨播放控制">
      <time className={editor.monitorTime}>{format(time)} <span>/ {format(duration)}</span></time>
      <IconButton label="跳到开头" onClick={()=>seek(0)}><SkipBack/></IconButton>
      <IconButton className={editor.playButton} disabled={status.kind==="error"} label={running?"暂停画面":"播放画面"} onClick={()=>running ? pause() : void play()}>{running?<Pause/>:<Play/>}</IconButton>
      <IconButton label="跳到结尾" onClick={()=>seek(duration)}><SkipForward/></IconButton>
      <input aria-label="多轨播放位置" aria-valuetext={format(time)} type="range" min={0} max={duration} step={.01} value={time} onChange={e=>seek(e.currentTarget.valueAsNumber)}/>
      <IconButton label={muted?"取消静音":"静音"} onClick={()=>{if(running) pause();props.toggleMute();}}>{muted?<VolumeX/>:<Volume2/>}</IconButton>
    </div>,transport)}
  </div>;
}
