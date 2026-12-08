import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ResourceManagementLink } from "../workbench/ResourceManagementLink";

const push = vi.hoisted(() => vi.fn());
vi.mock("next/navigation", () => ({ useRouter: () => ({ push }) }));
const originalBridge = window.electronAPI;
afterEach(() => { window.electronAPI = originalBridge; push.mockReset(); });

it("opens the desktop manager from the existing link and leaves focus in the workbench", async () => {
  const openResourceManagement = vi.fn().mockResolvedValue(true);
  window.electronAPI = { openResourceManagement };
  render(<ResourceManagementLink href="/library?mode=manage">完整管理</ResourceManagementLink>);
  const link = screen.getByRole("link", { name: "完整管理" });
  fireEvent.click(link);
  expect(openResourceManagement).toHaveBeenCalledExactlyOnceWith("/library?mode=manage");
  expect(link).toHaveFocus();
  await waitFor(() => expect(push).not.toHaveBeenCalled());
});

it("keeps the management link and uses its existing route when the desktop window is unavailable", async () => {
  window.electronAPI = { openResourceManagement: vi.fn().mockResolvedValue(false) };
  render(<ResourceManagementLink href="/knowledge?mode=manage">完整管理</ResourceManagementLink>);
  const link = screen.getByRole("link", { name: "完整管理" });
  expect(link).toHaveAttribute("href", "/knowledge?mode=manage");
  fireEvent.click(link);
  await waitFor(() => expect(push).toHaveBeenCalledExactlyOnceWith("/knowledge?mode=manage"));
});
