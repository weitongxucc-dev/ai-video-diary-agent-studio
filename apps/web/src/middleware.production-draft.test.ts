import { NextRequest, NextResponse } from "next/server";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { middleware } from "./middleware";
import { GET as startDraft } from "@/app/production/draft-start/route";

const { refreshSession } = vi.hoisted(() => ({ refreshSession: vi.fn() }));
vi.mock("@/lib/supabase/middleware", async importOriginal => ({
  ...await importOriginal<typeof import("@/lib/supabase/middleware")>(),
  refreshSession,
}));

const base = "http://localhost:3000";
const newVideo = "/production?new=1";
const documentRequest = (path = newVideo) => new NextRequest(new URL(path, base), {
  headers: { "sec-fetch-dest": "document" },
});

beforeEach(() => {
  vi.resetAllMocks();
  vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "local");
});
afterEach(() => vi.unstubAllEnvs());

it("redirects a fresh production document before rendering, retaining only the established draft parameters", async () => {
  const request = documentRequest(newVideo
    + "&goal=keep&starter=event-recap&template_id=template&template_version=2"
    + "&knowledge_item_id=knowledge&knowledge_version=3"
    + "&reply_conversation_id=c&reply_turn_id=t&reply_request_id=r&unrelated=omit");
  const rewritten = await middleware(request);
  expect(rewritten.headers.get("location")).toBeNull();
  const handlerUrl = new URL(rewritten.headers.get("x-middleware-rewrite")!);
  expect(handlerUrl.pathname).toBe("/production/draft-start");
  const response = startDraft(new Request(handlerUrl));
  expect(response.status).toBe(307);
  expect(response.headers.get("location")).toMatch(/^\/production\?/);
  expect(response.headers.get("cache-control")).toBe("no-store");
  const destination = new URL(response.headers.get("location")!, base);
  expect(destination.pathname).toBe("/production");
  expect(Object.fromEntries(destination.searchParams)).toEqual({
    new: "1", goal: "keep", starter: "event-recap", template_id: "template", template_version: "2",
    knowledge_item_id: "knowledge", knowledge_version: "3", reply_conversation_id: "c",
    reply_turn_id: "t", reply_request_id: "r", draft_start: "1",
    draft_id: expect.stringMatching(/^[a-f\d]{8}-[a-f\d]{4}-4[a-f\d]{3}-[89ab][a-f\d]{3}-[a-f\d]{12}$/i),
  });
  expect(startDraft(new Request(handlerUrl)).headers.get("location")).not.toBe(response.headers.get("location"));
  expect(refreshSession).not.toHaveBeenCalled();
});

it("returns a relative production URL even when the handler receives a normalized hostname", async () => {
  const browserOrigin = "http://127.0.0.1:3000";
  const rewritten = await middleware(new NextRequest(new URL(newVideo, base), {
    headers: { "sec-fetch-dest": "document", host: "127.0.0.1:3000" },
  }));
  const response = startDraft(new Request(rewritten.headers.get("x-middleware-rewrite")!));
  const location = response.headers.get("location")!;
  expect(new URL(location, browserOrigin).origin).toBe(browserOrigin);
  expect(location).toMatch(/^\/production\?/);
});

it("uses no redirect for an invalid direct draft handler request", () => {
  const response = startDraft(new Request(base + "/production/draft-start?new=1&draft_id=existing"));
  expect(response.status).toBe(404);
  expect(response.headers.get("location")).toBeNull();
});

it.each([
  ["&mode=manual&starter=event-recap", "manual"],
  ["&starter=unsupported", null],
  ["&starter=event-recap&starter=case-interview", null],
])("retains the original starter and mode rules for %s", async (query, mode) => {
  const rewritten = await middleware(documentRequest(newVideo + query));
  const response = startDraft(new Request(rewritten.headers.get("x-middleware-rewrite")!));
  const target = new URL(response.headers.get("location")!, base);
  expect(target.searchParams.get("mode")).toBe(mode);
  expect(target.searchParams.has("starter")).toBe(false);
});

it.each([
  "&draft_id=existing",
  "&request_id=",
  "&request_id=request_0123456789abcdef0123456789abcdef",
  "&view=automations",
  "&new=1",
])("leaves the existing production route in charge for %s", async query => {
  const response = await middleware(documentRequest(newVideo + query));
  expect(response.headers.get("x-middleware-rewrite")).toBeNull();
  expect(response.headers.get("location")).toBeNull();
});

it("leaves RSC navigation and prefetch to the existing page redirect", async () => {
  const variants: HeadersInit[] = [{ rsc: "1" }, { "next-router-prefetch": "1" }, { rsc: "1", "sec-fetch-dest": "document" }];
  for (const headers of variants) {
    const response = await middleware(new NextRequest(new URL(newVideo, base), { headers }));
    expect(response.headers.get("x-middleware-rewrite")).toBeNull();
    expect(response.headers.get("location")).toBeNull();
  }
});

it.each([
  [null, false, "/signin"],
  ["member", false, "/onboarding"],
  ["member", true, "/production/draft-start"],
] as const)("keeps the signed-in and onboarding gates ahead of generating a draft (%s, %s)", async (userId, onboardingComplete, pathname) => {
  vi.stubEnv("NEXT_PUBLIC_AUTH_MODE", "supabase");
  const refreshed = NextResponse.next();
  refreshed.cookies.set("qa-session", "renewed");
  refreshSession.mockResolvedValue({ userId, onboardingComplete, response: refreshed });
  const response = await middleware(documentRequest());
  const header = onboardingComplete ? "x-middleware-rewrite" : "location";
  const target = new URL(response.headers.get(header)!);
  expect(target.pathname).toBe(pathname);
  expect(target.searchParams.has("draft_id")).toBe(false);
  expect(response.cookies.get("qa-session")?.value).toBe("renewed");
  if (onboardingComplete) {
    const redirect = startDraft(new Request(target));
    expect(redirect.status).toBe(307);
    expect(redirect.headers.get("location")).toMatch(/^\/production\?/);
  } else {
    expect(response.headers.get("x-middleware-rewrite")).toBeNull();
    const direct = await middleware(documentRequest("/production/draft-start?new=1"));
    expect(new URL(direct.headers.get("location")!).pathname).toBe(pathname);
  }
});
