import { fireEvent, render, screen, within } from "@testing-library/react";
import type { AnchorHTMLAttributes, ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { RuntimeSettings } from "@/lib/types";

const api = vi.hoisted(() => ({
  getRuntimeSettings: vi.fn(),
  getLocalModels: vi.fn(),
  getProductionFoundation: vi.fn(),
  getVoiceProfiles: vi.fn(),
  refresh: vi.fn(),
}));
vi.mock("@/lib/api.server", () => api);
vi.mock("@/app/actions", () => ({
  createVoiceProfileAction: vi.fn(),
  setDefaultVoiceProfileAction: vi.fn(),
  updateProductionProfileAction: vi.fn(),
  updateRuntimeSettingsAction: vi.fn(),
}));
vi.mock("next/link", () => ({
  default: ({ children, href, ...props }: AnchorHTMLAttributes<HTMLAnchorElement>) => (
    <a href={href} {...props}>{children}</a>
  ),
}));
vi.mock("@/components/AppShell", () => ({
  AppShell: ({ children, inspector }: { children: ReactNode; inspector?: ReactNode }) => (
    <><div>{children}</div>{inspector ? <aside aria-label="设置状态">{inspector}</aside> : null}</>
  ),
}));
vi.mock("@/components/FormErrorBanner", () => ({
  FormErrorBanner: ({ children }: { children: ReactNode }) => <form>{children}</form>,
}));
vi.mock("@/components/DirectoryPickerButton", () => ({ DirectoryPickerButton: ({ kind = "directory", targetName }: { kind?: string; targetName: string }) => <button data-picker-kind={kind} data-target={targetName}>选择{kind === "file" ? "文件" : "目录"}</button> }));
vi.mock("next/navigation", async (importOriginal) => ({
  ...await importOriginal<typeof import("next/navigation")>(),
  useRouter: () => ({ refresh: api.refresh }),
}));

vi.mock("@/components/PeopleAndVoiceWorkspace", () => ({
  PeopleAndVoiceWorkspace: ({ initialView }: { initialView: string }) => <div>档案管理入口 {initialView}</div>,
}));

import SettingsPage from "@/app/settings/page";
import { chooseSelectValue } from "@/components/__tests__/select-interaction";

/**
 * The backend shape under test is exactly what the real service returns:
 * the four-tier label arrives as the `LLM_SERVICE_STATE` row of
 * `/api/settings/runtime`, and `status.llm` stays the old two-field shape.
 */
const SECRET = "sk-synthetic-not-a-real-key-000111222333";

function runtimeWithServiceState(serviceState: string | undefined, llmConfigured = true): RuntimeSettings {
  return {
    settings: [
      { name: "LLM_PROVIDER", configured: true, value: "minimax", secret: false },
      { name: "LLM_API_KEY", configured: llmConfigured, value: llmConfigured ? "已填写" : "未填写", secret: true },
      { name: "LLM_BASE_URL", configured: true, value: "https://api.minimax.io/v1", secret: false },
      { name: "LLM_MODEL", configured: true, value: "MiniMax-M3", secret: false },
      ...(serviceState === undefined
        ? []
        : [{ name: "LLM_SERVICE_STATE", configured: true, value: serviceState, secret: false }]),
    ],
    status: {
      llm: {
        provider: "minimax",
        configured: llmConfigured,
        model: "MiniMax-M3",
        base_url: "https://api.minimax.io/v1",
      },
      obsidian: { configured: false, exists: false, path: null, markdown_count: null },
      product_hunt: { configured: false, api_url: "" },
      external_sources: { configured: false, urls: [] },
      hermes_radar: {
        configured: false, exists: false, path: null, latest_report: null,
        total_count: 0, product_hunt_count: 0, watcha_count: 0,
      },
      video: {
        inbox_path: "", output_path: "", inbox_exists: false, output_exists: false,
        pending_count: 0, ffmpeg_available: false,
      },
      storage: { database_path: "", database_exists: false },
      asr: {
        provider: "tencent", configured: false, region: "ap-shanghai",
        engine_model_type: "16k_zh_en", max_local_audio_mb: 0,
        local_whisper_configured: false, local_whisper_python_path: null,
        local_whisper_model_path: null,
      },
    },
  } as RuntimeSettings;
}

/** The page is an async server component: await it, then render the tree. */
async function renderSettings() {
  return render(await SettingsPage({}));
}

beforeEach(() => {
  api.getRuntimeSettings.mockReset();
  api.getLocalModels.mockReset();
  api.getProductionFoundation.mockReset();
  api.getVoiceProfiles.mockReset();
  api.getLocalModels.mockResolvedValue({ models: [] });
  api.getProductionFoundation.mockResolvedValue(null);
  api.getVoiceProfiles.mockResolvedValue({ voices: [], total_count: 0 });
});

it("独立试用只展示已有型号和管理位置，不要求重填或修改连接", async () => {
  vi.stubEnv("AI_VIDEO_DIARY_READ_ONLY_WORKSPACE_CONFIG_ROOT", "/fixture/connections");
  try {
    const observed = runtimeWithServiceState("密钥状态未知", false);
    api.getRuntimeSettings.mockResolvedValue({ ...observed, connection_revision: "opened" });
    await renderSettings();
    expect(screen.getByText(/试用版沿用/)).toHaveTextContent(/原版/);
    expect(screen.getByText("MiniMax-M3")).toBeVisible();
    expect(screen.queryByRole("button", { name: /保存连接|添加连接|移除密钥/ })).toBeNull();
    expect(document.querySelector('input[name="llm_api_key"]')).toBeNull();
    expect(document.body.textContent).not.toMatch(/fixture\/connections|服务可用/);
  } finally {
    vi.unstubAllEnvs();
  }
});

describe("SettingsPage · LLM 服务状态徽章四档", () => {
  it("无已确认服务商时，留空保存不提交推测的默认连接", async () => {
    const observed = runtimeWithServiceState("密钥状态未知", false);
    for (const field of observed.settings) {
      if (["LLM_PROVIDER", "LLM_MODEL", "LLM_BASE_URL"].includes(field.name)) {
        field.configured = false;
        field.value = null;
      }
      if (field.name === "LLM_API_KEY") field.value = "状态未知";
    }
    api.getRuntimeSettings.mockResolvedValue({ ...observed, connection_revision: "opened" });
    await renderSettings();
    expect(screen.getByRole("button", { name: "模型服务" })).toHaveTextContent("保留当前服务商");
    const form = screen.getByLabelText("模型服务地址").closest("form")!;
    const original = new FormData(form);
    expect(original.get("expected_connection_revision")).toBe("opened");
    for (const name of ["llm_provider", "llm_model", "llm_base_url", "llm_api_key"]) {
      expect(original.has(name)).toBe(false);
    }
    fireEvent.click(screen.getByRole("button", { name: "模型服务" }));
    fireEvent.click(screen.getByRole("option", { name: "MiniMax" }));
    const chosen = new FormData(form);
    expect(chosen.get("llm_provider")).toBe("minimax");
    expect(chosen.get("llm_base_url")).toBe("https://api.minimax.cn/v1");
    expect(chosen.get("llm_model")).toBe("MiniMax-M3");
    expect(screen.getByLabelText("连接密钥")).toBeEnabled();
  });

  it("新配置回填国内默认，同时已有国际地址原样保留", async () => {
    const existing = runtimeWithServiceState("已填写，未验证");
    api.getRuntimeSettings.mockResolvedValue(existing);
    const view = await renderSettings();
    expect(screen.getByLabelText("模型服务地址")).toHaveValue("https://api.minimax.io/v1");
    view.unmount();
    const fresh = runtimeWithServiceState("未填写", false);
    fresh.settings = [];
    api.getRuntimeSettings.mockResolvedValue(fresh);
    await renderSettings();
    expect(screen.getByLabelText("模型服务地址")).toHaveValue("https://api.minimax.cn/v1");
  });
  it("服务真的失败时不许显示绿色「已配置」", async () => {
    // B03 回归线：后端已经记下一次真实失败，但字段仍然「填了」。
    // 用户今天看到的必须不是绿色「已配置」。
    api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("失败"));
    await renderSettings();
    const node = screen.getByTestId("llm-service-badge");
    expect(node).toHaveTextContent("失败");
    expect(node.textContent).not.toContain("已配置");
    expect(node.className).not.toContain("is-ready");
  });

  it("已填写但没有真实观测时不许染绿", async () => {
    api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("已填写，未验证"));
    await renderSettings();
    const node = screen.getByTestId("llm-service-badge");
    expect(node).toHaveTextContent("已配置·待验证");
    expect(node.className).not.toContain("is-ready");
    expect(node.textContent).not.toContain("可用");
  });

  it("只有真实观测到成功才显示可用并染绿", async () => {
    api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("可用"));
    await renderSettings();
    const node = screen.getByTestId("llm-service-badge");
    expect(node).toHaveTextContent("最近调用成功");
    expect(node.className).toContain("is-ready");
  });

  it("未填写时说明缺什么，并给下一步", async () => {
    api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("未填写", false));
    await renderSettings();
    const node = screen.getByTestId("llm-service-badge");
    expect(node).toHaveTextContent("未配置");
    const detail = screen.getByTestId("llm-service-detail");
    expect(detail).toHaveTextContent("连接密钥");
  });

  it("接不到后端状态线时如实说接不到，不拿 configured 硬凑四档", async () => {
    // 字段是填了的（configured=true），但没有 LLM_SERVICE_STATE 这一行。
    api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState(undefined));
    await renderSettings();
    const node = screen.getByTestId("llm-service-badge");
    expect(node).toHaveTextContent("暂时无法读取连接状态");
    expect(node.className).not.toContain("is-ready");
    expect(node.textContent).not.toContain("可用");
    expect(node.textContent).not.toContain("已填写，未验证");
  });

  it("失败时后端没给原因就不许编原因", async () => {
    api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("失败"));
    await renderSettings();
    const detail = screen.getByTestId("llm-service-detail");
    expect(detail).toHaveTextContent("暂时无法确认原因");
    // 不许把某个具体失败原因当成已知事实编上去
    expect(detail.textContent).not.toContain("拒绝了这把密钥");
    expect(detail.textContent).not.toContain("超时");
    expect(detail.textContent).not.toContain("地址填错");
  });

  it("按已知原因提供恢复动作，不显示服务错误原文", async () => {
    const runtime = runtimeWithServiceState("失败");
    runtime.settings.push(
      { name: "LLM_SERVICE_CAUSE", configured: true, value: "address_unreachable", secret: false },
      { name: "LLM_SERVICE_DETAIL", configured: true, value: "private-fixture-connection-error", secret: false },
      { name: "LLM_SERVICE_REPAIR_ACTION", configured: true, value: "/api/internal/connection", secret: false },
    );
    api.getRuntimeSettings.mockResolvedValue(runtime);
    await renderSettings();
    expect(screen.getByTestId("llm-service-detail")).toHaveTextContent("最近一次调用无法连接到服务。");
    expect(screen.getByTestId("llm-service-detail")).toHaveTextContent("请核对连接地址");
    expect(screen.getByTestId("llm-service-detail")).not.toHaveTextContent(/private-fixture|\/api\/internal/);
    expect(screen.getByTestId("llm-service-badge")).not.toHaveAttribute("title", expect.stringContaining("private-fixture"));
    expect(screen.getByTestId("llm-service-badge").className).not.toContain("is-ready");
  });

  it("任何形态下都不许显示密钥本身", async () => {
    api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("可用"));
    const { container } = await renderSettings();
    screen.getByTestId("llm-service-badge");
    expect(container.innerHTML).not.toContain(SECRET);
    expect(document.body.textContent ?? "").not.toContain(SECRET);
    expect(document.body.textContent ?? "").not.toMatch(/sk-[A-Za-z0-9_-]{8,}/);
  });

  it("四档文案与用户下一步的对照在各档都可读", async () => {
    for (const [state, expectedTone] of [
      ["未填写", "missing"],
      ["已填写，未验证", "unverified"],
      ["可用", "available"],
      ["失败", "failed"],
    ] as const) {
      api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState(state));
      const view = await renderSettings();
      const node = screen.getByTestId("llm-service-badge");
      expect(node.getAttribute("data-llm-service-state")).toBe(expectedTone);
      const detail = within(view.container).getByTestId("llm-service-detail");
      expect(detail.textContent?.trim().length ?? 0).toBeGreaterThan(0);
      view.unmount();
    }
  });
});


