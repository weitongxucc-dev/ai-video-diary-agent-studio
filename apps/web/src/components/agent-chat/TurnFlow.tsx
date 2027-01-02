"use client";

import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { History } from "lucide-react";
import { Button } from "../ui/button";
import { IconButton } from "../ui/icon-button";
import { Sheet } from "../ui/overlay";
import { ChainOfThought, ChainOfThoughtContent, ChainOfThoughtHeader } from "../ui/chain-of-thought";
import { TurnToolActivity, type TurnReadingState, type turnBlocks } from "../AssistantTurnExecutionRecord";
import type { AssistantConversationTurn } from "@/lib/types/assistant";

type Blocks = ReturnType<typeof turnBlocks>;
type Props = {
  turn: AssistantConversationTurn;
  blocks: Blocks;
  reading?: TurnReadingState;
  render: (block: Blocks[number]) => ReactNode;
};

export function selectingWithin(root: HTMLElement) {
  const selection = window.getSelection();
  return (
    !!selection &&
    !selection.isCollapsed &&
    selection.rangeCount > 0 &&
    selection.getRangeAt(0).intersectsNode(root)
  );
}

export function TurnFlow({ turn, blocks, reading, render }: Props) {
  const key = turn.id + ":work";
  const group = useRef<HTMLDivElement>(null);
  const answer = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(true);
  const once = useRef(false);
  const index = blocks.findIndex((b) => b.kind === "text" && b.final && b.text.trim());
  const before = index < 0 ? blocks : blocks.slice(0, index);
  const foldable =
    index > 0 &&
    before.every(
      (b) => b.kind === "text" || (b.kind === "tools" && b.tools.every((t) => t.state === "succeeded")),
    );
  const count = before.reduce((n, b) => n + (b.kind === "tools" ? b.tools.length : 0), 0);
  useLayoutEffect(() => {
    if (!foldable || once.current) return;
    once.current = true;
    const root = group.current;
    const keep =
      root?.contains(document.activeElement) ||
      (root && selectingWithin(root)) ||
      root?.querySelector("details[open]") ||
      reading?.get(key, false);
    setOpen(Boolean(keep));
  }, [foldable, key, reading]);
  return (
    <>
      <div className="chat-process" ref={group}>
        {foldable && (
          <Button
            variant="ghost"
            type="button"
            aria-expanded={open}
            onClick={() => {
              reading?.save(key, !open);
              setOpen(!open);
            }}
          >
            {open ? "收起过程" : count ? `已完成 ${count} 项步骤` : "查看过程"}
          </Button>
        )}
        <div className="chat-flow" hidden={foldable && !open}>
          {before.map(render)}
        </div>
        {foldable && open && (
          <Button
            variant="ghost"
            type="button"
            onClick={() => answer.current?.scrollIntoView({ block: "nearest" })}
          >
            查看回答
          </Button>
        )}
      </div>
      {index >= 0 && (
        <div className="chat-flow" ref={answer}>
          {blocks.slice(index).map(render)}
        </div>
      )}
    </>
  );
}

export function TurnTrail({
  turn,
  blocks,
  onOpenTurnTrace,
}: {
  turn: AssistantConversationTurn;
  blocks: Blocks;
  onOpenTurnTrace?: (turn: AssistantConversationTurn) => void;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const tools = blocks.flatMap((b) => (b.kind === "tools" ? b.tools : []));
  if (!tools.length) return null;
  return (
    <>
      <IconButton
        className="chat-trail"
        ref={trigger}
        type="button"
        label="查看本轮轨迹"
        onClick={() => (onOpenTurnTrace ? onOpenTurnTrace(turn) : setOpen(true))}
      >
        <History size={16} />
      </IconButton>
      {open && (
        <Sheet title="本轮轨迹" open onClose={() => setOpen(false)} anchor={trigger}>
          <p>{turn.user_message}</p>
          <ChainOfThought defaultOpen>
            <ChainOfThoughtHeader>本轮 {tools.length} 项操作</ChainOfThoughtHeader>
            <ChainOfThoughtContent>
              <li>
                <TurnToolActivity turn={turn} tools={tools} expanded />
              </li>
            </ChainOfThoughtContent>
          </ChainOfThought>
        </Sheet>
      )}
    </>
  );
}
