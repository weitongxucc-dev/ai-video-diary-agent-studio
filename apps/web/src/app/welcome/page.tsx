"use client";

import { buttonClassName } from "@/components/ui/button-styles";
import Link from "next/link";
import { steps, useWelcomeSetup } from "./useWelcomeSetup";
import { MaterialDiscoveryPanel } from "@/components/material-library/MaterialDiscoveryPanel";
import { VoiceSamplingSetup } from "@/components/voice-sampling";
import styles from "./welcome.module.css";

export default function WelcomePage() {
  const { step, restoring, retryRestore, restoreError, busy, error, progressKey, consent, setConsent, start, go, finish } = useWelcomeSetup();

  if (restoring) return <main className={styles.page}><p role="status">正在读取首次设置进度…</p></main>;
  if (restoreError) return <main className={styles.page}>
    <h1>暂时无法打开工作区</h1>
    <div role="alert" className={styles.error}>
      <p>{restoreError.storage ? restoreError.message : "还没能确认你的设置进度，请重新检查。"}</p>
      <button type="button" className={buttonClassName({ variant: "default" })} onClick={retryRestore}>重新检查</button>
      {restoreError.storage && <Link href="/onboarding">检查工作区存储</Link>}
    </div>
  </main>;
  return <main className={styles.page}>
    <header><span className="section-kicker">曜核</span><h1>{step === "welcome" ? "从你的第一条视频开始" : "按你的需要设置"}</h1><p>素材、声音、人物和偏好都可以稍后补齐。已保存的内容会保留。</p></header>
    <nav aria-label="首次设置步骤" className={styles.steps}>{steps.map(item => <button key={item.id} type="button" aria-current={step === item.id ? "step" : undefined} disabled={!progressKey || busy} onClick={() => go(item.id)}>{item.title}</button>)}</nav>
    {error ? <div role="alert" className={styles.error}><p>{error.message}</p>{error.storage && <Link href="/onboarding">检查工作区存储</Link>}</div> : null}
    <section className={styles.stage}>
      {step === "welcome" ? <>
        <h2>先进入工作区，再逐项设置</h2><p>可以浏览、导入和剪辑已有素材。需要对话模型、自己的声音或人物形象时，再连接对应能力。</p>
        <label className={styles.consent}><input type="checkbox" checked={consent} onChange={e => setConsent(e.target.checked)} />我已阅读并同意 <Link href="/privacy" target="_blank">隐私政策</Link>与<Link href="/terms" target="_blank">使用条款</Link></label>
        <div className={styles.actions}><button type="button" className={buttonClassName({ variant: "default" })} disabled={busy || !consent} onClick={() => void start()}>{busy ? "正在打开工作区…" : "开始设置"}</button><button type="button" className={buttonClassName({ variant: "outline" })} disabled={busy || !consent} onClick={() => void finish()}>全部跳过，开始使用</button></div>
      </> : null}
      {step === "materials" ? <><MaterialDiscoveryPanel /><div className={styles.actions}><button className={buttonClassName({ variant: "outline" })} type="button" onClick={() => go("voice")}>稍后设置</button><button className={buttonClassName({ variant: "default" })} type="button" onClick={() => go("voice")}>继续</button></div></> : null}
      {step === "voice" ? <><VoiceSamplingSetup onSkip={() => go("person")} onReceived={() => go("person")} /><button className={buttonClassName({ variant: "outline" })} type="button" onClick={() => go("person")}>继续设置人物</button></> : null}
      {step === "person" ? <><h2>人物形象（可选）</h2><p>在“人物与声音”中添加和预览形象。不设置人物也可以用已有画面完成视频。</p><Link className={buttonClassName({ variant: "outline" })} href="/profiles">打开人物与声音</Link><div className={styles.actions}><button className={buttonClassName({ variant: "outline" })} type="button" onClick={() => go("preferences")}>稍后设置</button><button className={buttonClassName({ variant: "default" })} type="button" onClick={() => go("preferences")}>继续</button></div></> : null}
      {step === "preferences" ? <><h2>偏好与模型（可选）</h2><p>模型连接、常用表达和创作偏好可以在设置中按需补齐。未配置的能力会在使用时说明原因。</p><Link className={buttonClassName({ variant: "outline" })} href="/settings">打开设置</Link><div className={styles.actions}><button className={buttonClassName({ variant: "outline" })} type="button" disabled={busy} onClick={() => void finish()}>稍后设置</button><button className={buttonClassName({ variant: "default" })} type="button" disabled={busy} onClick={() => void finish()}>进入工作台</button></div></> : null}
    </section>
    {step !== "welcome" ? <footer className={styles.actions}><button className={buttonClassName({ variant: "outline" })} type="button" onClick={() => go(steps[Math.max(0, steps.findIndex(item => item.id === step) - 1)].id)}>上一步</button><button className={buttonClassName({ variant: "outline" })} type="button" disabled={busy} onClick={() => void finish()}>跳过剩余设置，开始使用</button><span>以后可从素材库、人物与声音或设置继续。</span></footer> : null}
  </main>;
}
