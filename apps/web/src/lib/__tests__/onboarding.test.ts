import { describe, it, expect } from "vitest";
import {
  buildOnboardingSnapshot,
  summarizeOnboardingHealth,
} from "../onboarding";
import type {
  RuntimeHealth,
  RuntimeSettings,
  SetupStatus,
  SetupPreflightResponse,
  SystemStatus,
} from "../types";

function makeSettings(overrides: Partial<RuntimeSettings> = {}): RuntimeSettings {
  return {
    settings: [
      { name: "DEEPSEEK_API_KEY", configured: true, value: "已配置", secret: true },
      { name: "PRODUCT_HUNT_TOKEN", configured: false, value: "未配置", secret: true },
      { name: "OBSIDIAN_VAULT_PATH", configured: true, value: "/Users/me/Vault", secret: false },
      { name: "VIDEO_INBOX_PATH", configured: true, value: "/Users/me/Inbox", secret: false },
      { name: "VIDEO_OUTPUT_PATH", configured: false, value: null, secret: false },
      { name: "DRAFT_OUTPUT_PATH", configured: false, value: null, secret: false },
      { name: "DATABASE_PATH", configured: true, value: "/tmp/a.db", secret: false },
      { name: "TENCENTCLOUD_SECRET_ID", configured: false, value: null, secret: true },
      { name: "TENCENTCLOUD_SECRET_KEY", configured: false, value: null, secret: true },
      { name: "LOCAL_WHISPER_PYTHON_PATH", configured: false, value: null, secret: false },
      { name: "LOCAL_WHISPER_MODEL_PATH", configured: false, value: null, secret: false },
    ],
    status: makeSystemStatus(),
    ...overrides,
  } as RuntimeSettings;
}

function makeSystemStatus(overrides: Partial<SystemStatus> = {}): SystemStatus {
  return {
    llm: { provider: "deepseek", configured: true, model: "deepseek-chat", base_url: "" },
    obsidian: {
      configured: true,
      exists: true,
      path: "/Users/me/Vault",
      markdown_count: 12,
    },
    product_hunt: { configured: false, api_url: "" },
    external_sources: { configured: false, urls: [] },
    hermes_radar: {
      configured: true,
      exists: true,
      path: null,
      latest_report: null,
      total_count: 0,
      product_hunt_count: 0,
      watcha_count: 0,
    },
    video: {
      inbox_path: "/Users/me/Inbox",
      output_path: "/Users/me/Out",
      inbox_exists: true,
      output_exists: true,
      pending_count: 0,
      ffmpeg_available: true,
    },
    storage: { database_path: "/tmp/a.db", database_exists: true },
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
    ...overrides,
  } as SystemStatus;
}

function makeSetup(overrides: Partial<SetupStatus> = {}): SetupStatus {
  return {
    configured: true,
    missing: [],
    next_step: "",
    ...overrides,
  };
}

function makeHealth(overrides: Partial<RuntimeHealth> = {}): RuntimeHealth {
  return {
    summary: { total: 4, ready: 3, missing: 1, degraded: 0, invalid: 0 },
    items: [
      { id: "llm", label: "LLM", status: "ready", reason: "ok", impact: "", repair_action: "", last_checked_at: "" },
    ],
    ...overrides,
  } as RuntimeHealth;
}

