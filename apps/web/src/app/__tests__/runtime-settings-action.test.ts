import { describe, expect, it, vi } from "vitest";
import { redirect } from "next/navigation";
import { updateRuntimeSettings } from "@/lib/api.server";
import { ApiRequestError } from "@/lib/api/transport";
import { createVoiceProfileAction, setDefaultVoiceProfileAction, updateProductionProfileAction, updateRuntimeSettingsAction } from "../actions";

vi.mock("next/navigation", () => ({ redirect: vi.fn(() => { throw new Error("redirect"); }) }));
vi.mock("next/cache", () => ({ revalidatePath: vi.fn() }));
vi.mock("@/lib/api.server", () => ({ updateRuntimeSettings: vi.fn() }));

async function feedback(data: FormData) {
  await expect(updateRuntimeSettingsAction(data)).rejects.toThrow("redirect");
  const target = vi.mocked(redirect).mock.calls.at(-1)![0];
  const params = new URL(target, "http://localhost").searchParams;
  expect(params.get("toast")).toBe("error");
  expect(params.toString()).not.toContain("sensitive");
  return params.get("toast_message");
}

describe("设置保存反馈", () => {
  it("旧页面移除只核对原连接，不对新连接重试", async () => {
    const data = new FormData();
    data.set("settings_section", "model");
    data.set("llm_key_action", "delete");
    vi.mocked(updateRuntimeSettings).mockClear();
    expect(await feedback(data)).toContain("本次未更改");
    expect(updateRuntimeSettings).not.toHaveBeenCalled();
    data.set("expected_connection_revision", "original");
    vi.mocked(updateRuntimeSettings).mockRejectedValueOnce(new ApiRequestError(409,
      JSON.stringify({ detail: { error: "llm_connection_changed", message: "sensitive" } })));
    expect(await feedback(data)).toContain("核对最新连接");
    expect(updateRuntimeSettings).toHaveBeenCalledExactlyOnceWith({
      llm_key_action: "delete", expected_connection_revision: "original",
    });
  });
  it.each([false, true])("更换连接受阻，区分保存和移除密钥 %s", async removing => {
    const data = new FormData();
    if (removing) data.set("llm_key_action", "delete");
    vi.mocked(updateRuntimeSettings).mockRejectedValueOnce(new ApiRequestError(409,
      JSON.stringify({ detail: { error: "llm_connection_key_required", message: "sensitive" } })));
    expect(await feedback(data)).toContain(removing ? "密钥未移除" : "原连接已保留");
  });
  it("保存返回仍需恢复时不把连接误报为成功", async () => {
    const data = new FormData();
    data.set("settings_section", "model");
    data.set("expected_connection_revision", "original");
    vi.mocked(updateRuntimeSettings).mockResolvedValueOnce({
      connection_recovery_required: true,
    } as Awaited<ReturnType<typeof updateRuntimeSettings>>);
    expect(await feedback(data)).toContain("连接仍暂停");
  });
  it("恢复未完成时提示暂停，不展示服务原文", async () => {
    vi.mocked(updateRuntimeSettings).mockRejectedValueOnce(new ApiRequestError(503,
      JSON.stringify({detail:{error:"llm_connection_recovery_required",message:"sensitive"}})));
    expect(await feedback(new FormData())).toContain("连接已暂停");
  });
  it("已保存但未生效时不建议重新提交", async () => {
    vi.mocked(updateRuntimeSettings).mockRejectedValueOnce(new ApiRequestError(503,
      JSON.stringify({ detail: "配置已保存，运行重载失败；请检查运行状态。" })));
    expect(await feedback(new FormData())).toContain("已保存，暂未生效");
  });
  it.each([new ApiRequestError(409, "sensitive"), new Error("sensitive"),
    new ApiRequestError(503, '{"detail":"sensitive"}')])("未确认时不把错误详情发到页面地址", async error => {
    vi.mocked(updateRuntimeSettings).mockRejectedValueOnce(error);
    expect(await feedback(new FormData())).toContain("无法确认");
  });
  it.each([createVoiceProfileAction, setDefaultVoiceProfileAction, updateProductionProfileAction])(
    "其他设置缺少必填项时也不把字段名放进跳转地址", async action => {
      await expect(action(new FormData())).rejects.toThrow("redirect");
      const target = decodeURIComponent(vi.mocked(redirect).mock.calls.at(-1)![0]);
      expect(target).not.toMatch(/Missing|workspace_name|voice_profile_id/);
      expect(target).toContain("核对");
    },
  );
  it("本机目录填写错误不带出内部字段", async () => {
    const data = new FormData();
    data.set("video_output_path", "sensitive");
    expect(await feedback(data)).toContain("完整的目录路径");
    expect(vi.mocked(redirect).mock.calls.at(-1)![0]).not.toContain("video_output_path");
  });
});
