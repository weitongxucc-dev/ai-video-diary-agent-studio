"use client";

import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { useActiveEditorDock } from "./EditorDock";
import { useWorkspacePage } from "./context";

/** Move one stable portal destination; never remount a form when docking changes. */
export function EditorPaneMount({ docked, hidden, homeClassName, mountClassName, children, dockHost }: {
  docked: boolean; hidden: boolean; homeClassName: string; mountClassName: string; children: ReactNode;
  dockHost?: HTMLElement | null;
}) {
  const editorHost = useActiveEditorDock("auxiliary");
  const host = dockHost === undefined ? editorHost : dockHost;
  const active = useWorkspacePage()?.active !== false;
  const invisible = hidden || !active;
  const home = useRef<HTMLDivElement>(null);
  const [container, setContainer] = useState<HTMLDivElement | null>(null);
  const [fullscreenRevision, setFullscreenRevision] = useState(0);
  useLayoutEffect(() => {
    const node = document.createElement("div"); setContainer(node);
    return () => node.remove();
  }, []);
  useEffect(() => {
    const sync = () => {
      if (container) setFullscreenRevision(value => value + 1);
    };
    document.addEventListener("fullscreenchange", sync);
    return () => document.removeEventListener("fullscreenchange", sync);
  }, [container]);
  useLayoutEffect(() => {
    const destination = active && docked && host ? host : home.current;
    if (!container || !destination) return;
    const fullscreenElement = document.fullscreenElement;
    const preservingFullscreen = Boolean(fullscreenElement && container.contains(fullscreenElement)
      && container.parentElement !== destination);
    if (!preservingFullscreen && container.parentElement !== destination) {
      const movableDestination = destination as HTMLElement & {
        moveBefore?: (node: Node, child: Node | null) => void;
      };
      if (typeof movableDestination.moveBefore === "function") {
        try {
          movableDestination.moveBefore(container, null);
        } catch {
          // A portal host can become an invalid hierarchy during a route swap.
          // Keep the resource visible with the ordinary DOM move in that case.
          destination.appendChild(container);
        }
      } else destination.appendChild(container);
    }
    if (preservingFullscreen) {
      container.hidden = false;
      return;
    }
    container.hidden = invisible; container.className = mountClassName;
  }, [container, active, docked, host, invisible, mountClassName, fullscreenRevision]);
  return <><div ref={home} className={homeClassName} data-docked={docked || undefined} hidden={invisible || Boolean(docked && host)}/>
    {container ? createPortal(children, container) : null}</>;
}
