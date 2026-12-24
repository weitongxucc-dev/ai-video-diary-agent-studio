import { afterEach, expect, it, vi } from "vitest";
import { createMontagePreview, type PreviewClip, type PreviewSpan } from "./montage-preview";

const base: PreviewClip = {
  id: "base", asset_id: "a", cue_id: null, segment_id: null, source_reference: "a",
  role: "a_roll", locked: false, manually_selected: false, needs_confirmation: false, match_score: 1,
  timeline_start_seconds: 1, timeline_end_seconds: 3, source_start_seconds: 2, source_end_seconds: 6,
  compositing: "replace", layout: null, crop_x: 1,
};
const inset: PreviewClip = {
  ...base, id: "inset", asset_id: "b", fit_mode: "fit", compositing: "overlay",
  layout: { x: .5, y: 0, width: .5, height: .5, opacity: .6 },
};
const spans = [
  { start_frame: 30, end_frame: 60, clip_ids: ["base", "inset"] },
  { start_frame: 60, end_frame: 90, clip_ids: ["base"] },
];

function setup(picture: PreviewSpan[] = spans, clips: PreviewClip[] = [base, inset],
  foreground?: Parameters<typeof createMontagePreview>[0]["foreground"]) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 200;
  const context = {
    canvas, clearRect: vi.fn(), fillRect: vi.fn(), globalAlpha: 1, save: vi.fn(), restore: vi.fn(),
    drawImage: vi.fn(() => context.globalAlpha),
  };
  Object.defineProperty(canvas, "getContext", { value: () => context });
  const videos: HTMLVideoElement[] = [];
  const create = Document.prototype.createElement.bind(document);
  vi.spyOn(document, "createElement").mockImplementation(tag => {
    const video = create(tag);
    if (video instanceof HTMLVideoElement) {
      videos.push(video);
      Object.defineProperties(video, {
        videoWidth: { value: 400 }, videoHeight: { value: 200 }, duration: { value: 8 },
        readyState: { value: 0, configurable: true },
        play: { value: vi.fn(async () => { Object.defineProperty(video, "paused", { value: false, configurable: true }); }) },
        pause: { value: vi.fn(() => Object.defineProperty(video, "paused", { value: true, configurable: true })) },
        load: { value: vi.fn() },
      });
    }
    return video;
  });
  function ready(video: HTMLVideoElement) {
    Object.defineProperty(video, "readyState", { value: 4 });
    video.dispatchEvent(new Event("loadedmetadata"));
    video.dispatchEvent(new Event("seeked"));
  }
  const onStatus = vi.fn();
  const sourceUrl = vi.fn((clip: PreviewClip): string | null => "/" + clip.asset_id);
  const preview = createMontagePreview({ canvas, clips, spans: picture, sourceUrl, onStatus, foreground });
  return { ...preview, videos, context, onStatus, ready, sourceUrl };
}

afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers(); });

it("keeps the bilingual caption above a title in a picture gap and clears both at the end", () => {
  const words: string[] = [];
  const paint = {save:vi.fn(),restore:vi.fn(),clearRect:vi.fn(),scale:vi.fn(),beginPath:vi.fn(),roundRect:vi.fn(),fill:vi.fn(),
    strokeText:vi.fn(),fillText:(s:string)=>words.push(s),measureText:(s:string)=>({width:s.length*24,actualBoundingBoxAscent:30,actualBoundingBoxDescent:8})};
  vi.spyOn(HTMLCanvasElement.prototype,"getContext").mockReturnValue(paint as unknown as CanvasRenderingContext2D);
  const {render,context,onStatus,dispose}=setup([{start_frame:0,end_frame:90,clip_ids:[]}],[],{
    plan:{version_id:"v",width:1920,height:1080,layers:[
      {start_frame:5,end_frame:30,graphic_id:"title"},
      {start_frame:5,end_frame:30,caption:{text:"音箱\nSpeaker",style:{position:"bottom"},ranges:[[0,2]],terms:[]}},
    ]},graphics:[{id:"title",kind:"text",text:"新品",x:.5,y:.15,width:.6,color:"#FFFFFF",font_family:"sans-serif",font_size:60,start_seconds:.15,end_seconds:1}],
    imageUrl:()=>null});
  render(4/30,false);
  expect(context.drawImage).not.toHaveBeenCalled();
  render(5/30,false);
  expect(words.join("")).toBe("新品音箱Speaker");
  expect(onStatus).toHaveBeenLastCalledWith("ready", "");
  render(.8,true);
  expect(words.join("")).toBe("新品音箱Speaker");
  expect(context.drawImage).toHaveBeenCalledTimes(2);
  render(1,false);
  expect(context.drawImage).toHaveBeenCalledTimes(2);
  expect(onStatus).toHaveBeenLastCalledWith("ready",expect.stringContaining("没有画面"));
  dispose();
});

