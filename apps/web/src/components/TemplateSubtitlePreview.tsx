import type { CSSProperties } from "react";
import type { VideoTemplateSettings } from "@/lib/types";
import styles from "./TemplateSubtitlePreview.module.css";

const canvases = { "9:16": [1080, 1920], "16:9": [1920, 1080], "1:1": [1080, 1080] } as const;
const positions = { top: "顶部", middle: "居中", bottom: "底部" } as const;

function hexColor(value: unknown, fallback: string) {
  return typeof value === "string" && /^#[0-9a-f]{6}$/i.test(value) ? value : fallback;
}

export function TemplateSubtitlePreview({ settings }: { settings: VideoTemplateSettings }) {
  const style = settings.subtitle_style;
  const { font_family: family, font_size: size, position } = style;
  if (typeof family !== "string" || !family.trim() || typeof size !== "number" || !Number.isFinite(size) || size < 1 ||
      (position !== "top" && position !== "middle" && position !== "bottom")) return null;

  const [width, height] = canvases[settings.aspect_ratio];
  const stroke = typeof style.stroke_width === "number" ? style.stroke_width : 3;
  const opacity = typeof style.background_opacity === "number" ? style.background_opacity : 158 / 255;
  const alpha = Math.round(Math.max(0, Math.min(1, opacity)) * 255).toString(16).padStart(2, "0");
  const frame: CSSProperties = { aspectRatio: `${width} / ${height}`, maxWidth: width < height ? "11rem" : "20rem" };
  const caption: CSSProperties = {
    fontFamily: `${JSON.stringify(family)}, sans-serif`,
    fontSize: `max(0.75rem, ${100 * size / width}cqi)`,
    color: hexColor(style.primary_color, "#FFFFFF"),
    WebkitTextStroke: `${100 * stroke / width}cqi ${hexColor(style.stroke_color, "#000000")}`,
    backgroundColor: `${hexColor(style.background_color, "#000000")}${alpha}`,
  };
  const english = settings.language === "en-US";

  return <figure className={styles.preview} aria-label="字幕样式预览">
    <div className={styles.frame} data-position={position} style={frame}>
      <span className={styles.caption} style={caption}>
        {english ? "A sample " : "这是一条"}<strong style={{ color: hexColor(style.emphasis_color, "#FFD54F") }}>{english ? "caption" : "示例字幕"}</strong>
      </span>
    </div>
    <figcaption>字幕样式预览 · {family} · {size} px · {positions[position]}</figcaption>
  </figure>;
}
