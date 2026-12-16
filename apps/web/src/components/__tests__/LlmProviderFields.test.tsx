import { describe, it, expect, vi } from "vitest";
import { render, fireEvent, screen, within } from "@testing-library/react";
import { LlmProviderFields } from "../LlmProviderFields";
import { LLM_PROVIDER_PRESETS } from "@/lib/llm-providers";

function renderFields(apiKeyConfigured: boolean, apiKeyObservation?: string, onSubmit = vi.fn()) {
  return render(
    <form id="test-llm-form" onSubmit={event => {
      event.preventDefault();
      onSubmit((event.nativeEvent as SubmitEvent).submitter);
    }}>
      <LlmProviderFields
        formId="test-llm-form"
        apiKeyConfigured={apiKeyConfigured}
        apiKeyObservation={apiKeyObservation}
        baseUrl="https://api.minimax.io/v1"
        model="MiniMax-M3"
        provider="minimax"
      />
      <button type="submit">保存连接设置</button>
    </form>,
  );
}

describe("LlmProviderFields 删除密钥", () => {
  it("返回已保存的服务商时恢复原地址，密钥输入不跨服务商", () => {
    renderFields(true);
    const address = screen.getByLabelText("模型服务地址");
    expect(address).toHaveValue("https://api.minimax.io/v1");
    fireEvent.change(address, { target: { value: "https://example.com/custom/v1" } });
    expect(address).toHaveValue("https://example.com/custom/v1");
    fireEvent.change(screen.getByLabelText("连接密钥"), { target: { value: "synthetic-draft-key" } });
    expect(screen.getByText(/切换服务商会清空/)).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "模型服务" }));
    fireEvent.click(screen.getByRole("option", { name: "DeepSeek" }));
    expect(address).toHaveValue("https://api.deepseek.com");
    expect(screen.getByLabelText("连接密钥")).toHaveValue("");
    expect(screen.queryByText(/切换服务商会清空/)).toBeNull();
    expect(screen.getByRole("button", { name: "选择模型" })).toHaveTextContent("deepseek-flash");
    fireEvent.click(screen.getByRole("button", { name: "模型服务" }));
    fireEvent.click(screen.getByRole("option", { name: "MiniMax" }));
    expect(address).toHaveValue("https://api.minimax.io/v1");
    expect(screen.getByRole("button", { name: "选择模型" })).toHaveTextContent("MiniMax-M3");
  });
  it("同一服务商改地址不会捎带已输入的密钥或显示原连接的移除操作", () => {
    const { container } = renderFields(true);
    const address = screen.getByLabelText("模型服务地址");
    const original = address.getAttribute("value");
    const key = () => container.querySelector<HTMLInputElement>('input[name="llm_api_key"]')!;
    fireEvent.change(key(), { target: { value: "synthetic-draft" } });
    fireEvent.change(address, { target: { value: "https://api.minimax.io/different" } });
    expect(new FormData(key().form!).get("llm_api_key")).toBe("");
    expect(screen.queryByRole("button", { name: "移除密钥" })).toBeNull();
    fireEvent.change(address, { target: { value: original } });
    expect(key()).toHaveValue("");
    expect(screen.getByRole("button", { name: "移除密钥" })).toBeVisible();
  });

  it("keeps ordinary saves separate and submits deletion only from the explicit confirmation", () => {
    const submitted = vi.fn();
    renderFields(true, undefined, submitted);
    const remove = screen.getByRole("button", { name: "移除密钥" });
    const save = screen.getByRole("button", { name: "保存连接设置" });

    fireEvent.click(save);
    expect(submitted.mock.calls[0][0]).toBe(save);

    fireEvent.click(remove);
    const dialog = screen.getByRole("alertdialog", { name: "删除连接密钥" });
    expect(remove).toBeInTheDocument();
    expect(submitted).toHaveBeenCalledTimes(1);
    const confirm = within(dialog).getByRole("button", { name: "确认删除密钥" });
    fireEvent.click(confirm);
    expect(submitted.mock.calls[1][0]).toBe(confirm);
    expect(confirm).toHaveAttribute("name", "llm_key_action");
    expect(confirm).toHaveAttribute("value", "delete");
  });

  it("取消后不再带删除动作", () => {
    const submitted = vi.fn();
    renderFields(true, undefined, submitted);
    fireEvent.click(screen.getByRole("button", { name: "移除密钥" }));
    fireEvent.click(screen.getByRole("button", { name: "取消" }));

    expect(screen.queryByRole("button", { name: "确认删除密钥" })).not.toBeInTheDocument();
    expect(submitted).not.toHaveBeenCalled();
  });

  it("没配置密钥时不出现删除入口", () => {
    renderFields(false);

    expect(screen.queryByRole("button", { name: "移除密钥" })).toBeNull();
  });

  it.each(["状态未知", "暂不可读取"])("%s 时保留明确确认的删除入口", apiKeyObservation => {
    const form = renderFields(false, apiKeyObservation).container.querySelector("form")!;
    expect(screen.queryByText(apiKeyObservation)).toBeNull();
    expect(screen.getByLabelText("连接密钥")).toHaveAttribute("placeholder", "留空保留当前密钥");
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
    expect(screen.getByRole("button", { name: "选择模型" })).toHaveTextContent("qwen3.5-plus");
    expect(screen.getByText(/使用云端模型可能产生费用/)).toBeInTheDocument();
  });
});

it("uses a single selected model, allows custom models, and never submits on selection", () => {
  const submit = vi.fn();
  const form = renderFields(false, undefined, submit).container.querySelector("form")!;
  fireEvent.click(screen.getByRole("button", {name: "模型服务"}));
  fireEvent.click(screen.getByRole("option", {name: "DeepSeek"}));
  expect(new FormData(form).getAll("llm_model")).toEqual(["deepseek-flash"]);
  fireEvent.click(screen.getByRole("button", {name: "选择模型"}));
  fireEvent.click(screen.getByRole("option", {name: "其他模型"}));
  fireEvent.change(screen.getByLabelText("模型"), {target: {value: "custom-name"}});
  expect(new FormData(form).getAll("llm_model")).toEqual(["custom-name"]);
  fireEvent.click(screen.getByRole("button", {name: "选择模型"}));
  fireEvent.click(screen.getByRole("option", {name: "deepseek-flash"}));
  expect(new FormData(form).getAll("llm_model")).toEqual(["deepseek-flash"]);
  expect(submit).not.toHaveBeenCalled();
});
