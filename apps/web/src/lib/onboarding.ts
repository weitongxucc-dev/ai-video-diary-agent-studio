import type {
  RuntimeHealth,
  RuntimeHealthItem,
  RuntimeSettings,
  SetupStatus,
  SetupPreflightCheckItem,
  SetupPreflightResponse,
  SystemStatus,
} from "./types";

export type OnboardingChecklistId = string;

export type OnboardingChecklistState =
  "ready" | "attention" | "missing" | "unknown";

export type OnboardingChecklistEntry = {
  id: OnboardingChecklistId;
  title: string;
  detail: string;
  impact: string;
  state: OnboardingChecklistState;
  statusLabel: string;
  isSecret: boolean;
  fixHref: string;
  fixLabel: string;
  secretSummary: string;
  required?: boolean;
};

export type OnboardingChecklistSection = {
  id: string;
  title: string;
  description: string;
  entries: OnboardingChecklistEntry[];
};

export type RedactedSetting = {
  name: string;
  configured: boolean;
  secret: boolean;
};

export type RedactedSettings = {
  settings: RedactedSetting[];
};

export type OnboardingSnapshot = {
  ready: boolean;
  completion: { ready: number; total: number; percent: number };
  blockingCount: number;
  attentionCount: number;
  sources: {
    setup: SetupStatus | null;
    setupError: string | null;
    health: RuntimeHealth | null;
    healthError: string | null;
    settings: RedactedSettings | null;
    settingsError: string | null;
    status: SystemStatus | null;
    statusError: string | null;
    preflight: SetupPreflightResponse | null;
    preflightError: string | null;
  };
  sections: OnboardingChecklistSection[];
  generatedAt: string;
};

const HEALTH_TONE: Record<
  RuntimeHealthItem["status"],
  OnboardingChecklistState
> = {
  ready: "ready",
  missing: "missing",
  degraded: "attention",
  invalid: "attention",
};

function describeState(state: OnboardingChecklistState): string {
  if (state === "ready") return "已就绪";
  if (state === "missing") return "未配置";
  if (state === "attention") return "需要关注";
  return "未知";
}

function settingsValue(
  settings: RuntimeSettings | null,
  name: string,
): { configured: boolean; value: string | null; isSecret: boolean } {
  if (!settings) {
    return { configured: false, value: null, isSecret: false };
  }
  const item = settings.settings.find((entry) => entry.name === name) ?? null;
  if (!item) {
    return { configured: false, value: null, isSecret: false };
  }
  return {
    configured: item.configured,
    value: item.value,
    isSecret: item.secret,
  };
}

function pathConfigured(item: { configured: boolean } | undefined): boolean {
  return Boolean(item?.configured);
}

function statusPathConfigured(
  path: string | null | undefined,
  exists: boolean,
): boolean {
  if (!path || path.length === 0) {
    return false;
  }
  return exists;
}

function buildEntry(args: {
  id: OnboardingChecklistId;
  title: string;
  detail: string;
  impact: string;
  state: OnboardingChecklistState;
  fixHref: string;
  fixLabel: string;
  isSecret: boolean;
  secretSummary: string;
}): OnboardingChecklistEntry {
  return {
    ...args,
    statusLabel: describeState(args.state),
  };
}

function setupMissing(setup: SetupStatus | null, id: string): boolean | null {
  if (!setup || !Array.isArray(setup.missing)) {
    return null;
  }
  return setup.missing.includes(id);
}

function pickHealthItem(
  health: RuntimeHealth | null,
  matches: (item: RuntimeHealthItem) => boolean,
): RuntimeHealthItem | null {
  if (!health || !Array.isArray(health.items)) {
    return null;
  }
  return health.items.find(matches) ?? null;
}

function secretSummary(prefix: string, configured: boolean): string {
  return `${prefix}：${configured ? "已配置（不会显示具体内容）" : "未配置"}`;
}

type PreflightEntryCopy = {
  title: string;
  detail: string;
  impact: string;
};