it("routes SQLite, executable and model paths to file pickers while retaining directory pickers", async () => {
  api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("已填写，未验证"));
  const view = render(await SettingsPage({ searchParams: Promise.resolve({ section: "paths" }) }));
  for (const name of ["database_path", "understanding_runtime_python_path", "native_ocr_worker_path"]) {
    expect(view.container.querySelector(`[data-target="${name}"]`)).toHaveAttribute("data-picker-kind", "file");
  }
  expect(view.container.querySelector('[data-target="video_inbox_path"]')).toHaveAttribute("data-picker-kind", "directory");
  view.unmount();
  const asr = render(await SettingsPage({ searchParams: Promise.resolve({ section: "asr" }) }));
  for (const name of ["local_whisper_python_path", "local_whisper_cli_path", "local_whisper_model_path"]) {
    expect(asr.container.querySelector(`[data-target="${name}"]`)).toHaveAttribute("data-picker-kind", "file");
  }
});

it("only shows and submits fields for the selected speech provider and local engine", async () => {
  api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("已填写，未验证"));
  render(await SettingsPage({ searchParams: Promise.resolve({ section: "asr" }) }));
  const provider = screen.getByRole("combobox", { name: "转写方式" });
  const form = provider.closest("form")!;
  const submitted = () => new FormData(form);
  const advanced = screen.queryByText("高级诊断与连接细节", { exact: true });
  if (advanced) fireEvent.click(advanced);

  expect(screen.getByLabelText("Python 程序文件")).toBeVisible();
  expect(screen.getByLabelText("whisper.cpp 程序")).not.toBeVisible();
  expect(screen.getByLabelText("腾讯云区域")).not.toBeVisible();
  expect(submitted().has("tencentcloud_asr_region")).toBe(false);
  fireEvent.change(screen.getByLabelText("Python 程序文件"), { target: { value: "/fixture/python" } });

  await chooseSelectValue(screen.getByRole("combobox", { name: "本地运行方式" }), "whisper_cpp");
  expect(screen.getByLabelText("whisper.cpp 程序")).toBeVisible();
  expect(screen.getByLabelText("听写模型文件")).toHaveAttribute("placeholder", expect.stringContaining(".bin"));
  expect(submitted().has("local_whisper_python_path")).toBe(false);

  await chooseSelectValue(provider, "tencentcloud");
  expect(screen.getByLabelText("腾讯云区域")).toBeVisible();
  expect(screen.getByLabelText("腾讯云引擎")).toBeVisible();
  expect(screen.getByText(/听写时会把音频发送到腾讯云/)).toBeVisible();
  expect(submitted().has("local_whisper_cli_path")).toBe(false);
  expect(submitted().has("local_whisper_model_path")).toBe(false);

  await chooseSelectValue(provider, "local_whisper");
  await chooseSelectValue(screen.getByRole("combobox", { name: "本地运行方式" }), "openai_whisper");
  expect(screen.getByLabelText("Python 程序文件")).toHaveValue("/fixture/python");
  expect(screen.getByLabelText("听写模型文件")).toHaveAttribute("placeholder", expect.stringContaining(".pt"));
});

