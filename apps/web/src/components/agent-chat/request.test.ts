import { expect, it, vi } from "vitest";
import { bindTurnContent } from "@/lib/api/assistant";
import { sendCreationTaskAssistantTurn } from "@/lib/api/creation-tasks";
import { assistantStreamRequest } from "@/lib/api/creation-transport";
vi.mock("@/lib/api/creation-transport", () => ({ assistantStreamRequest: vi.fn() }));

it("sends preview only to the original task request after its draft checkpoint", async () => {
  const input = {
    conversation_id: "task-session",
    client_request_id: "preview",
    expected_draft_version: 1,
    message: "调整开头",
    context_stage: "montage",
    playhead_ms: null,
    selected_object_refs: ["s"],
  };
  const preview = {
    execution_mode: "preview_only",
    content_parts: [{ type: "text", text: input.message }],
    selected_references: [{ kind: "shot", object_id: "s", task_id: "task", label: "片头", version: "v1" }],
  } as const;
  const release = bindTurnContent(input.conversation_id, input.client_request_id, {
    ...preview,
    content_parts: [...preview.content_parts],
    selected_references: [...preview.selected_references],
  });
  const receive = vi.fn();
  try {
    const other = { ...input, client_request_id: "another" };
    await sendCreationTaskAssistantTurn("task", other, receive);
    await sendCreationTaskAssistantTurn("task", input, receive);
    expect(vi.mocked(assistantStreamRequest).mock.calls.map((args) => args[1])).toEqual([
      other,
      { ...input, ...preview },
    ]);
  } finally {
    release();
  }
});
