"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import Link from "next/link";
import {
  finalizeDevicePreparation, getDevicePreparation, getDeviceResourceStatus, isClipPreviewPreparationShape,
  prepareClipPreviewResources, type ClipPreviewPreparationRequest, type ClipPreviewPreparationShape,
  type DevicePreparationReceipt, type DeviceResourceStatus,
} from "@/lib/api/device-preparation";
import { ApiRequestError } from "@/lib/api/transport";
import { Button } from "./ui/button";
import styles from "./DeviceResourcePreparationPanel.module.css";

type Attempt = {
  payload: ClipPreviewPreparationRequest;
  workId?: string;
  settled?: "enabled" | "closed" | "rejected";
};

const prefix = "yaohe:clip-preview-preparation:v1:";
const active = new Set(["waiting", "blocked", "granted", "yield_requested"]);
const terminal = new Set(["done", "failed", "cancelled"]);

function readAttempt(key: string): Attempt | null {
  const value = JSON.parse(localStorage.getItem(key) ?? "null") as Attempt | null;
  if (value === null) return null;
  if (value.payload?.kind !== "clip_preview" || !isClipPreviewPreparationShape(value.payload.shape)
      || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value.payload.request_id)
      || value.workId !== undefined && (typeof value.workId !== "string" || !value.workId)
      || value.settled !== undefined && !["enabled", "closed", "rejected"].includes(value.settled)) {
    throw new Error("无法核对保存的短预览准备请求，尚未发起新请求。");
  }
  return value;
}

function receiptLabel(receipt: DevicePreparationReceipt) {
  switch (receipt.state) {
    case "waiting": return "已排队，等待设备。";
    case "blocked": return "正在等待准备条件。";
    case "granted": return "正在测量静音预览的两侧。";
    case "yield_requested": return "正在等待安全停止。";
    case "done": return "测量已完成，等待核验启用。";
    case "failed": return receipt.failure_reason ?? "本次准备未完成。";
    case "cancelled": return "本次准备已取消。";
    default: return "原准备结果尚未核实。";
  }
}