it("keeps first-use sending and credential explanations while folding repeated status diagnostics", async () => {
  api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("已填写，未验证"));
  await renderSettings();
  expect(screen.getByText(/仅发送相关文字，不发送原视频/)).toBeVisible();
  expect(screen.getByText("仅保存在这台电脑，不会显示完整内容。")).toBeVisible();
  const detail = screen.getByTestId("llm-service-detail");
  expect(detail).not.toBeVisible();
  expect(detail.closest("details")).not.toHaveAttribute("open");
});
it("describes storage locations and saving without claiming that files were moved or verified", async () => {
  const runtime = runtimeWithServiceState("已填写，未验证");
  runtime.settings.push({ name: "DATABASE_PATH", value: "/fixture/current.sqlite3", secret: false, configured: true });
  runtime.status.video.inbox_exists = true;
  runtime.status.video.output_exists = false;
  api.getRuntimeSettings.mockResolvedValue(runtime);
  render(await SettingsPage({ searchParams: Promise.resolve({ section: "paths" }) }));

  const database = screen.getByLabelText("数据库文件");
  const inbox = screen.getByLabelText("视频待处理目录");
  expect(database).toHaveValue("/fixture/current.sqlite3");
  expect(database).toHaveAttribute("title", expect.stringContaining("文件的完整路径"));
  expect(inbox).toHaveAttribute("title", expect.stringContaining("文件夹的完整路径"));
  expect(screen.getByText(/保存只更改使用位置，不会搬迁现有数据/)).toBeVisible();

  const save = screen.getByRole("button", { name: "保存配置" });
  const form = save.closest("form")!;
  expect(save).toBeEnabled();
  expect(within(form).getByText("更改保存后，本地服务会使用新位置。")).toBeVisible();
  expect(within(form).getByText("本地模型安装与诊断").closest("details")).not.toHaveAttribute("open");
  expect(form).not.toHaveTextContent(/SQLite|Vault 根目录|10\.7 检测|subtitle \/ cover \/ video|自动扫描|密钥留空/);

  const storageStatus = within(screen.getByRole("complementary", { name: "设置状态" }));
  expect(storageStatus.getByText("已找到目录")).toBeVisible();
  expect(storageStatus.getByText("未找到目录")).toBeVisible();
  const guidance = within(screen.getByRole("complementary", { name: "当前设置说明" }));
  expect(guidance.getByText("有目录未找到")).toBeVisible();
  expect(guidance.getByRole("link", { name: "检查运行情况" })).toHaveAttribute("href", "/health");
  expect(guidance.queryByText("目录可用")).toBeNull();
});

