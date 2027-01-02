import { Editor, Body } from "./Editor";
import { ObjectView, missing } from "./references";
import { ListFilter, ArrowLeft, Search, CornerDownRight } from "lucide-react";
import { Toolbar, initialChoice, snapshot } from "./Controls";
import {
  References,
  cut,
  picture,
  documentRef,
  skill,
  local,
  release,
} from "./references";
import React, {
  useState,
  useRef,
  useEffect,
  useLayoutEffect,
  useSyncExternalStore,
} from "react";
import { createRoot } from "react-dom/client";
import Markdown from "react-markdown";
import gfm from "remark-gfm";
import {
  Play,
  Pause,
  X,
  Square,
  AtSign,
  Slash,
  ArrowUp,
  ArrowDown,
  ChevronRight,
  ChevronDown,
  ChevronLeft,
  History,
  Paperclip,
  Plus,
  Check,
  Copy,
  RotateCcw,
  Undo2,
  Maximize2,
  Minimize2,
  Moon,
  Sun,
  Clapperboard,
  Film,
  ScanLine,
  FolderSearch,
  Clock3,
  Layers,
  PanelRight,
  ArrowUpRight,
  WifiOff,
  RefreshCw,
  Info,
  Settings2,
} from "lucide-react";
import {
  prompts,
  names,
  isPick,
  script,
  shots,
  notes,
  label,
  stamp,
  span,
} from "./scenarios";
const key = "yaohe-A6-review-01",
  uid = () => crypto.randomUUID();
function make(k, query = prompts[k], refs = [], version = 3) {
  return {
    id: uid(),
    k,
    query,
    refs,
    version,
    state: k ? "running" : "saved",
    phase: k === "short" ? "" : "正在思考",
    groups: [],
    pos: 0,
  };
}
const events = Object.fromEntries(
  Object.keys(prompts).map((k) => [k, script(k)]),
);
const first = make("pick", prompts.pick, [cut(3, 3, 3)]);
for (const e of events[first.k]) Object.assign(first, e.value);
first.original = 3;
const empty = {
  content: [],
  suggestion: null,
  ...initialChoice,
  turns: [first],
  queue: [],
  draft: "",
  refs: [],
  version: 3,
  clip: 3,
  mode: 1,
  log: [],
  width: 451,
  dark: false,
};
let saved = null,
  storageOK = true;
try {
  saved = JSON.parse(sessionStorage.getItem(key));
} catch {
  storageOK = false;
}
let s = {
  ...empty,
  ...saved,
  side: "剪辑",
  fixture: "full",
  overlay: false,
  preview: null,
  focus: false,
  notice: "",
  help: false,
  trace: null,
  inspecting: null,
};
for (const t of s.turns)
  if (t.state === "running" || t.state === "stopping")
    t.state = t.state === "stopping" ? "stopped" : "paused";
const subs = new Set(),
  listen = (f) => {
    subs.add(f);
    return () => subs.delete(f);
  };
let clock, toast, cache;
function put(obj) {
  s = { ...s, ...obj };
  subs.forEach((f) => f());
  clearTimeout(cache);
  cache = setTimeout(save, 100);
}
function save() {
  try {
    const snapshot = Object.fromEntries(
      Object.keys(empty).map((k) => [k, s[k]]),
    );
    sessionStorage.setItem(key, JSON.stringify(snapshot));
  } catch {
    if (storageOK) {
      storageOK = false;
      tell("当前浏览器无法保留示例，关闭后会清空。");
    }
  }
}
addEventListener("pagehide", save);
function tell(notice) {
  clearTimeout(toast);
  put({ notice });
  toast = setTimeout(() => put({ notice: "" }), 3300);
}
const active = () =>
  s.turns.find((t) => ["running", "stopping", "paused"].includes(t.state));