function preflightEntryCopy(
  check: SetupPreflightCheckItem,
  state: OnboardingChecklistState,
): PreflightEntryCopy {
  const status = check.status;
  const withRepair = (impact: string, repair: string) =>
    state === "ready"
      ? impact
      : `${impact} ${check.required ? "需要处理" : "可稍后配置"}：${repair}`;

  switch (check.id) {
    case "deepseek":
      return {
        title: "对话与文字模型",
        detail:
          status === "ready"
            ? "模型配置已保存，实际调用尚未验证。"
            : status === "not_applicable"
              ? "当前不需要检查对话与文字模型。"
              : status === "missing"
                ? "还没有配置对话与文字模型，请到设置中连接模型。"
                : "模型服务还没有确认可用，请到设置中检查连接情况。",
        impact: withRepair(
          "用于对话助手、选题和写稿；不影响进入工作台和本地视频编辑。",
          "在设置中连接对话模型。",
        ),
      };
    case "pi":
      return {
        title: "对话助手组件",
        detail:
          status === "ready"
            ? "已准备好，实际使用对话助手时再验证。"
            : status === "not_applicable"
              ? "当前不需要检查对话助手组件。"
              : "还没有准备好，对话助手暂时无法启动。",
        impact: withRepair(
          "只影响对话助手；不影响进入工作台和本地视频编辑。",
          "重新安装应用，或联系管理员修复对话助手组件。",
        ),
      };
    case "pi_node":
      return {
        title: "对话助手运行环境",
        detail:
          status === "ready"
            ? "已满足运行要求，实际使用对话助手时再验证。"
            : status === "not_applicable"
              ? "当前不需要检查对话助手运行环境。"
              : "运行环境暂不满足要求，对话助手无法启动。",
        impact: withRepair(
          "只影响对话助手；不影响进入工作台和本地视频编辑。",
          "重新安装应用，或联系管理员修复对话助手运行环境。",
        ),
      };
    case "pi_tools":
      return {
        title: "对话助手工具",
        detail:
          status === "ready"
            ? "已准备好，实际使用对话助手时再验证。"
            : status === "not_applicable"
              ? "当前不需要检查对话助手工具。"
              : "工具文件缺失或无法读取，对话助手暂时无法使用。",
        impact: withRepair(
          "只影响对话助手；不影响进入工作台和本地视频编辑。",
          "重新安装应用，或联系管理员修复对话助手工具。",
        ),
      };
    case "obsidian":
      return {
        title: "本地资料目录",
        detail:
          status === "ready"
            ? "已找到资料目录，可以在选题和写稿时参考其中的笔记。"
            : status === "invalid"
              ? "资料目录暂时无法访问，请到设置中重新选择。"
              : status === "missing"
                ? "还没有设置资料目录，请到设置中填写。"
                : status === "not_applicable"
                  ? "当前不需要检查资料目录。"
                  : "资料目录还没有准备好，请到设置中确认目录和其中的笔记。",
        impact: withRepair(
          "用于读取选题资料和日记笔记；不影响进入工作台和其他编辑。",
          "在设置中选择保存选题资料和日记的文件夹。",
        ),
      };
    case "video_inbox":
      return {
        title: "视频待处理目录",
        detail:
          status === "ready"
            ? "已找到视频待处理目录，可以放入待处理视频。"
            : status === "missing"
              ? "还没有设置视频待处理目录。"
              : status === "not_applicable"
                ? "当前不需要检查视频待处理目录。"
                : "视频待处理目录当前不可用，请到设置中检查或重新选择。",
        impact: withRepair(
          "用于扫描和导入待处理视频；不影响进入工作台。",
          "在设置中选择或创建可用的视频待处理文件夹。",
        ),
      };
    case "video_output":
      return {
        title: "视频输出目录",
        detail:
          status === "ready"
            ? "已找到视频输出目录，处理完成的视频会保存到这里。"
            : status === "missing"
              ? "还没有设置视频输出目录。"
              : status === "not_applicable"
                ? "当前不需要检查视频输出目录。"
                : "视频输出目录当前不可用，请到设置中检查或重新选择。",
        impact: withRepair(
          "用于保存处理完成的视频、字幕和素材；不影响进入工作台。",
          "在设置中选择或创建可用的视频输出文件夹。",
        ),
      };
    case "draft_output":
      return {
        title: "剪映素材包",
        detail:
          status === "ready"
            ? "已找到剪映素材包目录，可以生成素材包。"
            : status === "missing"
              ? "还没有设置剪映素材包目录，请到设置中填写。"
              : status === "not_applicable"
                ? "当前不需要检查剪映素材包目录。"
                : "剪映素材包目录当前不可用，请到设置中检查或重新选择。",
        impact: withRepair(
          "用于生成供剪映使用的素材包；不影响进入工作台和其他编辑。",
          "在设置中选择或创建可用的剪映素材包文件夹。",
        ),
      };
    case "jianying":
      return {
        title: "剪映草稿目录",
        detail:
          status === "ready"
            ? "已找到剪映草稿目录，素材包可以导入剪映。"
            : status === "degraded"
              ? "检测到较新版本的剪映草稿，导入时会以兼容方式写入；导入后请在剪映中刷新草稿箱确认。"
              : status === "not_applicable"
                ? "当前不需要检查剪映草稿目录。"
                : "还没有找到剪映草稿目录，请到设置中选择剪映保存草稿的文件夹。",
        impact: withRepair(
          "用于把素材包导入剪映草稿箱；不影响进入工作台和其他编辑。",
          status === "degraded"
            ? "导入后请在剪映中刷新草稿箱确认。"
            : "在设置中选择剪映保存草稿的文件夹。",
        ),
      };
    case "ffmpeg":
      return {
        title: "视频编码工具",
        detail:
          status === "ready"
            ? "视频编码工具可用，剪辑和导出可以正常进行。"
            : status === "not_applicable"
              ? "当前不需要检查视频编码工具。"
              : "还没有找到视频编码工具，视频剪辑、音频提取和封面生成暂时无法进行。",
        impact: withRepair(
          "用于视频预处理、音频提取、字幕和封面生成。",
          "安装或修复视频编码工具后，重新打开应用再检查。",
        ),
      };
    case "python":
      return {
        title: "基础运行环境",
        detail:
          status === "ready"
            ? "基础运行环境已就绪。"
            : status === "not_applicable"
              ? "当前不需要检查基础运行环境。"
              : "基础运行环境暂时不可用，部分本地处理功能会受影响。",
        impact: withRepair(
          "用于部分本地处理和离线语音转写；不影响进入工作台。",
          "重新安装应用，或联系管理员修复基础运行环境。",
        ),
      };
    case "asr":
      return {
        title: "语音转写",
        detail:
          status === "ready"
            ? "语音转写已配置，实际转写时再验证。"
            : status === "not_applicable"
              ? "当前不需要检查语音转写。"
              : "语音转写还没有配置完整，暂时无法转写语音。",
        impact: withRepair(
          "用于语音日记和语音指令的文字转写；不影响进入工作台和其他编辑。",
          "在设置中选择转写方式（本地离线识别或腾讯云），并补齐所需内容。",
        ),
      };
    case "local_whisper":
      return {
        title: "本地离线语音转写",
        detail:
          status === "ready"
            ? "已设置本地识别程序和模型文件，实际转写时再验证。"
            : status === "not_applicable"
              ? "当前不需要检查本地离线语音转写。"
              : "本地离线语音转写还没有配置完整，不会自动改用云端转写。",
        impact: withRepair(
          "用于离线语音转写；不影响进入工作台和其他编辑。",
          "在设置中配置本地识别程序和模型文件。",
        ),
      };
    default:
      return {
        title: check.label,
        detail: check.summary,
        impact: withRepair(check.impact, check.repair_action),
      };
  }
}