it("offers a read-only retry when connection settings fail to load and restores the saved provider", async () => {
  api.getRuntimeSettings.mockRejectedValueOnce(new Error("fixture offline"));
  const view = await renderSettings();
  expect(screen.getByRole("alert")).toHaveTextContent("暂时无法核对当前连接");
  expect(view.container).not.toHaveTextContent(/MiniMax|未配置|fixture offline/);
  expect(screen.queryByRole("button", { name: "模型服务" })).toBeNull();
  expect(screen.queryByLabelText("连接密钥")).toBeNull();
  expect(screen.queryByRole("button", { name: "保存连接" })).toBeNull();
  expect(screen.queryByRole("button", { name: "移除密钥" })).toBeNull();
  const status = within(screen.getByRole("complementary", { name: "设置状态" }));
  expect(status.queryByText("未创建")).toBeNull();
  expect(status.queryByText("未找到程序")).toBeNull();
  expect(status.getAllByText("暂时无法读取配置")).toHaveLength(4);

  const retry = screen.getByRole("button", { name: "重新读取连接" }).closest("form")!;
  expect(retry).toHaveAttribute("action", "/settings");
  expect(retry.method).toBe("get");
  expect([...new FormData(retry)]).toEqual([["section", "model"]]);

  const recovered = runtimeWithServiceState("已填写，未验证");
  recovered.connection_revision = "recovered-revision";
  recovered.settings.find(field => field.name === "LLM_PROVIDER")!.value = "deepseek";
  recovered.settings.find(field => field.name === "LLM_BASE_URL")!.value = "https://api.deepseek.com";
  recovered.settings.find(field => field.name === "LLM_MODEL")!.value = "deepseek-chat";
  Object.assign(recovered.status.llm, { provider: "deepseek", base_url: "https://api.deepseek.com", model: "deepseek-chat" });
  api.getRuntimeSettings.mockResolvedValueOnce(recovered);

  const section = String(new FormData(retry).get("section"));
  view.unmount();
  render(await SettingsPage({ searchParams: Promise.resolve({ section }) }));
  expect(api.getRuntimeSettings).toHaveBeenCalledTimes(2);
  expect(screen.queryByRole("button", { name: "重新读取连接" })).toBeNull();
  expect(screen.getByRole("button", { name: "模型服务" })).toHaveTextContent("DeepSeek");
  const address = screen.getByLabelText("模型服务地址");
  expect(address).toHaveValue("https://api.deepseek.com");
  expect(new FormData(address.closest("form")!).get("expected_connection_revision")).toBe("recovered-revision");
});

