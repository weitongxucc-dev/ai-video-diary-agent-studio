import { act, fireEvent, render, screen } from "@testing-library/react";
import { useRef, useState } from "react";
import { expect, it, vi } from "vitest";
import type { EditorView } from "prosemirror-view";
import { undo, redo } from "prosemirror-history";
import { ComposerEditor, insertObject } from "./ComposerEditor";
import type { SelectedAssistantReference } from "@/lib/assistant-reference";
import { serializeDocument } from "./content";
import { ModeRail } from "./ModeRail";

const first = { kind: "material", label: "远景", selection: { scope: "asset", asset_id: "a" } } as const;
const second = { kind: "material", label: "近景", selection: { scope: "asset", asset_id: "b" } } as const;
const noop = () => {};
it("undo and redo keep both atomic words, multiline paste and active references together", () => {
  let editor: EditorView;
  const onKey = vi.fn(),
    onReference = vi.fn();
  function Harness() {
    const ref = useRef<EditorView | null>(null);
    const [value, setValue] = useState("把");
    const [items, setItems] = useState<SelectedAssistantReference[]>([first, second]);
    return (
      <ComposerEditor
        view={ref}
        scope="draft-editor"
        label="草稿"
        value={value}
        disabled={false}
        help="help"
        placeholder="输入"
        selection={{ items, select: setItems, remove: noop, version: 1 }}
        pending={false}
        onFocusNode={(node) => {
          if (node) editor = ref.current!;
        }}
        onInput={setValue}
        onDocument={noop}
        onReference={onReference}
        onKey={onKey}
        onCompose={noop}
        onWarning={noop}
      />
    );
  }
  render(<Harness />);
  const node = screen.getByRole("textbox");
  fireEvent.compositionStart(node);
  fireEvent.keyDown(node, { key: "Enter", keyCode: 229, isComposing: true });
  fireEvent.compositionEnd(node);
  expect(onKey).not.toHaveBeenCalled();
  act(() => insertObject(editor, first));
  fireEvent.paste(node, { clipboardData: { getData: () => "换成\r\n" } });
  act(() => insertObject(editor, second));
  expect(node.textContent).toBe("把远景换成\n近景");
  expect(serializeDocument(editor!.state.doc, [first, second]).content_parts).toEqual([
    { type: "text", text: "把" },
    { type: "reference", ref_index: 0 },
    { type: "text", text: "换成\n" },
    { type: "reference", ref_index: 1 },
  ]);
  act(() => {
    undo(editor.state, editor.dispatch);
  });
  expect(node.textContent).toBe("把远景换成\n");
  act(() => {
    redo(editor.state, editor.dispatch);
  });
  expect(node.textContent).toBe("把远景换成\n近景");
  act(() => editor.dispatch(editor.state.tr.insertText(" test@")));
  expect(onReference).not.toHaveBeenCalled();
  act(() => editor.dispatch(editor.state.tr.insertText(" @")));
  expect(onReference).toHaveBeenCalledOnce();
});

it("keeps the controlled mode independent from pointer previews and cancellation", () => {
  const change = vi.fn();
  render(<ModeRail value="auto" change={change} settings />);
  const slider = screen.getByRole("slider");
  vi.spyOn(slider, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 240, 50));
  slider.setPointerCapture = vi.fn();
  fireEvent.pointerDown(slider, { button: 0, pointerId: 7, clientX: 120 });
  fireEvent.pointerMove(slider, { pointerId: 7, clientX: 250 });
  fireEvent.pointerCancel(slider, { pointerId: 7 });
  expect(change).not.toHaveBeenCalled();
  fireEvent.pointerDown(slider, { button: 0, pointerId: 8, clientX: 120 });
  fireEvent.pointerUp(slider, { pointerId: 8, clientX: 250 });
  expect(change).toHaveBeenCalledWith("pro");
  fireEvent.change(slider, { target: { value: "0" } });
  expect(change).toHaveBeenLastCalledWith("simple");
});

it("restores positions only after the same authorized references return", () => {
  const ref = { current: null } as { current: EditorView | null };
  const failed = vi.fn();
  const key = "test-restore";
  const props = {
    view: ref,
    scope: key,
    label: "草稿",
    disabled: false,
    help: "help",
    placeholder: "输入",
    onInput: noop,
    onFocusNode: noop,
    onDocument: noop,
    onReference: noop,
    onKey: noop,
    onCompose: noop,
    onWarning: noop,
    onUnresolved: failed,
  };
  const selection = { items: [first], select: noop, remove: noop, version: 1 };
  const initial = render(<ComposerEditor {...props} value="把" selection={selection} pending={false} />);
  act(() => insertObject(ref.current!, first));
  initial.unmount();
  const view = render(<ComposerEditor {...props} value="把远景" selection={null} pending />);
  view.rerender(<ComposerEditor {...props} value="把远景" selection={selection} pending={false} />);
  expect(ref.current!.state.doc.lastChild!.isAtom).toBe(true);
  expect(ref.current!.state.doc.lastChild!.type.name).toBe("reference");
  expect(failed).toHaveBeenLastCalledWith(false);
  view.unmount();
  render(<ComposerEditor {...props} value="把远景" selection={null} pending={false} />);
  expect(failed).toHaveBeenLastCalledWith(true);
  expect(ref.current!.state.doc.textContent).toBe("把远景");
  sessionStorage.removeItem(key);
});
