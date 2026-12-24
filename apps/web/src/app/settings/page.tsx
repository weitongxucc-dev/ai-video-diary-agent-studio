import formStyles from "@/components/SettingsForm.module.css";
import voiceStyles from "@/components/SettingsVoices.module.css";
import { buttonClassName } from "@/components/ui/button-styles";
import Link from "next/link";
import { PeopleAndVoiceWorkspace } from "@/components/PeopleAndVoiceWorkspace";
import {
  updateProductionProfileAction,
  updateRuntimeSettingsAction,
} from "@/app/actions";
import { SettingsHelpButton } from "@/components/SettingsHelpButton";
import { AssistantUsageSettings } from "@/components/AssistantUsageSettings";
import { SettingsAppearance } from "@/components/SettingsAppearance";
import { DialogPreferencesSettings } from "@/components/DialogPreferencesPanel";
import { SettingsCreators } from "@/components/SettingsCreators";
import { AppShell } from "@/components/AppShell";
import { FormErrorBanner } from "@/components/FormErrorBanner";
import { LlmProviderFields } from "@/components/LlmProviderFields";
import { LlmConnectionSettings } from "./LlmConnectionSettings";
import { AsrFields, FieldRow, type FieldDef } from "@/components/SettingsFields";
import { ModelInstallPanel } from "@/components/ModelInstallPanel";
import { DeviceResourcePreparationPanel } from "@/components/DeviceResourcePreparationPanel";
import { ClipPreviewPreparationPanel } from "@/components/ClipPreviewPreparationPanel";
import {
  getLocalModels,
  getProductionFoundation,
  getRuntimeSettings,
} from "@/lib/api.server";
import type {
  LocalModelStatus,
  LlmServiceState,
  ProductionFoundation,
  RuntimeSettingItem,
  RuntimeSettings,
  SystemStatus,
} from "@/lib/types";

import styles from "./llm-service-state.module.css";
import own from "./SettingsWorkspace.module.css";
import { isLocalAuthMode } from "@/lib/auth/routing";

export const dynamic = "force-dynamic";

async function loadSettings(): Promise<{
  runtime: RuntimeSettings | null;
  models: LocalModelStatus[] | null;
  foundation: ProductionFoundation | null;
  offline: boolean;
}> {
  const [runtime, catalog, foundation] = await Promise.all([
    getRuntimeSettings().catch(() => null),
    getLocalModels().catch(() => null),
    getProductionFoundation().catch(() => null),
  ]);
  return {
    runtime,
    models: catalog?.models ?? null,
    foundation,
    offline: runtime === null,
  };
}

type SectionDef = {
  id: string;
  title: string;
  description: string;
  tone: "blue" | "green" | "orange" | "purple";
};

const SECTIONS: SectionDef[] = [
  {
    id: "paths",
    title: "保存位置",
    description:
      "这些位置供本机读取和保存文件。请填写完整路径，或直接选择文件和文件夹。大模型可以放在空间充足的移动硬盘上。",
    tone: "green",
  },
  {
    id: "asr",
    title: "听写设置",
    description:
      "默认本地 Whisper；只有主动选择腾讯云才会外发音频，失败不自动切换。",
    tone: "orange",
  },
  {
    id: "sources",
    title: "外部信息源",
    description:
      "Product Hunt、Hermes Radar 与外链 URL 用于选题池；URL 用换行或逗号分隔。",
    tone: "purple",
  },
];

function getSetting(
  settings: RuntimeSettingItem[],
  name: string,
): RuntimeSettingItem | null {
  return settings.find((entry) => entry.name === name) ?? null;
}

// 采用后端 `LLM_SERVICE_STATE` 标签，凭据观测与最近模型调用分开呈现。
//
// 明确不做的事：
// · 不用 `status.llm.configured` 硬凑四档。填了密钥只是「已填写，未验证」。
// · 失败详情只消费后端安全状态行，不读取模型原始响应或日志。
// · 任何一档都不显示密钥本身。
type RuntimeLlmServiceState = LlmServiceState | "unknown" | "unavailable";

const LLM_SERVICE_STATE_BY_LABEL: Record<string, RuntimeLlmServiceState> = {
  "未填写": "missing",
  "已填写，未验证": "unverified",
  "可用": "available",
  "失败": "failed",
  "密钥状态未知": "unknown",
  "密钥暂不可读": "unavailable",
};

const LLM_SERVICE_VIEWS: Record<
  LlmServiceState,
  { label: string; detail: string; nextStep: string; tone: string }