it("stops retrying a timed out image over a gap and refuses cropped image exports", () => {
  vi.useFakeTimers();
  const paint = {save:vi.fn(),restore:vi.fn(),clearRect:vi.fn(),scale:vi.fn(),drawImage:vi.fn()};
  vi.spyOn(HTMLCanvasElement.prototype,"getContext").mockReturnValue(paint as unknown as CanvasRenderingContext2D);
  const images = vi.spyOn(HTMLImageElement.prototype,"src","set");
  const open = () => setup([{start_frame:0,end_frame:90,clip_ids:[]}],[],{
    plan:{version_id:"v",width:1920,height:1080,layers:[{start_frame:0,end_frame:90,graphic_id:"tall"}]},
    graphics:[{id:"tall",kind:"image",name:"竖图",source_ref:"original",x:.5,y:.5,width:.5,opacity:1,start_seconds:0,end_seconds:3}],
    imageUrl:()=>"/image"});
  const slow = open();
  slow.render(0,false);
  vi.advanceTimersByTime(15000);
  slow.render(.1,false);
  expect(slow.onStatus).toHaveBeenLastCalledWith("error",expect.stringContaining("图"));
  expect(images).toHaveBeenCalledTimes(1);
  slow.dispose();
  const retry = open();
  retry.render(0,false);
  const image = images.mock.contexts.at(-1) as HTMLImageElement;
  Object.defineProperties(image,{naturalWidth:{value:100},naturalHeight:{value:300},complete:{value:true}});
  image.dispatchEvent(new Event("load"));
  expect(retry.onStatus).toHaveBeenLastCalledWith("error",expect.stringContaining("画幅"));
  expect(paint.drawImage).not.toHaveBeenCalled();
  retry.dispose();
});

it("waits for every visible layer, crops fill and centers fit inside a live draft", () => {
  const { render, videos, ready, context, onStatus, dispose } = setup();
  render(1.5, false);
  ready(videos[0]);
  expect(context.drawImage).not.toHaveBeenCalled();
  expect(onStatus).toHaveBeenLastCalledWith("loading", expect.any(String));
  render(1.5, false, { clipId: inset.id, layout: { ...inset.layout!, x: .25, opacity: .3 } });
  ready(videos[1]);
  expect(videos[0].currentTime).toBe(3);
  expect(context.drawImage).toHaveBeenNthCalledWith(1, videos[0], 200, 0, 200, 200, 0, 0, 200, 200);
  expect(context.drawImage).toHaveBeenNthCalledWith(2, videos[1], 0, 0, 400, 200, 50, 25, 100, 50);
  expect(context.drawImage.mock.results[1].value).toBe(.3);
  expect(onStatus).toHaveBeenLastCalledWith("ready", "");
  dispose();
});

