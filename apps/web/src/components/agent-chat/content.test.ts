import { describe, expect, it } from "vitest";
import { createDocument, serializeDocument, restoredParts, referenceCapacity } from "./content";
import { bindTurnContent, turnContent } from "@/lib/api/assistant";

const item = {
  kind: "material",
  label: "近景",
  selection: { scope: "asset", asset_id: "a", expected_updated_at: "1" },
} as const;
const second = { ...item, source_window: { start_ms: 1000, end_ms: 2000, preserve_audio: false } };
const parts = [
  { type: "text", text: "把" },
  { type: "reference", ref_index: 1 },
  { type: "text", text: "换成\n" },
  { type: "reference", ref_index: 0 },
] as const;
describe("作品对话引用", () => {
  it("保留句中顺序、换行和同一素材的不同范围", () => {
    const refs = [item, second];
    const doc = createDocument(parts, refs);
    expect(serializeDocument(doc, refs)).toMatchObject({
      message: "把近景换成\n近景",
      content_parts: parts,
      selected_references: refs,
    });
    const positions = serializeDocument(doc, refs).positions;
    expect(restoredParts("把近景换成\n近景", positions, refs)).toEqual(parts);
    expect(serializeDocument(doc, [item]).invalid).toBe(true);
    expect(
      serializeDocument(doc, [{ ...item, selection: { ...item.selection, expected_updated_at: "2" } }, second])
        .invalid,
    ).toBe(true);
  });
  it("窄栏为展开入口留位", () => {
    expect(referenceCapacity(291, 5)).toBe(2);
    expect(referenceCapacity(416, 5)).toBe(2);
    expect(referenceCapacity(564, 5)).toBe(4);
  });
  it("仅预览绑定原会话与原请求，结束释放", () => {
    const payload = {
      execution_mode: "preview_only" as const,
      content_parts: [...parts],
      selected_references: [item, second],
    };
    const release = bindTurnContent("one", "request", payload);
    expect(turnContent("one", "request")).toEqual(payload);
    expect(turnContent("two", "request")).toBeUndefined();
    expect(turnContent("one", "other")).toBeUndefined();
    release();
    expect(turnContent("one", "request")).toBeUndefined();
  });
});
