import type { ArrowOverlay, CreationTaskMontage, GraphicOverlay } from "@/lib/types";

type Plan = NonNullable<CreationTaskMontage["foreground"]>;
type Layer = Plan["layers"][number];
type Caption = Extract<Layer, { caption: unknown }>["caption"];
type Paint = CanvasRenderingContext2D;
export type Foreground = {
  plan: Plan;
  graphics: readonly GraphicOverlay[];
  imageUrl: (id: string) => string | null;
};

// Coordinates and text metrics are in export pixels, not desktop UI pixels.
function linesFor(ctx: Paint, text: string, limit: number) {
  const result: string[] = [];
  for (const paragraph of text.split("\n")) {
    let line = "";
    for (const token of paragraph.match(/[a-z0-9]+(?:['’-][a-z0-9]+)*|./giu) ?? []) {
      const pieces = ctx.measureText(token).width > limit ? Array.from(token) : [token];
      for (const part of pieces) {
        if (line && ctx.measureText(line + part).width > limit) {
          result.push(line.trimEnd());
          line = part.trimStart();
        } else line += part;
      }
    }
    result.push(line);
  }
  return result.map(text => {
    const box = ctx.measureText(text);
    return {text, width:box.width, ascent:box.actualBoundingBoxAscent,
      height:box.actualBoundingBoxAscent + box.actualBoundingBoxDescent};
  });
}

function setFont(ctx: Paint, size: number, family: string) {
  ctx.font = `${size}px "${family.replace(/["\\]/g, "")}", sans-serif`;
  ctx.textBaseline = "alphabetic";
  ctx.lineJoin = "round";
}

function drawCaption(ctx: Paint, {text,style,ranges,terms}:Caption, {width,height}:Plan) {
  const margin = Math.round(height * 250 / 1920);
  const stroke = style.stroke_width ?? 3;
  const safeWidth = width - 200 - 2 * stroke;
  const safeHeight = height - 2 * margin - 40;
  const clean = text.trim().split(/\r?\n/).map(line=>line.trim().replace(/[\t ]+/g," ")).filter(Boolean).join("\n");
  let size = style.font_size ?? 40;
  let lines, block;
  do {
    setFont(ctx,size,style.font_family ?? "PingFang SC");
    lines = linesFor(ctx, clean, safeWidth);
    block = lines.reduce((sum,line)=>sum+line.height+2*stroke+10,-10);
    if (block <= safeHeight && lines.every(line=>line.width<=safeWidth)) break;
    size = Math.min(size-1,Math.floor(size * safeHeight / block));
  } while (size > 0);
  if (size <= 0) throw new Error("字幕超出画面");
  const panelWidth = Math.max(...lines.map(line=>line.width)) + 2*stroke + 52;
  const top = style.position === "top" ? margin : style.position === "middle" ? (height-block-40)/2 : height-margin-block-40;
  ctx.fillStyle = style.background_color ?? "#000000";
  ctx.globalAlpha = style.background_opacity ?? 158/255;
  ctx.beginPath();
  ctx.roundRect((width-panelWidth)/2,top,panelWidth,block+40,18);
  ctx.fill();
  ctx.globalAlpha = 1;
  ctx.strokeStyle = style.stroke_color ?? "rgba(0,0,0,.9)";
  ctx.lineWidth = stroke * 2;
  const strong = new Set<number>();
  for (const [start,end] of ranges ?? []) for (let i=start; i<end; i++) strong.add(i);
  if (ranges === null && terms.length) {
    const compact = Array.from(clean.replace(/\s/g,""));
    for (const term of terms) {
      const chars = Array.from(term.replace(/\s/g,""));
      compact.forEach((_,i)=>{
        if (chars.every((char,n)=>compact[i+n]===char)) chars.forEach((_,n)=>strong.add(i+n));
      });
    }
  }
  let y = top + 20, index = 0;
  for (const line of lines) {
    const left = (width-line.width)/2, baseline = y + stroke + line.ascent;
    if (stroke) ctx.strokeText(line.text,left,baseline);
    let prefix = "", run = "", highlighted = false;
    const flush = () => {
      if (!run) return;
      ctx.fillStyle = highlighted ? style.emphasis_color ?? "#FFD54F" : style.primary_color ?? "#FFFFFF";
      ctx.fillText(run,left+ctx.measureText(prefix).width,baseline);
      prefix += run;
      run = "";
    };
    for (const char of line.text) {
      const mark = !/\s/.test(char) && strong.has(index++);
      if (mark !== highlighted) flush();
      highlighted = mark;
      run += char;
    }
    flush();
    y += line.height + 2*stroke + 10;
  }
}

function drawArrow(ctx: Paint, item: ArrowOverlay, {width,height}: Plan) {
  const margin = Math.max(8,Math.round(Math.min(width,height)*.04));
  const left = item.position.startsWith("left"), top = item.position.endsWith("top");
  const x = left ? margin : width-margin, y = top ? margin : height-margin;
  const tx = width*item.x, ty = height*item.y;
  const length = Math.hypot(tx-x,ty-y);
  ctx.strokeStyle = ctx.fillStyle = item.color;
  ctx.lineWidth = 3;
  ctx.beginPath();ctx.moveTo(x,y);ctx.lineTo(tx,ty);ctx.stroke();
  if (length > 1) {
    const r = Math.max(6,Math.min(18,length*.25))/length;
    const dx=(tx-x)*r, dy=(ty-y)*r;
    ctx.beginPath();ctx.moveTo(tx,ty);ctx.lineTo(tx-dx-dy/2,ty-dy+dx/2);ctx.lineTo(tx-dx+dy/2,ty-dy-dx/2);ctx.fill();
  }
  setFont(ctx,32,"PingFang SC");
  ctx.textAlign = left ? "left" : "right";
  ctx.strokeStyle = "#000000";ctx.lineWidth = 4;
  const labels = item.purpose ? [item.name,item.purpose] : [item.name];
  labels.forEach((text,i)=>{
    const baseline = y + (top ? margin+32 : -margin-36*(labels.length-1)) + i*36;
    ctx.strokeText(text,x,baseline);ctx.fillText(text,x,baseline);
  });
}

function paint(ctx: Paint, plan: Plan, item: GraphicOverlay, image?: HTMLImageElement) {
  if (item.kind === "template") return; // Motion templates retain their dedicated preview.
  if (item.kind === "arrow") return drawArrow(ctx,item,plan);
  const width = Math.round(plan.width*item.width), x = plan.width*item.x, y = plan.height*item.y;
  if (item.kind === "image") {
    if (!image) throw new Error("图片不可用");
    const height = Math.round(width*image.naturalHeight/image.naturalWidth);
    ctx.globalAlpha = item.opacity;
    const left = Math.round(x-width/2), top = Math.round(y-height/2);
    if (left < 0 || top < 0 || left+width > plan.width || top+height > plan.height)
      throw new RangeError("图片超出画幅");
    ctx.drawImage(image,left,top,width,height);
    return;
  }
  setFont(ctx,item.font_size,item.font_family);
  ctx.fillStyle = item.color;ctx.strokeStyle = "#000000";ctx.lineWidth = 4;
  const lines = linesFor(ctx,item.text,width-8);
  let cursor = y - lines.reduce((n,line)=>n+line.height+8,-8)/2;
  for (const line of lines) {
    ctx.strokeText(line.text,x-line.width/2,cursor+line.ascent);
    ctx.fillText(line.text,x-line.width/2,cursor+line.ascent);
    cursor += line.height+8;
  }
}

/** Retain one viewport-sized raster between events, never a frame sequence. */
export function createForeground({plan,graphics,imageUrl}: Foreground, canvas: HTMLCanvasElement,
  refresh:()=>void, fail:()=>void) {
  const byId = new Map(graphics.map(item=>[item.id,item]));
  const images = new Map<string,HTMLImageElement>();
  const raster = document.createElement("canvas");
  raster.width = canvas.width;raster.height = canvas.height;
  const ctx = raster.getContext("2d");
  let rendered: Layer[] = [];
  function release(id:string, image:HTMLImageElement) {
    image.onload = image.onerror = null;
    image.removeAttribute("src");
    images.delete(id);
  }
  return {
    reset() {
      for (const [id,image] of images) release(id,image);
      rendered = [];
      ctx?.clearRect(0,0,raster.width,raster.height);
    },
    at(frame:number) {
      const layers = plan.layers.filter(layer => layer.start_frame<=frame && frame<layer.end_frame &&
        (!("graphic_id" in layer) || byId.get(layer.graphic_id)?.kind!=="template"));
      if (layers.length===rendered.length && layers.every((item,i)=>item===rendered[i]) && !images.size)
        return layers.length ? raster : null;
      const active = new Set(layers.flatMap(layer=>"graphic_id" in layer ? [layer.graphic_id] : []));
      for (const [id,image] of images) if (!active.has(id)) release(id,image);
      for (const id of active) {
        const item = byId.get(id);
        if (!item) throw new Error("找不到图文");
        if (item.kind!=="image") continue;
        if (!images.has(id)) {
          const url = imageUrl(id);
          if (!url) throw new Error("图片不可用");
          const image = new Image();
          images.set(id,image);
          image.onload = refresh;
          image.onerror = () => fail();
          image.src = url;
        }
        if (!images.get(id)!.naturalWidth || !images.get(id)!.complete) return undefined;
      }
      if (layers.length===rendered.length && layers.every((item,i)=>item===rendered[i])) return layers.length ? raster : null;
      if (!ctx) throw new Error("无法显示图文");
      ctx.clearRect(0,0,raster.width,raster.height);
      for (const layer of layers) {
        ctx.save();
        try {
          ctx.scale(raster.width/plan.width,raster.height/plan.height);
          if ("caption" in layer) drawCaption(ctx,layer.caption,plan);
          else paint(ctx,plan,byId.get(layer.graphic_id)!,images.get(layer.graphic_id));
        } finally { ctx.restore(); }
      }
      rendered = layers;
      return layers.length ? raster : null;
    },
  };
}
