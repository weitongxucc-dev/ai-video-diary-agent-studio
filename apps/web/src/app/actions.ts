"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import {
  createVoiceProfile,
  updateProductionProfile,
  updateRuntimeSettings,
  updateVoiceProfile,
} from "@/lib/api.server";
import type { RuntimeSettingsUpdate, ToastKind } from "@/lib/types";
import { ApiRequestError } from "@/lib/api/transport";
import { validateAbsolutePath } from "@/lib/absolutePath";

const DIRECTORY_FIELD_NAMES: ReadonlySet<string> = new Set([
  "obsidian_vault_path",
  "hermes_radar_path",
  "video_inbox_path",
  "video_output_path",
  "draft_output_path",
  "jianying_draft_root_path",
  "database_path",
  "model_root_path",
  "temporary_root_path",
]);

function requiredString(formData: FormData, key: string): string {
  const value = formData.get(key);
  if (typeof value !== "string" || value.length === 0) {
    throw new Error(`Missing form field: ${key}`);
  }
  return value;
}

function optionalString(formData: FormData, key: string): string | undefined {
  const value = formData.get(key);
  return typeof value === "string" && value.trim() ? value.trim() : undefined;
}

function redirectWithToast(
  path: string,
  kind: ToastKind,
  message: string,
): never {
  const separator = path.includes("?") ? "&" : "?";
  const params = new URLSearchParams({
    toast: kind,
    toast_message: message,
  });
  redirect(`${path}${separator}${params.toString()}`);
}

class RelativeDirectoryError extends Error {}

function runtimeSaveFeedback(error: unknown, removingKey: boolean): string {
  if (error instanceof RelativeDirectoryError) return "目录未保存。请选择完整的目录路径。";
  const unknown = "暂时无法确认是否保存。请重新打开设置，核对后再决定是否修改。";
  if (!(error instanceof ApiRequestError)) return unknown;
  if (error.status === 403) return "无法保存。请在电脑上确认你有权修改此工作区的设置。";
  if (error.status === 422) return "设置未保存。请检查填写的内容和格式。";
  let detail: unknown;
  try {
    detail = JSON.parse(error.message)?.detail;
  } catch {
    return unknown;
  }
  if (typeof detail === "object" && detail !== null && "error" in detail) {
    if (detail.error === "llm_connection_recovery_required") return "连接已暂停，请核对连接地址和密钥。";
    if (error.status !== 409) return unknown;
    if (detail.error === "llm_connection_changed") return "连接已在别处更改。本次操作未生效，请核对最新连接。";
    if (detail.error !== "llm_connection_key_required") return unknown;
    if (removingKey) return "密钥未移除。请先恢复原连接，单独移除密钥后再更换连接。";
    return "原连接已保留。请为新连接填写密钥。如需免密使用，请先在原连接移除密钥。";
  }
  if (error.status === 503 && detail === "配置已保存，运行重载失败；请检查运行状态。") {
    return "设置已保存，暂未生效。请重新打开曜核并核对设置。";
  }
  return unknown;
}

export async function updateRuntimeSettingsAction(formData: FormData) {
  const requestedSection = formData.get("settings_section");
  const section =
    typeof requestedSection === "string" &&
    ["model", "paths", "asr", "sources"].includes(requestedSection)
      ? requestedSection
      : "model";
  const destination = `/settings?section=${section}`;
  type RuntimeTextField = Exclude<
    keyof RuntimeSettingsUpdate,
    "topic_source_urls" | "llm_key_action"
  >;
  const textFieldNames: RuntimeTextField[] = [
    "asr_provider",
    "understanding_runtime_python_path",
    "native_ocr_worker_path",
    "local_whisper_backend",
    "local_whisper_cli_path",
    "llm_provider",
    "llm_api_key",
    "llm_base_url",
    "llm_model",
    "deepseek_api_key",
    "deepseek_model",
    "product_hunt_token",
    "tencentcloud_secret_id",
    "tencentcloud_secret_key",
    "tencentcloud_asr_region",
    "tencentcloud_asr_engine_model_type",
    "local_whisper_python_path",
    "local_whisper_model_path",
    "local_whisper_language",
    "obsidian_vault_path",
    "hermes_radar_path",
    "video_inbox_path",
    "video_output_path",
    "draft_output_path",
    "jianying_draft_root_path",
    "database_path",
    "model_root_path",
    "temporary_root_path",
  ];
  const payload: RuntimeSettingsUpdate = {};
  let connectionStillPaused = false;
  if (requestedSection === "model") {
    const revision = optionalString(formData, "expected_connection_revision");
    if (!revision) redirectWithToast(destination, "error", "还无法核对当前连接。本次未更改，请重新打开设置。");
    payload.expected_connection_revision = revision;
  }

  try {
    for (const fieldName of textFieldNames) {
      const value = formData.get(fieldName);
      if (typeof value !== "string") {
        continue;
      }
      const trimmed = value.trim();
      if (trimmed.length === 0) {
        continue;
      }
      if (DIRECTORY_FIELD_NAMES.has(fieldName)) {
        const validation = validateAbsolutePath(trimmed);
        if (validation.kind === "relative") {
          throw new RelativeDirectoryError();
        }
      }
      payload[fieldName] = trimmed;
    }

    const llmKeyAction = formData.get("llm_key_action");
    if (llmKeyAction === "delete") {
      // 只有明确的删除动作才删密钥；输入框留空表示不改。
      payload.llm_key_action = "delete";
    }

    const sourceUrls = formData.get("topic_source_urls");
    if (typeof sourceUrls === "string") {
      payload.topic_source_urls = sourceUrls
        .split(/[\n,]/)
        .map((url) => url.trim())
        .filter(Boolean);
    }

    const saved = await updateRuntimeSettings(payload);
    connectionStillPaused = requestedSection === "model" && saved.connection_recovery_required === true;
    revalidatePath("/settings");
  } catch (err) {
    redirectWithToast(
      destination,
      "error",
      runtimeSaveFeedback(err, payload.llm_key_action === "delete"),
    );
  }
  if (connectionStillPaused) redirectWithToast(destination, "error", "设置已保存，连接仍暂停。请核对尚未恢复的连接。");
  redirectWithToast(destination, "success", "配置已保存");
}