function patch(id, fields) {
  put({ turns: s.turns.map((t) => (t.id === id ? { ...t, ...fields } : t)) });
}
function advance(id) {
  const t = active();
  if (t?.id !== id || t.state !== "running") return;
  const step = events[t.k][t.pos];
  clock = setTimeout(() => {
    if (active()?.id !== id || active().state !== "running") return;
    const next = { ...step.value, pos: t.pos + 1 };
    if (next.disconnect) next.state = "paused";
    if (next.state === "done" && t.k === "stale" && s.version === t.version)
      commit(1, "同事在示例中修改了结尾");
    patch(id, next);
    if (next.state === "done") drain();
    else if (next.state !== "paused") advance(id);
  }, step.ms);
}
function stop() {
  const t = active();
  if (!t || t.state === "stopping") return;
  clearTimeout(clock);
  patch(t.id, { state: "stopping" });
  clock = setTimeout(() => {
    patch(t.id, { state: "stopped" });
    save();
  }, 240);
}
function pause() {
  let t = active();
  if (t?.state === "running") {
    clearTimeout(clock);
    patch(t.id, { state: "paused" });
  }
}
function resume() {
  let t = active();
  if (t?.state === "paused") {
    patch(t.id, { state: "running" });
    advance(t.id);
  }
}
function drain() {
  if (active() || !s.queue.length) return;
  const [t, ...rest] = s.queue;
  if (t.refs.some(missing)) return tell("排队的附件需重新选择");
  put({ queue: rest, turns: [...s.turns, t] });
  if (t.k) advance(t.id);
  else drain();
}
function enqueue(k, query, refs = [], draft = false) {
  const t = {
    ...make(k, query, refs, s.version),
    original: s.clip,
    configLabel: snapshot(s),
    mode: s.mode,
    ratio: s.ratio,
    language: s.language,
    content: draft ? s.content : [],
    parent: draft ? s.suggestion?.id : null,
    parentVersion: draft ? s.suggestion?.version : null,
  };
  const clear = draft
    ? {
        draft: "",
        content: [],
        suggestion: null,
        refs: [],
        ratio: initialChoice.ratio,
        language: initialChoice.language,
      }
    : {};
  if (active() || s.queue.length) {
    put({ ...clear, queue: [...s.queue, t] });
    tell("已排队，原草稿与引用随这条要求保留。");
    return;
  }
  followNow();
  let queue = k === "batch" ? [make("short"), make("why")] : [];
  queue = queue.map((v) => ({ ...v, version: s.version }));
  put({
    ...clear,
    queue,
    turns: [...s.turns, t],
  });
  if (k) advance(t.id);
}
function demo(k) {
  enqueue(k, prompts[k], isPick(k) ? [cut(s.clip, 3, s.version)] : []);
}
function promote(t) {
  if (t.refs.some(missing)) return tell("请先重选附件");
  if (!s.queue.some((q) => q.id === t.id) || active()?.state === "paused")
    return;
  const entry = t.k
    ? {
        ...t,
        state: "done",
        groups: [],
        final: events[t.k].findLast((e) => e.value.final)?.value.final,
        phase: "",
        instant: true,
      }
    : t;
  put({
    queue: s.queue.filter((q) => q.id !== t.id),
    turns: [...s.turns, entry],
  });
  tell("只提前了这一条，其他排队要求和草稿保留。");
}
function commit(clip, reason) {
  const version = s.version + 1;
  put({
    clip,
    version,
    preview: null,
    side: "剪辑",
    log: [...s.log, { version, clip, prev: s.clip, reason }],
  });
}
function apply(t, i) {
  if (t.version !== s.version || t.state !== "done" || s.clip === i)
    return tell("请核对当前版本后重新比较。");
  commit(i, "采用" + shots[i]);
  patch(t.id, { adopted: s.version, choice: i });
  jumpTo(12, false);
  tell("已应用到示例第 " + s.version + " 版");
}
function undo() {
  const edit = s.log.at(-1);
  if (!edit) return;
  commit(
    edit.prev,
    edit.reason === "撤销上一处修改" ? "恢复上一次换镜" : "撤销上一处修改",
  );
  jumpTo(12, false);
}
function inspect(item) {
  put({ inspecting: item });
}
function evidence(t, i) {
  return i === 3 ? cut(t.original ?? 3, 3, t.version) : cut(i);
}
function ask(t) {
  const question = prompts.why;
  if (s.suggestion?.id === t.id && s.draft.endsWith(question))
    return editor?.focus();
  editor?.append(question);
  put({ suggestion: { id: t.id, version: t.version } });
}
function addRef(...refs) {
  const all = new Map(s.refs.map((item) => [item.id, item]));
  for (const r of refs) all.set(r.id, r);
  put({ refs: [...all.values()] });
  editor?.focus();
}
function removeRef(item) {
  release(item);
  put({ refs: s.refs.filter((r) => r.id !== item.id) });
  editor?.focus();
}
const narrow = matchMedia("(max-width: 820px)");
function side(side, obj = {}) {
  put({ side, overlay: narrow.matches, focus: false, ...obj });
}
function preview(t, i) {
  if (s.version !== t.version) return tell("结尾已改变，请重新比较。");
  side("剪辑", { preview: { id: t.id, i } });
  jumpTo(12, false);
}
let editor,
  followNow = () => {},
  jumpTo = () => {},
  autoReading = true;
