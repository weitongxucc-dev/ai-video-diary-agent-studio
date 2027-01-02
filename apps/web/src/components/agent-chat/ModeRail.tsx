"use client";

import { useRef, useState, type PointerEvent } from "react";
import { ChevronDown } from "lucide-react";
import { Button } from "../ui/button";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "../ui/popover";

const modes = ["simple", "auto", "pro"] as const;
export type Mode = (typeof modes)[number];
const names = { simple: "快捷", auto: "Auto", pro: "专业" };

export function ModeRail({
  value,
  change,
  settings,
  closeSettings,
}: {
  settings?: boolean;
  closeSettings?: () => void;
  value: Mode;
  change: (mode: Mode) => void;
}) {
  const [open, setOpen] = useState(false);
  const [preview, setPreview] = useState<number | null>(null);
  const pointer = useRef<number | null>(null);
  const current = modes.indexOf(value);
  const active = preview ?? current;
  function position(event: PointerEvent<HTMLInputElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    return Math.min(2, Math.max(0, ((event.clientX - rect.left) * 3) / rect.width - 0.5));
  }
  function cancel() {
    pointer.current = null;
    setPreview(null);
  }
  return (
    <Popover
      open={open || !!settings}
      onOpenChange={(next) => {
        setOpen(next);
        if (!next) {
          cancel();
          closeSettings?.();
        }
      }}
    >
      <PopoverTrigger
        render={<Button type="button" variant="ghost" className="chat-mode" />}
        aria-label={`制作模式：${names[value]}`}
      >
        {names[value]}
        <ChevronDown size={12} />
      </PopoverTrigger>
      <PopoverContent className="chat-menu chat-rail">
        <PopoverTitle className="assistant-visually-hidden">制作模式</PopoverTitle>
        <div className="chat-rail-labels" aria-hidden>
          {modes.map((label, i) => (
            <span key={label} data-active={Math.round(active) === i}>
              {names[label]}
            </span>
          ))}
        </div>
        <div className="chat-track" aria-hidden>
          <i style={{ left: active * 50 + "%" }} />
        </div>
        <input
          type="range"
          min={0}
          max={2}
          step={1}
          value={current}
          aria-valuetext={names[value]}
          aria-label="制作模式"
          onChange={(event) => {
            if (pointer.current === null) change(modes[event.target.valueAsNumber]);
          }}
          onPointerDown={(event) => {
            if (pointer.current !== null || event.button !== 0) return;
            event.preventDefault();
            pointer.current = event.pointerId;
            event.currentTarget.setPointerCapture(event.pointerId);
            setPreview(position(event));
          }}
          onPointerMove={(event) => {
            if (pointer.current === event.pointerId) setPreview(position(event));
          }}
          onPointerUp={(event) => {
            if (pointer.current !== event.pointerId) return;
            cancel();
            change(modes[Math.round(position(event))]);
          }}
          onPointerCancel={cancel}
          onLostPointerCapture={cancel}
          onKeyDown={(event) => {
            if (event.key === "Escape") cancel();
          }}
        />
      </PopoverContent>
    </Popover>
  );
}