export function buildOnboardingSnapshot(input: {
  setup: SetupStatus | null;
  setupError: string | null;
  health: RuntimeHealth | null;
  healthError: string | null;
  settings: RuntimeSettings | null;
  settingsError: string | null;
  status: SystemStatus | null;
  statusError: string | null;
  preflight?: SetupPreflightResponse | null;
  preflightError?: string | null;
}): OnboardingSnapshot {
  const { setup, health, settings, status, settingsError } = input;

  const modelApiKey = settingsValue(settings, "LLM_API_KEY");
  const legacyDeepseekKey = settingsValue(settings, "DEEPSEEK_API_KEY");
  const configuredModelKey = modelApiKey.configured
    ? modelApiKey
    : legacyDeepseekKey;
  const productHunt = settingsValue(settings, "PRODUCT_HUNT_TOKEN");
  const tencentSecretId = settingsValue(settings, "TENCENTCLOUD_SECRET_ID");
  const tencentSecretKey = settingsValue(settings, "TENCENTCLOUD_SECRET_KEY");
  const localWhisperPython = settingsValue(
    settings,
    "LOCAL_WHISPER_PYTHON_PATH",
  );
  const localWhisperRuntime = settingsValue(settings, "LOCAL_WHISPER_BACKEND").value === "whisper_cpp"
    ? settingsValue(settings, "LOCAL_WHISPER_CLI_PATH") : localWhisperPython;
  const localWhisperModel = settingsValue(settings, "LOCAL_WHISPER_MODEL_PATH");
  const draftOutput = settingsValue(settings, "DRAFT_OUTPUT_PATH");
  const jianyingRoot = settingsValue(settings, "JIANYING_DRAFT_ROOT_PATH");

  const obsidianConfigured = pathConfigured(
    status?.obsidian.exists ? { configured: true } : undefined,
  );
  const videoInboxConfigured = statusPathConfigured(
    status?.video.inbox_path,
    status?.video.inbox_exists ?? false,
  );
  const videoOutputConfigured = statusPathConfigured(
    status?.video.output_path,
    status?.video.output_exists ?? false,
  );
  const databaseConfigured = status?.storage.database_exists ?? false;
  const ffmpegConfigured = status?.video.ffmpeg_available ?? false;

  const modelEntry: OnboardingChecklistEntry = (() => {
    const llmHealth = pickHealthItem(
      health,
      (item) =>
        item.id.toLowerCase().includes("llm") ||
        item.id.toLowerCase().includes("deepseek") ||
        item.label.includes("DeepSeek"),
    );
    const llmMissing =
      setupMissing(setup, "llm_api_key") ??
      setupMissing(setup, "deepseek_api_key");

    let state: OnboardingChecklistState = "unknown";
    let detail = "还没有读取模型连接情况。";

    if (llmMissing !== null) {
      state = llmMissing ? "missing" : "ready";
      detail = llmMissing
        ? "还没有连接模型服务，请到设置中完成连接。"
        : "模型服务已配置。";
    } else if (llmHealth) {
      state = HEALTH_TONE[llmHealth.status];
      detail =
        llmHealth.status === "ready"
          ? "模型服务可以使用。"
          : llmHealth.status === "missing"
            ? "还没有完成模型服务设置，请到设置中连接模型。"
            : "模型服务暂时还没有确认可用，请到设置中检查连接情况。";
    } else if (configuredModelKey.configured) {
      state = "ready";
      detail = "模型服务已配置。";
    } else if (!configuredModelKey.configured) {
      state = "missing";
      detail = "还没有连接模型服务，请到设置中完成连接。";
    }

    return buildEntry({
      id: "deepseek_api_key",
      title: "对话与文字模型",
      detail,
      impact: "没有可用的模型，AI 生成、语音转写和运行检查都会受影响。",
      state,
      fixHref: "/settings?section=model",
      fixLabel: "连接模型",
      isSecret: true,
      secretSummary: secretSummary(
        "模型服务密钥",
        configuredModelKey.configured,
      ),
    });
  })();

  const obsidianEntry: OnboardingChecklistEntry = (() => {
    let state: OnboardingChecklistState = "unknown";
    let detail = "还没有读取 Obsidian 资料目录。";

    if (status?.obsidian.path) {
      state = obsidianConfigured ? "ready" : "missing";
      detail = obsidianConfigured
        ? (status.obsidian.markdown_count === null ? "资料目录可用，内容会在需要时读取。" : `已找到资料目录，共 ${status.obsidian.markdown_count} 篇笔记。`)
        : `找不到目录：${status.obsidian.path}`;
    } else if (status) {
      state = "missing";
      detail = "还没有填写 Obsidian 资料目录。";
    }

    return buildEntry({
      id: "obsidian_vault",
      title: "Obsidian 资料目录",
      detail,
      impact: "没有资料目录，助手无法参考你的笔记、选题和日记。",
      state,
      fixHref: "/settings",
      fixLabel: "去设置目录",
      isSecret: false,
      secretSummary: "Obsidian 资料目录：未配置",
    });
  })();

  const videoInboxEntry: OnboardingChecklistEntry = (() => {
    let state: OnboardingChecklistState = "unknown";
    let detail = "还没有读取视频待处理目录。";

    if (status?.video.inbox_path) {
      state = videoInboxConfigured ? "ready" : "missing";
      // Only existence is verified here, so the copy must not claim readiness or
      // writability; the material library reports the directory's real state.
      detail = videoInboxConfigured
        ? `已找到视频待处理目录，当前 ${status.video.pending_count} 个待处理视频。`
        : `找不到目录：${status.video.inbox_path}`;
    } else if (status) {
      state = "missing";
      detail = "还没有填写视频待处理目录。";
    }

    return buildEntry({
      id: "video_inbox",
      title: "视频待处理目录",
      detail,
      impact: "没有视频待处理目录，新视频无法被发现和处理。",
      state,
      fixHref: "/settings",
      fixLabel: "去设置目录",
      isSecret: false,
      secretSummary: "视频待处理目录：未配置",
    });
  })();

  const videoOutputEntry: OnboardingChecklistEntry = buildEntry({
    id: "video_output",
    title: "视频输出目录",
    // output_exists only proves the path was found; writability is never probed
    // by this status call, so claiming "可写" here would outrun the evidence.
    detail: videoOutputConfigured
      ? "已找到视频输出目录。"
      : status?.video.output_path
        ? `找不到目录：${status.video.output_path}`
        : "还没有填写视频输出目录。",
    impact: "没有视频输出目录，处理完成的视频和重录报告将无法保存。",
    state: videoOutputConfigured
      ? "ready"
      : status?.video.output_path
        ? "missing"
        : "missing",
    fixHref: "/settings",
    fixLabel: "去设置目录",
    isSecret: false,
    secretSummary: "视频输出目录：未配置",
  });

  const draftOutputEntry: OnboardingChecklistEntry = (() => {
    if (draftOutput.configured) {
      return buildEntry({
        id: "draft_output",
        title: "剪映素材包",
        detail: jianyingRoot.configured
          ? "剪映素材包目录和剪映草稿位置都已设置，可以自动生成素材包并尝试导入剪映。"
          : "剪映素材包目录已设置；还没有设置剪映草稿位置，目前只会生成素材包，不会自动导入剪映。",
        impact: jianyingRoot.configured
          ? "可以生成剪映素材包并尝试导入剪映。"
          : "可以生成剪映素材包；补上剪映草稿位置后可以尝试自动导入。",
        state: jianyingRoot.configured ? "ready" : "attention",
        fixHref: "/settings",
        fixLabel: jianyingRoot.configured
          ? "查看设置"
          : "去设置剪映草稿位置",
        isSecret: false,
        secretSummary: `剪映素材包：${jianyingRoot.configured ? "已配置" : "素材包目录已配置，剪映草稿位置未配置"}`,
      });
    }
    if (settingsError) {
      return buildEntry({
        id: "draft_output",
        title: "剪映素材包",
        detail: "暂时无法读取设置，请重新检查。",
        impact: "暂时无法确认剪映素材包设置；设置恢复后重新检查即可。",
        state: "unknown",
        fixHref: "/settings",
        fixLabel: "查看设置",
        isSecret: false,
        secretSummary: "剪映素材包：未读取",
      });
    }
    return buildEntry({
      id: "draft_output",
      title: "剪映素材包",
      detail:
        "请到设置中填写剪映素材包目录，用于生成供剪映使用的素材包。",
      impact: "没有设置剪映素材包目录，剪映素材包无法生成。",
      state: "missing",
      fixHref: "/settings",
      fixLabel: "去设置目录",
      isSecret: false,
      secretSummary: "剪映素材包：未配置",
    });
  })();

  const databaseEntry: OnboardingChecklistEntry = buildEntry({
    id: "database",
    title: "工作数据存储",
    detail: databaseConfigured
      ? "数据保存位置可用。"
      : "还没有找到数据文件，请确认数据保存位置可以使用。",
    impact: "没有可用的数据存储，创作任务、偏好设置和反馈学习都无法保存。",
    state: databaseConfigured ? "ready" : "missing",
    fixHref: "/settings",
    fixLabel: "去设置目录",
    isSecret: false,
    secretSummary: "工作数据存储：未配置",
  });

  const ffmpegEntry: OnboardingChecklistEntry = buildEntry({
    id: "ffmpeg",
    title: "视频编码工具",
    detail: ffmpegConfigured
      ? "视频编码工具可用，视频剪辑和导出可以正常进行。"
      : "还没有找到视频编码工具，视频精剪、合并和静音处理暂时无法进行。",
    impact: "缺少视频编码工具，视频处理能力会受到限制。",
    state: ffmpegConfigured ? "ready" : "missing",
    fixHref: "https://ffmpeg.org/download.html",
    fixLabel: "安装视频编码工具",
    isSecret: false,
    secretSummary: "视频编码工具：不可用",
  });

  const productHuntEntry: OnboardingChecklistEntry = buildEntry({
    id: "product_hunt_token",
    title: "Product Hunt 资讯来源",
    detail: productHunt.configured
      ? "已配置（不会显示具体内容）。"
      : "可选；不填会跳过 Product Hunt 来源。",
    impact: "跳过 Product Hunt 会让资讯来源少一类。",
    state: productHunt.configured ? "ready" : "attention",
    fixHref: "/settings",
    fixLabel: "去设置来源",
    isSecret: true,
    secretSummary: secretSummary("Product Hunt 来源密钥", productHunt.configured),
  });

  const asrEntry: OnboardingChecklistEntry = (() => {
    const hasTencent =
      tencentSecretId.configured && tencentSecretKey.configured;
    const hasLocal =
      localWhisperRuntime.configured && localWhisperModel.configured;
    const useCloud = settingsValue(settings, "ASR_PROVIDER").value === "tencentcloud";
    const provider = useCloud ? "腾讯云语音转写" : "本地离线语音转写";
    if (useCloud ? hasTencent : hasLocal) {
      return buildEntry({
        id: "tencentcloud_asr",
        title: "语音转写",
        detail: `${provider}已配置，实际转写时再验证。`,
        impact: "可以使用语音转写。",
        state: "ready",
        fixHref: "/settings",
        fixLabel: "查看语音转写设置",
        isSecret: true,
        secretSummary: `语音转写：${provider}`,
      });
    }
    return buildEntry({
      id: "tencentcloud_asr",
      title: "语音转写",
      detail:
        `${provider}还没有配置完整，语音暂时无法转写；不会自动改用另一种方式。`,
      impact: "没有可用的语音转写，语音日记和语音指令无法转写。",
      state: "missing",
      fixHref: "/settings",
      fixLabel: "去设置语音转写",
      isSecret: true,
      secretSummary: secretSummary("语音转写设置", false),
    });
  })();

  const localWhisperEntry: OnboardingChecklistEntry = buildEntry({
    id: "local_whisper",
    title: "本地离线语音转写",
    detail:
      localWhisperRuntime.configured && localWhisperModel.configured
        ? "已设置本地识别程序和模型文件，实际转写时再验证。"
        : "还没有填写本地识别程序或模型文件，不会自动改用云端转写。",
    impact: "没有本地离线语音转写，断网时无法转写语音。",
    state:
      localWhisperRuntime.configured && localWhisperModel.configured
        ? "ready"
        : "attention",
    fixHref: "/settings",
    fixLabel: "去设置本地语音转写",
    isSecret: false,
    secretSummary: "本地离线语音转写：未配置",
  });

  let sections: OnboardingChecklistSection[] = [
    {
      id: "model",
      title: "AI 模型",
      description: "模型服务可用后，才能继续生成选题、口播稿和剪辑计划。",
      entries: [modelEntry, productHuntEntry, asrEntry, localWhisperEntry],
    },
    {
      id: "paths",
      title: "本地目录",
      description: "Obsidian、视频、剪映和数据存储都需要设置本地目录。",
      entries: [
        obsidianEntry,
        videoInboxEntry,
        videoOutputEntry,
        draftOutputEntry,
        databaseEntry,
      ],
    },
    {
      id: "system",
      title: "视频处理",
      description: "视频编码工具可用后，才能正常剪辑和导出视频。",
      entries: [ffmpegEntry],
    },
  ];

  if (input.preflight) {
    const preflightEntries = input.preflight.checks.map((check) => {
      const state: OnboardingChecklistState =
        check.status === "ready" || check.status === "not_applicable"
          ? "ready"
          : check.required
            ? "missing"
            : "attention";
      const copy = preflightEntryCopy(check, state);
      return {
        ...buildEntry({
          id: check.id,
          title: copy.title,
          detail: copy.detail,
          impact: copy.impact,
          state,
          fixHref: "/settings",
          fixLabel: check.settings_target ? "打开对应设置" : "查看设置",
          isSecret: check.id === "deepseek" || check.id === "asr",
          secretSummary: `${copy.title}：${describeState(state)}`,
        }),
        required: check.required,
      };
    });
    sections = [
      {
        id: "required",
        title: "工作区存储",
        description:
          "工作区存储必须可用，用于保存当前工作区的数据；不会自动切换到其他磁盘。",
        entries: preflightEntries.filter((entry) => entry.required),
      },
      {
        id: "optional",
        title: "可稍后配置",
        description:
          "语音识别、知识库、剪映和对话助手不会阻止进入工作台，只影响对应功能。",
        entries: preflightEntries.filter((entry) => !entry.required),
      },
    ];
  }

  const allEntries = sections.flatMap((section) => section.entries);
  const readyCount = allEntries.filter(
    (entry) => entry.state === "ready",
  ).length;
  const blockingCount = allEntries.filter(
    (entry) => entry.required === true && entry.state !== "ready",
  ).length;
  const attentionCount = allEntries.filter(
    (entry) => entry.required !== true && entry.state !== "ready",
  ).length;
  const total = allEntries.length;
  const percent = total === 0 ? 0 : Math.round((readyCount / total) * 100);

  return {
    ready:
      input.preflight?.overall === "ready",
    completion: { ready: readyCount, total, percent },
    blockingCount,
    attentionCount,
    sources: {
      setup: input.setup,
      setupError: input.setupError,
      health: input.health,
      healthError: input.healthError,
      settings: input.settings
        ? {
            settings: input.settings.settings.map((entry) => ({
              name: entry.name,
              configured: entry.configured,
              secret: entry.secret,
            })),
          }
        : null,
      settingsError: input.settingsError,
      status: input.status,
      statusError: input.statusError,
      preflight: input.preflight ?? null,
      preflightError: input.preflightError ?? null,
    },
    sections,
    generatedAt: new Date().toISOString(),
  };
}

