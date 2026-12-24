import { useCallback, useEffect, useRef, useState, type PointerEvent, type RefObject } from "react";
import type { CreationTaskExactEditInput, CreationTaskMontageClip as Clip } from "@/lib/types";
import { full, type PreviewLayout as Layout } from "./montage-preview";
import ui from "./PictureLayout.module.css";

const clamp = (n: number, min = 0, max = 1) => Math.max(min, Math.min(max, n));
const clean = (n: number) => Math.round(n * 100000) / 100000;
const percent = (n: number) => `${clean(n * 100)}%`;
const presets = [["铺满", 0, 0, 1], ["居中", .18, .18, .64], ["左下", .05, .49, .3], ["右下", .65, .49, .3]] as const;
const corners = ["左上", "右上", "左下", "右下"] as const;
type Save = (input: CreationTaskExactEditInput) => void;
export type Transform = {clipId: string; layout: Layout};

function saveLayout(clip: Clip, value: Layout, save: Save) {
  const before = clip.layout ?? full;
  const same = (Object.keys(full) as (keyof Layout)[]).every(key => before[key] === value[key]);
  const reset = value.width === 1 && value.height === 1 && value.opacity === 1;
  const compositing = reset ? "replace" : "overlay";
  if (same && compositing === (clip.compositing ?? "replace")) return;
  save({operation_type:"EditVideoTrack",video_track_edit:{action:"layout",clip_id:clip.id,
    track_id:clip.video_track_id ?? "v1",compositing,layout:reset ? null : value}});
}

export function LayoutInspector({clip, disabled, save}: {clip: Clip; disabled: boolean; save: Save}) {
  const layout = clip.layout ?? full;
  return <fieldset className={ui.properties} disabled={disabled}>
    <legend>画面布局</legend>
    <div className={ui.presets}>{presets.map(([name,x,y,size]) =>
      <button key={name} type="button" aria-pressed={layout.x===x && layout.y===y && layout.width===size && layout.height===size && (size<1 || layout.opacity===1)}
        onClick={() => saveLayout(clip,{x,y,width:size,height:size,opacity:size===1 ? 1 : layout.opacity},save)}>{name}</button>)}</div>
    {([['x','水平位置'],['y','垂直位置'],['width','宽度'],['height','高度'],['opacity','不透明度']] as const).map(([key,name]) => {
      const max = key==='x' ? 1-layout.width : key==='y' ? 1-layout.height : key==='width' ? 1-layout.x : key==='height' ? 1-layout.y : 1;
      return <label key={key}>{name}<input type="number" min={key==='width'||key==='height' ? 1 : 0} max={clean(max*100)} step="any"
        defaultValue={clean(layout[key]*100)} disabled={max===0}
        onKeyDown={e=>{
          if(e.key==='Escape') e.currentTarget.value=String(clean(layout[key]*100));
          if(e.key==='Enter'||e.key==='Escape') {e.preventDefault();e.currentTarget.blur();}
        }} onBlur={e=>{
          const input=e.currentTarget;
          const value=input.valueAsNumber;
          if(input.validity.valid && Number.isFinite(value) && value!==clean(layout[key]*100))
            saveLayout(clip,{...layout,[key]:value/100},save);
          input.value=String(clean(layout[key]*100));
        }}/> %</label>;
    })}
  </fieldset>;
}

type Drag = { id: number; x: number; y: number; bounds: DOMRect; corner: number; start: Layout };
function transform(drag: Drag, x: number, y: number, snap: boolean) {
  const {bounds,corner,start} = drag;
  const dx=(x-drag.x)/bounds.width, dy=(y-drag.y)/bounds.height;
  if (corner < 0) {
    const place = (n:number, limit:number, pixels:number) => {
      const stop = snap && [0,limit/2,limit].find(p=>Math.abs(n-p)*pixels<=6);
      return clean(clamp(typeof stop==='number' ? stop : n,0,limit));
    };
    return {...start,x:place(start.x+dx,1-start.width,bounds.width),y:place(start.y+dy,1-start.height,bounds.height)};
  }
  const left=corner%2===0, top=corner<2;
  const anchorX=start.x+(left ? start.width : 0), anchorY=start.y+(top ? start.height : 0);
  const vx=start.width*bounds.width*(left ? -1 : 1), vy=start.height*bounds.height*(top ? -1 : 1);
  const max=Math.min((left ? anchorX : 1-anchorX)/start.width,(top ? anchorY : 1-anchorY)/start.height);
  const scale=clamp(1+(vx*dx*bounds.width+vy*dy*bounds.height)/(vx*vx+vy*vy),Math.min(max,Math.max(.01/start.width,.01/start.height)),max);
  const width=clean(start.width*scale), height=clean(start.height*scale);
  return {...start,width,height,x:clean(left ? anchorX-width : anchorX),y:clean(top ? anchorY-height : anchorY)};
}

