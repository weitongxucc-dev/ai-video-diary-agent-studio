import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import type { AssistantConversation, AssistantConversationScope } from "@/lib/types";
import { AssistantConversationContext } from "../AssistantConversationContext";
import { useScopedAssistantConversation } from "../useAssistantConversation";
import { CreationWorkbenchEmptyState } from "../workbench/CreationWorkbenchEmptyState";

const api = vi.hoisted(() => ({
  getCurrentAssistantConversation: vi.fn(),
  listAssistantConversations: vi.fn(),
  updateAssistantConversation: vi.fn(),
  sendWorkspaceAssistantPlanTurn: vi.fn(),
}));
vi.mock("@/lib/api", async () => ({
  ...api, CreationPlanApiError: (await import("@/lib/api/creation-transport")).CreationPlanApiError,
}));

const draftA = "12345678-1234-4123-8123-123456789abc";
const draftB = "f8a0f32f-b30b-479c-8f76-61dbd08c2dae";
const homePrompt = "基于活动现场素材剪一条 30 秒节奏紧凑的活动回顾短视频";
const packagingPrompt = "用时尚大字混排风格剪辑这条口播，开场 3 秒出核心标题卡";
const stored = new Map<string, AssistantConversation>();

function seed(id: string, text = "", version = 0) {
  const record: AssistantConversation = {
    id, workspace_id: "workspace", scope_kind: "home", scope_id: `draft:${id}`,
    title: "新对话", draft_text: text, draft_version: version,
    created_at: "2026-10-09T00:00:00Z", updated_at: "2026-10-09T00:00:00Z", turns: [],
  };
  stored.set(id, record);
}

function Workbench({ draftId, activeDraft = draftId, starterId }: {
  draftId: string; activeDraft?: string; starterId?: string;
}) {
  const state = useScopedAssistantConversation({ scope_kind: "home", scope_id: `draft:${activeDraft}` });
  const manualHref = `/production?new=1&draft_id=${draftId}&draft_start=1&mode=manual`;
  return <AssistantConversationContext.Provider value={state}>
    <textarea aria-label="正式对话草稿" value={state.draftText} onChange={event => state.setDraftText(event.target.value)} />
    <CreationWorkbenchEmptyState draftId={draftId} starterId={starterId} manualHref={manualHref} />
  </AssistantConversationContext.Provider>;
}

beforeEach(() => {
  localStorage.clear();
  stored.clear();
  vi.clearAllMocks();
  api.getCurrentAssistantConversation.mockImplementation(async (scope: AssistantConversationScope) => {
    return stored.get(scope.scope_id.replace("draft:", ""));
  });
  api.listAssistantConversations.mockResolvedValue({ items: [] });
  api.updateAssistantConversation.mockImplementation(async (id: string, data: { draft_text: string; expected_draft_version: number }) => {
    const prior = stored.get(id)!;
    expect(data.expected_draft_version).toBe(prior.draft_version);
    const result = { ...prior, draft_text: data.draft_text, draft_version: prior.draft_version + 1 };
    stored.set(id, result);
    return result;
  });
});

it("persists the chosen homepage text once and does not restore it over a user's cleared draft", async () => {
  seed(draftA);
  const view = render(<Workbench draftId={draftA} starterId="event-recap" />);
  const composer = screen.getByRole("textbox", { name: "正式对话草稿" });
  await waitFor(() => expect(composer).toHaveValue(homePrompt));
  await waitFor(() => expect(stored.get(draftA)?.draft_text).toBe(homePrompt));
  expect(api.updateAssistantConversation).toHaveBeenCalledWith(draftA, expect.objectContaining({
    draft_text: homePrompt, expected_draft_version: 0,
  }), expect.anything());

  fireEvent.change(composer, { target: { value: "" } });
  await waitFor(() => expect(stored.get(draftA)).toMatchObject({ draft_text: "", draft_version: 2 }));
  view.unmount();
  render(<Workbench draftId={draftA} starterId="event-recap" />);
  const card = await screen.findByRole("button", { name: /活动现场回顾/ });
  await waitFor(() => expect(card).toBeEnabled());
  expect(screen.getByRole("textbox", { name: "正式对话草稿" })).toHaveValue("");
  expect(api.updateAssistantConversation).toHaveBeenCalledTimes(2);
  expect(api.sendWorkspaceAssistantPlanTurn).not.toHaveBeenCalled();
});

it("waits for the matching draft and appends a card to its existing text without touching another draft", async () => {
  seed(draftA, "A 保留的草稿", 1);
  seed(draftB, "B 已写的要求", 1);
  const view = render(<Workbench draftId={draftB} activeDraft={draftA} starterId="event-recap" />);
  const gallery = screen.getByRole("region", { name: "口播与画面包装" });
  const card = within(gallery).getByRole("button", { name: /时尚大字混排/ });
  await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue("A 保留的草稿"));
  expect(card).toBeDisabled();
  fireEvent.click(card);
  expect(api.updateAssistantConversation).not.toHaveBeenCalled();

  view.rerender(<Workbench draftId={draftB} starterId="event-recap" />);
  await waitFor(() => expect(card).toBeEnabled());
  expect(screen.getByRole("textbox")).toHaveValue("B 已写的要求");
  fireEvent.click(card);
  const expected = `B 已写的要求\n\n${packagingPrompt}`;
  expect(screen.getByRole("textbox")).toHaveValue(expected);
  await waitFor(() => expect(stored.get(draftB)?.draft_text).toBe(expected));
  expect(stored.get(draftA)?.draft_text).toBe("A 保留的草稿");
  expect(api.sendWorkspaceAssistantPlanTurn).not.toHaveBeenCalled();
});
