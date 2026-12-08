import { describe, it, expect } from "vitest";
import { render, fireEvent, screen } from "@testing-library/react";
import { LlmProviderFields } from "../LlmProviderFields";
import { LLM_PROVIDER_PRESETS } from "@/lib/llm-providers";

function renderFields(apiKeyConfigured: boolean, apiKeyObservation?: string) {
  return render(
    <form onSubmit={event => event.preventDefault()}>
      <LlmProviderFields
        apiKeyConfigured={apiKeyConfigured}
        apiKeyObservation={apiKeyObservation}
        baseUrl="https://api.minimax.io/v1"
        model="MiniMax-M3"
        provider="minimax"
      />
    </form>,
  );
}

describe("LlmProviderFields 删除密钥", () => {
  it("保留已有国际地址，主动选择 MiniMax 才填国内默认", () => {
    renderFields(true);
    const address = screen.getByLabelText("模型服务地址");
    expect(address).toHaveValue("https://api.minimax.io/v1");
    fireEvent.change(address, { target: { value: "https://example.com/custom/v1" } });
    expect(address).toHaveValue("https://example.com/custom/v1");
    fireEvent.click(screen.getByRole("button", { name: "模型服务" }));
    fireEvent.click(screen.getByRole("option", { name: "DeepSeek" }));
    expect(address).toHaveValue("https://api.deepseek.com");
    fireEvent.click(screen.getByRole("button", { name: "模型服务" }));
    fireEvent.click(screen.getByRole("option", { name: "MiniMax" }));
    expect(address).toHaveValue("https://api.minimax.cn/v1");
    expect(screen.getByLabelText("模型")).toHaveValue("MiniMax-M3");
  });
  it("已配置时才给删除入口，且要点两次才真的带删除动作", () => {
    const form = renderFields(true).container.querySelector("form")!;

    expect(form.querySelector('[name="llm_key_action"]')).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "移除密钥" }));
    fireEvent.click(screen.getByRole("button", { name: "确认删除密钥" }));
    const action = form.querySelector<HTMLButtonElement>('[name="llm_key_action"]');
    expect(action?.getAttribute("value")).toBe("delete");
  });

  it("取消后不再带删除动作", () => {
    const form = renderFields(true).container.querySelector("form")!;

    fireEvent.click(screen.getByRole("button", { name: "移除密钥" }));
    fireEvent.click(screen.getByRole("button", { name: "取消" }));

    expect(form.querySelector('[name="llm_key_action"]')).toBeNull();
  });

  it("没配置密钥时不出现删除入口", () => {
    renderFields(false);

    expect(screen.queryByRole("button", { name: "移除密钥" })).toBeNull();
  });

  it.each(["状态未知", "暂不可读取"])("%s 时保留明确确认的删除入口", apiKeyObservation => {
    const form = renderFields(false, apiKeyObservation).container.querySelector("form")!;
    expect(screen.getByText(apiKeyObservation)).toBeInTheDocument();
    expect(screen.getByLabelText("模型 API Key")).toHaveAttribute("placeholder", "留空保留当前密钥");
    expect(form.querySelector('[name="llm_key_action"]')).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "移除密钥" }));
    expect(screen.getByRole("button", { name: "确认删除密钥" })).toBeInTheDocument();
  });

  it("提供主流兼容接口预设，并允许切换到通义千问", () => {
    renderFields(false);

    fireEvent.click(screen.getByRole("button", { name: "模型服务" }));
    for (const preset of LLM_PROVIDER_PRESETS) {
      expect(screen.getByRole("option", { name: preset.label })).toBeInTheDocument();
    }
    fireEvent.click(screen.getByRole("option", { name: "通义千问 · DashScope" }));

    expect(screen.getByLabelText("模型服务地址")).toHaveValue("https://dashscope.aliyuncs.com/compatible-mode/v1");
    expect(screen.getByLabelText("模型")).toHaveValue("qwen3.5-plus");
    expect(screen.getByText(/保存只记录连接配置/)).toBeInTheDocument();
  });
});