export function PictureBox({clip,index,canvas,selected,disabled,select,save,snap,preview}: {
  clip: Clip; index:number; canvas:RefObject<HTMLCanvasElement|null>; selected:boolean; disabled:boolean;
  select:()=>boolean; save:Save; snap:boolean; preview:(value?:Transform)=>void;
}) {
  const gesture=useRef<Drag|null>(null);
  const [draft,setDraft]=useState<Layout>();
  const layout=draft ?? clip.layout ?? full;
  // The saved replacement stack omits covered sources until this edit is accepted.
  const outlineOnly = clip.compositing !== "overlay";
  const cancel = useCallback(() => {
    if (!gesture.current) return;
    gesture.current=null;
    setDraft(undefined);
    preview();
  }, [preview]);
  useEffect(()=>{
    if (disabled) cancel();
    const escape=(e:KeyboardEvent)=>{if(e.key==='Escape') cancel();};
    window.addEventListener('blur',cancel);
    window.addEventListener('keydown',escape);
    return ()=>{window.removeEventListener('blur',cancel);window.removeEventListener('keydown',escape);cancel();};
  },[disabled,cancel]);
  function start(e:PointerEvent<HTMLButtonElement>,corner:number) {
    if(disabled || e.button!==0 || gesture.current || !canvas.current || !select()) return;
    const bounds=canvas.current.getBoundingClientRect();
    if(!bounds.width || !bounds.height) return;
    e.currentTarget.setPointerCapture(e.pointerId);
    gesture.current={id:e.pointerId,x:e.clientX,y:e.clientY,bounds,corner,start:layout};
  }
  function update(e:PointerEvent,commit=false) {
    const drag=gesture.current;
    if(!drag || drag.id!==e.pointerId) return;
    const bounds=canvas.current?.getBoundingClientRect();
    if(disabled || !bounds || bounds.width!==drag.bounds.width || bounds.height!==drag.bounds.height ||
      Math.hypot(e.clientX-drag.x,e.clientY-drag.y)<3) {
      if(commit || disabled || bounds?.width!==drag.bounds.width || bounds?.height!==drag.bounds.height) cancel();
      else {setDraft(undefined);preview();}
      return;
    }
    const value=transform(drag,e.clientX,e.clientY,snap);
    if (commit) {cancel();saveLayout(clip,value,save);}
    else {
      setDraft(value);
      if (!outlineOnly) preview({clipId:clip.id,layout:value});
    }
  }
  return <><div className={ui.box} data-selected={selected} style={{left:percent(layout.x),top:percent(layout.y),width:percent(layout.width),height:percent(layout.height)}}
    onPointerMove={e=>update(e)} onPointerUp={e=>update(e,true)} onPointerCancel={cancel} onLostPointerCapture={cancel}>
    <button type="button" className={ui.move} disabled={disabled} aria-label={`移动镜头 ${index+1}`} onPointerDown={e=>start(e,-1)}
      onClick={e=>{if(!e.detail) select();}} />
    {selected && !disabled && corners.map((name,i)=><button type="button" key={name} className={ui.corner} tabIndex={-1}
      aria-label={`缩放镜头${name}角`} style={{left:i%2?'100%':'0%',top:i<2?'0%':'100%'}} onPointerDown={e=>start(e,i)}/>)}
  </div>
    {draft && <output className={ui.dimensions}>{percent(layout.width)} × {percent(layout.height)}
      {outlineOnly && " · 松开查看布局"}</output>}
  </>;
}
