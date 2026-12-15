"use client";

import { useId, useMemo, useRef, useState } from "react";
import formStyles from "./SettingsForm.module.css";
import styles from "./LlmProviderFields.module.css";
import { CardSelect, HomeCardDialog } from "./HomeCardDialog";
import { LLM_PROVIDER_PRESETS, llmProviderPreset } from "@/lib/llm-providers";

type LlmProviderFieldsProps = {
  formId: string;
  provider: string;
  baseUrl: string;
  model: string;
  apiKeyConfigured: boolean;
  apiKeyObservation?: string | null;
  providerUnresolved?: boolean;
  recoveryRequired?: boolean;
};

export function LlmProviderFields({
  formId,
  provider: initialProvider,
  baseUrl: initialBaseUrl,
  model: initialModel,
  apiKeyConfigured,
  apiKeyObservation,
  providerUnresolved = false,
  recoveryRequired = false,
}: LlmProviderFieldsProps) {
  const fallbackProvider = LLM_PROVIDER_PRESETS.some((item) => item.id === initialProvider)
    ? initialProvider
    : "custom";
  const [provider, setProvider] = useState(providerUnresolved ? "" : fallbackProvider);
  const [baseUrl, setBaseUrl] = useState(initialBaseUrl);
  const [model, setModel] = useState(initialModel);
  const [hasKeyDraft, setHasKeyDraft] = useState(false);
  const [keyDeleteArmed, setKeyDeleteArmed] = useState(false);
  const keyInputId = useId();
  const keyDeleteTrigger = useRef<HTMLButtonElement>(null);
  const preset = useMemo(
    () => llmProviderPreset(provider),
    [provider],
  );

  function selectProvider(nextProvider: string) {
    if (nextProvider === provider) return;
    setHasKeyDraft(false);
    if (nextProvider === "") {
      setProvider("");
      setBaseUrl(initialBaseUrl);
      setModel(initialModel);
      return;
    }
    const next = LLM_PROVIDER_PRESETS.find((item) => item.id === nextProvider);
    if (!next) return;
    setProvider(next.id);
    setBaseUrl(next.baseUrl);
    setModel(next.models[0] ?? "");
  }

  const keepingProvider = providerUnresolved && provider === "";
  const originalAddress = baseUrl === initialBaseUrl;
  const keyConfigured = apiKeyConfigured && provider === initialProvider && originalAddress;
  const keyStatusPending = originalAddress && (keepingProvider || provider === initialProvider)
    && (apiKeyObservation === "状态未知" || apiKeyObservation === "暂不可读取");
  const providerOptions = [
    ...(providerUnresolved ? [{ value: "", label: "保留当前服务商" }] : []),
    ...LLM_PROVIDER_PRESETS.map(item => ({ value: item.id, label: item.label })),
  ];

  return (
    <div className={`llm-settings-stack ${formStyles.surface}`}>
      <label className="settings-field wide">
          <span>服务商</span>
        <CardSelect label="模型服务" name={keepingProvider ? undefined : "llm_provider"} onChange={selectProvider} value={provider} options={providerOptions} />
        <small className="settings-field-helper">
          {keepingProvider ? "更换密钥前请先选定服务商。" : "选择你已开通的服务。保存只记录连接配置，不会在这里验证或消耗额度。"}
        </small>
      </label>

      <div className="settings-field wide">
        <span>
          <label htmlFor={keyInputId}>连接密钥</label>
          <span className={`settings-secret-badge ${keyStatusPending ? "" : keyConfigured ? "green" : "red"}`}>
            {keyStatusPending ? apiKeyObservation : keyConfigured ? "已配置" : preset.apiKeyOptional ? "可选" : "未配置"}
          </span>
        </span>
        <div className={styles.keyRow}>
          <input
            aria-label="模型 API Key"
            autoComplete="off"
            disabled={keepingProvider}
            id={keyInputId}
            key={JSON.stringify([provider, baseUrl])}
            maxLength={512}
            name="llm_api_key"
            onChange={event => setHasKeyDraft(event.currentTarget.value.length > 0)}
            placeholder={recoveryRequired ? "请重新填写密钥" : keyConfigured || keyStatusPending ? "留空保留当前密钥" : "粘贴服务商提供的密钥"}
            type="password"
          />
          {keyConfigured || keyStatusPending ? (
            <span className="settings-field-actions">
              <button className={styles.removeButton} onClick={() => setKeyDeleteArmed(true)} ref={keyDeleteTrigger} type="button">
                移除密钥
              </button>
              {keyDeleteArmed ? <HomeCardDialog kind="confirmation" placement="right" title="删除连接密钥" anchor={keyDeleteTrigger}
                onClose={() => setKeyDeleteArmed(false)}
                footer={<>
                  <button data-card-cancel onClick={() => setKeyDeleteArmed(false)} type="button">取消</button>
                  <button form={formId} name="llm_key_action" type="submit" value="delete">确认删除密钥</button>
                </>}>
                <p>删除当前工作区在本机保存的连接密钥。之后需要重新填写，才能继续需要密钥的文字模型调用。</p>
              </HomeCardDialog> : null}
            </span>
          ) : null}
        </div>
        <small role="status" className="settings-field-helper">{hasKeyDraft ? "切换服务商会清空尚未保存的密钥，修改连接地址也会清空。" : "仅保存在这台电脑，不会显示完整内容。"}</small>
      </div>

      <label className="settings-field wide">
        <span>模型</span>
        <input
          aria-label="模型"
          list="llm-model-presets"
          name={keepingProvider && model === initialModel ? undefined : "llm_model"}
          onChange={(event) => setModel(event.target.value)}
          placeholder="输入模型标识"
          required={!keepingProvider}
          value={model}
        />
        <datalist id="llm-model-presets">
          {preset.models.map((item) => (
            <option key={item} value={item} />
          ))}
        </datalist>
        {preset.helper ? <small className="settings-field-helper">{preset.helper}</small> : null}
      </label>

      <details className="settings-advanced">
        <summary>连接详情</summary>
        <label className="settings-field wide">
          <span>连接地址</span>
          <input
            aria-label="模型服务地址"
            name={keepingProvider && baseUrl === initialBaseUrl ? undefined : "llm_base_url"}
            onChange={(event) => {
              setHasKeyDraft(false);
              setBaseUrl(event.target.value);
            }}
            placeholder="https://api.example.com/v1"
            required={!keepingProvider}
            type="url"
            value={baseUrl}
          />
          <small className="settings-field-helper">
            请填写服务商或本机模型提供的连接地址。
          </small>
        </label>
      </details>
    </div>
  );
}
