import { afterEach, describe, expect, it, vi } from "vitest";
import { SourceApiError, importKnowledgeFile, listSourceItems, sourceErrorMessage } from "../source-api";

afterEach(() => vi.unstubAllGlobals());

describe("source API client", () => {
  it("keeps a connector filter in the real endpoint request", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ items: [], total_count: 0 }), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    await listSourceItems("connector 1");
    expect(fetchMock).toHaveBeenCalledWith("/api/source-items?connector_id=connector%201", expect.objectContaining({ cache: "no-store" }));
  });

  it("preserves the server's file-validation reason and status", async () => {
    const detail = "PDF 解析失败，请确认文件能正常打开。";
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ detail }, { status: 422 })));
    await expect(importKnowledgeFile({ filename: "broken.pdf", content_base64: "ZmlsZQ==", use_state: "available" }))
      .rejects.toMatchObject({ status: 422, message: detail });
  });

  it.each([
    [401, "authentication_required", "需要登录后才能访问此信息源。"],
    [403, "access_denied", "当前账号无权限访问此信息源。"],
    [429, "rate_limited", "信息源被限流，请稍后重试。"],
    [501, "capability_unavailable", "此平台尚未支持。"],
  ])("maps %s to a visible repair state", (status, code, expected) => {
    expect(sourceErrorMessage(new SourceApiError("backend detail", status, { code }))).toBe(expected);
  });

  it("uses the operation recovery message for unknown service failures", () => {
    const failure = new SourceApiError("UNKNOWN_CODE {synthetic_payload}", 503);
    expect(sourceErrorMessage(failure, "暂时无法读取这份资料。")).toBe("暂时无法读取这份资料。");
  });
});