> = {
  missing: {
    label: "未配置",
    detail:
      "对话服务配置尚未填齐，目前无法使用这个服务。",
    nextStep: "请核对服务商、连接地址、模型及所需的连接密钥，再保存。",
    tone: "missing",
  },
  unverified: {
    label: "已配置·待验证",
    detail:
      "连接配置已保存，尚未验证。",
    nextStep:
      "完成一次有授权的对话或写稿后，可在这里查看调用结果。",
    tone: "unverified",
  },
  available: {
    label: "最近调用成功",
    detail:
      "最近一次使用此配置的对话或写稿已收到回复。",
    nextStep:
      "",
    tone: "available",
  },
  failed: {
    label: "最近调用失败",
    detail:
      "最近一次调用失败，暂时无法确认原因。",
    nextStep:
      "请回原对话查看当时的提示，再决定如何继续。",
    tone: "failed",
  },
};

const LLM_SERVICE_UNKNOWN_VIEW = {
  label: "暂时无法读取连接状态",
  detail:
    "暂时无法核实最近一次调用的结果。",
  nextStep:
    "刷新此页查看当前工作区的连接状态。",
  tone: "unknown",
} as const;

type LlmServiceView = {
  state: RuntimeLlmServiceState;
  label: string;
  detail: string;
  nextStep: string;
  tone: string;
};

function llmServiceView(settings: RuntimeSettingItem[]): LlmServiceView {
  const label = getSetting(settings, "LLM_SERVICE_STATE")?.value ?? "";
  const state = Object.hasOwn(LLM_SERVICE_STATE_BY_LABEL, label) ? LLM_SERVICE_STATE_BY_LABEL[label] : undefined;
  if (!state) {
    return { state: "unknown", ...LLM_SERVICE_UNKNOWN_VIEW };
  }
  if (state === "unavailable" || state === "unknown") {
    return {
      state,
      label,
      detail: state === "unavailable" ? "本机暂时无法读取已保存的连接密钥。" : "尚未确认本机保存的连接密钥能否读取。",
      nextStep: state === "unavailable" ? "请检查应用能否使用本机保存的密钥，再重新读取连接状态。" : "请重新读取连接状态。",
      tone: "unknown",
    };
  }
  const view = { state, ...LLM_SERVICE_VIEWS[state] };
  if (state === "failed") {
    switch (getSetting(settings, "LLM_SERVICE_CAUSE")?.value) {
      case "key_rejected": return { ...view, detail: "服务商未接受本次身份验证。", nextStep: "请核对该服务是否需要密钥，再检查已保存的密钥。" };
      case "address_unreachable": return { ...view, detail: "最近一次调用无法连接到服务。", nextStep: "请核对连接地址，确认能访问后再继续。" };
      case "timeout": return { ...view, detail: "最近一次调用未能及时收到回复。", nextStep: "请回原对话查看结果后再决定是否重试。" };
      case "model_billing_required":
      case "quota_exhausted": return { ...view, detail: "最近一次调用受服务商的费用或用量限制。", nextStep: "请到服务商处检查账户状态，再回原对话继续。" };
      case "rate_limited":
      case "overloaded":
      case "provider_unavailable": return { ...view, detail: "服务商暂未能处理最近一次调用。", nextStep: "请稍后回原对话查看状态。" };
    }
  }
  return view;
}

function LlmServiceBadge({ settings }: { settings: RuntimeSettingItem[] }) {
  const view = llmServiceView(settings);
  return (
    <span
      className={`settings-connection-state ${own[view.tone]} ${
        view.state === "available" ? "is-ready" : ""
      }`}
      data-llm-service-state={view.state}
      data-testid="llm-service-badge"
      title={view.detail}
    >
      {view.label}
    </span>
  );
}

function LlmServiceDetail({ settings }: { settings: RuntimeSettingItem[] }) {
  const view = llmServiceView(settings);
  return (
    <details className={own.help}><summary>连接状态说明</summary><p className={styles.detail} data-testid="llm-service-detail">
      {view.detail} {view.nextStep}
    </p></details>
  );
}

