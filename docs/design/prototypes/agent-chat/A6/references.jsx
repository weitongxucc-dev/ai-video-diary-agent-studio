import { useState, useRef, useEffect, useLayoutEffect, useId } from "react";
import { createPortal } from "react-dom";
import {
  CornerDownRight,
  Film,
  FileText,
  Image,
  Layers,
  Play,
  X,
  ChevronLeft,
  ChevronRight,
} from "lucide-react";
import { shots, span, notes } from "./scenarios";

export function cut(
  source,
  position = source,
  version = null,
  preview = false,
) {
  const title = (version && position === 3 ? "结尾 · " : "") + shots[source];
  return {
    id: ["cut", source, position, version, preview].join(":"),
    title,
    kind: "video",
    time: span(position),
    source,
    position,
    version,
    preview,
  };
}
export const picture = {
  id: "illustration",
  kind: "image",
  title: "导轨示意图.jpg",
  source: 1,
};
export const documentRef = {
  id: "script",
  kind: "document",
  title: "封箱机解说稿.txt",
  text: notes.join("\n\n"),
};
export function skill(title) {
  return { id: "skill:" + title, title, kind: "skill" };
}
const localFiles = new Map();
export function local(file) {
  const id = crypto.randomUUID();
  const kind = ["image/jpeg", "image/png", "image/webp", "image/gif"].includes(
    file.type,
  )
    ? "image"
    : file.type.startsWith("video/")
      ? "video"
      : "document";
  localFiles.set(id, {
    file,
    url: kind !== "document" ? URL.createObjectURL(file) : null,
  });
  return { id, title: file.name, kind, local: true, bytes: file.size };
}
export function release(ref) {
  const url = localFiles.get(ref.id)?.url;
  if (url) URL.revokeObjectURL(url);
  localFiles.delete(ref.id);
}
function describe(r) {
  return r.title + (r.time ? " · " + r.time : "");
}
const icons = { video: Film, image: Image, document: FileText, skill: Layers };
function Thumbnail({ item: r }) {
  const src = r.local ? localFiles.get(r.id)?.url : MEDIA[r.source];
  const [bad, fail] = useState(false);
  const Icon = icons[r.kind];
  return (
    <span className={"mini " + r.kind}>
      {src && !bad ? (
        <>
          {r.local && r.kind === "video" ? (
            <video
              muted
              playsInline
              preload="metadata"
              src={src}
              onError={() => fail(true)}
            />
          ) : (
            <img alt="" src={src} onError={() => fail(true)} />
          )}
          {r.kind === "video" && <Play fill="currentColor" />}
        </>
      ) : (
        <Icon />
      )}
    </span>
  );
}
export const missing = (r) => r.local && !localFiles.has(r.id);
export function ObjectView({ item, media, close }) {
  const dialog = useRef();
  useLayoutEffect(() => {
    dialog.current.showModal();
  }, []);
  return (
    <dialog
      ref={dialog}
      className="viewer"
      onClose={close}
      aria-label="查看来源"
    >
      <div className="row">
        <b>{item.title}</b>
        <i />
        <button aria-label="关闭来源" onClick={() => dialog.current.close()}>
          <X />
        </button>
      </div>
      <Preview item={item} media={media} />
    </dialog>
  );
}
function Preview({ item: r, media }) {
  const [bad, fail] = useState(false),
    [text, setText] = useState(r.text);
  const data = localFiles.get(r.id);
  useEffect(() => {
    if (data?.file.type === "text/plain" && data.file.size < 256000) {
      let done = false;
      data.file.text().then(
        (v) => {
          if (!done) setText(v);
        },
        () => {
          if (!done) fail(true);
        },
      );
      return () => {
        done = true;
      };
    }
  }, [data]);
  if (r.local && !data)
    return <p>页面重新打开后仅保留文件名，不能再预览这份本地文件。</p>;
  if (bad) return <p>无法在这里预览这份文件，请检查原件。</p>;
  if (r.kind === "skill")
    return <p>本轮引用的制作技能。离线样板不会执行技能。</p>;
  if (r.kind === "document")
    return text !== undefined ? (
      <p className="plaintext">{text || "空白文档"}</p>
    ) : (
      <p>文档 · {Math.ceil(r.bytes / 1024)} KB　仅显示文件信息</p>
    );
  if (r.kind === "image")
    return (
      <img
        className="still"
        src={data?.url || MEDIA[r.source]}
        alt={r.title}
        onError={() => fail(true)}
      />
    );
  const start = r.source * 4;
  function sync(e) {
    const v = e.currentTarget;
    if (r.local || v.seeking) return;
    if (v.currentTime < start || v.currentTime >= start + 4) {
      v.pause();
      v.currentTime = start;
    }
  }
  return (
    <>
      <video
        controls
        muted
        playsInline
        className="film"
        src={data?.url || media}
        onLoadedMetadata={(e) => {
          if (!r.local) e.currentTarget.currentTime = start;
        }}
        onTimeUpdate={sync}
        onSeeked={sync}
        onError={() => fail(true)}
      />
      {!r.local && (
        <p>
          {r.version
            ? "作品第 " +
              r.version +
              " 版 · " +
              r.time +
              (r.preview ? "（试看）" : "") +
              "　"
            : ""}
          原片 {span(r.source)}
        </p>
      )}
    </>
  );
}
// Measure the available row, not the chip strip's own intrinsic width.
function layout(n, width, chipWidth) {
  const gap = 6;
  if (n * (chipWidth + gap) - gap <= width) return [n, 0];
  let count = Math.max(0, Math.floor((width - 36) / (chipWidth + gap)));
  const extra = () => Math.max(36, 20 + String(n - count).length * 8);
  while (count > 0 && count * (chipWidth + gap) + extra() > width) count--;
  return [count, extra()];
}
function compactName(item, items, draft) {
  if (item.kind !== "video" || item.local) return item.title;
  const time = item.time.slice(3, 6) + item.time.slice(-2);
  if (item.version && item.position === 3)
    return draft || items.length > 1
      ? "结尾 " + time
      : "结尾 · " + time + " 秒";
  return shots[item.source].slice(0, 2) + " " + time;
}
export function References({ items, draft = false, remove, media }) {
  const [view, show] = useState(null),
    [width, resize] = useState(0);
  const popupId = useId(),
    holder = useRef(),
    popup = useRef(),
    trigger = useRef(),
    dialog = useRef();
  const pos = items.findIndex((v) => v.id === view),
    selected = items[pos];
  const chipWidth = width < 330 && items.length > 1 ? 108 : 120;
  const [visible, extra] = layout(items.length, width - 24, chipWidth);
  const hasMore = visible < items.length;
  useLayoutEffect(() => {
    if (!items.length) return;
    const base =
      holder.current.closest(".userUnit") || holder.current.parentElement;
    const ro = new ResizeObserver(([e]) =>
      resize(Math.floor(e.contentRect.width)),
    );
    const css = getComputedStyle(base);
    resize(
      Math.floor(
        base.clientWidth -
          parseFloat(css.paddingLeft) -
          parseFloat(css.paddingRight),
      ),
    );
    ro.observe(base);
    return () => ro.disconnect();
  }, [!!items.length]);
  useEffect(() => {
    if (selected && !dialog.current.open) dialog.current.showModal();
  }, [selected]);
  function position() {
    const pop = popup.current,
      btn = trigger.current;
    if (!pop || !btn || !pop.matches(":popover-open")) return;
    const column = btn.closest(".chat").getBoundingClientRect();
    const a = (btn.closest(".entry") || btn).getBoundingClientRect();
    pop.style.maxWidth = column.width - 24 + "px";
    const above = a.top,
      below = innerHeight - a.bottom,
      up = above > below;
    pop.style.maxHeight =
      Math.min(340, Math.max(100, Math.max(above, below) - 20)) + "px";
    pop.style.left =
      Math.max(
        column.left + 12,
        Math.min(
          column.right - pop.offsetWidth - 12,
          a.right - pop.offsetWidth,
        ),
      ) + "px";
    pop.style.top = (up ? a.top - pop.offsetHeight - 6 : a.bottom + 6) + "px";
  }
  useLayoutEffect(() => {
    if (!hasMore) return;
    const pop = popup.current;
    const update = () => {
      position();
      trigger.current?.setAttribute(
        "aria-expanded",
        String(pop.matches(":popover-open")),
      );
    };
    update();
    const opening = (e) => {
      if (e.newState === "open") queueMicrotask(position);
    };
    pop.addEventListener("beforetoggle", opening);
    pop.addEventListener("toggle", update);
    window.addEventListener("resize", update);
    const scroll = (e) => {
      if (!pop.contains(e.target) && pop.matches(":popover-open"))
        pop.hidePopover();
    };
    document.addEventListener("scroll", scroll, true);
    return () => {
      pop.removeEventListener("beforetoggle", opening);
      pop.removeEventListener("toggle", update);
      window.removeEventListener("resize", update);
      document.removeEventListener("scroll", scroll, true);
    };
  }, [hasMore, width, items.length]);
  if (!items.length) return null;
  const row = (item, full = false) => (
    <div
      key={item.id}
      className={
        (full ? "fullref" : "refline") + (missing(item) ? " missing" : "")
      }
    >
      <button
        className="look"
        type="button"
        title={describe(item)}
        aria-label={"查看引用 " + describe(item)}
        onClick={() => {
          popup.current?.hidePopover();
          show(item.id);
        }}
      >
        <Thumbnail item={item} />
        <span className="refname">
          {full ? describe(item) : compactName(item, items, draft)}
          {full && item.local && !localFiles.has(item.id) && " · 仅名称"}
        </span>
      </button>
      {draft && (
        <button
          type="button"
          className="detach"
          title={"移除 " + describe(item)}
          aria-label={"移除 " + describe(item)}
          onClick={() => {
            popup.current?.hidePopover();
            remove(item);
          }}
        >
          <X />
        </button>
      )}
    </div>
  );
  return (
    <div
      role="group"
      aria-label="引用内容"
      ref={holder}
      className={"refs " + (draft ? "pending" : "sent")}
      style={{ "--chip": chipWidth + "px", "--overflow": extra + "px" }}
    >
      <CornerDownRight className="quoteMark" aria-hidden />
      {items.slice(0, visible).map((r) => row(r))}
      {hasMore && (
        <>
          <button
            ref={trigger}
            className="count"
            type="button"
            aria-label={"展开全部 " + items.length + " 项引用"}
            popoverTarget={popupId}
          >
            {visible
              ? "+" + (items.length - visible)
              : "共 " + items.length + " 项"}
          </button>
          <div
            id={popupId}
            className="refPopup"
            popover="auto"
            ref={popup}
            role="group"
            aria-label="引用清单"
          >
            <div className="refHeader">
              本次引用 · {items.length} 项
              <button
                type="button"
                aria-label="关闭清单"
                onClick={() => {
                  popup.current.hidePopover();
                  trigger.current.focus();
                }}
              >
                <X />
              </button>
            </div>
            {items.map((r) => row(r, true))}
          </div>
        </>
      )}
      {selected &&
        createPortal(
          <dialog
            className="viewer"
            aria-label="查看引用"
            ref={dialog}
            onClose={() => show(null)}
            onClick={(e) => {
              if (e.target !== dialog.current) return;
              const { top, bottom, left, right } =
                dialog.current.getBoundingClientRect();
              if (
                e.clientX < left ||
                e.clientX > right ||
                e.clientY < top ||
                e.clientY > bottom
              )
                dialog.current.close();
            }}
          >
            <div className="row">
              <b>{selected.title}</b>
              <i />
              <button
                aria-label="关闭引用"
                onClick={() => dialog.current.close()}
              >
                <X />
              </button>
            </div>
            <Preview key={selected.id} item={selected} media={media} />
            {items.length > 1 && (
              <div className="row pager">
                <button
                  aria-label="上一项"
                  disabled={pos === 0}
                  onClick={() => show(items[pos - 1].id)}
                >
                  <ChevronLeft />
                </button>
                {pos + 1} / {items.length}
                <button
                  aria-label="下一项"
                  disabled={pos === items.length - 1}
                  onClick={() => show(items[pos + 1].id)}
                >
                  <ChevronRight />
                </button>
              </div>
            )}
          </dialog>,
          document.querySelector(".studio"),
        )}
    </div>
  );
}
