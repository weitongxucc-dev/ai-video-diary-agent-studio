"use client";

import { useEffect, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { useLocalMemberIdentity } from "@/hooks/useLocalMemberIdentity";

export function LocalFirstVisit({ pathname, children }: { pathname: string; children: ReactNode }) {
  const router = useRouter();
  const member = useLocalMemberIdentity();
  const openWelcome = pathname === "/" && member.onboardingComplete === false;
  useEffect(() => {
    if (openWelcome) router.replace("/welcome");
  }, [openWelcome, router]);

  if (pathname !== "/" || member.onboardingComplete === true) return children;
  if (member.error) return <main>
    <p role="alert">{member.error}</p>
    <button type="button" onClick={member.refresh}>重新读取本机成员</button>
  </main>;
  return <p role="status">正在打开本机工作区…</p>;
}