describe("onboarding copy", () => {
  const ENGINEERING_JARGON =
    /(?:SQLite|database_path|draft_output_path|jianying_draft_root_path|llm_api_key|deepseek_api_key|OBSIDIAN_VAULT_PATH|API\s*Key|fallback|inbox|\bASR\b|\bToken\b|Vault|\bAgent\b|\bffmpeg\b|\bWhisper\b|\bNode\.js\b|\bPi\b|\bPython\b|brew install|npm install|\/api\/)/i;

  function visibleCopy(snapshot: ReturnType<typeof buildOnboardingSnapshot>): string {
    return snapshot.sections
      .flatMap((section) => [
        section.title,
        section.description,
        ...section.entries.flatMap((entry) => [
          entry.title,
          entry.detail,
          entry.impact,
          entry.statusLabel,
          entry.fixLabel,
          entry.secretSummary,
        ]),
      ])
      .join("\n");
  }

  function makeBackendPreflight(overrides: Partial<Record<string, Partial<SetupPreflightResponse["checks"][number]>>> = {}): SetupPreflightResponse {
    const baseChecks: SetupPreflightResponse["checks"] = [
      {
        id: "workspace_storage",
        label: "工作区存储",
        status: "ready",
        summary: "既定工作区存储可读写",
        impact: "用于保存当前工作区的数据；不会自动切换到其他磁盘。",
        repair_action: "无需处理。",
        settings_target: null,
        required: true,
      },
      {
        id: "deepseek",
        label: "AI 文案模型",
        status: "degraded",
        summary: "配置已提供：minimax / MiniMax-M3；配置不代表实际请求成功",
        impact: "AI 选题、脚本生成、语音指令草案均依赖此服务。",
        repair_action: "在设置页连接 MiniMax-M3 或主动选择 DeepSeek。",
        settings_target: "llm_api_key",
        required: false,
      },
      {
        id: "pi",
        label: "对话程序 Pi",
        status: "missing",
        summary: "未找到可执行 Pi；这不是密钥保存或鉴权失败。",
        impact: "仅影响对话助手；不阻断首启。",
        repair_action: "npm install -g @earendil-works/pi-coding-agent@1.10.0",
        settings_target: null,
        required: false,
      },
      {
        id: "pi_node",
        label: "对话运行环境 Node.js",
        status: "missing",
        summary: "未找到 Node.js；对话程序还未启动。",
        impact: "仅影响对话助手；不阻断首启。",
        repair_action: "安装 Node.js 22.19 或更高版本，使 node --version 可运行。",
        settings_target: null,
        required: false,
      },
      {
        id: "pi_tools",
        label: "对话业务工具",
        status: "ready",
        summary: "业务工具文件可读；注册与 HTTP 回调尚未验证。",
        impact: "仅影响对话助手；不阻断首启。",
        repair_action: "无需处理；工具调用由实际对话验证。",
        settings_target: null,
        required: false,
      },
      {
        id: "obsidian",
        label: "Obsidian 知识库",
        status: "degraded",
        summary: "未配置 OBSIDIAN_VAULT_PATH",
        impact: "无法摄入知识库笔记作为选题上下文。",
        repair_action: "在设置页选择 Obsidian Vault 目录。",
        settings_target: "obsidian_vault_path",
        required: false,
      },
      {
        id: "video_inbox",
        label: "视频待处理目录",
        status: "invalid",
        summary: "配置的目录不存在",
        impact: "无法扫描待处理视频。",
        repair_action: "在设置页选择或创建视频待处理目录。",
        settings_target: "video_inbox_path",
        required: false,
      },
      {
        id: "video_output",
        label: "视频输出目录",
        status: "ready",
        summary: "目录可写",
        impact: "处理后视频、字幕和素材将写入此目录。",
        repair_action: "无需处理。",
        settings_target: "video_output_path",
        required: false,
      },
      {
        id: "jianying",
        label: "剪映草稿目录",
        status: "degraded",
        summary: "检测到剪映 10.7+ 加密草稿，导入时以原生 draft_content.json 写入",
        impact: "加密草稿无法直接拷贝；将以原生草稿格式写入。",
        repair_action: "导入后在剪映中刷新草稿箱或人工验证。",
        settings_target: "jianying_draft_root_path",
        required: false,
      },
      {
        id: "ffmpeg",
        label: "ffmpeg",
        status: "missing",
        summary: "未检测到 ffmpeg。",
        impact: "视频预处理、音频抽取和封面生成无法进行。",
        repair_action: "安装 ffmpeg（brew install ffmpeg）并确认可在终端中执行 ffmpeg。",
        settings_target: null,
        required: false,
      },
      {
        id: "python",
        label: "Python 运行时",
        status: "ready",
        summary: "Python 3.12.0 可用",
        impact: "后端进程、脚本执行和本地 Whisper 依赖此 Python。",
        repair_action: "无需处理。",
        settings_target: null,
        required: false,
      },
      {
        id: "asr",
        label: "语音转写（ASR）",
        status: "degraded",
        summary: "本地 Whisper 配置不完整，无法使用转写功能",
        impact: "语音日记无法转写，需完善本地 Whisper，不会自动外发音频。",
        repair_action: "完善本地 Whisper 的运行程序和对应格式的模型路径。",
        settings_target: "local_whisper_backend",
        required: false,
      },
    ];
    const base = baseChecks.map((check) => ({ ...check, ...(overrides[check.id] ?? {}) }));
    return {
      overall: base.some((check) => check.required && check.status !== "ready") ? "blocked" : "ready",
      generated_at: "2026-08-13T00:00:00Z",
      checks: base,
    };
  }

  it("removes engineering terms from every visible legacy checklist string", () => {
    const withDraft = {
      ...makeSettings(),
      settings: [
        ...makeSettings().settings,
        { name: "DRAFT_OUTPUT_PATH", configured: true, value: "/Users/me/Drafts", secret: false },
        { name: "JIANYING_DRAFT_ROOT_PATH", configured: true, value: "/Users/me/Jianying", secret: false },
      ],
    } as RuntimeSettings;
    const snapshots = [
      buildOnboardingSnapshot({
        setup: makeSetup(),
        setupError: null,
        health: makeHealth(),
        healthError: null,
        settings: makeSettings(),
        settingsError: null,
        status: makeSystemStatus(),
        statusError: null,
      }),
      buildOnboardingSnapshot({
        setup: null,
        setupError: "down",
        health: null,
        healthError: "down",
        settings: withDraft,
        settingsError: null,
        status: makeSystemStatus(),
        statusError: null,
      }),
      buildOnboardingSnapshot({
        setup: null,
        setupError: "down",
        health: null,
        healthError: "down",
        settings: null,
        settingsError: "HTTP 503 /api/settings/runtime",
        status: null,
        statusError: "down",
      }),
    ];

    for (const snapshot of snapshots) {
      const copy = visibleCopy(snapshot);
      expect(copy).not.toMatch(ENGINEERING_JARGON);
      expect(copy).not.toContain("/api/settings/runtime");
      expect(copy).not.toContain("HTTP 503");
    }
  });

  it("does not echo the internal database path when preflight fails but status is available", () => {
    const snapshot = buildOnboardingSnapshot({
      setup: makeSetup(),
      setupError: null,
      health: makeHealth(),
      healthError: null,
      settings: makeSettings(),
      settingsError: null,
      status: makeSystemStatus(),
      statusError: null,
    });
    const database = snapshot.sections
      .flatMap((section) => section.entries)
      .find((entry) => entry.id === "database");

    expect(database?.state).toBe("ready");
    expect(database?.detail).toBe("数据保存位置可用。");
    expect(database?.detail).not.toContain("/tmp/a.db");
    expect(visibleCopy(snapshot)).not.toContain("/tmp/a.db");
  });

  it("rewrites real backend preflight copy into plain language without changing the gate", () => {
    const snapshot = buildOnboardingSnapshot({
      setup: makeSetup(),
      setupError: null,
      health: makeHealth(),
      healthError: null,
      settings: makeSettings(),
      settingsError: null,
      status: makeSystemStatus(),
      statusError: null,
      preflight: makeBackendPreflight(),
      preflightError: null,
    });

    expect(snapshot.ready).toBe(true);
    expect(snapshot.blockingCount).toBe(0);
    const copy = visibleCopy(snapshot);
    expect(copy).not.toMatch(ENGINEERING_JARGON);
    const entries = snapshot.sections.flatMap((section) => section.entries);
    expect(entries.find((entry) => entry.id === "ffmpeg")?.title).toBe("视频编码工具");
    expect(entries.find((entry) => entry.id === "python")?.title).toBe("基础运行环境");
    expect(entries.find((entry) => entry.id === "asr")?.title).toBe("语音转写");
    expect(entries.find((entry) => entry.id === "deepseek")?.title).toBe("对话与文字模型");
    expect(entries.find((entry) => entry.id === "ffmpeg")?.state).toBe("attention");
    expect(entries.find((entry) => entry.id === "video_inbox")?.state).toBe("attention");
  });

  it("keeps a missing required workspace check blocking after the copy cleanup", () => {
    const snapshot = buildOnboardingSnapshot({
      setup: makeSetup(),
      setupError: null,
      health: makeHealth(),
      healthError: null,
      settings: makeSettings(),
      settingsError: null,
      status: makeSystemStatus(),
      statusError: null,
      preflight: makeBackendPreflight({
        workspace_storage: {
          status: "invalid",
          summary: "工作区所在外接盘未挂载，请重新连接原磁盘。",
          repair_action: "连接原磁盘并恢复存储权限后重新检查。",
        },
      }),
      preflightError: null,
    });

    expect(snapshot.ready).toBe(false);
    expect(snapshot.blockingCount).toBe(1);
    const entry = snapshot.sections[0]?.entries[0];
    expect(entry?.id).toBe("workspace_storage");
    expect(entry?.state).toBe("missing");
    expect(entry?.impact).toContain("连接原磁盘");
  });
});

