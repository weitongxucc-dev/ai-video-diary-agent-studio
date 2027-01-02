"use client";

import { useLayoutEffect, useRef, type RefObject } from "react";
import { EditorState, TextSelection } from "prosemirror-state";
import { EditorView } from "prosemirror-view";
import { history, undo, redo, closeHistory } from "prosemirror-history";
import { baseKeymap } from "prosemirror-commands";
import { keymap } from "prosemirror-keymap";
import { locateAssistantReference, type SelectedAssistantReference as Reference } from "@/lib/assistant-reference";
import { createDocument, identity, restoredParts, schema, serializeDocument } from "./content";
import type { useAssistantSelection } from "../AssistantConversationProvider";

type Draft = ReturnType<typeof serializeDocument>;
type Props = {
  view: RefObject<EditorView | null>;
  scope: string;
  value: string;
  disabled: boolean;
  label: string;
  help: string;
  placeholder: string;
  controls?: string;
  active?: string;
  selection: ReturnType<typeof useAssistantSelection>;
  pending: boolean;
  onInput: (value: string) => void;
  onFocusNode: (node: HTMLElement | null) => void;
  onDocument: (draft: Draft) => void;
  onReference: () => void;
  onKey: (event: KeyboardEvent) => void;
  onCompose: (value: boolean) => void;
  onWarning: (message: string) => void;
  onUnresolved?: (value: boolean) => void;
};

export function insertObject(view: EditorView, item: Reference) {
  const { state } = view;
  // The document contains inline nodes directly, so position zero is a valid
  // insertion point. Consume only the trigger, never the selected draft text.
  const { from } = state.selection;
  const start = from > 0 && state.doc.textBetween(from - 1, from) === "@" ? from - 1 : from;
  const reference = schema.node("reference", { item });
  const tr = closeHistory(state.tr).setMeta("picked", true);
  tr.replaceWith(start, from, reference);
  tr.setSelection(TextSelection.create(tr.doc, start + reference.nodeSize));
  view.dispatch(tr);
  view.focus();
}

function initialState(props: Props) {
  const refs = props.selection?.items ?? [];
  let parts = null;
  let unresolved = false;
  if (props.value) {
    try {
      const stored = JSON.parse(sessionStorage.getItem(props.scope) ?? "[]");
      if (Array.isArray(stored)) parts = restoredParts(props.value, stored, refs);
      unresolved = !parts;
    } catch {
      unresolved = true;
      props.onWarning("暂时无法恢复引用位置，请核对草稿。");
    }
  }
  props.onUnresolved?.(unresolved && !props.pending);
  const doc = createDocument(parts ?? [{ type: "text", text: props.value }], refs);
  return EditorState.create({
    doc,
    selection: TextSelection.atEnd(doc),
    plugins: [
      history(),
      keymap({ "Mod-z": undo, "Shift-Mod-z": redo, "Mod-y": redo }),
      keymap({ Backspace: baseKeymap.Backspace, Delete: baseKeymap.Delete, "Mod-a": baseKeymap["Mod-a"] }),
    ],
  });
}

function attributes(props: Props) {
  return {
    role: "textbox",
    "aria-label": props.label,
    "aria-multiline": "true",
    "aria-describedby": props.help,
    "aria-disabled": String(props.disabled),
    "data-placeholder": props.placeholder,
    ...(props.controls ? { "aria-controls": props.controls, "aria-activedescendant": props.active ?? "" } : {}),
  };
}

