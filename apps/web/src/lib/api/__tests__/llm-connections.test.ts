import { beforeEach, expect, it, vi } from "vitest";
import { listLlmConnections, updateLlmConnection } from "../llm-connections";

const request = vi.hoisted(() => vi.fn());

vi.mock("../transport", async importOriginal => ({
  ...await importOriginal<typeof import("../transport")>(),
  API_BASE: "",
  authorizedFetch: request,
}));

beforeEach(() => request.mockReset());

it("uses the same scoped endpoint for reading and for one revision-bound removal", async () => {
  request.mockResolvedValueOnce(Response.json({ items: [] })).mockResolvedValueOnce(Response.json({ items: [] }));
  const signal = new AbortController().signal;
  await expect(listLlmConnections(signal)).resolves.toEqual({ items: [] });
  await updateLlmConnection({ action: "delete", provider: "deepseek", expected_revision: "opened" }, signal);
  expect(request).toHaveBeenNthCalledWith(1, "/api/settings/llm-connections", { signal });
  expect(request).toHaveBeenNthCalledWith(2, "/api/settings/llm-connections", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action: "delete", provider: "deepseek", expected_revision: "opened" }),
    signal,
  });
});

it("preserves rejection status without passing server text to settings or task consumers", async () => {
  request.mockResolvedValueOnce(new Response("internal credential-service diagnostic", { status: 403 }));
  await expect(listLlmConnections()).rejects.toMatchObject({ status: 403, message: "暂时无法核对额外连接。" });
});

it("offers credential repair only for a confirmed recovery requirement", async () => {
  request.mockResolvedValueOnce(Response.json({ detail: {
    error: "llm_connection_recovery_required", message: "private diagnostic",
  } }, { status: 409 }));
  await expect(updateLlmConnection({action: "save", provider: "minimax", expected_revision: "rev"}))
    .rejects.toMatchObject({status: 409, message: expect.stringMatching(/重新填写密钥.*移除/)});
});