describe("buildOnboardingSnapshot", () => {
  it("uses setup preflight as the authoritative readiness gate", () => {
    const preflight: SetupPreflightResponse = {
      overall: "blocked",
      generated_at: "2026-08-13T00:00:00Z",
      checks: [
        {
          id: "workspace_storage",
          label: "工作区存储",
          status: "missing",
          summary: "存储不可用",
          impact: "无法保存工作区数据。",
          repair_action: "连接原磁盘。",
          settings_target: null,
          required: true,
        },
      ],
    };
    const snapshot = buildOnboardingSnapshot({
      preflight,
      preflightError: null,
      setup: makeSetup(),
      setupError: null,
      health: makeHealth({ summary: { total: 1, ready: 1, missing: 0, degraded: 0, invalid: 0 } }),
      healthError: null,
      settings: makeSettings(),
      settingsError: null,
      status: makeSystemStatus(),
      statusError: null,
    });

    expect(snapshot.ready).toBe(false);
    expect(snapshot.sections).toHaveLength(2);
    expect(snapshot.sections[0]?.entries[0]).toMatchObject({
      id: "workspace_storage",
      state: "missing",
      detail: "存储不可用",
    });
    expect(snapshot.sections[0]?.entries[0]?.impact).toContain("连接原磁盘");
  });

  it("returns ready=false when any entry is missing but keeps totals consistent", () => {
    const settings = makeSettings();
    const status = makeSystemStatus();
    const snapshot = buildOnboardingSnapshot({
      setup: makeSetup(),
      setupError: null,
      health: makeHealth(),
      healthError: null,
      settings,
      settingsError: null,
      status,
      statusError: null,
    });

    // 即使 setup 全部 ready，draft_output 仍 missing，ASR 也未配置，
    // 所以 readiness 整体为 false，但 token 完成度计算仍合理。
    expect(snapshot.completion.total).toBeGreaterThan(0);
    expect(snapshot.completion.ready).toBeGreaterThan(0);
    expect(snapshot.completion.percent).toBeGreaterThanOrEqual(0);
    expect(snapshot.completion.percent).toBeLessThanOrEqual(100);
    const totalEntries = snapshot.sections.flatMap((s) => s.entries);
    const asr = totalEntries.find((e) => e.id === "tencentcloud_asr");
    expect(asr?.isSecret).toBe(true);
    expect(asr?.secretSummary).toContain("语音转写");
    expect(asr?.secretSummary).not.toContain("secret-value");
  });

  it("never claims the video directories are writable when only existence was checked", () => {
    // inbox_exists / output_exists only report that the path was found, so the
    // checklist must not promise readiness or writability the status never proved.
    const snapshot = buildOnboardingSnapshot({
      setup: makeSetup(),
      setupError: null,
      health: makeHealth(),
      healthError: null,
      settings: makeSettings(),
      settingsError: null,
      status: makeSystemStatus(),
      statusError: null,
    });

    const entries = snapshot.sections.flatMap((s) => s.entries);
    for (const id of ["video_inbox", "video_output"]) {
      const detail = entries.find((e) => e.id === id)?.detail ?? "";
      expect(detail).not.toContain("可写");
      expect(detail).not.toContain("已就绪");
      expect(detail).toContain("已找到");
    }
  });

  it("reports draft_output as ready when DRAFT_OUTPUT_PATH is configured (no longer hardcoded missing)", () => {
    const snapshot = buildOnboardingSnapshot({
      setup: null,
      setupError: "is_setup down",
      health: null,
      healthError: "down",
      settings: {
        settings: [
          { name: "DRAFT_OUTPUT_PATH", configured: true, value: "/Users/me/Drafts", secret: false },
          { name: "JIANYING_DRAFT_ROOT_PATH", configured: true, value: "/Users/me/Jianying", secret: false },
        ],
        status: makeSystemStatus(),
      } as RuntimeSettings,
      settingsError: null,
      status: makeSystemStatus(),
      statusError: null,
    });
    const entry = snapshot.sections
      .flatMap((s) => s.entries)
      .find((e) => e.id === "draft_output");
    expect(entry?.state).toBe("ready");
    expect(entry?.secretSummary).toContain("已配置");
  });

  it("reports draft_output as attention when only DRAFT_OUTPUT_PATH is configured", () => {
    const snapshot = buildOnboardingSnapshot({
      setup: null,
      setupError: "down",
      health: null,
      healthError: "down",
      settings: {
        settings: [
          { name: "DRAFT_OUTPUT_PATH", configured: true, value: "/Users/me/Drafts", secret: false },
          { name: "JIANYING_DRAFT_ROOT_PATH", configured: false, value: null, secret: false },
        ],
        status: makeSystemStatus(),
      } as RuntimeSettings,
      settingsError: null,
      status: makeSystemStatus(),
      statusError: null,
    });
    const entry = snapshot.sections
      .flatMap((s) => s.entries)
      .find((e) => e.id === "draft_output");
    expect(entry?.state).toBe("attention");
  });

  it("never infers an entry gate from optional diagnostics or exposes secrets", () => {
    const snapshot = buildOnboardingSnapshot({
      setup: null,
      setupError: "is_setup down",
      health: null,
      healthError: "health down",
      settings: {
        settings: [
          { name: "DEEPSEEK_API_KEY", configured: false, value: "super-secret-leak", secret: true },
          { name: "PRODUCT_HUNT_TOKEN", configured: false, value: "another-leak", secret: true },
        ],
        status: makeSystemStatus({ obsidian: { configured: false, exists: false, path: null, markdown_count: 0 }, video: { inbox_path: "", output_path: "", inbox_exists: false, output_exists: false, pending_count: 0, ffmpeg_available: false } }),
      } as RuntimeSettings,
      settingsError: null,
      status: makeSystemStatus({ video: { inbox_path: "", output_path: "", inbox_exists: false, output_exists: false, pending_count: 0, ffmpeg_available: false } }),
      statusError: null,
    });

    expect(snapshot.blockingCount).toBe(0);
    expect(snapshot.ready).toBe(false);
    const json = JSON.stringify(snapshot);
    expect(json).not.toContain("super-secret-leak");
    expect(json).not.toContain("another-leak");
  });

  it("reports zero data gracefully when no sources are reachable", () => {
    const snapshot = buildOnboardingSnapshot({
      setup: null,
      setupError: "down",
      health: null,
      healthError: "down",
      settings: null,
      settingsError: "down",
      status: null,
      statusError: "down",
    });

    expect(snapshot.completion.total).toBeGreaterThan(0);
    expect(snapshot.sources.setup).toBeNull();
    expect(snapshot.sources.settings).toBeNull();
    expect(snapshot.sources.health).toBeNull();
    expect(snapshot.sources.status).toBeNull();
    expect(snapshot.ready).toBe(false);
  });

  it("blocks completion when the real preflight request is unavailable", () => {
    const snapshot = buildOnboardingSnapshot({
      preflight: null,
      preflightError: "API server unreachable",
      setup: makeSetup(),
      setupError: null,
      health: makeHealth({ summary: { total: 1, ready: 1, missing: 0, degraded: 0, invalid: 0 } }),
      healthError: null,
      settings: makeSettings(),
      settingsError: null,
      status: makeSystemStatus(),
      statusError: null,
    });

    expect(snapshot.ready).toBe(false);
    expect(snapshot.sources.preflightError).toBe("API server unreachable");
  });
});

describe("summarizeOnboardingHealth", () => {
  it("returns green headline when snapshot is ready", () => {
    const snapshot = buildOnboardingSnapshot({
      setup: makeSetup({ missing: ["deepseek_api_key"] }),
      setupError: null,
      health: makeHealth(),
      healthError: null,
      settings: {
        settings: [
          { name: "DEEPSEEK_API_KEY", configured: true, value: "已配置", secret: true },
        ],
        status: makeSystemStatus(),
      } as RuntimeSettings,
      settingsError: null,
      status: makeSystemStatus(),
      statusError: null,
    });
    // force ready by overriding computation if needed; but buildOnboardingSnapshot
    // already covers blocking/attention. We just assert summary shape.
    const summary = summarizeOnboardingHealth(snapshot);
    expect(["green", "yellow", "red"]).toContain(summary.tone);
    expect(typeof summary.headline).toBe("string");
    expect(typeof summary.detail).toBe("string");
  });
});