it.each(["asr", "sources"])("offers retry in %s instead of showing assumed connection fields", async section => {
  api.getRuntimeSettings.mockRejectedValue(new Error("fixture offline"));
  const view = render(await SettingsPage({ searchParams: Promise.resolve({ section }) }));
  expect(screen.getByRole("alert")).toHaveTextContent("暂时无法读取这部分设置");
  expect(view.container).not.toHaveTextContent(/未配置/);
  expect(screen.queryByRole("button", { name: "保存配置" })).toBeNull();
  const retry = screen.getByRole("button", { name: "重新读取设置" }).closest("form")!;
  expect(retry.method).toBe("get");
  expect([...new FormData(retry)]).toEqual([["section", section]]);
});

it("exposes every settings destination directly and keeps public legal links in About",async()=>{
 api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("available"));api.getLocalModels.mockResolvedValue({models:[]});api.getProductionFoundation.mockResolvedValue(null);
 render(await SettingsPage({searchParams:Promise.resolve({section:"about"})}));
 const nav=screen.getByRole("navigation",{name:"设置分类"});
 expect(within(nav).getAllByRole("link")).toHaveLength(11);
 for(const label of ["我的空间","外观与操作","对话偏好","AI 服务","制作设置","人物与声音","素材与存储","听写与设备","信息源","高级诊断","隐私、帮助与关于"])expect(within(nav).getByRole("link",{name:label})).toBeInTheDocument();
 expect(screen.queryByText("对话用量与诊断")).not.toBeInTheDocument();
 expect(screen.getByRole("link",{name:"隐私政策"})).toHaveAttribute("href","/privacy");expect(screen.getByRole("link",{name:"使用条款"})).toHaveAttribute("href","/terms");expect(screen.getByRole("button",{name:"打开使用帮助"})).toBeInTheDocument();
});

