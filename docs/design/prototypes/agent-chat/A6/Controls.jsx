import { Library } from "./Editor";
import { useEffect, useRef, useState, useLayoutEffect, useId } from "react";
import { Popover } from "@base-ui/react/popover";
import { ModeRail } from "./ModeRail";
import {
  Film,
  ChevronDown,
  ArrowUp,
  ArrowLeft,
  ChevronRight,
  Square,
  Check,
  Paperclip,
  Layers,
  Plus,
  SlidersHorizontal,
  Mic,
  Search,
  RefreshCw,
  X,
  LayoutGrid,
  AudioLines,
  Info,
  RotateCcw,
  ChevronsDownUp,
} from "lucide-react";

// Isolated review fixtures. No provider configuration is read or persisted.
const grades = ["极低", "低", "中", "高", "很高", "最高"];
const catalogue = [
  ["GPT-6.3 Astra", "GPT-6.3", "OpenAI", grades, "高", 38],
  ["GPT-6.2 Astra", "GPT-6.2", "OpenAI", grades.slice(1, 5), "中", 51],
  ["GPT-6.2 Sol", "6.2 Sol", "OpenAI", [], "", null],
  ["GPT-6.1 Terra", "6.1 Terra", "OpenAI", null, "", null],
  ["Claude Sonnet", "Sonnet", "Anthropic", ["低", "中", "高"], "中", 26],
  ["Claude Opus", "Opus", "Anthropic", grades.slice(1), "高", 28],
  ["Gemini Pro", "Gemini", "Google", ["低", "高"], "低", 15],
  ["DeepSeek V4 Pro", "V4 Pro", "DeepSeek", ["关闭", "开启"], "开启", 92],
].map(([name, short, brand, levels, initial, usage], id) => ({
  name,
  short,
  brand,
  levels,
  initial,
  usage,
  id,
}));
const groups = ["全部", "OpenAI", "Anthropic", "Google", "DeepSeek"];
const initials = ["", "O", "A", "G", "D"];
export const initialChoice = {
  modelId: 0,
  efforts: {},
  ratio: "跟随原片",
  language: "跟随原声",
  sorted: false,
};
function selected(s) {
  const m = catalogue[s.modelId];
  const old = s.efforts[m.id];
  const effort = m.levels?.includes(old) ? old : m.initial;
  const used =
    m.usage == null ? null : s.sorted ? Math.floor(m.usage * 0.55) : m.usage;
  return { ...m, effort, used };
}
export function snapshot(s) {
  const m = selected(s);
  return [m.name, m.effort, s.ratio, s.language].filter(Boolean).join(" · ");
}
function Panel({
  label,
  kind,
  button,
  children,
  align = "end",
  cls = "",
  disabled = false,
  title = label,
  onShow,
}) {
  const [open, set] = useState(false),
    trigger = useRef();
  const close = () => set(false);
  useEffect(() => {
    if (disabled) set(false);
  }, [disabled]);
  return (
    <Popover.Root
      open={open}
      onOpenChange={(v) => {
        if (v) onShow?.();
        set(v);
      }}
    >
      <Popover.Trigger
        className={"tool " + kind + "Trigger " + cls}
        aria-label={label}
        title={title}
        disabled={disabled}
        ref={trigger}
      >
        {button}
      </Popover.Trigger>
      {open && (
        <Popover.Portal container={trigger.current.closest(".studio")}>
          <Popover.Positioner
            className="anchor4"
            side="top"
            sideOffset={() => {
              const el = trigger.current;
              if (!el) return 8;
              const r = el.getBoundingClientRect(),
                box = (
                  el.closest(".composer").querySelector(".pending") ||
                  el.closest(".entry")
                ).getBoundingClientRect();
              return 8 + Math.min(r.top - box.top, Math.max(0, r.top - 186));
            }}
            align={align}
            collisionPadding={12}
            collisionAvoidance={{
              side: "none",
              align: "shift",
              fallbackAxisSide: "none",
            }}
          >
            <Popover.Popup
              aria-label={label}
              className={"card4 " + kind + "Card"}
              finalFocus={trigger}
            >
              {children(close)}
            </Popover.Popup>
          </Popover.Positioner>
        </Popover.Portal>
      )}
    </Popover.Root>
  );
}
function Effort({ m, change }) {
  const { levels, effort } = m;
  if (!levels)
    return (
      <div className="effort4 quiet">
        <Info />
        尚未取得模型能力，暂时无法调节
      </div>
    );
  if (!levels.length) return null;
  if (levels[0] === "关闭" && levels[1] === "开启")
    return (
      <div className="effort4">
        思考
        <i />
        <button
          className="binary"
          role="switch"
          aria-label="思考"
          aria-checked={effort === "开启"}
          onClick={() => change(effort === "开启" ? "关闭" : "开启")}
        >
          <span />
        </button>
      </div>
    );
  const index = levels.indexOf(effort),
    [tip, setTip] = useState(null);
  const last = levels.length - 1;
  const offset = (i) => "calc(7px + (100% - 14px) * " + i / last + ")";
  return (
    <div className="effort4">
      <span>思考强度</span>
      <strong>{effort}</strong>
      <div className="level4" style={{ "--at": offset(index) }}>
        <div className="bar4" />
        {levels.map((l, i) => (
          <span
            key={l}
            style={{ left: offset(i) }}
            className={i <= index ? "dot4 filled" : "dot4"}
          />
        ))}
        <input
          aria-label="思考强度"
          type="range"
          min="0"
          max={last}
          step="1"
          value={index}
          aria-valuetext={effort}
          onChange={(e) => change(levels[+e.target.value])}
          onPointerMove={(e) => {
            const b = e.currentTarget.getBoundingClientRect();
            setTip(
              Math.min(
                last,
                Math.max(
                  0,
                  Math.round(
                    ((e.clientX - b.left - 7) / (b.width - 14)) * last,
                  ),
                ),
              ),
            );
          }}
          onPointerLeave={() => setTip(null)}
          onFocus={() => setTip(index)}
          onBlur={() => setTip(null)}
          onKeyUp={(e) => setTip(+e.target.value)}
        />
        {tip != null && <em style={{ left: offset(tip) }}>{levels[tip]}</em>}
      </div>
      <button
        className="reset4"
        title={"恢复模型默认强度 · " + m.initial}
        aria-label="恢复模型默认强度"
        onClick={() => change(m.initial)}
      >
        <RotateCcw />
      </button>
    </div>
  );
}
function Models({ s, m, put, fixture }) {
  const [term, search] = useState(""),
    [brand, filter] = useState(0),
    [cursor, highlight] = useState(m.id),
    [sync, syncTo] = useState(fixture === "fail" ? "fail" : "ready");
  const list = useRef(),
    input = useRef(),
    uuid = useId();
  const few = fixture === "small",
    models = few
      ? [catalogue[0], catalogue[1], catalogue[Math.max(2, m.id)]]
      : catalogue;
  const rows = models.filter(
    (x) =>
      (!brand || x.brand === groups[brand]) &&
      [x.name, x.brand, x.id === 0 ? "工作区默认" : ""]
        .join(" ")
        .toLowerCase()
        .includes(term.toLowerCase().trim()),
  );
  const focus = rows.find((x) => x.id === cursor) ?? rows[0];
  const refresh = () => syncTo("loading");
  useEffect(() => {
    if (sync === "loading") {
      const t = setTimeout(() => syncTo("ready"), 400);
      return () => clearTimeout(t);
    }
  }, [sync]);
  useLayoutEffect(() => {
    if (sync === "ready")
      list.current?.querySelector(".hot")?.scrollIntoView({ block: "nearest" });
  }, [focus?.id, sync, brand, term]);
  function choose(x) {
    if (!x || sync !== "ready") return;
    put({ modelId: x.id });
    highlight(x.id);
  }
  function move(e) {
    if (
      e.nativeEvent.isComposing ||
      e.keyCode === 229 ||
      sync !== "ready" ||
      !rows.length
    )
      return;
    const i = rows.indexOf(focus);
    if (e.key === "Enter") {
      e.preventDefault();
      choose(focus);
      return;
    }
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
    if (e.target === input.current && ["Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const n =
      e.key === "Home"
        ? 0
        : e.key === "End"
          ? rows.length - 1
          : (i + (e.key === "ArrowDown" ? 1 : -1) + rows.length) % rows.length;
    highlight(rows[n].id);
  }
  const act = focus && sync === "ready" ? uuid + "-" + focus.id : undefined;
  return (
    <>
      {!few && (
        <div className="search4">
          <Search />
          <input
            role="combobox"
            aria-label="搜索模型"
            autoComplete="off"
            spellCheck={false}
            ref={input}
            aria-expanded="true"
            aria-controls={uuid}
            aria-activedescendant={act}
            placeholder="搜索模型"
            value={term}
            onKeyDown={move}
            onChange={(e) => {
              search(e.target.value);
              filter(0);
              highlight(-1);
            }}
          />
          {!term && <small>示例</small>}
          {term && (
            <button
              aria-label="清空搜索"
              onClick={() => {
                search("");
                highlight(m.id);
                input.current.focus();
              }}
            >
              <X />
            </button>
          )}
          <button
            title="刷新示例目录"
            aria-label="刷新示例目录"
            disabled={sync === "loading"}
            onClick={refresh}
          >
            <RefreshCw className={sync === "loading" ? "turn4" : ""} />
          </button>
        </div>
      )}
      <div className={"body4" + (few ? " few4" : "")}>
        {!few && (
          <div className="providers4" role="group" aria-label="按供应商筛选">
            {groups.map((name, i) => (
              <button
                key={name}
                title={name}
                aria-label={name}
                aria-pressed={i === brand}
                onClick={() => {
                  search("");
                  filter(i);
                  highlight(m.id);
                  input.current.focus();
                }}
              >
                {i === 0 ? (
                  <LayoutGrid />
                ) : (
                  <span className={"mark4 m" + i}>{initials[i]}</span>
                )}
              </button>
            ))}
          </div>
        )}
        {sync !== "ready" || !rows.length ? (
          <div role="status" className="empty4" id={uuid}>
            {sync === "fail" ? (
              <>
                示例目录读取失败<button onClick={refresh}>重新读取</button>
              </>
            ) : sync === "loading" ? (
              "正在刷新示例目录…"
            ) : (
              <>
                没有匹配的模型
                <button
                  onClick={() => {
                    search("");
                    filter(0);
                    input.current.focus();
                  }}
                >
                  查看全部
                </button>
              </>
            )}
          </div>
        ) : (
          <div
            role="listbox"
            id={uuid}
            ref={list}
            tabIndex={0}
            aria-label="可选示例模型"
            className="modelRows"
            aria-activedescendant={act}
            onKeyDown={move}
          >
            {rows.map((x) => (
              <button
                tabIndex={-1}
                role="option"
                id={uuid + "-" + x.id}
                aria-selected={x.id === m.id}
                key={x.id}
                title={x.brand + " · " + x.name}
                className={focus === x ? "hot" : ""}
                onClick={() => choose(x)}
              >
                <span>{x.name}</span>
                {x.id === 0 && <small>工作区默认</small>}
                <i />
                {m.id === x.id && <Check />}
              </button>
            ))}
          </div>
        )}
      </div>
      {sync === "ready" && rows.some((x) => x.id === m.id) ? (
        <Effort
          key={m.id}
          m={m}
          change={(v) => put({ efforts: { ...s.efforts, [m.id]: v } })}
        />
      ) : (
        <div className="effort4 quiet">当前仍用 {m.name}</div>
      )}
    </>
  );
}
function Capacity({ m, s, put, live }) {
  return (
    <div className="detail4">
      <strong>对话容量</strong>
      <small>示例估算 · {m.name}</small>
      {m.used == null ? (
        <p>暂时无法获取剩余容量。</p>
      ) : (
        <>
          <div className="meter4">
            <div style={{ width: m.used + "%" }} />
          </div>
          <div className="usage4">
            <span>已用 {m.used}%</span>
            <span>剩余约 {100 - m.used}%</span>
          </div>
          <p>
            {s.sorted
              ? "已演示整理，原对话与引用仍保留。"
              : live
                ? "当前任务结束后可以整理。"
                : "只整理供模型阅读的上下文，保留对话原文和引用。"}
          </p>
          <button
            className="wide4"
            disabled={!!live || s.sorted}
            onClick={() => put({ sorted: true })}
          >
            <ChevronsDownUp />
            {s.sorted ? "已整理示例" : "演示整理上下文"}
          </button>
        </>
      )}
    </div>
  );
}
function Voice({ put, input, close, s }) {
  const [state, set] = useState("idle");
  const example = "结尾保留原声，先给我看两个版本。";
  const cancel = () => {
    close();
    input.current.focus();
  };
  function insert() {
    input.current.insert(example);
    close();
    requestAnimationFrame(() => input.current?.focus());
  }
  return (
    <div className="detail4">
      <strong>语音转文字</strong>
      <p>离线演示不使用麦克风。示例文字可编辑，需手动发送。</p>
      {state === "idle" ? (
        <button className="wide4" onClick={() => set("record")}>
          <Mic />
          模拟语音输入
        </button>
      ) : state === "record" ? (
        <>
          <div className="record4" role="status">
            <AudioLines />
            模拟录音中
          </div>
          <button className="wide4" onClick={() => set("text")}>
            结束并查看示例文字
          </button>
        </>
      ) : (
        <>
          <p className="quote4">{example}</p>
          <button className="wide4" onClick={insert}>
            插入草稿
          </button>
        </>
      )}
      <button className="wide4 quiet" onClick={cancel}>
        取消
      </button>
    </div>
  );
}
function Params({ put, s }) {
  return (
    <div className="detail4">
      <strong>剪辑参数</strong>
      <small>仅随下一条草稿记录</small>
      {Object.entries({
        ratio: ["画幅", "跟随原片", "16:9", "9:16", "1:1"],
        language: ["字幕", "跟随原声", "中文", "英文", "中英双语"],
      }).map(([key, [name, ...values]]) => (
        <div className="param4" key={key}>
          <span>{name}</span>
          <div role="group" aria-label={name}>
            {values.map((x) => (
              <button
                aria-pressed={x === s[key]}
                key={x}
                onClick={() => put({ [key]: x })}
              >
                {x}
              </button>
            ))}
          </div>
        </div>
      ))}
      <button
        className="wide4 quiet"
        onClick={() =>
          put({ ratio: initialChoice.ratio, language: initialChoice.language })
        }
      >
        恢复默认
      </button>
    </div>
  );
}
const modes = ["快捷", "Auto", "专业"];
function ModePicker({ value, change, close }) {
  const timer = useRef();
  useEffect(() => () => clearTimeout(timer.current), []);
  return (
    <div
      className="modeInner"
      onKeyDown={(e) => {
        clearTimeout(timer.current);
        if (e.key === "Enter") {
          e.preventDefault();
          close();
        }
      }}
    >
      <ModeRail
        value={value}
        choose={(n, commit) => {
          clearTimeout(timer.current);
          if (n !== value) change(n);
          if (commit) timer.current = setTimeout(close, 175);
        }}
      />
      <small>{["按文稿剪辑", "当前使用文稿", "查看片段属性"][value]}</small>
    </div>
  );
}
export function Toolbar({
  s,
  put,
  input,
  live,
  valid,
  send,
  stop,
  addFile,
  current,
}) {
  const m = selected(s);
  const [page, setPage] = useState("");
  const vprops = { s, put, input };
  const usage =
    m.used == null ? "暂时未知" : "预计剩余 " + (100 - m.used) + "%";
  const modelName = m.name + (m.effort ? " · " + m.effort : "");
  const liveLabel = live ? "本轮已固定，结束后可切换" : "点击选择示例模型";
  const changed =
    s.ratio !== initialChoice.ratio || s.language !== initialChoice.language;
  return (
    <div
      className={
        "toolbar" + (live ? " live4" : "") + (live && valid ? " extra4" : "")
      }
    >
      <Panel
        label="添加引用"
        kind="add"
        button={<Plus />}
        cls={changed ? "adjusted" : ""}
        align="start"
        onShow={() => setPage("")}
      >
        {(close) =>
          page === "@" || page === "/" ? (
            <Library
              kind={page}
              current={current}
              back={() => setPage("")}
              select={(item) => {
                close();
                requestAnimationFrame(() => input.current?.choose(item));
              }}
            />
          ) : page === "params" ? (
            <>
              <button className="back4" onClick={() => setPage("")}>
                <ArrowLeft />
                返回
              </button>
              <Params {...vprops} />
            </>
          ) : (
            <div className="addList">
              <button
                onClick={() => {
                  close();
                  addFile();
                }}
              >
                <Paperclip />
                添加附件
              </button>
              <button
                onClick={() => {
                  setPage("@");
                }}
              >
                <Film />
                引用素材
                <i />
                <kbd aria-hidden="true">@</kbd>
              </button>
              <button
                onClick={() => {
                  setPage("/");
                }}
              >
                <Layers />
                选择技能
                <i />
                <kbd aria-hidden="true">/</kbd>
              </button>
              <hr />
              <button onClick={() => setPage("params")}>
                <SlidersHorizontal />
                剪辑设置
                <i />
                <ChevronRight />
              </button>
            </div>
          )
        }
      </Panel>
      <Panel
        kind="mode"
        label={"制作模式 · " + modes[s.mode]}
        button={
          <>
            {modes[s.mode]}
            <ChevronDown />
          </>
        }
        align="start"
      >
        {(close) => (
          <ModePicker
            value={s.mode}
            change={(mode) => put({ mode })}
            close={close}
          />
        )}
      </Panel>
      <i />
      <Panel
        label={"对话容量 · " + usage}
        kind="usage"
        title={"示例容量 · " + usage}
        button={
          <svg viewBox="0 0 16 16" fill="none" aria-hidden="true">
            <circle
              cx="8"
              cy="8"
              r="6"
              stroke="var(--line)"
              strokeDasharray={m.used == null ? "3 2" : undefined}
            />
            {m.used != null && (
              <circle
                cx="8"
                cy="8"
                r="6"
                pathLength="100"
                stroke={m.used > 85 ? "var(--warn)" : "currentColor"}
                strokeLinecap="round"
                strokeDasharray={m.used + " 100"}
                transform="rotate(-90 8 8)"
              />
            )}
          </svg>
        }
      >
        {() => <Capacity {...vprops} live={live} m={m} />}
      </Panel>
      <Panel
        kind="model"
        label={"选择模型 · " + modelName}
        title={modelName + " · " + liveLabel}
        disabled={!!live}
        button={
          <>
            <span className="full4">{m.name}</span>
            <span className="abbr4">{m.short}</span>
            <span className="tiny4">
              {
                [
                  "GPT-6.3",
                  "GPT-6.2",
                  "GPT Sol",
                  "Terra",
                  "Sonnet",
                  "Opus",
                  "Gemini",
                  "DS V4",
                ][m.id]
              }
            </span>
            {m.effort && (
              <span className={m.effort.length > 1 ? "grade4 long4" : "grade4"}>
                {m.effort}
              </span>
            )}
          </>
        }
      >
        {() => <Models s={s} m={m} put={put} fixture={s.fixture} />}
      </Panel>
      <Panel kind="voice" label="语音输入" button={<Mic />}>
        {(close) => <Voice {...vprops} close={close} />}
      </Panel>
      {live && (
        <button
          className="tool halt"
          aria-label="停止本轮回答"
          title="停止本轮回答"
          disabled={live.state === "stopping"}
          onClick={stop}
        >
          <Square fill="currentColor" />
        </button>
      )}
      {(!live || valid) && (
        <button
          className="tool send"
          aria-label={live ? "排队发送" : "发送本地消息"}
          title={live ? "排队发送" : "发送本地消息"}
          onClick={send}
          disabled={!valid}
        >
          <ArrowUp />
        </button>
      )}
    </div>
  );
}