function buildFields(
  settings: RuntimeSettingItem[],
  status: SystemStatus,
): Record<string, FieldDef[]> {
  const lookup = (name: string): RuntimeSettingItem | null =>
    getSetting(settings, name);
  const valueOf = (name: string): string => lookup(name)?.value ?? "";
  const configuredOf = (name: string): boolean =>
    lookup(name)?.configured ?? false;

  return {
    paths: [
      { name: "understanding_runtime_python_path", label: "画面理解程序", kind: "file", defaultValue: valueOf("UNDERSTANDING_RUNTIME_PYTHON_PATH"), helper: "Qwen3-VL 独立运行环境；模型、环境和缓存建议一起放在外接盘。" },
      { name: "native_ocr_worker_path", label: "画面文字程序", kind: "file", defaultValue: valueOf("NATIVE_OCR_WORKER_PATH"), helper: "macOS Vision OCR 的本地可执行文件。" },
      {
        name: "obsidian_vault_path",
        label: "本地资料目录",
        helper: "选择保存选题资料和日记的 Obsidian 文件夹。",
        kind: "directory",
        defaultValue: valueOf("OBSIDIAN_VAULT_PATH"),
        placeholder: "/Users/you/Documents/Notes",
      },
      {
        name: "video_inbox_path",
        label: "视频待处理目录",
        helper: "素材库从这个文件夹读取视频。添加或查看素材请前往素材库。",
        kind: "directory",
        defaultValue: valueOf("VIDEO_INBOX_PATH"),
        placeholder: "/Users/you/Movies/AI-Video-Inbox",
      },
      {
        name: "video_output_path",
        label: "视频输出目录",
        helper: "保存处理完成的视频和重录报告。",
        kind: "directory",
        defaultValue: valueOf("VIDEO_OUTPUT_PATH"),
        placeholder: "/Users/you/Movies/AI-Video-Output",
      },
      {
        name: "draft_output_path",
        label: "剪映草稿素材包目录",
        helper: "存放供剪映使用的素材包，其中包含字幕、封面和视频。",
        kind: "directory",
        defaultValue: valueOf("DRAFT_OUTPUT_PATH"),
        placeholder: "/Users/you/Movies/JianyingDrafts",
      },
      {
        name: "jianying_draft_root_path",
        label: "剪映草稿位置",
        helper: "用于查找剪映已有的草稿。新作品请从作品页面保存成片。",
        kind: "directory",
        defaultValue: valueOf("JIANYING_DRAFT_ROOT_PATH"),
        placeholder: "/Users/you/Library/.../JianyingPro",
      },
      {
        name: "database_path",
        label: "数据库文件",
        helper: "选择已有的数据库文件。保存只更改使用位置，不会搬迁现有数据。",
        kind: "file",
        defaultValue: valueOf("DATABASE_PATH"),
        placeholder: "/Users/you/.ai-video-diary/studio.db",
      },
      {
        name: "model_root_path",
        label: "本地模型与缓存目录",
        helper:
          "模型、运行环境和下载缓存会优先放在这里；移动硬盘未挂载时安装会直接停止，不会回退到内置硬盘。",
        kind: "directory",
        defaultValue: valueOf("MODEL_ROOT_PATH"),
        placeholder: "/Volumes/External/AI视频日记/models",
      },
      {
        name: "temporary_root_path",
        label: "临时处理目录",
        helper:
          "存放抽帧、听写、配音和草稿生成时的临时文件。可以与模型放在同一块移动硬盘上。",
        kind: "directory",
        defaultValue: valueOf("TEMPORARY_ROOT_PATH"),
        placeholder: "/Volumes/External/AI视频日记/temporary",
      },
    ],
    asr: [
      {
        name: "local_whisper_backend", label: "本地运行方式", kind: "select",
        defaultValue: valueOf("LOCAL_WHISPER_BACKEND") || "openai_whisper",
        options: [{ value: "whisper_cpp", label: "whisper.cpp（原生运行）" }, { value: "openai_whisper", label: "OpenAI Whisper（Python）" }],
      },
      {
        name: "local_whisper_cli_path", label: "whisper.cpp 程序", kind: "file",
        defaultValue: valueOf("LOCAL_WHISPER_CLI_PATH"), helper: "选择 whisper.cpp 时使用；模型须为 GGML 格式。",
      },
      {
        name: "asr_provider", label: "转写方式", kind: "select",
        defaultValue: valueOf("ASR_PROVIDER") || "local_whisper",
        options: [{ value: "local_whisper", label: "本地 Whisper" }, { value: "tencentcloud", label: "腾讯云（音频外发，可能产生费用）" }],
      },
      {
        name: "tencentcloud_secret_id",
        label: "Tencent SecretId",
        helper: "腾讯云访问凭证 SecretId。",
        kind: "secret",
        placeholder: configuredOf("TENCENTCLOUD_SECRET_ID")
          ? "已填写 · 留空不修改"
          : "粘贴 SecretId",
        configured: configuredOf("TENCENTCLOUD_SECRET_ID"),
      },
      {
        name: "tencentcloud_secret_key",
        label: "Tencent SecretKey",
        helper: "腾讯云访问凭证 SecretKey。",
        kind: "secret",
        placeholder: configuredOf("TENCENTCLOUD_SECRET_KEY")
          ? "已填写 · 留空不修改"
          : "粘贴 SecretKey",
        configured: configuredOf("TENCENTCLOUD_SECRET_KEY"),
      },
      {
        name: "tencentcloud_asr_region",
        label: "腾讯云区域",
        helper: "腾讯云 ASR 服务区域，常见 ap-shanghai / ap-guangzhou。",
        kind: "text",
        defaultValue:
          valueOf("TENCENTCLOUD_ASR_REGION") ||
          status.asr.region ||
          "ap-shanghai",
      },
      {
        name: "tencentcloud_asr_engine_model_type",
        label: "腾讯云引擎",
        helper: "腾讯云引擎模型类型，常见 16k_zh_en / 16k_zh。",
        kind: "text",
        defaultValue:
          valueOf("TENCENTCLOUD_ASR_ENGINE_MODEL_TYPE") ||
          status.asr.engine_model_type ||
          "16k_zh_en",
      },
      {
        name: "local_whisper_python_path",
        label: "Python 程序文件",
        helper: "本地 Whisper 解释器绝对路径，例如 /opt/homebrew/bin/python3。",
        kind: "file",
        defaultValue: valueOf("LOCAL_WHISPER_PYTHON_PATH"),
        placeholder: "/opt/homebrew/bin/python3",
      },
      {
        name: "local_whisper_model_path",
        label: "听写模型文件",
        helper: "模型文件路径：whisper.cpp 使用 ggml .bin，Python 使用 .pt。",
        kind: "file",
        defaultValue: valueOf("LOCAL_WHISPER_MODEL_PATH"),
        placeholder: "/Users/you/.cache/whisper/medium",
      },
      {
        name: "local_whisper_language",
        label: "听写语言",
        helper: "auto 自动检测；也可指定 zh 中文或 en 英文。",
        kind: "text",
        defaultValue: valueOf("LOCAL_WHISPER_LANGUAGE") || "auto",
      },
    ],
    sources: [
      {
        name: "product_hunt_token",
        label: "Product Hunt Token",
        helper: "可选；不填则跳过 Product Hunt 来源。",
        kind: "secret",
        placeholder: configuredOf("PRODUCT_HUNT_TOKEN")
          ? "已填写 · 留空不修改"
          : "粘贴 Product Hunt Token",
        configured: configuredOf("PRODUCT_HUNT_TOKEN"),
      },
      {
        name: "hermes_radar_path",
        label: "Hermes Radar 路径",
        helper: "Hermes 日报落盘的目录路径。",
        kind: "directory",
        defaultValue: valueOf("HERMES_RADAR_PATH"),
        placeholder: "/Users/you/.ai-video-diary/hermes-radar",
      },
      {
        name: "topic_source_urls",
        label: "资料来源链接",
        helper: "外链素材列表，每行一个 URL 或逗号分隔。",
        kind: "textarea",
        defaultValue: status.external_sources.urls.join("\n"),
      },
    ],
  };
}


