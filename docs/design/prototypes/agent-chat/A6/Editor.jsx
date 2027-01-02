import React, { useLayoutEffect, useRef, useState } from "react";
import { Schema } from "prosemirror-model";
import { EditorState, TextSelection } from "prosemirror-state";
import { EditorView } from "prosemirror-view";
import { history, undo, redo, closeHistory } from "prosemirror-history";
import { keymap } from "prosemirror-keymap";
import { baseKeymap } from "prosemirror-commands";
import {
  Search,
  ArrowLeft,
  Film,
  Layers,
  FileText,
  Image,
  BookOpen,
  User,
  Mic,
  SwatchBook,
  History,
} from "lucide-react";
import { cut, skill, documentRef, picture } from "./references";
import { shots, span, notes } from "./scenarios";
const schema = new Schema({
  nodes: {
    doc: { content: "inline*", whitespace: "pre" },
    text: { group: "inline" },
    ref: {
      group: "inline",
      inline: true,
      atom: true,
      selectable: true,
      attrs: { item: {} },
      leafText: (n) => n.attrs.item.title,
      toDOM(n) {
        const item = n.attrs.item;
        return [
          "button",
          {
            type: "button",
            class: "atom",
            contenteditable: "false",
            title: describe(item),
            "aria-label": "查看引用 " + describe(item),
          },
          item.title,
        ];
      },
    },
  },
});
const describe = (a) =>
  [a.title, a.time, a.version && "第 " + a.version + " 版"]
    .filter(Boolean)
    .join(" · ");