it("explains the current setting impact and points to the real repair surface", async () => {
 api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("available"));api.getLocalModels.mockResolvedValue({models:[]});api.getProductionFoundation.mockResolvedValue(null);
 render(await SettingsPage({searchParams:Promise.resolve({section:"model"})}));
 const guidance = screen.getByRole("complementary", { name: "当前设置说明" });
 expect(guidance).toHaveTextContent("暂时无法读取连接状态");
 expect(guidance).toHaveTextContent("影响聊天、选题和写稿");
 expect(within(guidance).getByRole("link", { name: "查看运行情况" })).toHaveAttribute("href", "/health");
});


it.each(["model", "production", "voices", "asr", "dialog"] as const)("keeps creation deep link %s selected in the settings navigation",async section=>{
 api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("available"));api.getLocalModels.mockResolvedValue({models:[]});api.getProductionFoundation.mockResolvedValue(null);
 render(await SettingsPage({searchParams:Promise.resolve({section})}));
 const nav=screen.getByRole("navigation",{name:"设置分类"});
 expect(within(nav).getByRole("link",{current:"page"})).toHaveAttribute("href",`/settings?section=${section}`);
 expect(within(nav).getByRole("link",{name:{model:"AI 服务",production:"制作设置",voices:"人物与声音",asr:"听写与设备",dialog:"对话偏好"}[section]!})).toHaveAttribute("href",`/settings?section=${section}`);
 if (section === "production") expect(screen.getByRole("link", { name: "查看视频模板" })).toHaveAttribute("href", "/templates?mode=manage");
});

it("places conversation diagnostics behind a closed advanced-settings disclosure", async () => {
  api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("available"));
  api.getLocalModels.mockResolvedValue({models:[]});
  api.getProductionFoundation.mockResolvedValue(null);
  render(await SettingsPage({searchParams:Promise.resolve({section:"runtime"})}));
  const runtime = screen.getByRole("region", {name:"运行与诊断"});
  expect(within(runtime).getByText("对话用量与诊断").closest("details")).not.toHaveAttribute("open");
  expect(within(runtime).queryByRole("combobox",{name:"对话范围"})).not.toBeInTheDocument();
});

it("loads the named work's execution preview only from the runtime settings deep link", async () => {
  api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState("available"));
  const fetchLocal = vi.spyOn(globalThis, "fetch").mockImplementation(async input => {
    const path = String(input);
    if (path.endsWith("/api/device/resource-preparations")) {
      return Response.json({platform: "darwin", cpu_preparation_supported: true, preparation_configured: true,
        actor_scope: "a".repeat(64), profile_status: "available", revision: 1, available_operations: ["cpu_render", "cpu_audio"],
        media_execution_ready: true, status_endpoint: "/status", prepare_endpoint: "/prepare", message: "已准备", repair_action: null});
    }
    if (path.endsWith("/api/creation-tasks/task-original/execution/preview")) {
      return Response.json({task_id: "task-original",
        source_audio_input: {status: "verified", source_bytes: 260_204_973, input_count: 2, max_input_bytes: 46_913_536, max_input_count: 2}});
    }
    return Response.json({}, {status: 404});
  });
  try {
    render(await SettingsPage({searchParams: Promise.resolve({section: "runtime", task_id: "task-original"})}));
    expect(await screen.findByText(/本作品已核实的原声输入 260,204,973 字节/)).toBeVisible();
    expect(fetchLocal.mock.calls.filter(([path]) => String(path).endsWith("/execution/preview")))
      .toHaveLength(1);
  } finally {
    fetchLocal.mockRestore();
  }
});


