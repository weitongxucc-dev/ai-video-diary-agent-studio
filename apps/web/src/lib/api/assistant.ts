import { ensureLocalMemberIdentity, readLocalMemberToken } from "../local-member-auth";
import { isLocalAuthMode } from "../auth/routing";
import type { WorkspaceAssistantPlanTurnResponse, AssistantStreamEvent, AssistantConversation, AssistantConversationScope, AssistantCapabilities, AssistantTurnTrace } from '../types/assistant';
import type { MaterialAssistantSelection, MaterialAssistantTurnResponse } from '../types/materials';
import { creationPlanRequest, assistantStreamRequest } from './creation-transport';
import type { AssistantInputReceipt, AssistantVideoProbe, AssistantVideoRange } from '../types/assistant';
import { API_BASE, authorizedFetch } from './transport';

import type { AssistantTurnContent } from "../types/assistant";

// Existing task hosts checkpoint drafts before dispatch. Keep the exact same
// request id through that await, without sharing a mutable "current draft".
const pendingContent = new Map<string, AssistantTurnContent>();
export function bindTurnContent(conversationId: string, requestId: string, content: AssistantTurnContent) {
    const key = JSON.stringify([conversationId, requestId]);
    pendingContent.set(key, content);
    return () => pendingContent.delete(key);
}
export function turnContent(conversationId: string, requestId: string) {
    return pendingContent.get(JSON.stringify([conversationId, requestId]));
}

export async function enqueueAssistantInput(conversationId: string, input: AssistantTurnContent & {
    client_request_id: string; target_turn_id: string; message: string; mode: "steer" | "follow_up";
    expected_draft_version: number; expected_reference_version: number;
}): Promise<AssistantInputReceipt> {
    const result = await creationPlanRequest<{input: AssistantInputReceipt; draft_version: number}>(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/inputs`, {
        method: "POST", body: JSON.stringify(input),
    });
    return result.input;
}
export async function readAssistantInput(conversationId: string, inputId: string): Promise<AssistantInputReceipt | undefined> {
    const { items } = await creationPlanRequest<{ items: AssistantInputReceipt[] }>(
        `/api/assistant/conversations/${encodeURIComponent(conversationId)}/inputs`, { cache: "no-store" },
    );
    return items.find(item => item.input_id === inputId);
}
export function promoteAssistantInput(conversationId: string, inputId: string): Promise<AssistantInputReceipt> {
    return creationPlanRequest(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/inputs/${encodeURIComponent(inputId)}/promote`, { method: "POST" });
}
export function withdrawAssistantInput(conversationId: string, inputId: string): Promise<AssistantInputReceipt> {
    return creationPlanRequest(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/inputs/${encodeURIComponent(inputId)}/withdraw`, { method: "POST" });
}
export async function getCurrentAssistantConversation(scope: AssistantConversationScope): Promise<AssistantConversation> {
    if (typeof window !== "undefined" && isLocalAuthMode() && !readLocalMemberToken())
        await ensureLocalMemberIdentity();
    return creationPlanRequest<AssistantConversation>("/api/assistant/conversations/current", {
        method: "POST", body: JSON.stringify(scope),
    });
}
export async function createAssistantConversation(scope: AssistantConversationScope): Promise<AssistantConversation> {
    if (typeof window !== "undefined" && isLocalAuthMode() && !readLocalMemberToken())
        await ensureLocalMemberIdentity();
    return creationPlanRequest<AssistantConversation>("/api/assistant/conversations", {
        method: "POST", body: JSON.stringify(scope),
    });
}
export function listAssistantConversations(scope: AssistantConversationScope): Promise<{
    items: AssistantConversation[];
}> {
    const query = new URLSearchParams({ scope_kind: scope.scope_kind, scope_id: scope.scope_id });
    return creationPlanRequest(`/api/assistant/conversations?${query.toString()}`);
}
export function getAssistantConversation(conversationId: string, signal?: AbortSignal): Promise<AssistantConversation> {
    return creationPlanRequest(`/api/assistant/conversations/${encodeURIComponent(conversationId)}`, { signal });
}
export function readAssistantConversationRequest(conversationId: string, requestId: string, signal?: AbortSignal) {
    return creationPlanRequest<{
        conversation_id: string;
        client_request_id: string;
        expected_draft_version: number;
        request_context: Record<string, unknown>;
        outcome: "consumed" | "recovered";
        turn_id: string | null;
    }>(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/requests/${encodeURIComponent(requestId)}`, {
        signal, cache: "no-store",
    });
}
export function getAssistantTurnTrace(turnId: string, before?: number | null): Promise<AssistantTurnTrace> {
    const query = before == null ? "" : `?before=${encodeURIComponent(String(before))}`;
    return creationPlanRequest(`/api/assistant/turns/${encodeURIComponent(turnId)}/trace${query}`);
}
export function resumeAssistantConversation(conversationId: string): Promise<AssistantConversation> {
    return creationPlanRequest(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/resume`, {
        method: "POST",
    });
}
export function updateAssistantConversation(conversationId: string, update: {
    title?: string;
    draft_text?: string;
    expected_draft_version?: number;
    draft_write_id?: string;
    after_draft_write_id?: string;
}, options?: { keepalive: boolean }): Promise<AssistantConversation> {
    return creationPlanRequest(`/api/assistant/conversations/${encodeURIComponent(conversationId)}`, {
        method: "PATCH", body: JSON.stringify(update), keepalive: options?.keepalive,
    });
}
export function restoreUnpersistedAssistantTurnDraft(conversationId: string, input: {
    client_request_id: string;
    user_message: string;
    expected_draft_version: number;
}): Promise<{
    status: "restored" | "already_recovered" | "already_persisted";
    conversation: AssistantConversation;
}> {
    return creationPlanRequest(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/restore-unpersisted-turn`, {
        method: "POST", body: JSON.stringify(input),
    });
}
export function stopAssistantConversationTurn(conversationId: string, turnId: string): Promise<{
    turn_id: string;
    status: "stopping" | "stopped";
}> {
    return creationPlanRequest(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/stop`, {
        method: "POST", body: JSON.stringify({ turn_id: turnId }),
    });
}
export async function getAssistantCapabilities(signal?: AbortSignal): Promise<AssistantCapabilities> {
    if (typeof window !== "undefined" && isLocalAuthMode() && !readLocalMemberToken())
        await ensureLocalMemberIdentity();
    signal?.throwIfAborted();
    return creationPlanRequest("/api/assistant/capabilities", { signal });
}
export function getAssistantConversationReference(conversationId: string): Promise<import("../types").AssistantConversationReferenceState> {
    return creationPlanRequest(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/reference`);
}

