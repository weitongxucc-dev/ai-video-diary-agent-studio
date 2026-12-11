"use client";

import NextImage from "next/image";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { readCreationTaskGraphicSource } from "@/lib/api";
import type { GraphicSource } from "@/lib/types";
import styles from "./GraphicSourcePreview.module.css";

export function GraphicSourcePreview({ taskId, name, source, defer = false, children }: {
  taskId: string;
  name: string;
  source?: GraphicSource;
  defer?: boolean;
  children?: (ready: boolean) => ReactNode;
}) {
  const frame = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  const [preview, setPreview] = useState<{ key: string; url?: string; error?: string }>();
  const artifactId = source?.artifact_id;
  const previewKey = JSON.stringify([taskId, artifactId]);
  const current = preview?.key === previewKey ? preview : undefined;

  useEffect(() => {
    if (!defer || typeof IntersectionObserver !== "function") {
      setVisible(true);
      return;
    }
    const observer = new IntersectionObserver(entries => {
      if (!entries.some(entry => entry.isIntersecting)) return;
      setVisible(true);
      observer.disconnect();
    });
    if (frame.current) observer.observe(frame.current);
    return () => observer.disconnect();
  }, [defer]);

  useEffect(() => {
    if (!artifactId || !visible) return;
    const controller = new AbortController();
    let objectUrl: string | undefined;
    void readCreationTaskGraphicSource(taskId, artifactId, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      objectUrl = URL.createObjectURL(blob);
      setPreview({ key: previewKey, url: objectUrl });
    }).catch(cause => {
      if (!controller.signal.aborted)
        setPreview({ key: previewKey, error: cause instanceof Error ? cause.message : "图片来源未读取。" });
    });
    return () => {
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [artifactId, previewKey, taskId, visible]);

  return <div className={styles.row}>
    <div className={styles.frame} ref={frame}>
      {source && current?.url && !current.error ? <NextImage
        src={current.url} alt="实际登记的图片来源" width={source.width} height={source.height} unoptimized
        onError={() => setPreview({ key: previewKey, error: "无法显示图片。" })} /> : null}
    </div>
    <div className={styles.info}>
      <span className={styles.name}>{name}</span>
      {source ? <span className={styles.meta}>{source.width}×{source.height}</span> : null}
      {current?.error ? <span className={styles.meta} role="status">{current.error}</span> : null}
      {children?.(Boolean(current?.url && !current.error))}
    </div>
  </div>;
}