type SettingsCategory =
  "model" | "production" | "voices" | "paths" | "asr" | "sources" | "creators" | "appearance" | "dialog" | "runtime" | "about";

const SETTINGS_CATEGORIES: Array<{
  id: SettingsCategory;
  label: string;
  description: string;
}> = [
  { id: "creators", label: "我的空间", description: "身份、工作区与成员" },
  { id: "appearance", label: "外观与操作", description: "主题和界面偏好" },
  { id: "dialog", label: "对话偏好", description: "默认模型、输入框和发送快捷键" },
  { id: "model", label: "AI 服务", description: "对话服务与连接状态" },
  { id: "production", label: "制作设置", description: "成片时长、品牌与字幕备注" },
  { id: "voices", label: "人物与声音", description: "默认人物、声音与授权" },
  { id: "paths", label: "素材与存储", description: "素材库和导出位置" },
  { id: "asr", label: "听写与设备", description: "转写方式和本机能力" },
  { id: "sources", label: "信息源", description: "外部来源和连接细节" },
  { id: "runtime", label: "高级诊断", description: "运行检查和修复入口" },
  { id: "about", label: "隐私、帮助与关于", description: "数据说明、法律和版本" },
];

type SettingGuidance = {
  status?: string;
  impact: string;
  actionHref?: string;
  actionLabel?: string;
};

