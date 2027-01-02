"use client";
import { useRef, useState } from "react";
import { ChevronDown, X } from "lucide-react";
import { Collapsible } from "@base-ui/react/collapsible";
import { MessageBody } from "./MessageBody";
import { Button } from "../ui/button";
import type { useAssistantConversation } from "../useAssistantConversation";
import type { AssistantInputReceipt } from "@/lib/types/assistant";

type QueuedInputAction = "promote" | "withdraw";

export function AssistantQueue({
  items,
  activeTurnId,
  stoppedTurnIds,
  changeInput,
  focusComposer,
}: {
  items: AssistantInputReceipt[];
  activeTurnId?: string;
  stoppedTurnIds: Set<string>;
  changeInput: ReturnType<typeof useAssistantConversation>["changeQueuedInput"];
  focusComposer: () => void;
}) {
  const [expandedInput, setExpandedInput] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const [unconfirmed, setUnconfirmed] = useState<{ id: string; action: QueuedInputAction } | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const unresolved = unconfirmed && items.some((item) => item.input_id === unconfirmed.id) ? unconfirmed : null;
  const allStopped = items.every((item) => stoppedTurnIds.has(item.target_turn_id));

  async function actOnInput(id: string, action: QueuedInputAction, control: HTMLElement, readOnly = false) {
    if (working) return;
    setWorking(true);
    setNotice(null);
    try {
      const receipt = await changeInput(id, readOnly ? "read" : action);
      if (!receipt) throw new Error("消息状态暂不可读");
      setUnconfirmed(null);
      const stillWaiting =
        receipt.status === "accepted" && (action === "withdraw" || receipt.delivery_mode !== "steer");
      if (stillWaiting) setNotice("这条消息仍在等待。可以重新查看它的可用操作。");
      if (document.activeElement === control) {
        if (receipt.status !== "accepted" && items.length === 1) focusComposer();
        else if (readOnly || !stillWaiting) trigger.current?.focus();
      }
    } catch {
      setUnconfirmed({ id, action });
    } finally {
      setWorking(false);
    }
  }

  return (
    <Collapsible.Root defaultOpen className="assistant-queue-strip">
      <Collapsible.Trigger
        ref={trigger}
        render={<Button variant="ghost" type="button" className="assistant-queue-trigger" />}
      >
        <ChevronDown size={13} className="assistant-queue-chevron" aria-hidden="true" />
        <span>
          {allStopped ? "未发送" : "已排队"}
          {items.length > 1 ? ` · ${items.length}` : ""}
        </span>
      </Collapsible.Trigger>
      <Collapsible.Panel className="assistant-queue-panel">
        <ol aria-label="待发消息" className="assistant-queue-list">
          {items.map((item, index) => {
            const expanded = expandedInput === item.input_id;
            const stopped = stoppedTurnIds.has(item.target_turn_id);
            const canPromote =
              item.target_turn_id === activeTurnId && item.mode === "follow_up" && !item.delivery_mode;
            return (
              <li key={item.input_id}>
                <Button
                  variant="ghost"
                  type="button"
                  className="assistant-queue-withdraw"
                  aria-label={`撤回第 ${index + 1} 条消息`}
                  aria-disabled={working || unresolved?.id === item.input_id}
                  title="撤回这条消息"
                  onClick={(event) => {
                    if (unresolved?.id !== item.input_id)
                      void actOnInput(item.input_id, "withdraw", event.currentTarget);
                  }}
                >
                  <X size={14} aria-hidden="true" />
                </Button>
                <button
                  className="assistant-queue-text"
                  type="button"
                  data-expanded={expanded || undefined}
                  aria-expanded={expanded}
                  title={expanded ? "收起这条消息" : "展开这条消息"}
                  onClick={() => setExpandedInput(expanded ? null : item.input_id)}
                >
                  <MessageBody content={item} text={item.message} readOnly />
                </button>
                {canPromote ? (
                  <Button
                    variant="ghost"
                    type="button"
                    className="assistant-queue-promote"
                    aria-disabled={working || unresolved?.id === item.input_id}
                    onClick={(event) => {
                      if (unresolved?.id !== item.input_id)
                        void actOnInput(item.input_id, "promote", event.currentTarget);
                    }}
                  >
                    立即发送
                  </Button>
                ) : !stopped && item.target_turn_id === activeTurnId ? (
                  <span className="assistant-queue-waiting" role="status">
                    等待接收
                  </span>
                ) : null}
              </li>
            );
          })}
        </ol>
      </Collapsible.Panel>
      {unresolved ? (
        <div className="assistant-queue-error">
          <span role="alert">暂时无法确认这条消息的状态。</span>
          <Button
            variant="ghost"
            type="button"
            aria-disabled={working}
            onClick={(event) => void actOnInput(unresolved.id, unresolved.action, event.currentTarget, true)}
          >
            查看消息状态
          </Button>
        </div>
      ) : notice ? (
        <p className="assistant-queue-error" role="status">
          {notice}
        </p>
      ) : null}
    </Collapsible.Root>
  );
}
