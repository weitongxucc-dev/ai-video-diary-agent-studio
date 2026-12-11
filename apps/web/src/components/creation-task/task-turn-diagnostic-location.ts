const conversationParam = "diagnostic_conversation";
const turnParam = "diagnostic_turn";

export function taskTurnDiagnosticHref(taskId: string, conversationId: string, turnId: string) {
  const query = new URLSearchParams({ [conversationParam]: conversationId, [turnParam]: turnId });
  return `/tasks/${encodeURIComponent(taskId)}?${query}`;
}

export function taskTurnDiagnosticTarget(search: Pick<URLSearchParams, "get">) {
  const conversationId = search.get(conversationParam);
  const turnId = search.get(turnParam);
  return conversationId && turnId ? { conversationId, turnId } : null;
}

export function clearTaskTurnDiagnosticTarget(search: URLSearchParams) {
  const query = new URLSearchParams(search);
  query.delete(conversationParam);
  query.delete(turnParam);
  return query.toString();
}