function Btn({ title, children, onClick, cls = "", ...props }) {
  return (
    <button
      type="button"
      className={cls}
      onClick={onClick}
      aria-label={title}
      title={title}
      {...props}
    >
      {children}
    </button>
  );
}
function Menu({ title, trigger, children, cls = "", open, setOpen }) {
  const [own, set] = useState(false),
    show = open ?? own,
    change = setOpen ?? set;
  const ref = useRef(),
    btn = useRef();
  useEffect(() => {
    if (!show) return;
    const away = (e) => {
      if (!ref.current?.contains(e.target)) change(false);
    };
    const escape = (e) => {
      if (e.key === "Escape" && !e.isComposing) {
        e.preventDefault();
        change(false);
        btn.current?.focus();
      }
    };
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("pointerdown", away);
      document.removeEventListener("keydown", escape);
    };
  }, [show]);
  return (
    <div className={"menu " + cls} ref={ref}>
      <button
        ref={btn}
        title={title}
        aria-label={title}
        aria-expanded={show}
        onClick={() => change(!show)}
      >
        {trigger}
      </button>
      {show && (
        <div
          className="popup"
          onClick={(e) => {
            if (e.target.closest("button")) change(false);
          }}
        >
          {children}
        </div>
      )}
    </div>
  );
}
function Header() {
  return (
    <header>
      <img src={MEDIA.icon} alt="" />
      <b>曜核</b>

      <small className="demo">离线演示</small>
      <i />
      <Menu
        title="选择演示场景"
        cls="scenes"
        trigger={
          <>
            <Layers />
            场景
            <ChevronDown />
          </>
        }
      >
        {active()?.state === "running" && (
          <button onClick={pause}>
            <WifiOff />
            模拟断开
          </button>
        )}
        <small>对话回放</small>
        {Object.entries(names).map(([k, v]) => (
          <button key={k} onClick={() => demo(k)}>
            {v}
            <ChevronRight />
          </button>
        ))}
        <button
          onClick={() =>
            addRef(
              cut(s.clip, 3, s.version),
              cut(1),
              picture,
              documentRef,
              cut(0),
            )
          }
        >
          试用五项引用
        </button>
        <small>模型目录</small>
        {[
          ["full", "完整目录"],
          ["small", "仅三个模型"],
          ["fail", "模拟目录读取失败"],
        ].map(([id, name]) => (
          <button key={id} onClick={() => put({ fixture: id })}>
            {name}
            {s.fixture === id && <Check />}
          </button>
        ))}
      </Menu>
      <Menu
        title="调整对话栏宽度"
        cls="width"
        trigger={
          <>
            {s.width} px
            <ChevronDown />
          </>
        }
      >
        {[317, 375, 390, 451, 600].map((w) => (
          <button key={w} onClick={() => put({ width: w, focus: false })}>
            {w} px{s.width === w && <Check />}
          </button>
        ))}
      </Menu>
      <Btn
        title={s.dark ? "浅色外观" : "深色外观"}
        onClick={() => put({ dark: !s.dark })}
      >
        {s.dark ? <Sun /> : <Moon />}
      </Btn>
      <Btn title="试用说明" onClick={() => put({ help: true })}>
        <Info />
      </Btn>
    </header>
  );
}
function Help() {
  const d = useRef();
  useEffect(() => {
    d.current.showModal();
  }, []);
  return (
    <dialog ref={d} onClose={() => put({ help: false })}>
      <div className="row">
        <b>如何试用</b>
        <i />
        <Btn title="关闭说明" onClick={() => d.current.close()}>
          <X />
        </Btn>
      </div>
      <p>离线样板。文件留在本页，刷新后需重选。模型、容量和语音均为示例。</p>
      <p>
        「场景」可回放选镜、排队与中断。自由输入只记入当前会话。点镜头试看，采用后才更改本片。
      </p>
      <p>
        @ 引用，/ 选技能。回车发送，Shift + 回车换行。Auto 在这里沿用文稿视图。
      </p>
    </dialog>
  );
}
function CopyBtn({ text, title = "复制回答" }) {
  const [result, set] = useState(""),
    timer = useRef();
  useEffect(() => () => clearTimeout(timer.current), []);
  return (
    <Btn
      title={result || title}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          set("已复制");
          tell("已复制");
        } catch {
          tell("无法写入剪贴板，请选中文字复制。");
        }
        clearTimeout(timer.current);
        timer.current = setTimeout(() => set(""), 1600);
      }}
    >
      {result ? <Check /> : <Copy />}
    </Btn>
  );
}
const renderers = {
  table: ({ children }) => (
    <div className="tablebox" tabIndex={0}>
      <table>{children}</table>
    </div>
  ),
};
// Keep the user's selection if Markdown replaces a text node in a growing block.
class Prose extends React.PureComponent {
  ref = React.createRef();
  getSnapshotBeforeUpdate() {
    const root = this.ref.current,
      sel = getSelection();
    if (
      !sel.rangeCount ||
      sel.isCollapsed ||
      !root.contains(sel.anchorNode) ||
      !root.contains(sel.focusNode)
    )
      return null;
    function offset(node, n) {
      const range = document.createRange();
      range.selectNodeContents(root);
      range.setEnd(node, n);
      return range.toString().length;
    }
    return {
      start: offset(sel.anchorNode, sel.anchorOffset),
      end: offset(sel.focusNode, sel.focusOffset),
      text: sel.getRangeAt(0).toString(),
    };
  }
  componentDidUpdate(_, __, snap) {
    if (!snap) return;
    const sel = getSelection(),
      root = this.ref.current;
    if (sel.rangeCount && sel.getRangeAt(0).toString() === snap.text) return;
    const { start, end, text } = snap;
    if (
      root.textContent.slice(Math.min(start, end), Math.max(start, end)) !==
      text
    )
      return;
    function point(index) {
      const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
      while (walk.nextNode()) {
        const node = walk.currentNode;
        if (index <= node.length) return [node, index];
        index -= node.length;
      }
    }
    sel.setBaseAndExtent(...point(start), ...point(end));
  }
  render() {
    return (
      <div className="prose" ref={this.ref}>
        <Markdown remarkPlugins={[gfm]} components={renderers} skipHtml>
          {this.props.text}
        </Markdown>
      </div>
    );
  }
}
function Process({ t }) {
  const [open, setOpen] = useState(false);
  const hold = useRef(false),
    root = useRef(null);
  const pin = useRef(null);
  useLayoutEffect(() => {
    if (t.final) return;
    const parent = root.current?.closest(".history");
    if (!parent) return;
    function remember() {
      pin.current = root.current
        ?.querySelector(".steps")
        .getBoundingClientRect().top;
    }
    remember();
    parent.addEventListener("scroll", remember);
    return () => parent.removeEventListener("scroll", remember);
  }, [t]);
  useLayoutEffect(() => {
    if (!t.final || !open || autoReading) return;
    const el = root.current,
      place = pin.current;
    if (place != null && el) {
      const box = el.closest(".history");
      box.scrollTop +=
        el.querySelector(".steps").getBoundingClientRect().top - place;
      pin.current = null;
    }
  }, [t.final, open]);
  useLayoutEffect(() => {
    if (t.final && !hold.current) {
      hold.current = true;
      if (!autoReading) setOpen(true);
    }
  }, [t.final]);
  const delivered = !!t.final,
    count = t.groups.reduce((v, g) => v + g.done.length, 0);
  if (!t.intro) return null;
  return (
    <div
      ref={root}
      className="process"
      onFocus={() => {
        if (!delivered) setOpen(true);
      }}
      onClick={(e) => {
        if (!delivered && e.target.closest("summary")) setOpen(true);
      }}
    >
      {delivered && (
        <button
          className="disclose"
          aria-expanded={open}
          onClick={() => setOpen(!open)}
        >
          {open ? <ChevronDown /> : <ChevronRight />}已核对 {count} 段画面
        </button>
      )}
      <div className="steps" hidden={delivered && !open}>
        <p>{t.intro}</p>
        {t.groups.map((g, j) => (
          <React.Fragment key={g.id}>
            <details>
              <summary>
                <ChevronRight />
                {j ? <FolderSearch /> : <ScanLine />}
                {g.title} · {g.done.length}/{g.rows.length}
              </summary>
              <div className="rail">
                {g.rows.map((i) => (
                  <button key={i} onClick={() => inspect(evidence(t, i))}>
                    {evidence(t, i).title} · {span(i)}
                    <i />
                    {g.done.includes(i)
                      ? "已查看"
                      : t.state === "running"
                        ? "核对中"
                        : "未完成"}
                  </button>
                ))}
              </div>
            </details>
            {j === 0 && t.finding && <p>{t.finding}</p>}
          </React.Fragment>
        ))}
      </div>
    </div>
  );
}
function Candidates({ t }) {
  const stale = t.version !== s.version;
  if (t.adopted)
    return (
      <p className="receipt">
        <Check />第 {t.adopted} 版采用了{shots[t.choice]}
      </p>
    );
  if (stale)
    return (
      <div className="warning">
        第 {t.version} 版的结尾已变更，当前为第 {s.version} 版。
        <button onClick={() => demo("pick")}>按当前版本重新比较</button>
      </div>
    );
  return (
    <div className="choices">
      {[2, 1].map((i) => {
        const current = s.preview?.id === t.id && s.preview.i === i;
        return (
          <div className={"choice " + (current ? "selected" : "")} key={i}>
            <button
              className="shot"
              onClick={() => preview(t, i)}
              aria-label={"预览" + shots[i]}
            >
              <img src={MEDIA[i]} />
              <span>
                {shots[i]}
                <small>
                  {i === 2 ? "出口清晰" : "进箱角度"} · {span(i)}
                </small>
              </span>
            </button>
            {s.clip === i ? (
              <small>当前</small>
            ) : current ? (
              <button className="solid" onClick={() => apply(t, i)}>
                采用
              </button>
            ) : (
              <Btn
                title={"查看" + shots[i]}
                onClick={() => {
                  preview(t, i);
                  jumpTo(12, true);
                }}
              >
                <Play />
              </Btn>
            )}
          </div>
        );
      })}
      {s.preview?.id === t.id && s.preview.i === 2 && (
        <small className="warn">将重播上一段的 4 秒画面。</small>
      )}
    </div>
  );
}
function Turn({ t }) {
  let running = t.state === "running",
    done = t.state === "done",
    pick = isPick(t.k);
  const source = pick ? "\n\n" + [2, 1].map(label).join("\n") : "";
  return (
    <article tabIndex={-1} data-id={t.id}>
      <div className="userUnit">
        <div className="bubble">
          <References items={t.refs} media={raw} />
          {t.parent && (
            <button className="parent6" onClick={() => locate(t.parent)}>
              <CornerDownRight />第{" "}
              {s.turns.findIndex((a) => a.id === t.parent) + 1} 轮 · 第{" "}
              {t.parentVersion} 版
            </button>
          )}
          {t.query && (
            <div className="userText">
              <Body content={t.content} text={t.query} open={inspect} />
            </div>
          )}
        </div>
      </div>
      <div className="response">
        <Process t={t} />
        {running && t.phase && (
          <span className="activity" role="status">
            {t.phase}
          </span>
        )}
        {t.final && <Prose text={t.final} />}
        {t.state === "saved" && (
          <small className="saved6" title={t.configLabel}>
            仅本地记录
          </small>
        )}
        {t.state === "paused" && (
          <div className="warning">
            演示已暂停，已保留收到的内容。
            <button onClick={resume}>
              <RefreshCw />
              继续本轮
            </button>
          </div>
        )}
        {t.state === "stopping" && <small>正在停止</small>}
        {t.state === "stopped" && (
          <small>回答已停止{t.final ? "，已保留部分内容" : ""}。</small>
        )}
        {done && pick && <Candidates t={t} />}
        {done && (
          <footer>
            <CopyBtn text={t.final + source} />
            {!!t.groups.length && (
              <Btn
                title="查看本轮轨迹"
                cls="traceBtn"
                onClick={() => side("轨迹", { trace: t.id })}
              >
                <History />
              </Btn>
            )}
          </footer>
        )}
        {done && pick && (
          <button
            type="button"
            className="ask"
            title="填入草稿"
            onClick={() => ask(t)}
          >
            {prompts.why}
          </button>
        )}
      </div>
    </article>
  );
}
let locate = () => {};
function Directory() {
  const [filter, set] = useState(""),
    [index, mark] = useState(0);
  const list = s.turns
    .map((t, i) => ({ t, i, label: t.query || t.refs[0]?.title || "附件" }))
    .filter(({ t, label }) =>
      [label, t.final, ...t.refs.map((r) => r.title)]
        .join(" ")
        .toLowerCase()
        .includes(filter.toLowerCase()),
    );
  const box = useRef();
  useLayoutEffect(() => {
    box.current.focus();
  }, []);
  return (
    <div className="dir6">
      <div className="row">
        <Search />
        <input
          ref={box}
          aria-label="查找对话"
          placeholder="搜索本次对话"
          value={filter}
          onChange={(e) => {
            set(e.target.value);
            mark(0);
          }}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || !list.length) return;
            if (e.key === "Enter") {
              e.preventDefault();
              box.current
                .closest(".dir6")
                .querySelectorAll("button")
                [index]?.click();
            }
            if (["ArrowUp", "ArrowDown"].includes(e.key)) {
              e.preventDefault();
              const n =
                (index + (e.key === "ArrowDown" ? 1 : -1) + list.length) %
                list.length;
              mark(n);
              box.current
                .closest(".dir6")
                .querySelectorAll("button")
                [n].scrollIntoView({ block: "nearest" });
            }
          }}
        />
      </div>
      {!list.length && <p>没有匹配的对话</p>}
      {list.map(({ t, i, label }, j) => (
        <button
          key={t.id}
          title={label}
          className={j === index ? "on" : ""}
          onClick={() => locate(t.id)}
        >
          <small>{i + 1}</small>
          <span>{label}</span>
        </button>
      ))}
    </div>
  );
}
function Feed() {
  const [back, setBack] = useState([]);
  function saveLocation() {
    const root = box.current,
      top = root.getBoundingClientRect().top;
    const a = [...body.current.children].find(
      (el) => el.getBoundingClientRect().bottom > top,
    );
    if (a)
      setBack((old) => [
        ...old,
        { id: a.dataset.id, offset: a.getBoundingClientRect().top - top },
      ]);
  }
  function position(id, offset = 10) {
    const el = [...body.current.children].find((el) => el.dataset.id === id);
    if (!el) return;
    const root = box.current;
    stay();
    setAnswer(null);
    root.scrollTop +=
      el.getBoundingClientRect().top -
      root.getBoundingClientRect().top -
      offset;
    el.focus({ preventScroll: true });
    el.classList.add("hit6");
    setTimeout(() => el.classList.remove("hit6"), 1200);
  }
  locate = (id) => {
    saveLocation();
    put({ overlay: false });
    requestAnimationFrame(() => position(id));
  };

  const box = useRef(),
    body = useRef(),
    auto = useRef(true),
    [jump, setJump] = useState(false),
    [answer, setAnswer] = useState(null);
  const prev = useRef(null);
  function stay() {
    auto.current = autoReading = false;
    const el = box.current;
    if (el && el.scrollHeight - el.scrollTop - el.clientHeight > 3)
      setJump(true);
  }
  function latest() {
    if (!getSelection().isCollapsed) getSelection().removeAllRanges();
    const el = box.current;
    setBack([]);
    auto.current = autoReading = true;
    el.scrollTop = el.scrollHeight;
    setJump(false);
    setAnswer(null);
  }
  followNow = latest;
  useLayoutEffect(() => {
    const el = box.current;
    function sync() {
      if (auto.current) el.scrollTop = el.scrollHeight;
      setJump(
        !auto.current && el.scrollHeight - el.scrollTop - el.clientHeight > 3,
      );
    }
    const observer = new ResizeObserver(sync);
    observer.observe(el);
    observer.observe(body.current);
    function onSelection() {
      const range = getSelection();
      if (!range.isCollapsed && el.contains(range.anchorNode)) stay();
    }
    let y = 0;
    function wheel(e) {
      if (e.deltaY < 0) stay();
      if (e.deltaY > 0)
        requestAnimationFrame(() => {
          if (
            el.scrollHeight - el.scrollTop - el.clientHeight < 2 &&
            getSelection().isCollapsed
          )
            latest();
        });
    }
    function touch(e) {
      y = e.touches[0].clientY;
    }
    function drag(e) {
      if (e.touches[0].clientY > y) stay();
    }
    function scroll() {
      if (el.scrollHeight - el.scrollTop - el.clientHeight > 3) {
        if (auto.current && scrollBar) stay();
        if (!auto.current) setJump(true);
      } else setJump(false);
    }
    let scrollBar = false;
    function down(e) {
      scrollBar = e.target === el;
      if (scrollBar) stay();
    }
    function up() {
      scrollBar = false;
    }
    el.addEventListener("wheel", wheel, { passive: true });
    el.addEventListener("touchstart", touch, { passive: true });
    el.addEventListener("touchmove", drag, { passive: true });
    el.addEventListener("scroll", scroll);
    el.addEventListener("pointerdown", down);
    document.addEventListener("pointerup", up);
    document.addEventListener("selectionchange", onSelection);
    sync();
    return () => {
      observer.disconnect();
      el.removeEventListener("wheel", wheel);
      el.removeEventListener("scroll", scroll);
      el.removeEventListener("pointerdown", down);
      el.removeEventListener("touchstart", touch);
      el.removeEventListener("touchmove", drag);
      document.removeEventListener("pointerup", up);
      document.removeEventListener("selectionchange", onSelection);
    };
  }, []);
  const live = active();
  useLayoutEffect(() => {
    if (!saved && box.current.scrollHeight > box.current.clientHeight) {
      box.current.scrollTop = 0;
      stay();
    }
  }, []);
  useLayoutEffect(() => {
    if (live?.final && prev.current !== live.id) {
      prev.current = live.id;
      if (!auto.current && live.intro) setAnswer(live.id);
    }
    if (auto.current) box.current.scrollTop = box.current.scrollHeight;
  }, [s.turns]);
  function reveal() {
    if (answer) {
      const p = body.current.querySelector('[data-id="' + answer + '"] .prose');
      p?.scrollIntoView({ block: "start" });
      setAnswer(null);
    } else latest();
  }
  return (
    <div className={"feed " + (jump || answer ? "hasJump" : "")}>
      <div
        ref={box}
        className="history"
        aria-label="对话记录"
        role="region"
        tabIndex="0"
        onKeyDown={(e) => {
          if (["PageUp", "Home", "ArrowUp"].includes(e.key)) stay();
          if (e.key === "End") latest();
        }}
        onClickCapture={(e) => {
          if (e.target.closest("summary,.disclose,.rail,.refs")) stay();
        }}
        onFocusCapture={(e) => {
          if (e.target.closest(".process,.refs")) stay();
        }}
      >
        <div ref={body} className="flow">
          {s.turns.map((t) => (
            <Turn key={t.id} t={t} />
          ))}
        </div>
      </div>
      {s.turns.length >= 4 && (
        <div className="ticks6" aria-label="轮次定位">
          {s.turns
            .map((t, i) => ({ t, i }))
            .filter(
              ({ i }) =>
                i === s.turns.length - 1 ||
                i % Math.ceil(s.turns.length / 16) === 0,
            )
            .map(({ t, i }) => (
              <button
                key={t.id}
                aria-label={"跳到第 " + (i + 1) + " 轮"}
                title={i + 1 + " · " + (t.query || t.refs[0]?.title)}
                onClick={() => locate(t.id)}
              />
            ))}
        </div>
      )}
      {!!back.length && (
        <button
          className="jump back6"
          onClick={() => {
            const last = back.at(-1);
            setBack(back.slice(0, -1));
            position(last.id, last.offset);
          }}
        >
          <ArrowLeft />
          返回原位
        </button>
      )}
      {!back.length && (jump || answer) && (
        <button className="jump" onClick={reveal}>
          <ArrowDown />
          {answer ? "查看回答" : "回到最新"}
        </button>
      )}
    </div>
  );
}
function Queue() {
  const [expanded, expand] = useState(true);
  if (!s.queue.length) return null;
  return (
    <section className="queue">
      <div className="row">
        <button onClick={() => expand(!expanded)} aria-expanded={expanded}>
          <Clock3 />
          已排队 · {s.queue.length}
          {expanded ? <ChevronDown /> : <ChevronRight />}
        </button>
        <i />
        {!active() && <button onClick={drain}>继续处理</button>}
      </div>
      {expanded && (
        <div className="items">
          {s.queue.map((t) => (
            <div className="row" key={t.id}>
              <details>
                <summary>{t.query || t.refs[0]?.title}</summary>
                <div>
                  <References items={t.refs} media={raw} />
                  <Body content={t.content} text={t.query} open={inspect} /> ·
                  第 {t.version} 版
                  {t.configLabel && (
                    <span className="receipt4">{t.configLabel}</span>
                  )}
                </div>
              </details>
              {t.refs.some(missing) && <Reconnect turn={t} />}
              <Btn
                title={"立即发送「" + (t.query || t.refs[0]?.title) + "」"}
                disabled={active()?.state === "paused" || t.refs.some(missing)}
                onClick={() => promote(t)}
              >
                立即发送
              </Btn>
              <Btn
                title={"撤回「" + (t.query || t.refs[0]?.title) + "」"}
                onClick={() => {
                  t.refs.forEach(release);
                  put({ queue: s.queue.filter((x) => x.id !== t.id) });
                  tell("已撤回，未执行。");
                }}
              >
                <X />
              </Btn>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

function Reconnect({ turn }) {
  const lost = (turn?.refs || s.refs).filter(missing),
    file = useRef(),
    target = useRef();
  if (!lost.length) return null;
  return (
    <div className="reconnect6" role="alert">
      {lost.map((r) => (
        <div key={r.id} className="row">
          <span title={r.title}>{r.title} · 已离线</span>
          <button
            onClick={() => {
              target.current = r;
              file.current.click();
            }}
          >
            {turn ? "取回并重选" : "重选"}
          </button>
        </div>
      ))}
      <input
        type="file"
        hidden
        ref={file}
        onChange={(e) => {
          const f = e.target.files[0];
          if (!f) return;
          const old = target.current;
          e.target.value = "";
          if (!old) return;
          if (turn) {
            const fresh = local(f);
            const restored = turn.refs.map((r) =>
              r.id === old.id ? fresh : r,
            );
            if (s.content.length || s.refs.length) {
              release(fresh);
              tell("请先处理当前草稿，再取回排队要求");
              return;
            }
            put({
              refs: restored,
              queue: s.queue.filter((t) => t.id !== turn.id),
              draft: turn.query,
              content: turn.content || [],
              ratio: turn.ratio || s.ratio,
              language: turn.language || s.language,
            });
            editor.load(turn.content || []);
            tell("已取回草稿，请核对后再发送");
            return;
          }
          const fresh = local(f);
          put({ refs: s.refs.map((r) => (r.id === old.id ? fresh : r)) });
        }}
      />
    </div>
  );
}
function Composer() {
  const file = useRef(),
    input = useRef(),
    live = active();
  const valid = !!(s.draft.trim() || s.refs.length) && !s.refs.some(missing);
  function files(list) {
    if (list.length) addRef(...list.map(local));
  }
  function send() {
    if (
      !input.current ||
      input.current.composing ||
      s.refs.some(missing) ||
      !(s.draft.trim() || s.refs.length)
    )
      return;
    const reply = s.suggestion && s.draft === prompts.why && !s.refs.length;
    enqueue(reply ? "why" : null, s.draft, s.refs, true);
    input.current.reset();
    input.current.focus();
  }
  const playIndex = s.playIndex ?? 3,
    current = cut(
      playIndex === 3 ? (s.preview?.i ?? s.clip) : playIndex,
      playIndex,
      s.version,
      !!s.preview && playIndex === 3,
    );
  return (
    <div
      className="composer"
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes("Files")) e.preventDefault();
      }}
      onDrop={(e) => {
        if (e.dataTransfer.files.length) {
          e.preventDefault();
          files([...e.dataTransfer.files]);
        }
      }}
    >
      <Queue />
      <Reconnect />
      {s.suggestion && (
        <div className="context6">
          <CornerDownRight />
          追问第 {s.turns.findIndex((t) => t.id === s.suggestion.id) + 1} 轮 ·
          第 {s.suggestion.version} 版
          <button
            aria-label="取消关联"
            onClick={() => put({ suggestion: null })}
          >
            <X />
          </button>
        </div>
      )}
      {!!s.refs.length && (
        <References items={s.refs} media={raw} draft remove={removeRef} />
      )}
      <div
        className="entry"
        onClick={(e) => {
          if (e.target === e.currentTarget) input.current.focus();
        }}
      >
        <Editor
          {...{
            input,
            files,
            current,
            content: s.content,
            open: inspect,
            add: addRef,
            send,
          }}
          ready={(a) => (editor = a)}
          changed={(v) =>
            put({ ...v, ...(!v.draft ? { suggestion: null } : {}) })
          }
          hint={
            live
              ? "补充要求，发送后排队…"
              : "写下你的剪辑想法，@ 引用，/ 选技能"
          }
        />
        <input
          type="file"
          hidden
          multiple
          ref={file}
          onChange={(e) => {
            files([...e.target.files]);
            e.target.value = "";
          }}
        />
        <Toolbar
          {...{ s, put, input, live, valid, send, stop, current }}
          addFile={() => file.current.click()}
        />
      </div>
    </div>
  );
}
const raw = URL.createObjectURL(
  new Blob(
    [Uint8Array.from(atob(MEDIA.line.split(",")[1]), (c) => c.charCodeAt(0))],
    { type: "video/webm" },
  ),
);
function Edit() {
  const video = useRef(),
    [time, setTime] = useState(12),
    [playing, play] = useState(false),
    [error, err] = useState(false);
  const curr = useRef(12),
    previewing = s.preview,
    tail = previewing?.i ?? s.clip;
  const seq = [0, 1, 2, tail],
    idx = Math.min(3, Math.floor(time / 4));
  useLayoutEffect(() => {
    if (s.playIndex !== idx) put({ playIndex: idx });
  }, [idx]);
  const sourceTime = (n) => (n < 12 ? n : n - 12 + 4 * tail);
  function go(n, run = false) {
    const player = video.current;
    curr.current = n;
    setTime(n);
    if (!run) player.pause();
    player.currentTime = sourceTime(n);
    if (run)
      player.play().catch((e) => {
        if (e.name !== "AbortError") err(true);
      });
  }
  jumpTo = (n, run) =>
    requestAnimationFrame(() => {
      if (video.current) go(n, run);
    });
  useLayoutEffect(() => {
    go(curr.current);
  }, [tail, s.side]);
  function tick() {
    const el = video.current;
    if (el.seeking || el.paused) return;
    let n = el.currentTime;
    if (curr.current >= 12) n = n - tail * 4 + 12;
    else if (n >= 12 && tail !== 3) {
      go(12, true);
      return;
    }
    if (n >= 15.97) {
      go(12);
      return;
    }
    curr.current = n;
    setTime(n);
  }
  function toggle() {
    playing
      ? video.current.pause()
      : go(curr.current >= 15.95 ? 0 : curr.current, true);
  }
  const t = s.turns.find((v) => v.id === previewing?.id);
  const example = s.turns.findLast(
    (t) => isPick(t.k) && t.state === "done" && t.version === s.version,
  );
  return (
    <div className="edit" hidden={s.side !== "剪辑"}>
      <div className="media-zone">
        <div className="player">
          <div className="screen">
            <video
              ref={video}
              src={raw}
              muted
              playsInline
              preload="auto"
              onLoadedMetadata={() => go(curr.current)}
              onError={() => err(true)}
              onPlay={() => play(true)}
              onPause={() => play(false)}
              onTimeUpdate={tick}
              onEnded={() => go(12)}
            />
            {error ? (
              <p>示例视频无法播放，请使用支持此视频的浏览器。</p>
            ) : (
              <Btn
                title={playing ? "暂停画面" : "播放画面"}
                onClick={toggle}
                cls="cover"
              />
            )}
            {previewing && <span className="flag">试看 · {shots[tail]}</span>}
          </div>
          <div className="transport">
            <span>
              {stamp(time)} <em>/ 00:16</em>
            </span>
            <div className="row">
              <Btn title="上一段" onClick={() => go(Math.max(0, idx - 1) * 4)}>
                <ChevronLeft />
              </Btn>
              <Btn title={playing ? "暂停" : "播放"} onClick={toggle}>
                {playing ? <Pause /> : <Play fill="currentColor" />}
              </Btn>
              <Btn title="下一段" onClick={() => go(Math.min(3, idx + 1) * 4)}>
                <ChevronRight />
              </Btn>
            </div>
            <div className="playerActions">
              {example && !previewing && (
                <Btn
                  title="先看效果"
                  disabled={!!active()}
                  onClick={() =>
                    preview(example, example.original === 2 ? 1 : 2)
                  }
                >
                  <Play />
                  <span>先看效果</span>
                </Btn>
              )}
              <Btn
                title="引用当前片段"
                onClick={() => {
                  addRef(
                    cut(seq[idx], idx, s.version, !!previewing && idx === 3),
                  );
                  put({ overlay: false });
                }}
              >
                <AtSign />
              </Btn>
            </div>
          </div>
        </div>
        <div className="inspector">
          {previewing && t ? (
            <>
              <small>片内试看 · 保留原片</small>
              {[s.clip, 2, 1]
                .filter((v, i, a) => a.indexOf(v) === i)
                .map((i) => (
                  <button
                    className={"option " + (tail === i ? "on" : "")}
                    key={i}
                    onClick={() => preview(t, i)}
                  >
                    <img src={MEDIA[i]} />
                    <span>
                      {shots[i]}
                      <small>{i === s.clip ? "原镜头" : span(i)}</small>
                    </span>
                  </button>
                ))}
              {tail === 2 && (
                <small className="warn">采用后将重播前一段的 4 秒画面。</small>
              )}
              <div className="row">
                <button
                  onClick={() => {
                    put({ preview: null });
                    jumpTo(12, false);
                  }}
                >
                  放弃试看
                </button>
                <button
                  className="solid"
                  disabled={tail === s.clip}
                  onClick={() => apply(t, tail)}
                >
                  采用镜头
                </button>
              </div>
            </>
          ) : s.mode === 2 ? (
            <>
              <small>片段属性</small>
              <h3>{shots[seq[idx]]}</h3>
              <p>作品位置　{span(idx)}</p>
              <p>素材位置　{span(seq[idx])}</p>
              <p>时长　4 秒</p>
              <p>画幅　16 ∶ 9</p>
            </>
          ) : (
            <>
              <small>同步文稿</small>
              {notes.map((line, i) => (
                <button
                  className={"sentence " + (idx === i ? "on" : "")}
                  key={i}
                  onClick={() => go(i * 4)}
                >
                  <small>{stamp(i * 4)}</small>
                  {line}
                </button>
              ))}
            </>
          )}
        </div>
      </div>
      <div className="timeline">
        <div className="row">
          <small>时间线</small>
          <Btn
            title={
              s.log.at(-1)?.reason === "撤销上一处修改"
                ? "重做上一次换镜"
                : "撤销上一次换镜"
            }
            onClick={undo}
            disabled={!s.log.length || !!previewing}
          >
            <Undo2 />
          </Btn>
          <i />
          <small>
            {previewing ? "试看中 · 未采用" : "第 " + s.version + " 版"}　·　16
            秒
          </small>
        </div>
        <div className="track">
          <div className="ruler">
            {notes.map((v, i) => (
              <small key={i}>{stamp(i * 4)}</small>
            ))}
          </div>
          <div className="clips">
            {seq.map((v, i) => (
              <Btn
                title={shots[v] + " · " + span(i)}
                key={i}
                cls={idx === i ? "selected" : ""}
                onClick={() => go(i * 4)}
              >
                <img src={MEDIA["early" + v]} />
                <img src={MEDIA["late" + v]} />
              </Btn>
            ))}
          </div>
          <div className="subs">
            {notes.map((v, i) => (
              <button key={i} onClick={() => go(i * 4)}>
                {v}
              </button>
            ))}
          </div>
          <div className="needle" style={{ left: (time / 16) * 100 + "%" }} />
          <input
            aria-label="播放位置"
            type="range"
            min="0"
            max="15.95"
            value={time}
            step=".05"
            onChange={(e) => go(+e.target.value, playing)}
          />
        </div>
      </div>
    </div>
  );
}
function Trace() {
  const candidates = s.turns.filter((t) => t.groups.length);
  const t = candidates.find((v) => v.id === s.trace) || candidates.at(-1);
  return (
    <div className="trace">
      <h2>制作轨迹</h2>
      {t && (
        <>
          <select
            aria-label="查看其他轮次"
            value={t.id}
            onChange={(e) => put({ trace: e.target.value })}
          >
            {candidates.map((v, i) => (
              <option key={v.id} value={v.id}>
                第 {s.turns.indexOf(v) + 1} 轮 · {names[v.k]} · 第 {v.version}{" "}
                版
              </option>
            ))}
          </select>
          <section>
            <small>理解</small>
            <button
              className="jumpSource"
              onClick={() => locate(t.id)}
              title="返回原消息"
            >
              {t.query}
              <ChevronRight />
            </button>
          </section>
          <section>
            <small>检索</small>
            {t.groups.map((g) => (
              <div key={g.id}>
                <b>{g.title}</b>
                {g.rows.map((i) => (
                  <button key={i} onClick={() => inspect(evidence(t, i))}>
                    <span>
                      {evidence(t, i).title} · {span(i)}
                    </span>
                    <i />
                    {g.done.includes(i) ? "已查看" : "未完成"}
                    <ChevronRight />
                  </button>
                ))}
              </div>
            ))}
          </section>
          <section>
            <small>剪辑与合成</small>
            <p>
              {t.adopted
                ? "采用到第 " + t.adopted + " 版"
                : t.state === "done"
                  ? "本轮未修改作品"
                  : t.state === "stopped"
                    ? "本轮已停止"
                    : t.state === "paused"
                      ? "已暂停"
                      : "进行中"}
            </p>
          </section>
          <section>
            <small>核验与导出</small>
            <p>本轮未导出</p>
          </section>
        </>
      )}
      <h3>作品版本</h3>
      {[...s.log].reverse().map((v) => (
        <p key={v.version}>
          第 {v.version} 版　{v.reason} · {shots[v.clip]}
        </p>
      ))}
      <p>第 3 版　初始示例</p>
    </div>
  );
}
function App() {
  useSyncExternalStore(listen, () => s);
  useEffect(() => {
    const esc = (e) => {
      if (
        e.key === "Escape" &&
        !e.defaultPrevented &&
        s.overlay &&
        !s.help &&
        !s.inspecting
      )
        put({ overlay: false });
    };
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, []);
  const live = active();
  return (
    <div
      className={
        "studio " +
        (s.dark ? "dark " : "") +
        (s.focus ? "focus " : "") +
        (s.overlay ? "overlay" : "")
      }
      style={{ "--column": s.width + "px" }}
    >
      <Header />
      <main>
        <section className="chat pane">
          <div className="bar">
            <b>封箱机工作流程</b>

            <small className="version6">第 {s.version} 版</small>
            <i />
            {s.turns.length > 1 && (
              <Menu cls="turnMenu" title="查找对话" trigger={<Search />}>
                <Directory />
              </Menu>
            )}
            <Btn
              title={s.focus ? "返回双栏" : "展开对话"}
              cls="expand"
              onClick={() => put({ focus: !s.focus })}
            >
              {s.focus ? <Minimize2 /> : <Maximize2 />}
            </Btn>
            <Btn
              title="查看工作区"
              cls="mobile"
              onClick={() => put({ overlay: true })}
            >
              <PanelRight />
            </Btn>
          </div>
          <Feed />
          <Composer />
        </section>
        <section className="rightPane pane">
          <div className="bar">
            <Btn
              title="返回对话"
              cls="mobile"
              onClick={() => put({ overlay: false })}
            >
              <ChevronLeft />
            </Btn>
            <small>第 {s.version} 版</small>
            <i />
            <div className="tabs">
              {["剪辑", "轨迹"].map((v, i) => (
                <button
                  key={v}
                  className={s.side === v ? "on" : ""}
                  aria-pressed={s.side === v}
                  onClick={() => put({ side: v, trace: null })}
                >
                  {i ? <History /> : <Clapperboard />}
                  {v}
                </button>
              ))}
            </div>
            <i />
            <small>16 ∶ 9</small>
          </div>
          <Edit />
          {s.side === "轨迹" && <Trace />}
        </section>
      </main>
      <div role="status" className="toast">
        {s.notice}
      </div>
      {s.help && <Help />}
      {s.inspecting && (
        <ObjectView
          item={s.inspecting}
          media={raw}
          close={() => put({ inspecting: null })}
        />
      )}
    </div>
  );
}
createRoot(document.getElementById("root")).render(<App />);