export function summarizeOnboardingHealth(snapshot: OnboardingSnapshot): {
  tone: "green" | "yellow" | "red";
  headline: string;
  detail: string;
} {
  if (!snapshot.sources.preflight) {
    return { tone: "red", headline: "无法确认工作区存储", detail: "请重新检查。其他可选项目的状态不能替代工作区存储检查。" };
  }
  if (snapshot.ready) {
    if (snapshot.attentionCount > 0) {
      return {
        tone: "yellow",
        headline: "已可进入工作台",
        detail: `工作区存储已就绪，还有 ${snapshot.attentionCount} 项增强能力可稍后配置。`,
      };
    }
    return {
      tone: "green",
      headline: "工作区可用",
      detail: "可以进入工作台，各项能力在使用时检查实际条件。",
    };
  }
  if (snapshot.blockingCount > 0) {
    return {
      tone: "red",
      headline: `还有 ${snapshot.blockingCount} 项必须配置`,
      detail: `请恢复原工作区存储后重试。${
        snapshot.attentionCount > 0
          ? `另有 ${snapshot.attentionCount} 项建议关注。`
          : ""
      }`,
    };
  }
  return {
    tone: "yellow",
    headline: `有 ${snapshot.attentionCount} 项需要关注`,
    detail: "没有必须先处理的项目，建议补齐这些项以获得完整体验。",
  };
}
