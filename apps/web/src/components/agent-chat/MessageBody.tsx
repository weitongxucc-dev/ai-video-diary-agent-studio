import { locateAssistantReference } from "@/lib/assistant-reference";
import type { AssistantTurnContent } from "@/lib/types/assistant";
import { Button } from "../ui/button";

export function MessageBody({
  content,
  text,
  readOnly = false,
}: {
  content: AssistantTurnContent;
  text: string;
  readOnly?: boolean;
}) {
  const refs = content.selected_references ?? [];
  const parts = content.content_parts ?? [];
  const inline = new Set(parts.flatMap((p) => (p.type === "reference" ? [p.ref_index] : [])));
  const render = (index: number, key: string) => {
    const item = refs[index];
    if (!item)
      return (
        <span className="chat-object" key={key}>
          引用不可用
        </span>
      );
    if (
      readOnly ||
      item.kind === "skill" ||
      item.kind === "catalog_resource" ||
      item.kind === "turn_pdf" ||
      item.kind === "turn_video"
    )
      return (
        <span className="chat-object" key={key}>
          {item.label}
        </span>
      );
    return (
      <Button
        key={key}
        className="chat-object"
        variant="ghost"
        type="button"
        onClick={() => locateAssistantReference(item)}
      >
        {item.label}
      </Button>
    );
  };
  return (
    <>
      {refs.some((_, i) => !inline.has(i)) && (
        <span className="chat-attached">{refs.map((_, i) => !inline.has(i) && render(i, "top" + i))}</span>
      )}
      {parts.length
        ? parts.map((part, i) => (part.type === "text" ? part.text : render(part.ref_index, "body" + i)))
        : text}
    </>
  );
}