export function ComposerEditor(props: Props) {
  const host = useRef<HTMLDivElement>(null);
  const latest = useRef(props);
  latest.current = props;
  const { view, scope } = props;
  const recovering = useRef(props.pending);
  function locate(item: Reference) {
    if (
      item.kind !== "skill" &&
      item.kind !== "catalog_resource" &&
      item.kind !== "turn_pdf" &&
      item.kind !== "turn_video" &&
      latest.current.selection?.items.some((value) => identity(value) === identity(item))
    )
      locateAssistantReference(item);
  }
  useLayoutEffect(() => {
    const editor = new EditorView(host.current, {
      state: initialState(latest.current),
      attributes: attributes(latest.current),
      editable: () => !latest.current.disabled,
      handleDOMEvents: {
        compositionstart: () => {
          latest.current.onCompose(true);
          return false;
        },
        compositionend: () => {
          latest.current.onCompose(false);
          return false;
        },
      },
      handleKeyDown(current, event) {
        if (current.composing || event.isComposing || event.keyCode === 229) return false;
        if (
          event.target instanceof HTMLElement &&
          event.target.classList.contains("chat-object") &&
          (event.key === "Enter" || event.key === " ")
        ) {
          const node = current.state.doc.nodeAt(current.posAtDOM(event.target, 0));
          if (node?.type === schema.nodes.reference) locate(node.attrs.item);
          return true;
        }
        latest.current.onKey(event);
        if (event.defaultPrevented) return true;
        if (event.key !== "Enter") return false;
        current.dispatch(current.state.tr.insertText("\n"));
        return true;
      },
      handlePaste(current, event) {
        const text = event.clipboardData?.getData("text/plain");
        if (text) current.dispatch(current.state.tr.insertText(text.replaceAll("\r\n", "\n")));
        return true;
      },
      handleClickOn(_view, _pos, node) {
        if (node.type !== schema.nodes.reference) return false;
        locate(node.attrs.item);
        return true;
      },
      dispatchTransaction(tr) {
        const current = latest.current;
        const refs = current.selection?.items ?? [];
        const before = editor.state.doc;
        editor.updateState(editor.state.apply(tr));
        if (!tr.docChanged) return;
        recovering.current = false;
        const after = editor.state.doc;
        const draft = serializeDocument(after, refs);
        const previous = serializeDocument(before, refs);
        const removed = previous.positions.filter((pos) => !draft.positions.some((next) => next.key === pos.key));
        const next = refs.filter((item) => !removed.some((pos) => pos.key === identity(item)));
        after.forEach((node) => {
          if (node.isText) return;
          const item: Reference = node.attrs.item;
          if (
            !next.some((ref) => identity(ref) === identity(item)) &&
            !previous.positions.some((p) => p.key === identity(item))
          )
            next.push(item);
        });
        if (!tr.getMeta("picked") && (removed.length || next.length !== refs.length))
          current.selection?.select(next);
        try {
          if (draft.positions.length) sessionStorage.setItem(scope, JSON.stringify(draft.positions));
          else sessionStorage.removeItem(scope);
        } catch {
          current.onWarning("引用位置暂时无法保存在本机，请勿刷新页面。");
        }
        current.onDocument(serializeDocument(after, next));
        if (!draft.message) current.onUnresolved?.(false);
        current.onInput(draft.message);
        const caret = editor.state.selection.from;
        if (
          !editor.composing &&
          caret &&
          after.textBetween(caret - 1, caret) === "@" &&
          !/[A-Za-z0-9._%+-]/.test(after.textBetween(Math.max(0, caret - 2), caret - 1))
        )
          current.onReference();
      },
    });
    view.current = editor;
    latest.current.onFocusNode(editor.dom);
    latest.current.onDocument(serializeDocument(editor.state.doc, latest.current.selection?.items ?? []));
    return () => {
      editor.destroy();
      view.current = null;
      latest.current.onFocusNode(null);
    };
  }, [view, scope]);

  useLayoutEffect(() => {
    const editor = view.current;
    if (!editor) return;
    editor.setProps({ attributes: attributes(props), editable: () => !props.disabled });
    const text = serializeDocument(editor.state.doc, props.selection?.items ?? []).message;
    if (text !== props.value || (recovering.current && !props.pending)) {
      recovering.current = props.pending;
      editor.updateState(initialState(props));
      props.onDocument(serializeDocument(editor.state.doc, props.selection?.items ?? []));
    }
  }, [props, view]);
  return <div className="chat-editor" ref={host} />;
}
