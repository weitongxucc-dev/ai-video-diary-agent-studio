"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import type { MouseEvent, ReactNode } from "react";

export function ResourceManagementLink({ href, className, prefetch, children }: {
  href: string; className?: string; prefetch?: boolean; children: ReactNode;
}) {
  const router = useRouter();
  function openManagement(event: MouseEvent<HTMLAnchorElement>) {
    const openWindow = window.electronAPI?.openResourceManagement;
    if (!openWindow || event.defaultPrevented || event.button !== 0
      || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    event.currentTarget.focus({ preventScroll: true });
    void openWindow(href).then((opened) => {
      if (!opened) router.push(href);
    }, () => router.push(href));
  }
  return <Link href={href} className={className} prefetch={prefetch} onClick={openManagement}>{children}</Link>;
}
