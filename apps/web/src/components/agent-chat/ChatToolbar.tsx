"use client";

import { useState, type ReactNode } from "react";
import { ModeRail, type Mode } from "./ModeRail";
import { VoiceInput } from "./VoiceInput";
import { ReferencePicker } from "../ui/reference-picker";
import { useWorkspaceViewState } from "../workbench/context";
import type { SelectedAssistantReference } from "@/lib/assistant-reference";

export function ChatToolbar({
  mode,
  onModeChange,
  scope,
  conversationId,
  pickerOpen,
  setPickerOpen,
  browse,
  setBrowse,
  chooseSkill,
  add,
  append,
  disabled,
  skillDisabled,
  capacity,
  model,
  children,
}: {
  mode?: Mode;
  onModeChange?: (mode: Mode) => void;
  scope: string;
  conversationId: string;
  pickerOpen: boolean;
  setPickerOpen: (open: boolean) => void;
  browse: boolean;
  setBrowse: (browse: boolean) => void;
  chooseSkill: () => void;
  add: (item?: SelectedAssistantReference) => void;
  append: (text: string) => void;
  disabled: boolean;
  skillDisabled: boolean;
  capacity: ReactNode;
  model: ReactNode;
  children: ReactNode;
}) {
  const [localMode, setMode] = useWorkspaceViewState<Mode>("chat-mode:" + scope, "auto");
  const [settings, setSettings] = useState(false);
  return (
    <div className="assistant-conversation-actions chat-toolbar">
      <ReferencePicker
        conversationId={conversationId}
        open={pickerOpen}
        onOpenChange={setPickerOpen}
        onAdded={add}
        menu={{
          browse,
          setBrowse,
          skills: chooseSkill,
          settings: () => {
            setPickerOpen(false);
            setSettings(true);
          },
          disabled: skillDisabled,
        }}
      />
      <ModeRail
        value={mode ?? localMode}
        change={(value) => {
          setMode(value);
          onModeChange?.(value);
        }}
        settings={settings}
        closeSettings={() => setSettings(false)}
      />
      <div className="chat-model-group">
        {capacity}
        {model}
      </div>
      <VoiceInput disabled={disabled} append={append} />
      {children}
    </div>
  );
}