function attachmentBase64(file: File) {
    return new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
        reader.onerror = () => reject(new Error("无法读取所选文件，请重新选择。"));
        reader.readAsDataURL(file);
    });
}

export async function attachAssistantTurnPdf(conversationId: string, file: File, expectedReferenceVersion: number) {
    if (file.size === 0 || file.size > 2 * 1024 * 1024 || !/\.pdf$/i.test(file.name)) {
        throw new Error("请选择非空的 PDF 文件，大小不超过 2 MiB。");
    }
    return creationPlanRequest<import("../types").AssistantConversationReferenceState>(
        `/api/assistant/conversations/${encodeURIComponent(conversationId)}/turn-pdf`, {
            method: "POST",
            body: JSON.stringify({
                filename: file.name, content_base64: await attachmentBase64(file),
                expected_reference_version: expectedReferenceVersion,
            }),
        });
}

export function getAssistantTurnVideoAvailability(conversationId: string, signal: AbortSignal) {
    return creationPlanRequest<{available: boolean; reason: string | null; probe: AssistantVideoProbe | null}>(
        `/api/assistant/conversations/${encodeURIComponent(conversationId)}/turn-video`, { signal },
    );
}

export async function submitAssistantTurnVideo(conversationId: string, file: File, expectedReferenceVersion: number,
    range: AssistantVideoRange, requestId: string, signal: AbortSignal) {
    if (!file.size || file.size > 4 * 1024 * 1024 || !/\.mp4$/i.test(file.name)) {
        throw new Error("请选择不超过 4 MiB 的 MP4 文件。");
    }
    return creationPlanRequest<AssistantVideoProbe>(
        `/api/assistant/conversations/${encodeURIComponent(conversationId)}/turn-video`, {
            method: "POST", signal,
            body: JSON.stringify({
                filename: file.name, content_base64: await attachmentBase64(file),
                client_request_id: requestId, expected_reference_version: expectedReferenceVersion, ...range,
            }),
        });
}

