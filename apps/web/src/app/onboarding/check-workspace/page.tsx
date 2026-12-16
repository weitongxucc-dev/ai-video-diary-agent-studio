"use client";

import { buttonClassName } from "@/components/ui/button-styles";

export default function CheckWorkspacePage() {
  return (
    <main className="modern-auth-page">
      <section className="modern-auth-card" aria-labelledby="workspace-check-title">
        <h1 id="workspace-check-title">暂时无法确认工作区</h1>
        <p>当前页面暂时无法打开。重新核验后可继续访问原页面。</p>
        <button className={buttonClassName({ variant: "default" })} type="button" onClick={() => window.location.reload()}>
          重新核验
        </button>
      </section>
    </main>
  );
}