export function ClipPreviewPreparationPanel({ shape }: { shape?: ClipPreviewPreparationShape }) {
  const heading = useId();
  const [view, setView] = useState<{
    device: DeviceResourceStatus; attempt: Attempt | null; receipt: DevicePreparationReceipt | null;
  } | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const mounted = useRef(false);
  const busyRef = useRef(false);
  const actorScope = useRef<string | null>(null);

  const run = useCallback(async (action: "read" | "submit" | "finalize" = "read") => {
    if (busyRef.current) return;
    const expectedScope = actorScope.current;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      let device = await getDeviceResourceStatus();
      if (!mounted.current) return;
      actorScope.current = device.actor_scope;
      const key = prefix + device.actor_scope;
      let attempt = readAttempt(key);
      if (expectedScope !== device.actor_scope) {
        setView({ device, attempt, receipt: null });
        if (action !== "read") throw new Error("当前成员、工作区或主机已变化，请重新读取原准备。");
      }
      let receipt = null;
      if (action === "submit") {
        if (!attempt || attempt.settled) {
          if (!shape || !device.cpu_preparation_supported || !device.preparation_configured
              || !device.available_operations.includes("cpu_render") || device.production_blocker) return;
          attempt = { payload: { request_id: crypto.randomUUID(), kind: "clip_preview", shape } };
          localStorage.setItem(key, JSON.stringify(attempt));
          setView({ device, attempt, receipt: null });
        }
        if (attempt.workId) {
          receipt = await getDevicePreparation(attempt.workId, device.actor_scope);
        } else {
          try {
            receipt = await prepareClipPreviewResources(attempt.payload, device.actor_scope);
          } catch (cause) {
            if (cause instanceof ApiRequestError && cause.status === 422) {
              attempt = { ...attempt, settled: "rejected" };
              localStorage.setItem(key, JSON.stringify(attempt));
              if (mounted.current) setView({ device, attempt, receipt: null });
            }
            throw cause;
          }
          attempt = { ...attempt, workId: receipt.id };
          localStorage.setItem(key, JSON.stringify(attempt));
        }
      } else if (attempt?.workId) {
        if (action === "finalize" && !attempt.settled) {
          const result = await finalizeDevicePreparation(attempt.workId, device.actor_scope);
          if (!terminal.has(result.state) || result.normal_work_started !== false
              || result.profile_published !== (result.state === "done")) {
            throw new Error("尚未取得有效的核验回执，请查询原准备。");
          }
          receipt = result;
          attempt = { ...attempt, settled: result.profile_published ? "enabled" : "closed" };
          localStorage.setItem(key, JSON.stringify(attempt));
          const refreshed = await getDeviceResourceStatus();
          if (refreshed.actor_scope !== device.actor_scope) throw new Error("当前成员已变化，请重新读取状态。");
          device = refreshed;
        } else {
          receipt = await getDevicePreparation(attempt.workId, device.actor_scope);
        }
      }
      if (mounted.current) setView({ device, attempt, receipt });
    } catch (cause) {
      if (!mounted.current) return;
      let message = cause instanceof Error ? cause.message : "短预览准备未完成。";
      if (cause instanceof ApiRequestError) {
        try {
          const { detail } = JSON.parse(message);
          message = typeof detail === "string" ? detail : "短预览准备未完成，请查询原请求。";
        } catch {
          message = "短预览准备未完成，请查询原请求。";
        }
      }
      setError(message);
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  }, [shape]);

  useEffect(() => {
    mounted.current = true;
    void run();
    const refresh = () => { void run(); };
    const stored = (event: StorageEvent) => { if (event.key?.startsWith(prefix)) refresh(); };
    window.addEventListener("focus", refresh);
    window.addEventListener("storage", stored);
    return () => {
      mounted.current = false;
      window.removeEventListener("focus", refresh);
      window.removeEventListener("storage", stored);
    };
  }, [run]);

  const attempt = view?.attempt;
  const receipt = view?.receipt;
  useEffect(() => {
    if (!receipt || !active.has(receipt.state) || busy || error || attempt?.settled) return;
    const timer = window.setTimeout(() => { void run(); }, 1500);
    return () => window.clearTimeout(timer);
  }, [attempt, busy, error, receipt, run]);

  const device = view?.device;
  const measured = device?.available_operations.includes("clip_preview");
  const requiresCpu = !!device && !device.available_operations.includes("cpu_render");
  const unavailable = !!device && (!device.preparation_configured || !device.cpu_preparation_supported);
  const openAttempt = attempt && !attempt.settled;
  const otherShape = !!shape && !!attempt && JSON.stringify(shape) !== JSON.stringify(attempt.payload.shape);
  const otherActive = otherShape && openAttempt;
  const canStart = !!shape && !!device && !requiresCpu && !unavailable && !device.production_blocker;
  const canFinalize = openAttempt && !!receipt && terminal.has(receipt.state);

  return <section className={styles.panel} aria-labelledby={heading}>
    <h3 id={heading}>静音短预览准备</h3>
    <p className={styles.secondary}>{shape ? "按这次预览的已选镜头和版本测量，范围最多五秒。"
      : measured ? "已有静音短预览测量，适用范围由当前镜头和修改决定。"
      : device ? "尚无独立测量。请在作品的候选比较或画面预览中选择镜头后开始准备。" : "正在读取设备状态…"}</p>
    {requiresCpu ? <p>请先完成同一设备的基础媒体准备，再测量静音短预览。</p> : null}
    {unavailable ? <p>请使用已绑定设备档的 macOS 桌面应用。</p> : null}
    {device?.production_blocker ? <p>{device.production_blocker}</p> : null}
    {otherActive ? <p>另一个镜头的原准备仍待处理。 <Link href="/settings?section=runtime">在设置中查看原准备</Link></p> : null}
    <p role="status">{attempt && !otherShape ? attempt.settled === "enabled" ? "原准备已核验启用，可回到原镜头再次请求预览。"
      : attempt.settled === "closed" ? "原准备已收束。"
      : attempt.settled === "rejected" ? "原输入未被接受，请重新读取镜头。"
      : receipt ? receiptLabel(receipt) : "原提交结果尚未核实，请继续核对同一请求。" : null}</p>
    {error ? <p role="alert" className={styles.error}>{error}</p> : null}
    <div className={styles.actions}>
      {otherActive ? null : canFinalize ? <Button type="button" disabled={busy} onClick={() => void run("finalize")}>
        {receipt.state === "done" ? "核验并启用短预览档" : "收束原短预览准备"}
      </Button> : openAttempt ? <Button type="button" disabled={busy} onClick={() => void run("submit")}>
        {attempt.workId ? "查询原短预览准备" : "继续核对原短预览请求"}
      </Button> : shape ? <Button type="button" disabled={busy || !canStart} onClick={() => void run("submit")}>
        {!otherShape && attempt?.settled === "enabled" ? "重新准备静音预览" : "开始准备静音预览"}
      </Button> : null}
      <Button type="button" variant="ghost" disabled={busy} onClick={() => void run()}>重新读取短预览状态</Button>
    </div>
  </section>;
}
