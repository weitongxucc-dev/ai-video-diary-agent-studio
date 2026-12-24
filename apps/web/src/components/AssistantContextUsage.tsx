"use client";

import { useEffect, useRef, useState, type CSSProperties } from "react";
import { X } from "lucide-react";
import {
  getContextCapacity, getContextCompaction, getLatestContextCompaction, startContextCompaction,
  type ContextCapacity, type ContextCompaction,
} from "../lib/api/assistant-context";
import { CreationPlanApiError } from "../lib/api/creation-transport";
import type { AssistantConversation, TaskLlmConnectionBinding } from "../lib/types/assistant";
import { Popover, PopoverClose, PopoverContent, PopoverTitle, PopoverTrigger } from "./ui/popover";
import "./AssistantContextUsage.css";

type Props = {
  conversation: AssistantConversation | null;
  binding?: TaskLlmConnectionBinding;
  bindingUnavailable?: boolean;
  busy: boolean;
  capacityStyle: "ring" | "ring-number";
  lowCapacityReminder: boolean;
  onBusyChange: (busy: boolean) => void;
  onShowUsage?: () => void;
  refreshKey?: string | number;
};

function Ring({ used }: { used: number | null }) {
  return <span aria-hidden="true" className="assistant-context-ring" data-known={used !== null}
    style={used === null ? undefined : { "--assistant-context-used": `${used}%` } as CSSProperties}/>;
}

export function AssistantContextUsage({ conversation, ...props }: Props) {
  return conversation ? <ContextUsage key={conversation.id} conversationId={conversation.id} {...props}/> : null;
}