export default async function SettingsPage({
  searchParams,
}: {
  searchParams?: Promise<{ section?: string; member?: string; task_id?: string | string[] }>;
}) {
  const params = searchParams ? await searchParams : {};
  const requestedSection = params.section ?? "model";
  const activeCategory = SETTINGS_CATEGORIES.some(
    (item) => item.id === requestedSection,
  )
    ? (requestedSection as SettingsCategory)
    : "model";
  const { runtime, models, foundation, offline } = await loadSettings();
  const profile = foundation?.profile;
  const settingItems = runtime?.settings ?? [];
  const recoveryRequired = runtime?.connection_recovery_required === true;
  const providerSetting = getSetting(settingItems, "LLM_PROVIDER");
  const providerUnresolved = providerSetting?.configured === false && providerSetting.value === null;
  const status = runtime?.status;
  const fields = buildFields(settingItems, runtime?.status ?? defaultStatus);
  const activeRuntimeSection = SECTIONS.find(
    (section) => section.id === activeCategory,
  );
  const readOnlyConnections = process.env.AI_VIDEO_DIARY_READ_ONLY_WORKSPACE_CONFIG_ROOT !== undefined;
  const retryConnection = activeCategory === "model" && (offline || runtime?.connection_revision === null);
  const retryRuntimeSettings = offline && activeRuntimeSection !== undefined;
  const activeGuidance: SettingGuidance = (() => {
    switch (activeCategory) {
      case "model":
        if (readOnlyConnections) return { impact: "试用版沿用原版的文字服务。可在对话框选择模型。如需更改连接，请在原版中修改。" };
        return { impact: retryConnection ? "此连接用于聊天、选题和写稿。" : "此连接影响聊天、选题和写稿。更换后，新任务会使用新的服务，正在进行的任务不受影响。", actionHref: "/health", actionLabel: "查看运行情况" };
      case "production":
        return { status: profile ? "已设置" : "尚未设置", impact: "成片时长可在单个任务调整。要采用品牌样式或字幕模板，请在新作品中选择视频模板。", actionHref: "/templates?mode=manage", actionLabel: "查看视频模板" };
      case "voices":
        return { impact: "影响新任务的配音；授权和模型不可用时不会静默替换。", actionHref: "/profiles?mode=manage&view=voices", actionLabel: "管理人物与声音" };
      case "paths":
        return { status: status && (!status.video.inbox_exists || !status.video.output_exists) ? "有目录未找到" : undefined, impact: "这些位置用于读取素材和保存处理结果。", actionHref: "/health", actionLabel: "检查运行情况" };
      case "asr":
        return { status: status ? status.asr.local_whisper_configured || status.asr.configured ? "已配置·待验证" : "尚未配置" : "暂时无法读取", impact: "影响听写、字幕和配音前的文字准备；外部服务可能产生费用。", actionHref: "/health", actionLabel: "检查本机能力" };
      case "sources":
        return { status: status ? status.external_sources.configured ? "已配置" : "尚未配置" : "暂时无法读取", impact: "影响选题和资料检索；内容添加仍在信息源和知识库页面完成。", actionHref: "/sources", actionLabel: "管理信息源" };
      case "runtime":
        return { status: "按需查看", impact: "用于解释能力阻断和修复动作，不改变普通创作默认值。", actionHref: "/health", actionLabel: "打开运行检查" };
      case "creators":
        return { status: "当前工作区", impact: "影响成员权限、共享范围和手机伴侣归属。", actionHref: "/members", actionLabel: isLocalAuthMode() ? "管理成员" : "查看成员身份" };
      case "appearance":
        return { status: "当前界面偏好", impact: "只影响本机界面和操作习惯，不影响成片内容。" };
      case "dialog":
        return { impact: "偏好保存在本机，只适用于你在当前工作区的对话。" };
      case "about":
        return { status: "可随时查看", impact: "说明数据处理范围、帮助入口和版本信息。", actionHref: "/privacy", actionLabel: "查看隐私说明" };
    }
  })();

  return (
    <AppShell
      inspector={
        <div className="settings-status-inspector">
          <h3>当前设置</h3>
          <dl>
            <div>
              <dt>对话与文字模型</dt>
              <dd>
                {recoveryRequired ? "需重新核对" : status?.llm.configured
                  ? `${llmServiceView(settingItems).label} · ${status.llm.provider} / ${status.llm.model}`
                  : llmServiceView(settingItems).label}
              </dd>
            </div>
            <div>
              <dt>语音识别</dt>
              <dd>
                {!status ? "暂时无法读取配置" : valueOfSetting(settingItems, "ASR_PROVIDER") === "tencentcloud"
                  ? `腾讯云 · ${status.asr.configured ? "已配置·待验证" : "未配置"}`
                  : `本地 Whisper · ${status.asr.local_whisper_configured ? "已配置·待验证" : "未配置"}`}
              </dd>
            </div>
            <div>
              <dt>视频编码工具</dt>
              <dd>{!status ? "暂时无法读取配置" : status.video.ffmpeg_available ? "已找到程序" : "未找到程序"}</dd>
            </div>
            <div>
              <dt>素材接收目录</dt>
              <dd>{!status ? "暂时无法读取配置" : status.video.inbox_exists ? "已找到目录" : "未找到目录"}</dd>
            </div>
            <div>
              <dt>输出目录</dt>
              <dd>{!status ? "暂时无法读取配置" : status.video.output_exists ? "已找到目录" : "未找到目录"}</dd>
            </div>
          </dl>
          <p>密钥只显示是否已填写，不会返回原文。</p>
        </div>
      }
      inspectorTitle="设置状态"
    >
      <div className={`workspace-page ${own.page}`}>
        <nav className={own.categoryNav} aria-label="设置分类">
          {SETTINGS_CATEGORIES.map(category => <Link
            aria-label={category.label}
            aria-describedby={`settings-category-${category.id}-description`}
            aria-current={activeCategory === category.id ? "page" : undefined}
            href={`/settings?section=${category.id}`}
            key={category.id}
          ><span className={own.categoryLabel}>{category.label}</span><small id={`settings-category-${category.id}-description`}>{category.description}</small></Link>)}
        </nav>
        <section className={`${own.main} ${formStyles.surface} ${voiceStyles.surface}`}>
          {offline && !retryConnection && !retryRuntimeSettings ? <p role="alert">暂时无法连接本地服务。</p> : null}
          <aside className={own.guidance} aria-label="当前设置说明">
            {activeCategory === "model" && !recoveryRequired && !retryConnection ? <LlmServiceBadge settings={settingItems} /> : null}
            {activeGuidance.status ? <div><span>当前状态</span><strong>{activeGuidance.status}</strong></div> : null}
            <p>{activeGuidance.impact}</p>
            {activeGuidance.actionHref && activeGuidance.actionLabel ? <Link href={activeGuidance.actionHref}>{activeGuidance.actionLabel}</Link> : null}
          </aside>
          {activeCategory === "creators" ? <SettingsCreators selectedMemberId={params.member} /> : null}
          {activeCategory === "dialog" ? <DialogPreferencesSettings /> : null}
          {activeCategory === "appearance" ? <section className={own.auxiliary} aria-label="外观设置"><h2>外观</h2><SettingsAppearance /></section> : null}
          {activeCategory === "runtime" ? <section className={own.auxiliary} aria-label="运行与诊断"><h2>运行与诊断</h2><AssistantUsageSettings/><DeviceResourcePreparationPanel sourceTaskId={typeof params.task_id === "string" ? params.task_id : undefined}/><ClipPreviewPreparationPanel/><nav aria-label="运行帮助"><Link href="/health">运行情况与修复</Link><Link href="/settings?section=paths">本地模型与路径</Link><Link href="/settings?section=model">对话服务连接</Link></nav></section> : null}
          {activeCategory === "about" ? <section className={own.auxiliary} aria-label="关于与隐私"><h2>曜核AI剪辑</h2><SettingsHelpButton/><nav aria-label="法律与帮助"><Link href="/privacy">隐私政策</Link><Link href="/terms">使用条款</Link><Link href="/health">运行检查与技术诊断</Link></nav><details><summary>数据与模型使用说明</summary><p>本地素材处理使用本机能力；对话和文案使用你配置的文字服务。发送范围、凭据与外部服务费用在相应设置中说明。原始音视频不会因普通文字对话自动上传。</p></details></section> : null}


          {retryConnection || retryRuntimeSettings ? (
            <form action="/settings" method="get" className="settings-actions">
              <p role={offline ? "alert" : "status"}>
                {retryConnection
                  ? (readOnlyConnections ? "暂时无法核对已有连接，请重新读取。" : "暂时无法核对当前连接，请重新读取后再修改。")
                  : "暂时无法读取这部分设置，请重新读取后再修改。"}
              </p>
              <input type="hidden" name="section" value={activeCategory} />
              <button className={buttonClassName({ variant: "outline" })} type="submit">
                {retryConnection ? "重新读取连接" : "重新读取设置"}
              </button>
            </form>
          ) : null}

          {activeCategory === "model" && !retryConnection && readOnlyConnections ? (
            <section className={own.auxiliary}>
              <h2>默认文字模型</h2>
              {recoveryRequired ? <p role="alert">连接已暂停，请在原版中核对连接。</p> : (
                <p>{valueOfSetting(settingItems, "LLM_MODEL") || "暂时无法确认型号"}</p>
              )}
              <p>发送相关文字时，服务商可能按用量收费。原视频不会随普通对话上传。</p>
            </section>
          ) : null}
          {activeCategory === "model" && !retryConnection && !readOnlyConnections ? (
            <FormErrorBanner
              action={updateRuntimeSettingsAction}
              key={runtime?.connection_revision}
              formId="llm-settings-form"
              className={`settings-form settings-focused-form ${own.modelForm}`}
              emptyMessage="请检查模型连接配置"
            >
              <input name="settings_section" type="hidden" value="model" />
              <input name="expected_connection_revision" type="hidden" value={runtime?.connection_revision ?? ""} />
              <div className="settings-section-header">
                <div>
                  <h2>当前对话服务</h2>
                  <p>仅发送相关文字，不发送原视频。</p>
                </div>

              </div>
              {recoveryRequired ? (
                <p role="alert">上次更改的结果还没有确认，连接已暂停。请核对服务商和连接地址，重新填写密钥并保存。</p>
              ) : <LlmServiceDetail settings={settingItems} />}
              {/* 这三处 `status?.llm.configured` 只是回填表单的兵底，不是状态显示。
                  未配置时后端把 llm.base_url / model / provider 换成占位值
                  （"local" / "source-grounded-v1" / "local-extractive"），
                  那些不能当成用户的真实配置填回去。 */}
              <LlmProviderFields
                formId="llm-settings-form"
                providerUnresolved={providerUnresolved}
                recoveryRequired={recoveryRequired}
                apiKeyConfigured={!recoveryRequired && Boolean(
                  getSetting(settingItems, "LLM_API_KEY")?.configured,
                )}
                apiKeyObservation={recoveryRequired ? "状态未知" : getSetting(settingItems, "LLM_API_KEY")?.value}
                baseUrl={
                  valueOfSetting(settingItems, "LLM_BASE_URL") ||
                  (providerUnresolved ? "" : (status?.llm.configured ? status.llm.base_url : null) || "https://api.minimax.cn/v1")
                }
                model={
                  valueOfSetting(settingItems, "LLM_MODEL") ||
                  (providerUnresolved ? "" : (status?.llm.configured ? status.llm.model : null) || "MiniMax-M3")
                }
                provider={
                  valueOfSetting(settingItems, "LLM_PROVIDER") ||
                  (status?.llm.configured ? status.llm.provider : "minimax")
                }
              />
              <div className="settings-actions">
                <button
                  className={buttonClassName({ variant: "default" })}
                  type="submit"
                >
                  保存连接
                </button>
              </div>
            </FormErrorBanner>
          ) : null}

          {activeCategory === "model" && !offline && !readOnlyConnections ? <LlmConnectionSettings /> : null}

          {activeCategory === "voices" ? <div className="settings-product-block">
            <PeopleAndVoiceWorkspace initialView="voices" embedded />
          </div> : null}

          {profile && activeCategory === "production" ? (
            <div className="settings-product-block">
              <div
                className="settings-product-heading"
              >
                <div>
                  <h2>文案与成片</h2>
                  <p>
                    设置常用的成片时长，记录品牌和字幕偏好。
                  </p>
                </div>
              </div>
              <FormErrorBanner
                action={updateProductionProfileAction}
                className="settings-form settings-product-form"
                emptyMessage="请检查制作设置"
              >
                <div className="settings-grid">
                  <label className="settings-field">
                    <span>工作区名称</span>
                    <input
                      name="workspace_name"
                      required
                      defaultValue={profile.workspace_name}
                    />
                  </label>
                  <label className="settings-field">
                    <span>品牌名称（可选）</span>
                    <input
                      name="brand_name"
                      defaultValue={profile.brand_name}
                    />
                  </label>
                  <label className="settings-field">
                    <span>最短成片（秒）</span>
                    <input
                      name="target_duration_min_seconds"
                      type="number"
                      min={5}
                      max={1800}
                      required
                      defaultValue={profile.target_duration_min_seconds}
                    />
                    <small className="settings-field-helper">
                      文案和混剪可接受的下限。
                    </small>
                  </label>
                  <label className="settings-field">
                    <span>最长成片（秒）</span>
                    <input
                      name="target_duration_max_seconds"
                      type="number"
                      min={5}
                      max={1800}
                      required
                      defaultValue={profile.target_duration_max_seconds}
                    />
                    <small className="settings-field-helper">
                      300 秒即 5 分钟，上限可设为 1800 秒。
                    </small>
                  </label>
                  <label className="settings-field">
                    <span>品牌样式备注（可选）</span>
                    <input
                      name="brand_template_name"
                      defaultValue={profile.brand_template_name}
                      maxLength={80}
                      placeholder="例如：公司产品介绍风格"
                    />
                    <small className="settings-field-helper">备注供参考。要应用画面样式，请在新作品中选择视频模板。</small>
                  </label>
                  <label className="settings-field">
                    <span>字幕偏好备注（可选）</span>
                    <input
                      name="subtitle_style"
                      defaultValue={profile.subtitle_style}
                      maxLength={240}
                      placeholder="例如：白字黑边，重点词用黄色"
                    />
                    <small className="settings-field-helper">备注供参考。字幕样式可在作品中调整，也可随视频模板采用。</small>
                  </label>
                </div>
                <input
                  type="hidden"
                  name="brand_colors"
                  value={profile.brand_colors.join(",")}
                />
                <input
                  type="hidden"
                  name="intro_text"
                  value={profile.intro_text}
                />
                <input
                  type="hidden"
                  name="outro_text"
                  value={profile.outro_text}
                />
                <input
                  type="hidden"
                  name="background_music_path"
                  value={profile.background_music_path ?? ""}
                />
                <input
                  type="hidden"
                  name="voice_name"
                  value={profile.voice_name}
                />
                <input
                  type="hidden"
                  name="voice_reference_path"
                  value={profile.voice_reference_path ?? ""}
                />
                <input
                  type="hidden"
                  name="voice_reference_text"
                  value={profile.voice_reference_text}
                />
                <input
                  type="hidden"
                  name="source_urls"
                  value={profile.source_urls.join("\n")}
                />
                {profile.voice_consent_confirmed ? (
                  <input
                    type="hidden"
                    name="voice_consent_confirmed"
                    value="on"
                  />
                ) : null}
                {profile.use_obsidian ? (
                  <input type="hidden" name="use_obsidian" value="on" />
                ) : null}
                {profile.use_hermes ? (
                  <input type="hidden" name="use_hermes" value="on" />
                ) : null}
                {profile.cloud_enhancement_enabled ? (
                  <input
                    type="hidden"
                    name="cloud_enhancement_enabled"
                    value="on"
                  />
                ) : null}
                <div className="settings-actions">
                  <button className={buttonClassName({ variant: "default" })} type="submit">
                    保存制作设置
                  </button>
                  <span>后续可在单个内容中临时覆盖时长。</span>
                </div>
              </FormErrorBanner>

            </div>
          ) : null}

          {activeRuntimeSection && (!offline || activeCategory === "paths") ? (
            <FormErrorBanner
              action={updateRuntimeSettingsAction}
              className="settings-form settings-focused-form"
              emptyMessage="请检查设置表单字段"
            >
              <input
                name="settings_section"
                type="hidden"
                value={activeCategory}
              />
              {[activeRuntimeSection].map((section) => {
                const sectionFields = fields[section.id] ?? [];
                const advancedNames = new Set(
                  section.id === "paths"
                    ? ["understanding_runtime_python_path", "native_ocr_worker_path"]
                    : section.id === "sources"
                      ? ["product_hunt_token", "hermes_radar_path"]
                      : [],
                );
                const primaryFields = sectionFields.filter((field) => !advancedNames.has(field.name));
                const advancedFields = sectionFields.filter((field) => advancedNames.has(field.name));
                return (
                  <fieldset
                    aria-labelledby={`settings-section-${section.id}`}
                    className={`settings-section ${own.section}`}
                    key={section.id}
                  >
                    <legend className="settings-section-legend">
                      <strong id={`settings-section-${section.id}`}>
                        {section.title}
                      </strong>
                    </legend>
                    <details className={own.help}><summary>使用说明</summary><p>
                      {section.description}
                    </p></details>
                    <div className="settings-grid">
                      {section.id === "asr" ? <AsrFields fields={primaryFields} /> : primaryFields.map((field) => (
                        <FieldRow field={field} key={field.name} />
                      ))}
                    </div>
                    {advancedFields.length ? <details className={own.help}>
                      <summary>高级诊断与连接细节</summary>
                      <p>这些字段只在本机能力异常或需要接入外部来源时使用；修改前先确认当前路径和服务状态。</p>
                      <div className="settings-grid">
                        {advancedFields.map((field) => <FieldRow field={field} key={field.name} />)}
                      </div>
                    </details> : null}
                  </fieldset>
                );
              })}

              {activeCategory === "paths" ? (
                <details className={own.help}><summary>本地模型安装与诊断</summary><ModelInstallPanel
                  modelRootPath={valueOfSetting(
                    settingItems,
                    "MODEL_ROOT_PATH",
                  )}
                  models={models}
                /></details>
              ) : null}

              <div className="settings-actions">
                <button
                  className={buttonClassName({ variant: "default" })}
                  disabled={offline}
                  type="submit"
                >
                  保存配置
                </button>
                <span>
                  {activeCategory === "paths"
                    ? "更改保存后，本地服务会使用新位置。"
                    : "更改保存后，本地服务会重新读取设置。密钥留空时保留原值。"}
                </span>
              </div>
            </FormErrorBanner>
          ) : null}
        </section>
      </div>
    </AppShell>
  );
}

function valueOfSetting(settings: RuntimeSettingItem[], name: string): string {
  return settings.find((entry) => entry.name === name)?.value ?? "";
}

const defaultStatus: SystemStatus = {
  llm: {
    provider: "deepseek",
    configured: false,
    model: null,
    base_url: "",
  },
  obsidian: {
    configured: false,
    exists: false,
    path: null,
    markdown_count: 0,
  },
  product_hunt: {
    configured: false,
    api_url: "",
  },
  external_sources: {
    configured: false,
    urls: [],
  },
  hermes_radar: {
    configured: false,
    exists: false,
    path: null,
    latest_report: null,
    total_count: 0,
    product_hunt_count: 0,
    watcha_count: 0,
  },
  video: {
    inbox_path: "",
    output_path: "",
    inbox_exists: false,
    output_exists: false,
    pending_count: 0,
    ffmpeg_available: false,
  },
  storage: {
    database_path: "",
    database_exists: false,
  },
  asr: {
    provider: "tencent",
    configured: false,
    region: "ap-shanghai",
    engine_model_type: "16k_zh_en",
    max_local_audio_mb: 0,
    local_whisper_configured: false,
    local_whisper_python_path: null,
    local_whisper_model_path: null,
  },
};
