"use client";

import { useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ChevronUp, X } from "lucide-react";
import { Button } from "../ui/button";
import { MediaVisibility } from "../ui/media-visibility";
import styles from "../CreationTaskWorkspace.module.css";

export function InlineEditingDetails({ title, actionLabel, closeLabel, open, onOpenChange, children, summary, detailsContainer }: {
  summary?: ReactNode; detailsContainer?: HTMLElement | null;
  title: string; actionLabel: string; closeLabel: string; open: boolean;
  onOpenChange: (open: boolean) => void; children: (close: () => void) => ReactNode;
}) {
  const id = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const close = () => {
    onOpenChange(false);
    trigger.current?.focus();
  };
  const escape = (event: KeyboardEvent<HTMLElement>) => {
    if (event.key !== "Escape" || event.defaultPrevented || event.nativeEvent.isComposing) return;
    event.preventDefault();
    event.stopPropagation();
    close();
  };
  const details = <section id={id} aria-labelledby={`${id}-title`} hidden={!open}
    className={styles.inlineEditingDetails} onKeyDown={escape}>
    <header className={styles.inlineEditingDetailsHeader}>
      <h3 id={`${id}-title`}>{title}</h3>
      <Button variant="ghost" type="button" onClick={close}>{closeLabel}</Button>
    </header>
    <MediaVisibility visible={open}>{children(close)}</MediaVisibility>
  </section>;
  return <>
    <Button ref={trigger} variant="outline" type="button" aria-expanded={open} aria-controls={id}
      onClick={() => open ? close() : onOpenChange(true)} onKeyDown={open ? escape : undefined}>{actionLabel}</Button>
    {!open && summary}
    {detailsContainer === undefined ? details : detailsContainer ? createPortal(details, detailsContainer) : null}
  </>;
}

/** Keep operation state mounted while giving the preview its height back. */
export function EditingStatusTray({ compact, status, attention, revealReason, children, paused = false, onActivate, actionLabel = "制作与检查" }: {
  compact: boolean; status: string; attention: boolean; revealReason?: object | null; paused?: boolean; onActivate?: () => void; children: ReactNode; actionLabel?: string;
}) {
  const [open, setOpen] = useState(false);
  const [dismissedReason, setDismissedReason] = useState<object | null>(null);
  const expanded = !paused && (open || Boolean(revealReason && revealReason !== dismissedReason));
  const trigger = useRef<HTMLButtonElement>(null);
  const close = () => { setOpen(false); setDismissedReason(revealReason ?? null); trigger.current?.focus({ preventScroll: true }); };
  return <section className={compact ? styles.statusTray : styles.statusFlow} aria-label={compact ? "制作与检查" : undefined}>
    <Button ref={trigger} hidden={!compact} variant="ghost" className={styles.statusSummary} aria-expanded={expanded} onClick={() => { if (expanded) close(); else { onActivate?.(); setOpen(true); } }}>
      <span className={styles.statusDot} data-attention={attention || undefined} aria-hidden />
      <span>{status}</span><span className={styles.statusAction}>{actionLabel}<ChevronUp size={14}/></span>
    </Button>
    <div data-editing-status-scroll={compact || undefined} className={compact ? styles.statusContents : styles.statusFlow} hidden={compact && !expanded}
      onClickCapture={compact && expanded && !open ? () => setOpen(true) : undefined}
      onKeyDown={event => {
        if (event.key === "Escape" && !event.defaultPrevented && !event.nativeEvent.isComposing) { event.stopPropagation(); close(); }
      }}>
      <header hidden={!compact}><span>制作与检查</span><Button variant="ghost" size="icon" title="收起制作与检查" aria-label="收起制作与检查" onClick={close}><X size={16}/></Button></header>
      <MediaVisibility visible={!compact || expanded}>{children}</MediaVisibility>
    </div>
  </section>;
}
