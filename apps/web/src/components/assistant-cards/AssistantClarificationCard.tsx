import { Button } from "../ui/button";
import { cardText, record } from "./card-fields";

export function clarificationQuestions(value: unknown, requestId: unknown, workspaceId: string) {
  const request = record(record(value)?.creation_request);
  if (!request || !requestId || request.id !== requestId || request.workspace_id != null && request.workspace_id !== workspaceId
    || request.status !== "awaiting_clarification" || !Array.isArray(request.clarification_questions)) return [];
  return request.clarification_questions.flatMap(question => {
    const text = cardText(question, 280);
    return text ? [text] : [];
  });
}

export function AssistantClarificationCard({ questions, onOpen }: { questions: string[]; onOpen: () => void }) {
  return <section className="assistant-card assistant-clarification-card" aria-label="补全制作要求">
    <h3>补全制作要求</h3>
    <ul>{questions.map((question, index) => <li key={index}>{question}</li>)}</ul>
    <div className="assistant-card-actions"><Button type="button" onClick={onOpen}>补充要求</Button></div>
  </section>;
}
