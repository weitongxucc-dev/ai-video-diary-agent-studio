"use client";

import formStyles from "./SettingsForm.module.css";
import { buttonClassName } from "@/components/ui/button-styles";
import { useEffect, useState, useTransition } from "react";
import { useRouter } from "next/navigation";
import { getModelInstallJob, installLocalModel } from "@/lib/api";
import { ApiRequestError } from "@/lib/api/transport";
import type { LocalModelStatus, ModelInstallJob } from "@/lib/types";

type Props = {
  models: LocalModelStatus[] | null;
  modelRootPath: string;
};

function humanSize(bytes: number): string {
  return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
}

const MODEL_STATUS: Record<LocalModelStatus["state"], string> = {
  ready: "已可使用",
  missing_runtime: "本机还缺少使用这个模型所需的环境。",
  missing_worker: "本机还缺少启动这个模型所需的组件。",
  not_installed: "尚未安装。",
  invalid: "模型文件或使用环境未通过检查，请核对模型目录。",
};

const INSTALL_STATUS: Record<ModelInstallJob["status"], string> = {
  queued: "安装已排队。",
  running: "正在安装模型。",
  ready: "模型文件已安装。能否使用以本机模型列表为准。",
  failed: "安装未完成。请核对模型目录和可用空间，再决定是否重试。",
  interrupted: "安装已中断。可以继续安装。",
};

function installErrorMessage(error: unknown): string {
  if (error instanceof ApiRequestError) {
    if (error.status === 403) return "此入口无法安装模型。请从桌面应用重新打开设置。";
    if (error.status === 400 || error.status === 409) return "本次未开始安装。请核对模型目录和可用空间；已有安装时请先等待完成。";
  }
  return "暂时无法确认安装是否开始，请重新查看本机模型状态。";
}

export function ModelInstallPanel({ models, modelRootPath }: Props) {
  const router = useRouter();
  const [checkingCatalog, startCatalogCheck] = useTransition();
  const [accepted, setAccepted] = useState<Record<string, boolean>>({});
  const [jobs, setJobs] = useState<Record<string, ModelInstallJob>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});

  useEffect(() => {
    const active = Object.values(jobs).filter((job) =>
      ["queued", "running"].includes(job.status),
    );
    if (active.length === 0) return;
    const timer = window.setTimeout(async () => {
      const refreshed = await Promise.all(
        active.map(async (job) => {
          try {
            return await getModelInstallJob(job.id);
          } catch {
            return job;
          }
        }),
      );
      setJobs((current) => {
        const next = { ...current };
        for (const job of refreshed) next[job.model_id] = job;
        return next;
      });
      if (refreshed.some((job) => job.status === "ready")) router.refresh();
    }, 1500);
    return () => window.clearTimeout(timer);
  }, [jobs, router]);

  async function start(model: LocalModelStatus) {
    setErrors((current) => ({ ...current, [model.model.id]: "" }));
    try {
      const job = await installLocalModel(model.model.id);
      setJobs((current) => ({ ...current, [model.model.id]: job }));
    } catch (error) {
      setErrors((current) => ({
        ...current,
        [model.model.id]: installErrorMessage(error),
      }));
    }
  }

  return (
    <fieldset className={`settings-section ${formStyles.surface}`} aria-labelledby="local-models-title">
      <legend className="settings-section-legend">
        <strong id="local-models-title">本地模型安装</strong>
      </legend>
      <p className="settings-section-description">
        先保存上方模型目录，再逐个确认许可证并安装。当前目录：
        <code>{modelRootPath || "未配置"}</code>
      </p>
      <div className="settings-grid">
        {models === null ? <div>
          <p role="alert">暂时无法读取本机模型。可以重新读取，已保存的目录设置会保留。</p>
          <button className={buttonClassName({ variant: "outline" })} type="button" disabled={checkingCatalog}
            onClick={() => startCatalogCheck(() => router.refresh())}>
            {checkingCatalog ? "正在读取模型…" : "重新读取模型"}
          </button>
        </div> : models.length === 0 ? <p>当前没有列出的本机模型。</p> : null}
        {models?.map((model) => {
          const job = jobs[model.model.id];
          const active = job && ["queued", "running"].includes(job.status);
          const progress = Math.round((job?.progress ?? 0) * 100);
          return (
            <div className="ui-panel side-note" key={model.model.id}>
              <h2>{model.model.display_name}</h2>
              <p>{MODEL_STATUS[model.state] ?? "暂时无法确认这个模型能否使用。"}</p>
              <p>
                下载约 {humanSize(model.model.approximate_download_bytes)} · {model.model.license_name}
              </p>
              {job ? (
                <>
                  <div
                    aria-label={`${model.model.display_name} 安装进度`}
                    aria-valuemax={100}
                    aria-valuemin={0}
                    aria-valuenow={progress}
                    className="onboarding-progress"
                    role="progressbar"
                  >
                    <span
                      className="onboarding-progress-bar"
                      style={{ width: `${progress}%` }}
                    />
                    <em>{progress}%</em>
                  </div>
                  <small className="settings-field-helper">{INSTALL_STATUS[job.status] ?? "暂时无法确认安装状态。"}</small>
                </>
              ) : null}
              {!model.ready ? (
                <div className="settings-grid">
                  <label className={formStyles.choice}>
                    <input
                      checked={Boolean(accepted[model.model.id])}
                      disabled={Boolean(active)}
                      onChange={(event) =>
                        setAccepted((current) => ({
                          ...current,
                          [model.model.id]: event.target.checked,
                        }))
                      }
                      type="checkbox"
                    />{" "}
                    我已阅读并接受{" "}
                    <a href={model.model.license_url} rel="noreferrer" target="_blank">
                      {model.model.license_name} 许可证
                    </a>
                  </label>
                  <button
                    className={buttonClassName({ variant: "outline" })}
                    disabled={!accepted[model.model.id] || Boolean(active)}
                    onClick={() => void start(model)}
                    type="button"
                  >
                    {active ? "安装中…" : job?.status === "failed" ? "从断点重试" : "安装到指定目录"}
                  </button>
                </div>
              ) : null}
              {errors[model.model.id] ? (
                <p role="alert">{errors[model.model.id]}</p>
              ) : null}
            </div>
          );
        })}
      </div>
    </fieldset>
  );
}