function ContextUsage({ conversationId, binding, bindingUnavailable = false, busy, capacityStyle, lowCapacityReminder,
  onBusyChange, onShowUsage, refreshKey }: Omit<Props, "conversation"> & { conversationId: string }) {
  const bindingKey = binding ? JSON.stringify(binding) : "";
  const [capacity, setCapacity] = useState<{ key: string; value: ContextCapacity }>();
  const [savedReceipt, setSavedReceipt] = useState<ContextCompaction | null>(null);
  const [open, setOpen] = useState(false);
  const [reload, setReload] = useState(0);
  const [readFailed, setReadFailed] = useState(false);
  const [action, setAction] = useState<ContextCompaction & { unconfirmedSubmission?: boolean }>();
  const [notice, setNotice] = useState("");
  const inFlight = useRef(false);
  const capacityRead = useRef<AbortController>(null);
  const mounted = useRef(false);
  const current = !bindingUnavailable && capacity?.key === bindingKey ? capacity.value : null;
  const modelUnavailable = bindingUnavailable || current?.binding_unavailable === true;
  const receipt = action ?? savedReceipt;
  const compacting = receipt?.status === "running";
  const checking = receipt?.status === "unknown" || compacting;
  const canStart = Boolean(binding && !modelUnavailable && current?.can_compact && !compacting
    && !action?.unconfirmedSubmission);

  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    onBusyChange(compacting);
    return () => onBusyChange(false);
  }, [compacting, onBusyChange]);
  useEffect(() => {
    const controller = new AbortController();
    capacityRead.current = controller;
    const selection = bindingKey ? JSON.parse(bindingKey) as TaskLlmConnectionBinding : undefined;
    const read = bindingUnavailable
      ? getLatestContextCompaction(conversationId, controller.signal).then(compaction => ({ compaction, capacity: undefined }))
      : getContextCapacity(conversationId, selection, controller.signal).then(value => ({
        compaction: value.compaction, capacity: { key: bindingKey, value },
      }));
    read.then(snapshot => {
      if (controller.signal.aborted) return;
      setReadFailed(false);
      setCapacity(snapshot.capacity);
      setSavedReceipt(snapshot.compaction);
      setAction(previous => previous && (inFlight.current || (previous.unconfirmedSubmission
        && previous.request_id !== snapshot.compaction?.request_id)) ? previous : undefined);
    }, () => {
      if (controller.signal.aborted) return;
      setReadFailed(true);
      setCapacity(undefined);
    });
    return () => controller.abort();
  }, [conversationId, bindingKey, bindingUnavailable, refreshKey, busy, reload]);

  async function compact() {
    if (!binding || !canStart || inFlight.current || busy || current?.busy) return;
    inFlight.current = true;
    const requestId = crypto.randomUUID();
    setNotice("");
    setAction({ request_id: requestId, status: "running" });
    onBusyChange(true);
    try {
      const result = await startContextCompaction(conversationId, requestId, binding);
      if (!mounted.current) return;
      if (result.status === "completed") {
        capacityRead.current?.abort();
        setCapacity(undefined);
      }
      setAction(result);
    } catch (error) {
      if (!mounted.current) return;
      if (error instanceof CreationPlanApiError
          && (error.submissionEffect === "not_submitted" || [403, 404, 409, 422].includes(error.status))) {
        capacityRead.current?.abort();
        setCapacity(undefined);
        setAction(undefined);
        setNotice("这次没有开始压缩。请重新查看对话容量。");
      } else {
        setAction({ request_id: requestId, status: "unknown", unconfirmedSubmission: true });
      }
    } finally {
      inFlight.current = false;
      if (mounted.current) setReload(count => count + 1);
    }
  }

  async function recheck() {
    if (!receipt || inFlight.current) return;
    inFlight.current = true;
    setNotice("");
    try {
      const result = await getContextCompaction(conversationId, receipt.request_id);
      if (!mounted.current) return;
      if (result.status === "completed") {
        capacityRead.current?.abort();
        setCapacity(undefined);
      }
      setAction(result);
    } catch (error) {
      if (!mounted.current) return;
      if (error instanceof CreationPlanApiError && error.status === 404) {
        setAction(undefined);
        setSavedReceipt(previous => previous?.request_id === receipt.request_id ? null : previous);
        setNotice("找不到这次压缩。请重新查看对话容量。");
      } else {
        setNotice("暂时无法查看这次压缩的结果，可以再查一次。");
      }
    } finally {
      inFlight.current = false;
      if (mounted.current) setReload(count => count + 1);
    }
  }

  const used = current?.usage ? Math.max(0, Math.min(100, current.usage.percent)) : null;
  const remaining = used === null ? null : Math.round(100 - used);
  const waitingForReply = remaining === null && !current?.can_compact && receipt?.status === "completed";
  const low = lowCapacityReminder && remaining !== null && remaining <= 10;
  const label = modelUnavailable ? "上下文容量 · 待核对型号"
    : remaining === null ? "上下文容量 · 余量未知" : `上下文容量 · 约剩 ${remaining}%`;
  const blocked = busy || current?.busy || compacting;
  const status = notice || (compacting ? "正在压缩上下文…" : receipt?.status === "unknown"
    ? canStart ? "上次压缩结果仍可查看。" : "暂时无法确认压缩结果，请查看这次操作。"
    : receipt?.status === "failed" ? receipt.message ?? "这次没有压缩成功。"
      : blocked ? "正在处理当前要求，稍后可再压缩。"
        : modelUnavailable ? "请先核对当前选择的型号。"
          : waitingForReply ? "原对话仍可查看，可以继续发送。"
            : current?.can_compact === false ? "这段对话目前无法压缩。"
              : `${low ? "剩余空间较少。" : ""}压缩会整理较早的对话，原对话仍可查看。`);

  return <Popover open={open} onOpenChange={next => {
    setOpen(next);
    if (next) setReload(count => count + 1);
  }}>
    <PopoverTrigger className="assistant-context-trigger" aria-label={label} title={label} data-low={low}>
      <Ring used={used}/>
      {(capacityStyle === "ring-number" || low) && remaining !== null ? <span>{remaining}%</span> : null}
    </PopoverTrigger>
    <PopoverContent align="end" className="assistant-context-popover" data-low={low}>
      <div className="assistant-context-heading">
        <PopoverTitle>上下文容量</PopoverTitle>
        <PopoverClose className="assistant-context-close" aria-label="关闭"><X size={15}/></PopoverClose>
      </div>
      <div className="assistant-context-reading">
        <Ring used={used}/>
        <div><strong>{remaining === null ? waitingForReply ? "已压缩" : "余量未知" : `约剩 ${remaining}%`}</strong>
          <small>{modelUnavailable ? "当前型号待核对" : remaining === null
            ? waitingForReply ? "下次收到回复后更新" : "暂时无法确认当前容量"
            : `已用约 ${Math.round(used!)}% · 不含草稿`}</small></div>
      </div>
      <p role="status">{status}</p>
      {canStart && !blocked ? <p>压缩可能产生模型费用。</p> : null}
      <div className="assistant-context-actions">
        {canStart ? <button type="button" disabled={Boolean(blocked)} onClick={() => void compact()}>
          {receipt?.status === "failed" ? "重新压缩" : "压缩上下文"}
        </button> : null}
        {checking ? <button type="button" className={canStart ? "assistant-context-usage" : undefined}
          disabled={compacting && inFlight.current} onClick={() => void recheck()}>查看压缩结果</button> : null}
        {readFailed || (current?.binding_unavailable && !bindingUnavailable) ? <button type="button" onClick={() => {
          setNotice("");
          setReload(count => count + 1);
        }}>{bindingUnavailable ? "重新查看压缩结果" : "重新查看容量"}</button> : null}
        {onShowUsage ? <button type="button" className="assistant-context-usage" onClick={() => {
          setOpen(false);
          onShowUsage();
        }}>查看对话用量</button> : null}
      </div>
    </PopoverContent>
  </Popover>;
}
