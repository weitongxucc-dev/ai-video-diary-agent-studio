"use client";

import { useEffect, useRef, useState } from "react";
import { Button } from "../ui/button";
import { Mic, Square, X } from "lucide-react";
import { transcribeMaterialVoiceNote } from "@/lib/api/materials";
import { IconButton } from "../ui/icon-button";

export function VoiceInput({ append, disabled }: { append: (text: string) => void; disabled: boolean }) {
  const [phase, setPhase] = useState<"idle" | "request" | "record" | "convert">("idle");
  const [error, setError] = useState("");
  const latest = useRef(append);
  latest.current = append;
  const session = useRef<{ controller: AbortController; recorder?: MediaRecorder } | null>(null);
  function cancel() {
    const active = session.current;
    session.current = null;
    active?.controller.abort();
    active?.recorder?.stream.getTracks().forEach((track) => track.stop());
  }
  useEffect(() => cancel, []);
  async function start() {
    if (session.current) return;
    const controller = new AbortController();
    session.current = { controller };
    setPhase("request");
    setError("");
    let stream: MediaStream | undefined;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      if (controller.signal.aborted) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      const recorder = new MediaRecorder(stream);
      session.current = { controller, recorder };
      const chunks: Blob[] = [];
      recorder.ondataavailable = (event) => chunks.push(event.data);
      recorder.onerror = () => {
        if (controller.signal.aborted) return;
        cancel();
        setPhase("idle");
        setError("录音中断，请重新录音。");
      };
      recorder.onstop = async () => {
        recorder.stream.getTracks().forEach((track) => track.stop());
        if (controller.signal.aborted) return;
        if (!requested) {
          cancel();
          setPhase("idle");
          setError("录音中断，请重新录音。");
          return;
        }
        try {
          const text = await transcribeMaterialVoiceNote(
            new Blob(chunks, { type: recorder.mimeType }),
            controller.signal,
          );
          if (!controller.signal.aborted) latest.current(text);
        } catch {
          if (!controller.signal.aborted) setError("转写未完成，原草稿仍保留。请重录或输入文字。");
        } finally {
          if (!controller.signal.aborted) {
            session.current = null;
            setPhase("idle");
          }
        }
      };
      let requested = false;
      recorder.start();
      finish.current = () => {
        if (recorder.state === "recording") {
          requested = true;
          setPhase("convert");
          recorder.stop();
        }
      };
      setPhase("record");
    } catch {
      stream?.getTracks().forEach((track) => track.stop());
      if (!controller.signal.aborted) {
        cancel();
        setPhase("idle");
        setError("无法录音，请检查麦克风和使用权限。");
      }
    }
  }
  const finish = useRef<() => void>(() => {});
  return (
    <>
      {phase === "idle" ? (
        <IconButton
          type="button"
          label="语音输入"
          description="本机转写到草稿"
          disabled={disabled}
          onClick={start}
        >
          <Mic size={16} />
        </IconButton>
      ) : (
        <IconButton
          type="button"
          label="取消语音输入"
          onClick={() => {
            cancel();
            setPhase("idle");
          }}
        >
          <X size={16} />
        </IconButton>
      )}
      {(phase !== "idle" || error) && (
        <div className="chat-voice chat-menu" role="status">
          {error ||
            (phase === "request" ? (
              "正在连接麦克风…"
            ) : phase === "convert" ? (
              "正在本机转写到草稿…"
            ) : (
              <>
                正在录音
                <Button variant="ghost" type="button" onClick={() => finish.current()}>
                  <Square size={14} />
                  停止并转写到草稿
                </Button>
              </>
            ))}
          {error && (
            <IconButton type="button" label="关闭录音提示" onClick={() => setError("")}>
              <X size={14} />
            </IconButton>
          )}
        </div>
      )}
    </>
  );
}
