import { render, screen } from "@testing-library/react";
import type { ReactNode } from "react";
import { expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({ check: vi.fn(), checklist: vi.fn(() => null) }));

vi.mock("@/lib/api.server", () => ({
  getSetupPreflight: mocks.check,
  getSetupStatus: mocks.check,
  getRuntimeHealth: mocks.check,
  getRuntimeSettings: mocks.check,
  getSystemStatus: mocks.check,
}));
vi.mock("@/components/AppShell", () => ({ AppShell: ({ children }: { children: ReactNode }) => children }));
vi.mock("@/components/OnboardingChecklist", () => ({ OnboardingChecklist: mocks.checklist }));

import OnboardingPage from "../page";

it("shows a recoverable storage-check failure without rendering interface paths or error bodies", async () => {
  mocks.check.mockRejectedValue(new Error('{"private-error":"connection-detail"}'));
  const page = render(await OnboardingPage({}));

  expect(screen.getByRole("alert")).toHaveTextContent("部分工作区检查暂时没有结果");
  expect(screen.getByRole("alert")).toHaveTextContent("重新检查");
  expect(page.container).not.toHaveTextContent(/\/api\/|private-error|connection-detail/);
  expect(mocks.checklist).toHaveBeenCalledWith(expect.objectContaining({
    initialSnapshot: expect.objectContaining({
      ready: false, sources: expect.objectContaining({ preflightError: "暂时无法检查工作区存储" }),
    }),
  }), undefined);
});