it("holds the last in-range frame of a half-second overlay across a cut at frame 19", () => {
  const { render, videos, ready, onStatus, dispose } = setup([
    {start_frame:4,end_frame:19,clip_ids:["base","inset"]},
    {start_frame:19,end_frame:20,clip_ids:["right","inset"]},
    {start_frame:20,end_frame:30,clip_ids:["right"]},
  ], [
    {...base,timeline_start_seconds:0,timeline_end_seconds:.633,source_start_seconds:0,source_end_seconds:.633},
    {...base,id:"right",timeline_start_seconds:.633,timeline_end_seconds:1,source_start_seconds:0,source_end_seconds:.367},
    {...inset,timeline_start_seconds:.15,timeline_end_seconds:.65,source_start_seconds:0,source_end_seconds:.5},
  ]);
  render(18/30,false);
  videos.forEach(ready);
  expect(videos[1].currentTime).toBeCloseTo(14/30);
  render(19/30,false);
  ready(videos[2]);
  expect(onStatus).toHaveBeenLastCalledWith("ready", "");
  expect(videos[1].currentTime).toBeCloseTo(14/30);
  render(20/30,false);
  expect(videos[1].hasAttribute("src")).toBe(false);
  dispose();
});

it("never draws outside a playing source cut even within the drift tolerance", () => {
  const { render, videos, ready, context, dispose } = setup([
    {start_frame:4,end_frame:20,clip_ids:["inset"]},
  ], [{...inset,timeline_start_seconds:.15,timeline_end_seconds:.65,source_start_seconds:0,source_end_seconds:.5}]);
  render(17/30,true);
  const video = videos[0];
  ready(video);
  expect(video.paused).toBe(false);
  context.drawImage.mockClear();
  video.currentTime = .51;
  render(18/30,true);
  expect(context.drawImage).not.toHaveBeenCalled();
  expect(video.currentTime).toBeCloseTo(14/30);
  video.dispatchEvent(new Event("seeked"));
  expect(context.drawImage).toHaveBeenCalledOnce();
  render(19/30,true);
  expect(video.paused).toBe(true);
  expect(video.currentTime).toBeCloseTo(14/30);
  dispose();
});

it("recovers when the browser truncates a 4.1 second source seek to 4.099999", () => {
  const {render,ready,videos,context,dispose}=setup([{start_frame:0,end_frame:117,clip_ids:["base"]}],
    [{...base,timeline_start_seconds:0,timeline_end_seconds:3.9,source_start_seconds:4.1,source_end_seconds:8}]);
  render(0,false);
  const video=videos[0];
  let current=0;
  Object.defineProperty(video,"currentTime",{get:()=>current,set:(v:number)=>{current=Math.trunc(v*1e6)/1e6; if(v===4.1) current=4.099999;}});
  ready(video);
  video.dispatchEvent(new Event("seeked"));
  expect(current).toBeGreaterThanOrEqual(4.1);
  expect(current).toBeLessThan(4.10001);
  expect(context.drawImage).toHaveBeenCalled();
  dispose();
});

it.each([[4.15,4.68,124,0],[.01,.52,15,.5]])("keeps in-range samples on a cut starting at %s", (start,end,frame,time) => {
  const first = start===4.15 ? 124 : 0;
  const { render, videos, ready, onStatus, dispose } = setup([
    {start_frame:first,end_frame:first+16,clip_ids:["base"]},
  ], [{...base,timeline_start_seconds:start,timeline_end_seconds:end,source_start_seconds:0,source_end_seconds:end-start}]);
  render(frame/30,false);
  ready(videos[0]);
  expect(onStatus).toHaveBeenLastCalledWith("ready", "");
  expect(videos[0].currentTime).toBeCloseTo(time,6);
  dispose();
});

it("cuts on half-open boundaries, releases outgoing decoders and maps the final frame", () => {
  const { render, videos, ready, context, dispose } = setup();
  render(1.99, false);
  render(2, true);
  expect(videos[1].hasAttribute("src")).toBe(false);
  ready(videos[1]);
  expect(context.drawImage).not.toHaveBeenCalled();
  ready(videos[0]);
  expect(videos[0].muted).toBe(true);
  expect(videos[0].playbackRate).toBe(2);
  expect(videos[0].play).toHaveBeenCalled();
  render(3, false);
  expect(videos[0].paused).toBe(true);
  expect(videos[0].currentTime).toBeCloseTo(6 - 2 / 30);
  render(.9, false);
  expect(videos[0].hasAttribute("src")).toBe(false);
  expect(context.clearRect).toHaveBeenCalledWith(0, 0, 200, 200);
  dispose();
});

