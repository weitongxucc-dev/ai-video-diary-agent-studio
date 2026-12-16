import type { SupabaseClient } from "@supabase/supabase-js";
import { describe, expect, it, vi } from "vitest";
import {
  bootstrapPersonalWorkspace,
  resolveLoginWorkspace,
  WORKSPACE_BOOTSTRAP_ERROR,
  WORKSPACE_LOOKUP_ERROR,
} from "../bootstrap";

describe("workspace bootstrap", () => {
  it("creates or restores onboarding state through one idempotent RPC", async () => {
    const rpc = vi.fn().mockResolvedValue({
      data: [{ workspace_id: "workspace-1", onboarding_complete: false }],
      error: null,
    });

    await expect(
      bootstrapPersonalWorkspace({ rpc }, "creator@example.com"),
    ).resolves.toEqual({
      ok: true,
      workspaceId: "workspace-1",
      nextPath: "/onboarding",
    });
    expect(rpc).toHaveBeenCalledWith("bootstrap_personal_workspace", {
      workspace_name: "creator的创作空间",
    });
  });

  it("restores completed users to the workbench", async () => {
    const rpc = vi.fn().mockResolvedValue({
      data: [{ workspace_id: "workspace-1", onboarding_complete: true }],
      error: null,
    });

    await expect(bootstrapPersonalWorkspace({ rpc })).resolves.toMatchObject({
      ok: true,
      nextPath: "/",
    });
  });

  it("returns a useful error when the RPC fails", async () => {
    const rpc = vi.fn().mockResolvedValue({
      data: null,
      error: { message: "database unavailable" },
    });

    await expect(bootstrapPersonalWorkspace({ rpc })).resolves.toEqual({
      ok: false,
      message: WORKSPACE_BOOTSTRAP_ERROR,
    });
  });
});

describe("default workspace on authenticated login", () => {
  function fixture(memberships: { workspace_id: string; role: "owner" | "member" }[], completedAt: string | null) {
    const membership = {
      select: vi.fn().mockReturnThis(), eq: vi.fn().mockReturnThis(),
      order: vi.fn().mockResolvedValue({ data: memberships, error: null }),
    };
    const onboarding = {
      select: vi.fn().mockReturnThis(), eq: vi.fn().mockReturnThis(),
      maybeSingle: vi.fn().mockResolvedValue({
        data: { workspace_id: "invited-space", completed_at: completedAt }, error: null,
      }),
    };
    const from = vi.fn((table: string) => table === "workspace_members" ? membership : onboarding);
    const rpc = vi.fn().mockResolvedValue({
      data: [{ workspace_id: "personal-space", onboarding_complete: false }], error: null,
    });
    return { client: { from: from as unknown as SupabaseClient["from"], rpc }, membership, onboarding };
  }

  it.each([null, "2026-12-16"])("keeps a verified invited owner workspace on login when completion is %s", async completedAt => {
    const { client, onboarding } = fixture([
      { workspace_id: "invited-space", role: "owner" },
      { workspace_id: "personal-space", role: "owner" },
    ], completedAt);

    await expect(resolveLoginWorkspace(client, "verified-user", "creator")).resolves.toEqual({
      ok: true, workspaceId: "invited-space", nextPath: completedAt ? "/" : "/onboarding",
    });
    expect(onboarding.eq.mock.calls).toEqual([["user_id", "verified-user"], ["workspace_id", "invited-space"]]);
    expect(client.rpc).not.toHaveBeenCalled();
  });

  it("keeps personal bootstrap for a verified account without an owned workspace", async () => {
    const { client, onboarding } = fixture([{ workspace_id: "shared-space", role: "member" }], null);
    await expect(resolveLoginWorkspace(client, "verified-user", "creator")).resolves.toEqual({
      ok: true, workspaceId: "personal-space", nextPath: "/onboarding",
    });
    expect(onboarding.maybeSingle).not.toHaveBeenCalled();
    expect(client.rpc).toHaveBeenCalledExactlyOnceWith("bootstrap_personal_workspace", { workspace_name: "creator的创作空间" });
  });

  it("does not bootstrap when the membership or selected workspace readiness is unknown", async () => {
    const { client, membership, onboarding } = fixture([{ workspace_id: "invited-space", role: "owner" }], null);
    membership.order.mockResolvedValueOnce({ data: [], error: { message: "private read error" } });
    onboarding.maybeSingle.mockResolvedValueOnce({ data: null, error: { message: "private workspace error" } });
    for (const failure of ["membership", "readiness"]) {
      await expect(resolveLoginWorkspace(client, "verified-user"), failure).resolves.toEqual({
        ok: false, message: WORKSPACE_LOOKUP_ERROR,
      });
    }
    expect(client.rpc).not.toHaveBeenCalled();
  });
});