export function getAssistantVideoProbe(conversationId: string, probeId: string, signal: AbortSignal) {
    return creationPlanRequest<AssistantVideoProbe>(
        `/api/assistant/conversations/${encodeURIComponent(conversationId)}/turn-video/probes/${encodeURIComponent(probeId)}`,
        { signal, cache: "no-store" },
    );
}

export function attachAssistantTurnVideo(conversationId: string, probeId: string) {
    return creationPlanRequest<import("../types").AssistantConversationReferenceState>(
        `/api/assistant/conversations/${encodeURIComponent(conversationId)}/turn-video/probes/${encodeURIComponent(probeId)}/attach`,
        { method: "POST" },
    );
}

export async function getAssistantTurnVideo(conversationId: string, attachmentId: string, turnId: string | undefined, signal: AbortSignal) {
    const query = turnId ? `?turn_id=${encodeURIComponent(turnId)}` : "";
    const path = `/api/assistant/conversations/${encodeURIComponent(conversationId)}/turn-video/${encodeURIComponent(attachmentId)}${query}`;
    const response = await authorizedFetch(`${API_BASE}${path}`, { signal });
    if (!response.ok) {
        const {detail} = await response.json() as {detail?: string};
        throw new Error(detail ?? "本轮视频暂不可读取。");
    }
    return response.blob();
}

export function getAssistantTurnPdf(conversationId: string, attachmentId: string, turnId?: string, signal?: AbortSignal) {
    const query = turnId ? `?turn_id=${encodeURIComponent(turnId)}` : "";
    return creationPlanRequest<{pages: {locator: string; text: string}[]}>(
        `/api/assistant/conversations/${encodeURIComponent(conversationId)}/turn-pdf/${encodeURIComponent(attachmentId)}${query}`,
        { signal, cache: "no-store" },
    );
}
export function saveAssistantConversationReference(conversationId: string, selectedReference: import("../types").AssistantSavedReference | null, expectedReferenceVersion: number): Promise<import("../types").AssistantConversationReferenceState> {
    return creationPlanRequest(`/api/assistant/conversations/${encodeURIComponent(conversationId)}/reference`, {
        method: "PATCH", body: JSON.stringify({ selected_reference: selectedReference, expected_reference_version: expectedReferenceVersion }),
    });
}
export function sendWorkspaceAssistantPlanTurn(message: string, conversationId: string, clientRequestId: string, expectedDraftVersion: number, onEvent?: (event: AssistantStreamEvent) => void, profileReference?: {
    kind: "person" | "voice";
    profile_id: string;
    version: string;
} | null, knowledgeReference?: {
    knowledge_item_id: string;
    version: string;
    locator?: string;
} | null, expectedReferenceVersion?: number): Promise<WorkspaceAssistantPlanTurnResponse> {
    const input = { message, conversation_id: conversationId, client_request_id: clientRequestId,
        expected_draft_version: expectedDraftVersion, expected_reference_version: expectedReferenceVersion, ...(profileReference ? { selected_profile_reference: profileReference } : {}),
        ...(knowledgeReference ? { selected_knowledge_reference: knowledgeReference } : {}) };
    if (onEvent)
        return assistantStreamRequest<WorkspaceAssistantPlanTurnResponse>("/api/assistant/plan/turn", input, onEvent);
    return creationPlanRequest<WorkspaceAssistantPlanTurnResponse>("/api/assistant/plan/turn", { method: "POST", body: JSON.stringify(input) });
}
export function sendMaterialAssistantTurn(message: string, conversationId: string, selection: MaterialAssistantSelection | null, clientRequestId: string, expectedDraftVersion: number, onEvent: (event: AssistantStreamEvent) => void, expectedReferenceVersion?: number): Promise<MaterialAssistantTurnResponse> {
    return assistantStreamRequest<MaterialAssistantTurnResponse>("/api/assistant/material/turn", { ...turnContent(conversationId, clientRequestId), message, conversation_id: conversationId, selection, client_request_id: clientRequestId,
        expected_draft_version: expectedDraftVersion, expected_reference_version: expectedReferenceVersion }, onEvent);
}
