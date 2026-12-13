"use client";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";

/** Clip the actual message, measuring rendered content instead of inventing summaries. */
export function ConversationMessage({ children, className, savedOpen = false, onOpenChange }: {
  children: ReactNode; className: string; savedOpen?: boolean; onOpenChange?: (open: boolean) => void;
}) {
  const content = useRef<HTMLDivElement>(null);
  const measurementFrame = useRef<number | null>(null);
  const [expanded, setExpanded] = useState(savedOpen);
  const [truncated, setTruncated] = useState(false);
  const lastTruncated = useRef(false);
  useEffect(() => setExpanded(savedOpen), [savedOpen]);

  const scheduleMeasurement = useCallback(() => {
    if (measurementFrame.current !== null) return;
    // Stream commits and resize notifications can arrive together. Measure the
    // latest layout once per frame, outside React's effect flush.
    measurementFrame.current = window.requestAnimationFrame(() => {
      measurementFrame.current = null;
      const node = content.current;
      if (!node) return;
      const lines = className.includes("assistant-user-message") ? 3 : 6;
      const lineHeight = Number.parseFloat(getComputedStyle(node).lineHeight) || 21;
      const nextTruncated = node.scrollHeight > lines * lineHeight + 1;
      if (lastTruncated.current === nextTruncated) return;
      lastTruncated.current = nextTruncated;
      setTruncated(nextTruncated);
    });
  }, [className]);

  useEffect(() => {
    const node = content.current;
    if (!node) return;
    const observer = new ResizeObserver(scheduleMeasurement);
    observer.observe(node);
    return () => {
      observer.disconnect();
      if (measurementFrame.current !== null) {
        window.cancelAnimationFrame(measurementFrame.current);
        measurementFrame.current = null;
      }
    };
  }, [scheduleMeasurement]);

  useEffect(() => {
    // Clamped content can grow without resizing its visible box.
    scheduleMeasurement();
  }, [children, expanded, scheduleMeasurement]);

  return <div className={`assistant-message ${className}`}>
    <div ref={content} className="assistant-message-content" data-expanded={expanded || undefined}>{children}</div>
    {truncated ? <button className="assistant-text-action" type="button" aria-expanded={expanded} onClick={() => {
      const next = !expanded; setExpanded(next); onOpenChange?.(next);
    }}>{expanded ? "收起" : "展开全文"}</button> : null}
  </div>;
}
