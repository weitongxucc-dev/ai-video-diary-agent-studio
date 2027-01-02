"use client";

import { useRef, useState } from "react";
import Image from "next/image";
import { Play, Volume2 } from "lucide-react";
import type { CreationTaskEditPreviewResponse } from "@/lib/types";
import { cardText } from "../assistant-cards/card-fields";
import { PreviewVideo } from "../creation-task/EditPreviewCard";
import { WorkspaceAudio, WorkspaceVideo } from "../workbench/WorkspaceMedia";
import { Button } from "../ui/button";

function media(path?: string | null) {
  return typeof path === "string" && path.startsWith("/api/") ? path : null;
}

export function CandidateMedia({ preview }: { preview: CreationTaskEditPreviewResponse }) {
  const [active, setActive] = useState<string>();
  const root = useRef<HTMLDivElement>(null);
  function pauseOthers(current: HTMLMediaElement) {
    root.current?.querySelectorAll<HTMLMediaElement>("audio,video").forEach((item) => {
      if (item !== current) item.pause();
    });
  }
  return (
    <div className="chat-candidates" ref={root}>
      {(["before", "after"] as const).map((key) => {
        const item = preview.proposal.preview?.[key];
        const video = media(item?.video_url),
          audio = media(item?.audio_url),
          image = media(item?.image_url);
        if (!item || !(video || audio || image)) return null;
        const label = key === "before" ? "原片" : "候选";
        const name = cardText(item.label, 100);
        const range = video?.match(/#t=(\d+(?:\.\d+)?),(\d+(?:\.\d+)?)$/);
        return (
          <div key={key}>
            <Button
              type="button"
              variant="ghost"
              aria-expanded={active === key}
              onClick={() => setActive(active === key ? undefined : key)}
            >
              {image ? (
                <Image unoptimized width={64} height={36} src={image} alt="" />
              ) : video ? (
                <WorkspaceVideo src={video} aria-hidden preload="metadata" muted />
              ) : (
                <Volume2 size={16} />
              )}
              <span>
                {label}
                {name && " · " + name}
                <small>
                  {range && range[1] + "–" + range[2] + " 秒 "}
                  {cardText(item.detail, 140)}
                </small>
              </span>
              <Play size={16} />
              {video || image ? "试看" : "试听"}
            </Button>
            {active === key && (
              <>
                {video ? (
                  <PreviewVideo url={video} label={label + "画面"} muted={false} pauseOthers={pauseOthers} />
                ) : (
                  image && <Image unoptimized width={640} height={360} src={image} alt={label} />
                )}
                {audio && (
                  <WorkspaceAudio
                    controls
                    src={audio}
                    aria-label={label + "声音"}
                    onPlay={(event) => pauseOthers(event.currentTarget)}
                  />
                )}
              </>
            )}
          </div>
        );
      })}
    </div>
  );
}
