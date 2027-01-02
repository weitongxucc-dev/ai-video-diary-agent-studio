import { Schema, type Node } from "prosemirror-model";
import { assistantReferenceKey, type SelectedAssistantReference as Reference } from "@/lib/assistant-reference";
import type { AssistantContentPart as Part } from "@/lib/types/assistant";
import { compactObjectName } from "@/lib/object-display-name";

export const schema = new Schema({
  nodes: {
    doc: { content: "inline*", whitespace: "pre" },
    text: { group: "inline" },
    reference: {
      group: "inline",
      inline: true,
      atom: true,
      attrs: { item: {} },
      toDOM: (node) => [
        "span",
        {
          class: "chat-object",
          contenteditable: "false",
          title: node.attrs.item.label,
          role: "button",
          tabindex: "0",
        },
        compactObjectName(node.attrs.item.label),
      ],
      leafText: (node) => node.attrs.item.label,
    },
  },
});

export function identity(item: Reference) {
  return JSON.stringify([
    assistantReferenceKey(item),
    "version" in item ? item.version : null,
    item.kind === "material"
      ? [
          item.selection.expected_updated_at,
          item.selection.expected_segment_updated_at,
          item.source_window?.preserve_audio,
        ]
      : null,
    "start_ms" in item ? [item.start_ms, item.end_ms] : null,
  ]);
}

export function createDocument(parts: readonly Part[], refs: Reference[]) {
  return schema.node(
    "doc",
    null,
    parts.flatMap((part) =>
      part.type === "text"
        ? part.text
          ? [schema.text(part.text)]
          : []
        : [schema.node("reference", { item: refs[part.ref_index] })],
    ),
  );
}

type Position = { offset: number; key: string };
export function serializeDocument(doc: Node, refs: Reference[]) {
  const positions: Position[] = [];
  const content_parts: Part[] = [];
  let message = "";
  let invalid = false;
  const keys = refs.map(identity);
  doc.forEach((node) => {
    if (node.isText) {
      content_parts.push({ type: "text", text: node.text! });
      message += node.text;
    } else {
      const item = node.attrs.item as Reference;
      const key = identity(item);
      const index = keys.indexOf(key);
      if (index < 0) invalid = true;
      positions.push({ offset: message.length, key });
      content_parts.push({ type: "reference", ref_index: index });
      message += item.label;
    }
  });
  return { message, positions, content_parts, selected_references: refs, invalid };
}

// The server owns plain text and authorized objects. Session storage holds only
// positions and identities, never a second copy of message text or attachments.
export function restoredParts(text: string, positions: Position[], refs: Reference[]): Part[] | null {
  const parts: Part[] = [];
  let cursor = 0;
  for (const position of positions) {
    const index = refs.findIndex((item) => identity(item) === position?.key);
    if (
      index < 0 ||
      !Number.isSafeInteger(position.offset) ||
      position.offset < cursor ||
      !text.startsWith(refs[index].label, position.offset)
    )
      return null;
    if (position.offset > cursor) parts.push({ type: "text", text: text.slice(cursor, position.offset) });
    parts.push({ type: "reference", ref_index: index });
    cursor = position.offset + refs[index].label.length;
  }
  if (cursor < text.length) parts.push({ type: "text", text: text.slice(cursor) });
  return parts;
}

export function referenceCapacity(width: number, count: number) {
  const chip = width < 330 && count > 1 ? 108 : 120;
  return Math.max(1, Math.floor((width - (count * (chip + 6) + 24 <= width ? 24 : 48)) / (chip + 6)));
}
