import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { useState } from "react";
import { afterEach, expect, it } from "vitest";
import { EditorPaneMount } from "../workbench/EditorPaneMount";
import { EditorDockProvider } from "../workbench/EditorDock";
import { WorkspacePageContext } from "../workbench/context";

function Fixture({ docked }: { docked: boolean }) {
  const [destination, setDestination] = useState<HTMLDivElement | null>(null);
  return <WorkspacePageContext.Provider value={{ id: "/tasks/a", href: "/tasks/a", active: true, updateShell: () => {}, viewState: new Map() }}>
    <EditorDockProvider activePageId="/tasks/a">
      <div data-testid="home" />
      <div data-testid="destination" ref={setDestination} />
      <EditorPaneMount docked={docked} hidden={false} homeClassName="home" mountClassName="mount" dockHost={destination}>
        <video aria-label="资源预览" />
      </EditorPaneMount>
    </EditorDockProvider>
  </WorkspacePageContext.Provider>;
}

afterEach(() => {
  document.exitFullscreen?.();
});

it("defers moving a fullscreen resource until fullscreen exits", async () => {
  const fullscreenProperty = Object.getOwnPropertyDescriptor(document, "fullscreenElement");
  let fullscreen: Element | null = null;
  Object.defineProperty(document, "fullscreenElement", { configurable: true, get: () => fullscreen });
  try {
    const view = render(<Fixture docked={false} />);
    const video = await screen.findByLabelText("资源预览");
    const home = document.querySelector(".home")!;
    const destination = screen.getByTestId("destination");
    await waitFor(() => expect(video.parentElement?.parentElement).toBe(home));
    fullscreen = video;
    fireEvent(document, new Event("fullscreenchange"));
    view.rerender(<Fixture docked />);
    expect(video.parentElement?.parentElement).toBe(home);
    fullscreen = null;
    fireEvent(document, new Event("fullscreenchange"));
    await waitFor(() => expect(video.parentElement?.parentElement).toBe(destination));
  } finally {
    if (fullscreenProperty) Object.defineProperty(document, "fullscreenElement", fullscreenProperty);
    else Reflect.deleteProperty(document, "fullscreenElement");
  }
});