it("keeps the voice registry usable without a production profile", async () => {
  api.getRuntimeSettings.mockResolvedValue(runtimeWithServiceState(undefined));
  render(await SettingsPage({ searchParams: Promise.resolve({ section: "voices" }) }));
  expect(screen.getByText("档案管理入口 voices")).toBeVisible();
  expect(screen.getByRole("link", { name: "管理人物与声音" })).toHaveAttribute("href", "/profiles?mode=manage&view=voices");
  expect(screen.queryByText("尚未选择默认声音")).not.toBeInTheDocument();
});

it("keeps the configured directory and re-reads an unavailable local catalog without saving", async () => {
  const runtime = runtimeWithServiceState("available");
  runtime.settings.push({ name: "MODEL_ROOT_PATH", configured: true, value: "/Volumes/qa/models", secret: false });
  api.getRuntimeSettings.mockResolvedValue(runtime);
  api.getLocalModels.mockRejectedValueOnce(new Error('{"internal":"catalog-details"}'));
  const props = { searchParams: Promise.resolve({ section: "paths" }) };
  const view = render(await SettingsPage(props));
  const catalog = screen.getByRole("group", { name: "本地模型安装" });
  fireEvent.click(screen.getByText("本地模型安装与诊断"));
  expect(within(catalog).getByRole("alert")).toHaveTextContent("暂时无法读取本机模型");
  expect(within(catalog).getByRole("alert")).not.toHaveTextContent("catalog-details");
  expect(within(catalog).getByText("/Volumes/qa/models")).toBeInTheDocument();
  const directory = screen.getByRole("textbox", { name: "本地模型与缓存目录" });
  fireEvent.change(directory, { target: { value: "/Volumes/qa/unsaved-models" } });
  const retry = within(catalog).getByRole("button", { name: "重新读取模型" });
  expect(retry).toHaveAttribute("type", "button");
  api.refresh.mockClear();
  fireEvent.click(retry);
  expect(api.refresh).toHaveBeenCalledOnce();

  api.getLocalModels.mockResolvedValueOnce({ models: [{ model: { id: "local-model", display_name: "本机模型样本",
    approximate_download_bytes: 1, license_name: "样本许可证", license_url: "https://example.invalid/license" },
    state: "ready", ready: true, message: "private-model-detail" }] });
  view.rerender(await SettingsPage(props));
  expect(within(catalog).getByText("本机模型样本")).toBeInTheDocument();
  expect(within(catalog).getByText("已可使用")).toBeInTheDocument();
  expect(within(catalog).queryByText("private-model-detail")).not.toBeInTheDocument();
  expect(within(catalog).queryByRole("alert")).not.toBeInTheDocument();
  expect(within(catalog).getByText("/Volumes/qa/models")).toBeInTheDocument();
  expect(directory).toHaveValue("/Volumes/qa/unsaved-models");
});
it("核对不到原连接时只提供读取，不开放保存或移除操作", async () => {
  api.getRuntimeSettings.mockResolvedValue({ ...runtimeWithServiceState("已填写，未验证"), connection_revision: null });
  await renderSettings();
  const form = screen.getByRole("button", { name: "重新读取连接" }).closest("form")!;
  expect(form.method).toBe("get");
  expect(new FormData(form).get("section")).toBe("model");
  expect(screen.queryByRole("button", { name: "移除密钥" })).toBeNull();
  expect(screen.queryByRole("button", { name: "保存连接" })).toBeNull();
});

it("重开遇到连接恢复未完成时不展示此前可用状态", async () => {
  api.getRuntimeSettings.mockResolvedValue({ ...runtimeWithServiceState("可用"),
    connection_revision: "unsettled", connection_recovery_required: true });
  await renderSettings();
  expect(screen.getByRole("alert")).toHaveTextContent("重新填写密钥");
  expect(screen.queryByTestId("llm-service-badge")).toBeNull();
  expect(screen.getByPlaceholderText("请重新填写密钥")).toBeEnabled();
  expect(screen.getByRole("button", { name: "移除密钥" })).toBeEnabled();
  expect(screen.queryByText(/最近调用成功/)).toBeNull();
  expect(screen.getByRole("button", { name: "保存连接" })).toBeEnabled();
});
