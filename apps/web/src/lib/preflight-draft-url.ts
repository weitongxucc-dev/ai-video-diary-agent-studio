import { findCreationStarter } from "@/components/workbench/creation-starters";

export const NEW_VIDEO_HREF = "/production?new=1";

const initialDraftFields = [
  "goal", "template_id", "template_version", "knowledge_item_id", "knowledge_version",
  "reply_conversation_id", "reply_turn_id", "reply_request_id",
] as const;

type DraftStartQuery = Readonly<Record<string, string | string[] | undefined>> | URLSearchParams;

function readInitialDraftParam(query: DraftStartQuery, key: string) {
  if (!(query instanceof URLSearchParams)) return query[key];
  const values = query.getAll(key);
  return values.length > 1 ? values : values[0];
}

export function needsInitialVideoDraft(query: DraftStartQuery): boolean {
  return readInitialDraftParam(query, "new") === "1"
    && readInitialDraftParam(query, "view") !== "automations"
    && !readInitialDraftParam(query, "draft_id")
    && readInitialDraftParam(query, "request_id") === undefined;
}

export function initialVideoDraftHref(query: DraftStartQuery): string | null {
  if (!needsInitialVideoDraft(query)) return null;
  const read = (key: string) => readInitialDraftParam(query, key);
  const draft = new URLSearchParams();
  for (const key of initialDraftFields) {
    const value = read(key);
    if (typeof value === "string") draft.set(key, value);
  }
  draft.set("draft_id", crypto.randomUUID());
  draft.set("draft_start", "1");
  if (read("mode") === "manual") {
    draft.set("mode", "manual");
  } else {
    const id = read("starter");
    const starter = typeof id === "string" ? findCreationStarter(id) : undefined;
    if (starter) draft.set("starter", starter.id);
  }
  return `${NEW_VIDEO_HREF}&${draft}`;
}