export async function updateProductionProfileAction(formData: FormData) {
  const sourceUrls = String(formData.get("source_urls") ?? "")
    .split(/[\n,]/)
    .map((value) => value.trim())
    .filter(Boolean);
  try {
    await updateProductionProfile({
      workspace_name: requiredString(formData, "workspace_name"),
      brand_name: String(formData.get("brand_name") ?? "").trim(),
      target_duration_min_seconds: Number(
        requiredString(formData, "target_duration_min_seconds"),
      ),
      target_duration_max_seconds: Number(
        requiredString(formData, "target_duration_max_seconds"),
      ),
      brand_template_name: String(
        formData.get("brand_template_name") ?? "",
      ).trim(),
      brand_colors: String(formData.get("brand_colors") ?? "")
        .split(/[\n,]/)
        .map((value) => value.trim())
        .filter(Boolean),
      subtitle_style: String(formData.get("subtitle_style") ?? "").trim(),
      intro_text: String(formData.get("intro_text") ?? "").trim(),
      outro_text: String(formData.get("outro_text") ?? "").trim(),
      background_music_path:
        optionalString(formData, "background_music_path") ?? null,
      voice_name: String(formData.get("voice_name") ?? "").trim(),
      voice_reference_path:
        optionalString(formData, "voice_reference_path") ?? null,
      voice_reference_text: String(
        formData.get("voice_reference_text") ?? "",
      ).trim(),
      voice_consent_confirmed:
        formData.get("voice_consent_confirmed") === "on",
      source_urls: sourceUrls,
      use_obsidian: formData.get("use_obsidian") === "on",
      use_hermes: formData.get("use_hermes") === "on",
      factuality_gate_enabled: true,
      cloud_enhancement_enabled:
        formData.get("cloud_enhancement_enabled") === "on",
    });
  } catch {
    redirectWithToast("/settings?section=production", "error", "无法确认制作设置是否保存。请重新打开制作设置核对。");
  }
  revalidatePath("/settings");
  revalidatePath("/production");
  redirectWithToast("/settings", "success", "生产基础配置已保存");
}

export async function createVoiceProfileAction(formData: FormData) {
  try {
    await createVoiceProfile({
      name: requiredString(formData, "name").trim(),
      reference_audio_path: requiredString(
        formData,
        "reference_audio_path",
      ).trim(),
      reference_text: requiredString(formData, "reference_text").trim(),
      consent_confirmed: formData.get("consent_confirmed") === "on",
      is_default: formData.get("is_default") === "on",
    });
  } catch {
    redirectWithToast("/settings?section=voices", "error", "无法确认声音是否已添加。请先在声音库里核对。");
  }
  revalidatePath("/settings");
  redirectWithToast("/settings", "success", "授权声音已加入声音库");
}

export async function setDefaultVoiceProfileAction(formData: FormData) {
  try {
    await updateVoiceProfile(requiredString(formData, "voice_profile_id"), {
      name: requiredString(formData, "name"),
      reference_audio_path: requiredString(formData, "reference_audio_path"),
      reference_text: requiredString(formData, "reference_text"),
      consent_confirmed: formData.get("consent_confirmed") === "true",
      is_default: true,
    });
  } catch {
    redirectWithToast("/settings?section=voices", "error", "无法确认默认声音是否已更改。请重新打开声音库核对。");
  }
  revalidatePath("/settings");
  redirectWithToast("/settings", "success", "默认声音已切换");
}
