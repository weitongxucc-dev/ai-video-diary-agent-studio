"use client";

import { useRef, useState, type RefObject } from "react";
import { Search, Undo2 } from "lucide-react";
import type { AssistantConversationTurn } from "@/lib/types/assistant";
import { Button } from "../ui/button";
import { IconButton } from "../ui/icon-button";
import { InputGroup, InputGroupInput } from "../ui/input-group";
import { Popover, PopoverTrigger, PopoverTitle, PopoverContent } from "../ui/popover";
import { hasPrivateExecutionText } from "../AssistantTurnExecutionRecord";

export function FindTurn({
  turns,
  history,
  pause,
}: {
  turns: AssistantConversationTurn[];
  history: RefObject<HTMLDivElement | null>;
  pause: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [origin, setOrigin] = useState<number | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const matches = turns.flatMap((turn) => {
    const match = [
      turn.user_message,
      turn.assistant_text,
      ...(turn.selected_references ?? []).map((item) => item.label),
    ].find((text) => text && !hasPrivateExecutionText(text) && text.toLowerCase().includes(query.toLowerCase()));
    if (!match) return [];
    const start = Math.max(0, match.toLowerCase().indexOf(query.toLowerCase()) - 12);
    return [{ id: turn.id, label: match.slice(start, start + 80) }];
  });
  function go(id: string) {
    const node = history.current;
    const target = Array.from(node?.querySelectorAll<HTMLElement>("[data-turn-id]") ?? []).find(
      (el) => el.dataset.turnId === id,
    );
    if (!node || !target) return;
    pause();
    setOrigin(origin ?? node.scrollTop);
    setOpen(false);
    node.scrollTop += target.getBoundingClientRect().top - node.getBoundingClientRect().top;
  }
  if (!turns.length) return null;
  return (
    <>
      {origin !== null && (
        <IconButton
          type="button"
          label="返回查找前的位置"
          onClick={() => {
            if (history.current) history.current.scrollTop = origin;
            setOrigin(null);
          }}
        >
          <Undo2 size={16} />
        </IconButton>
      )}
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger
          render={<Button type="button" size="icon" variant="ghost" />}
          aria-label="查找当前对话"
          title="查找当前对话"
        >
          <Search size={16} />
        </PopoverTrigger>
        <PopoverContent side="bottom" align="end" className="chat-menu chat-find">
          <PopoverTitle className="assistant-visually-hidden">查找当前对话</PopoverTitle>
          <InputGroup className="chat-search">
            <Search size={16} />
            <InputGroupInput
              aria-label="查找消息或引用"
              placeholder="查找消息或引用"
              value={query}
              onChange={(event) => {
                setQuery(event.target.value);
                setActive(0);
              }}
              onKeyDown={(event) => {
                if (event.nativeEvent.isComposing || event.keyCode === 229 || !matches.length) return;
                if (event.key === "Enter" && matches[active]) {
                  event.preventDefault();
                  go(matches[active].id);
                }
                if (event.key === "ArrowDown" || event.key === "ArrowUp") {
                  event.preventDefault();
                  const next = (active + (event.key === "ArrowDown" ? 1 : -1) + matches.length) % matches.length;
                  setActive(next);
                  list.current?.children[next]?.scrollIntoView?.({ block: "nearest" });
                }
              }}
            />
          </InputGroup>
          <div ref={list}>
            {matches.map((match, index) => (
              <Button
                key={match.id}
                variant="ghost"
                type="button"
                aria-current={active === index}
                onClick={() => go(match.id)}
              >
                {match.label}
              </Button>
            ))}
          </div>
          {!matches.length && <p role="status">没有找到匹配的消息</p>}
        </PopoverContent>
      </Popover>
    </>
  );
}
