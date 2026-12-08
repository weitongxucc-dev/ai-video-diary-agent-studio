import type { MaterialAssistantSelection } from "./types";
import type { AssistantCatalogResourceReference, AssistantReferenceItem, AssistantSavedReference, AssistantSkillReference, AssistantTimelineReference, AssistantTurnAttachment } from "./types/assistant";

type NavigableAssistantReference = AssistantReferenceItem | AssistantTimelineReference;
export type SelectedAssistantReference = NavigableAssistantReference | AssistantTurnAttachment | AssistantSkillReference | AssistantCatalogResourceReference;
export const ASSISTANT_SELECTION_EVENT = "yaohe:assistant-selection";
export const ASSISTANT_LOCATE_REFERENCE_EVENT = "yaohe:assistant-locate-reference";
export function assistantReferenceItems(value: AssistantSavedReference | null | undefined): SelectedAssistantReference[] {
  return !value ? [] : value.kind === "selection" ? value.items : [value];
}
export function assistantReferenceKey(value: SelectedAssistantReference): string {
  if (value.kind === "material") {
    const source = `material:${value.selection.asset_id}:${value.selection.scope === "segment" ? value.selection.segment_id : ""}`;
    const window = value.source_window;
    return window ? `${source}:${window.start_ms}:${window.end_ms}` : source;
  }
  if ("profile_id" in value) return `${value.kind}:${value.profile_id}`;
  if (value.kind === "knowledge") return `knowledge:${value.knowledge_item_id}:${value.locator ?? ""}`;
  if (value.kind === "skill") return `skill:${value.skill_name}`;
  if (value.kind === "catalog_resource") return `catalog-resource:${value.resource_id}:${value.version}`;
  if (value.kind === "turn_pdf" || value.kind === "turn_video") return `${value.kind}:${value.attachment_id}`;
  return `${value.kind}:${value.task_id}:${value.object_id}`;
}
export function referenceAssistantSelection(items: SelectedAssistantReference[], additive = false) {
  window.dispatchEvent(new CustomEvent(ASSISTANT_SELECTION_EVENT, { detail: { items, additive } }));
}
export function locateAssistantReference(reference: NavigableAssistantReference) {
  window.dispatchEvent(new CustomEvent(ASSISTANT_LOCATE_REFERENCE_EVENT, { detail: reference, cancelable: true }));
}
export function assistantReferenceHref(reference: NavigableAssistantReference): string {
  const base = reference.kind === "material" ? "/library"
    : reference.kind === "knowledge" ? "/knowledge"
      : "profile_id" in reference ? `/profiles?view=${reference.kind === "voice" ? "voices" : "people"}`
        : `/tasks/${encodeURIComponent(reference.task_id)}`;
  return `${base}${base.includes("?") ? "&" : "?"}locate_ref=${encodeURIComponent(JSON.stringify(reference))}`;
}
/** A navigation hint only. Consumers must read and authorize the actual object. */
export function readAssistantLocateReference(search: {get:(key:string)=>string|null}): NavigableAssistantReference | null {
  const raw = search.get("locate_ref");
  if (!raw) return null;
  const value = JSON.parse(raw);
  if (!value || typeof value !== "object" || typeof value.label !== "string"
      || !["material","knowledge","person","voice","shot","narration","audio","subtitle","effect"].includes(value.kind)) throw new Error("引用定位格式不可用。");
  assistantReferenceKey(value);
  return value as NavigableAssistantReference;
}

export type AssistantMaterialReference = { selection: MaterialAssistantSelection; label: string };
export const ASSISTANT_MATERIAL_REFERENCE_EVENT = "yaohe:assistant-material-reference";

export function referenceAssistantMaterial(reference: AssistantMaterialReference, additive = false) {
  if (additive) { referenceAssistantSelection([{kind:"material",...reference}],true); return; }
  window.dispatchEvent(new CustomEvent(ASSISTANT_MATERIAL_REFERENCE_EVENT, { detail: reference }));
}
export function clearAssistantMaterialReference() {
  window.dispatchEvent(new CustomEvent(ASSISTANT_MATERIAL_REFERENCE_EVENT, { detail: null }));
}

export type AssistantProfileReference = { kind: "person" | "voice"; profile_id: string; version: string; label: string };
export const ASSISTANT_PROFILE_REFERENCE_EVENT = "yaohe:assistant-profile-reference";
export function referenceAssistantProfile(reference: AssistantProfileReference, additive = false) {
  if (additive) { referenceAssistantSelection([reference],true); return; }
  window.dispatchEvent(new CustomEvent(ASSISTANT_PROFILE_REFERENCE_EVENT, { detail: reference }));
}
export function clearAssistantProfileReference() {
  window.dispatchEvent(new CustomEvent(ASSISTANT_PROFILE_REFERENCE_EVENT, { detail: null }));
}

export type AssistantKnowledgeReference = { knowledge_item_id: string; version: string; locator?: string; label: string };
export const ASSISTANT_KNOWLEDGE_REFERENCE_EVENT = "yaohe:assistant-knowledge-reference";
export function referenceAssistantKnowledge(reference: AssistantKnowledgeReference, additive = false) {
  if (additive) { referenceAssistantSelection([{kind:"knowledge",...reference}],true); return; }
  window.dispatchEvent(new CustomEvent(ASSISTANT_KNOWLEDGE_REFERENCE_EVENT, { detail: reference }));
}
export function clearAssistantKnowledgeReference() {
  window.dispatchEvent(new CustomEvent(ASSISTANT_KNOWLEDGE_REFERENCE_EVENT, { detail: null }));
}