it("does not read replaced layers, or let delayed events redraw after loss of access", () => {
  const { render, videos, ready, sourceUrl, onStatus, context, dispose } = setup([
    { start_frame: 30, end_frame: 90, clip_ids: ["inset", "base"] },
  ]);
  render(1, false);
  expect(videos).toHaveLength(1);
  expect(videos[0].getAttribute("src")).toBe("/a");
  sourceUrl.mockReturnValue(null);
  render(1, false);
  expect(videos[0].hasAttribute("src")).toBe(false);
  expect(onStatus).toHaveBeenLastCalledWith("error", expect.stringContaining("权限"));
  ready(videos[0]);
  dispose();
  render(1, true);
  expect(context.drawImage).not.toHaveBeenCalled();
});

it("releases hidden media, rechecks access when visible and resumes only with a valid URL", () => {
  const { render, videos, ready, sourceUrl, context, dispose } = setup();
  const visibility = vi.spyOn(document, "hidden", "get");
  render(2, false);
  ready(videos[0]);
  visibility.mockReturnValue(true);
  document.dispatchEvent(new Event("visibilitychange"));
  expect(videos[0].hasAttribute("src")).toBe(false);
  expect(context.clearRect).toHaveBeenCalledWith(0, 0, 200, 200);
  sourceUrl.mockReturnValue(null);
  visibility.mockReturnValue(false);
  document.dispatchEvent(new Event("visibilitychange"));
  expect(videos).toHaveLength(1);
  sourceUrl.mockReturnValue("/restored");
  render(2, false);
  expect(videos).toHaveLength(2);
  ready(videos[1]);
  expect(context.drawImage).toHaveBeenLastCalledWith(videos[1], 200, 0, 200, 200, 0, 0, 200, 200);
  dispose();
});

it("times out blocked loads without retrying every tick, then accepts a replacement source", () => {
  vi.useFakeTimers();
  const { render, videos, ready, onStatus, sourceUrl, dispose } = setup();
  render(2, true);
  vi.advanceTimersByTime(16000);
  expect(onStatus).toHaveBeenLastCalledWith("error", expect.stringContaining("重新打开"));
  render(2.1, true);
  expect(videos).toHaveLength(1);
  expect(videos[0].hasAttribute("src")).toBe(false);
  sourceUrl.mockReturnValue("/new");
  render(2.2, false);
  expect(videos).toHaveLength(2);
  ready(videos[1]);
  expect(onStatus).toHaveBeenLastCalledWith("ready", "");
  dispose();
});

it("can reopen the same source after access is restored without showing the revoked frame", () => {
  const { render, videos, ready, sourceUrl, context, dispose } = setup();
  render(2, false);
  ready(videos[0]);
  sourceUrl.mockReturnValueOnce(null);
  context.clearRect.mockClear();
  render(2, false);
  expect(context.clearRect).toHaveBeenCalled();
  render(2, false);
  expect(videos).toHaveLength(2);
  dispose();
});

it("does not let an aborted play promise erase the next frame or start a hidden source", async () => {
  const { render, videos, ready, context, onStatus, dispose } = setup();
  render(1, true, { clipId: inset.id, layout: { ...inset.layout!, opacity: 0 } });
  expect(videos).toHaveLength(1);
  vi.mocked(videos[0].play).mockRejectedValueOnce(new DOMException("cancelled", "AbortError"));
  ready(videos[0]);
  render(0, false);
  await Promise.resolve();
  expect(onStatus).toHaveBeenLastCalledWith("ready", expect.stringContaining("没有画面"));
  context.drawImage.mockClear();
  dispose();
  ready(videos[0]);
  expect(context.drawImage).not.toHaveBeenCalled();
});
