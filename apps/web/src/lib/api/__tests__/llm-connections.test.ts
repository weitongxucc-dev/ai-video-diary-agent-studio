import { beforeEach, expect, it, vi } from "vitest";
import { listLlmConnections, readLlmConnectionModels, updateLlmConnection } from "../llm-connections";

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

it("saves additional models together and exposes the returned capabilities for each model", async () => {
  const models = [
    { id: "deepseek-flash", name: "DeepSeek V4.1 Flash", thinking_levels: ["off", "low", "high", "max"] },
    { id: "deepseek-v4-pro", name: "DeepSeek V4 Pro", thinking_levels: ["off", "high", "max"] },
  ];
  const input = {
    action: "save" as const, provider: "deepseek", expected_revision: "opened",
    model: "deepseek-flash", additional_models: ["deepseek-v4-pro"],
  };
  request.mockResolvedValueOnce(Response.json({ items: [{
    connection_id: "deepseek", provider: "deepseek", base_url: "https://api.deepseek.com",
    revision: "saved", model: input.model, configured: true, models, directory_available: true,
  }] }));

  const { items: [connection] } = await updateLlmConnection(input);
  expect(request.mock.calls[0][1].body).toBe(JSON.stringify(input));
  expect(connection.models).toEqual(models);
  expect(connection.directory_available).toBe(true);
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

it("requests only the saved connection identity, revision and model, and rejects mismatched directory responses", async () => {
  const connection = { connection_id: "deepseek", revision: "saved", model: "deepseek-flash" };
  const signal = new AbortController().signal;
  const result = { connection_id: "deepseek", revision: "saved", models: ["deepseek-directory-model"] };
  request.mockResolvedValueOnce(Response.json(result));
  await expect(readLlmConnectionModels(connection, signal)).resolves.toEqual(result);
  expect(request).toHaveBeenCalledExactlyOnceWith("/api/settings/llm-connections/models", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(connection),
    signal,
  });
  request.mockResolvedValueOnce(Response.json({ ...result, revision: "other" }));
  await expect(readLlmConnectionModels(connection)).rejects.toThrow("暂时无法核对模型目录。");
  request.mockResolvedValueOnce(Response.json({ detail: "private upstream error" }, { status: 503 }));
  await expect(readLlmConnectionModels(connection)).rejects.toMatchObject({
    status: 503,
    message: "暂时无法读取模型目录。",
  });
});