const skills = [
  ["比对镜头", "对比画面与节奏"],
  ["双语字幕核对", "逐句核对中英文字幕"],
  ["口播精剪与企业混剪", "匹配口播和企业实拍"],
  ["零拍摄知识成片", "从手册梳理分镜"],
  ["文稿、真人旁白与双语配音", "按文稿安排旁白与声轨"],
].map(([title, detail]) => ({ ...skill(title), detail, category: "技能" }));
const doc = (id, title, category, text) => ({
  id,
  kind: "document",
  title,
  category,
  text,
});
const fixed = [
  ...shots.map((_, i) => ({ ...cut(i), category: "镜头" })),
  { ...documentRef, category: "文案" },
  { ...picture, category: "图片" },
  doc(
    "manual",
    "操作手册 · 第 2 页",
    "知识",
    "纸箱通过机头后，沿出箱导轨送至下一站。",
  ),
  doc(
    "speaker",
    "林晓 · 讲解员",
    "人物",
    "人物资料 · 仅作选角参考，未授权出镜。",
  ),
  doc(
    "voice",
    "林晓 · 中文旁白",
    "声音",
    "声音档案 · 中文，平稳。未提供试听与合成授权。",
  ),
  doc("brand", "品牌片尾规范", "品牌", "收尾保留产品全景，字幕避开品牌标识。"),
  doc("past", "设备演示 · 初版", "历史作品", notes.join("\n")),
];
const icons = {
  镜头: Film,
  文案: FileText,
  技能: Layers,
  图片: Image,
  知识: BookOpen,
  人物: User,
  声音: Mic,
  品牌: SwatchBook,
  历史作品: History,
};
function options(kind, filter, current) {
  const list =
    kind === "/"
      ? skills
      : [...(current ? [{ ...current, category: "当前片段" }] : []), ...fixed];
  return list.filter((r) =>
    [describe(r), r.category, r.detail]
      .join(" ")
      .toLowerCase()
      .includes(filter.trim().toLowerCase()),
  );
}
function Choices({ list, index, choose }) {
  return (
    <div id="choices" role="listbox" aria-label="匹配结果" className="results6">
      {!list.length && <p role="status">没有匹配项</p>}
      {list.map((a, i) => {
        const Icon = icons[a.category] || Film;
        return (
          <button
            type="button"
            key={a.id}
            role="option"
            tabIndex={-1}
            id={"option" + i}
            aria-selected={i === index}
            onMouseDown={(e) => e.preventDefault()}
            onClick={() => choose(a)}
          >
            <Icon />
            <span>
              {a.title}
              {a.detail && <small>{a.detail}</small>}
            </span>
            <i />
            <small>{a.time || a.category}</small>
          </button>
        );
      })}
    </div>
  );
}
function navigate(e, list, index, set, choose) {
  if (e.isComposing || e.keyCode === 229) return false;
  if (!["ArrowDown", "ArrowUp", "Enter"].includes(e.key)) return false;
  e.preventDefault();
  if (e.key === "Enter") {
    if (list[index] && !e.repeat) choose(list[index]);
  } else if (list.length) {
    const i =
      (index + (e.key === "ArrowDown" ? 1 : -1) + list.length) % list.length;
    set(i);
    document.getElementById("option" + i)?.scrollIntoView({ block: "nearest" });
  }
  return true;
}
export function Library({ kind, back, select, current }) {
  const [text, set] = useState(""),
    [index, mark] = useState(0),
    ref = useRef();
  const list = options(kind, text, current);
  useLayoutEffect(() => {
    ref.current.focus();
  }, []);
  return (
    <div className="library6">
      <div className="row">
        <button aria-label="返回" onClick={back}>
          <ArrowLeft />
        </button>
        <input
          ref={ref}
          role="combobox"
          aria-controls="choices"
          aria-expanded="true"
          aria-activedescendant={list[index] ? "option" + index : undefined}
          aria-label="搜索"
          placeholder={kind === "/" ? "搜索技能" : "搜索素材与资料"}
          value={text}
          onChange={(e) => {
            mark(0);
            set(e.target.value);
          }}
          onKeyDown={(e) => navigate(e, list, index, mark, select)}
        />
        <Search />
      </div>
      <Choices {...{ list, index, choose: select }} />
    </div>
  );
}
export function Body({ content, text, open }) {
  return content?.length
    ? content.map((a, i) =>
        a.type === "ref" ? (
          <button
            key={i}
            className="atom"
            title={describe(a.attrs.item)}
            onClick={() => open(a.attrs.item)}
          >
            {a.attrs.item.title}
          </button>
        ) : (
          a.text
        ),
      )
    : text;
}
export function Editor(props) {
  const host = useRef(),
    [picker, show] = useState(null),
    [index, mark] = useState(0),
    latest = useRef();
  const list = picker ? options(picker.kind, picker.term, props.current) : [];
  latest.current = { ...props, picker, index, list };
  function setPicker(value) {
    show(value);
    mark(0);
  }
  useLayoutEffect(() => {
    let composing = false,
      ended = -1000,
      trigger = null;
    const initial = (content) =>
      EditorState.create({
        schema,
        doc: schema.nodeFromJSON({ type: "doc", content }),
        plugins: [
          history(),
          keymap({ "Mod-z": undo, "Shift-Mod-z": redo, "Mod-y": redo }),
          keymap(baseKeymap),
        ],
      });
    const dismiss = () => {
      trigger = null;
      setPicker(null);
    };
    function update(view) {
      const { selection, doc } = view.state;
      if (trigger == null) return;
      if (!selection.empty || selection.from <= trigger) return dismiss();
      const token = doc.textBetween(trigger, selection.from, "", "\uFFFC"),
        kind = token[0];
      if (!["@", "/"].includes(kind) || /[\s@/\uFFFC]/u.test(token.slice(1)))
        return dismiss();
      setPicker({ kind, term: token.slice(1) });
    }
    const view = new EditorView(host.current, {
      state: initial(props.content),
      attributes: {
        role: "textbox",
        "aria-label": "输入对话内容",
        "aria-multiline": "true",
        spellcheck: "false",
      },
      dispatchTransaction(tr) {
        const state = view.state.apply(tr);
        view.updateState(state);
        if (tr.docChanged) {
          const doc = state.doc;
          latest.current.changed({
            draft: doc.textBetween(
              0,
              doc.content.size,
              "",
              (n) => n.attrs.item.title,
            ),
            content: doc.toJSON().content || [],
          });
        }
        if (!composing) update(view);
      },
      handleTextInput(view, from, to, text) {
        if (!composing && (text === "@" || text === "/")) {
          const before = view.state.doc.textBetween(0, from, "", " ");
          const prev = before.slice(-1);
          const allowed =
            !before ||
            /\s/u.test(prev) ||
            /[\p{Script=Han}，。；：、（「“]/u.test(prev);
          if (allowed) {
            trigger = from;
            view.dispatch(
              view.state.tr.insertText(text, from, to).scrollIntoView(),
            );
            return true;
          }
        }
        return false;
      },
      handlePaste(v, e) {
        dismiss();
        if (e.clipboardData.files.length) {
          latest.current.files([...e.clipboardData.files]);
          return true;
        }
        const text = e.clipboardData.getData("text/plain");
        if (text) v.dispatch(v.state.tr.insertText(text).scrollIntoView());
        return true;
      },
      handleClickOn(v, pos, node) {
        if (node.type === schema.nodes.ref) {
          latest.current.open(node.attrs.item);
          return true;
        }
        return false;
      },
      handleDOMEvents: {
        compositionstart() {
          composing = true;
          return false;
        },
        compositionend() {
          composing = false;
          ended = performance.now();
          queueMicrotask(() => {
            if (!view.isDestroyed) update(view);
          });
          return false;
        },
        blur() {
          dismiss();
          return false;
        },
        beforeinput(v, e) {
          if (
            !composing &&
            !e.isComposing &&
            e.inputType === "insertText" &&
            e.data?.includes("\n")
          ) {
            e.preventDefault();
            dismiss();
            v.dispatch(v.state.tr.insertText(e.data).scrollIntoView());
            return true;
          }
          if (!composing && e.inputType === "insertParagraph") {
            e.preventDefault();
            if (performance.now() - ended > 60 && !latest.current.picker)
              latest.current.send();
            return true;
          }
          return false;
        },
      },
      handleKeyDown(v, e) {
        if (composing || e.isComposing || e.keyCode === 229) return false;
        if (e.key === "Enter" && performance.now() - ended < 60) return true;
        const { picker, list, index } = latest.current;
        if (picker) {
          if (e.key === "Escape") {
            dismiss();
            return true;
          }
          if (navigate(e, list, index, mark, (a) => choose(a, true)))
            return true;
          if (["ArrowLeft", "ArrowRight", "Home", "End", "Tab"].includes(e.key))
            dismiss();
        }
        if (e.key === "Enter") {
          const node = v.state.selection.node;
          if (node?.type === schema.nodes.ref)
            latest.current.open(node.attrs.item);
          else if (e.shiftKey)
            v.dispatch(v.state.tr.insertText("\n").scrollIntoView());
          else if (!e.repeat) latest.current.send();
          return true;
        }
        return false;
      },
    });
    function choose(item, typed = false) {
      const { selection, doc } = view.state,
        from = typed ? trigger : selection.from;
      if (from == null || composing) return;
      const inline =
        typed &&
        item.kind !== "skill" &&
        (doc.textBetween(0, from, "", "·").trim() ||
          doc.textBetween(selection.to, doc.content.size, "", "·").trim());
      dismiss();
      if (inline) {
        let tr = closeHistory(view.state.tr).replaceWith(
          from,
          selection.to,
          schema.nodes.ref.create({ item }),
        );
        view.dispatch(
          tr
            .setSelection(TextSelection.create(tr.doc, from + 1))
            .scrollIntoView(),
        );
      } else {
        if (typed)
          view.dispatch(closeHistory(view.state.tr).delete(from, selection.to));
        latest.current.add(item);
      }
      view.focus();
    }
    const api = {
      load: (content) => {
        dismiss();
        view.updateState(initial(content));
        view.focus();
      },
      focus: () => view.focus(),
      choose,
      reset() {
        dismiss();
        view.updateState(initial([]));
      },
      insert(text) {
        view.dispatch(view.state.tr.insertText(text).scrollIntoView());
        view.focus();
      },
      append(text) {
        dismiss();
        const at = view.state.doc.content.size;
        const content = (at ? "\n" : "") + text;
        let tr = closeHistory(view.state.tr).insertText(content, at, at);
        view.dispatch(
          tr
            .setSelection(TextSelection.create(tr.doc, at + content.length))
            .scrollIntoView(),
        );
        view.focus();
      },
      get composing() {
        return composing || view.composing;
      },
    };
    props.input.current = api;
    props.ready(api);
    return () => {
      props.input.current = null;
      view.destroy();
    };
  }, []);
  useLayoutEffect(() => {
    const el = host.current.firstChild;
    el.setAttribute("aria-haspopup", "listbox");
    el.setAttribute("aria-expanded", String(!!picker));
    if (picker && list[index]) {
      el.setAttribute("aria-controls", "choices");
      el.setAttribute("aria-activedescendant", "option" + index);
    } else {
      el.removeAttribute("aria-controls");
      el.removeAttribute("aria-activedescendant");
    }
  }, [picker, index, list.length]);
  return (
    <>
      {picker && (
        <div className="chooser popup">
          <Choices
            {...{ list, index }}
            choose={(a) => props.input.current.choose(a, true)}
          />
        </div>
      )}
      <div
        ref={host}
        className={"editor6" + (!props.content.length ? " blank" : "")}
        data-hint={props.hint}
      />
    </>
  );
}
