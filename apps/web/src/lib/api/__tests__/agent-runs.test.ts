import { beforeEach, expect, it, vi } from "vitest";

const mock = vi.hoisted(() => ({ request: vi.fn() }));
vi.mock("../transport", () => ({ request: mock.request }));

import { reconcileAgentRun } from "../agent-runs";

beforeEach(() => { vi.resetAllMocks(); });

it("posts reconciliation to the original run without a request body", async () => {
  mock.request.mockResolvedValue({ reconcile_available: false });

  await reconcileAgentRun("run/1");

  expect(mock.request).toHaveBeenCalledExactlyOnceWith("/api/agent-runs/run%2F1/reconcile", { method: "POST" });
});
