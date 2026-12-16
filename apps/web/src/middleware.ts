import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { WORKSPACE_ACCESS_DENIED } from "@/lib/auth/bootstrap";
import { needsInitialVideoDraft } from "@/lib/preflight-draft-url";
import {
  isDeviceInviteAcceptApiPath,
  isLocalAuthMode,
  isOnboardingSupportPath,
  isPublicApiPath,
  isPublicAuthPath,
  shouldBlockOnboarding,
  signInRedirectUrl,
  trustedApiHeaders,
} from "@/lib/auth/routing";
import {
  copyRefreshedSession,
  redirectWithRefreshedCookies,
  refreshSession,
} from "@/lib/supabase/middleware";
import {
  isSectionCandidateConfirmationRead,
  LOCAL_MEMBER_TOKEN_HEADER,
  localMemberTokenCookieName,
  localNativeMediaHeaders,
} from "@/lib/native-media-auth";

const API_PORT = process.env.API_PORT ?? "8000";

function blockedWorkspaceResponse(denied: boolean, session: NextResponse, request: NextRequest) {
  if (request.method === "POST" && /^\/api\/creation-tasks\/[^/]+\/assistant\/turn$/.test(request.nextUrl.pathname)) {
    return copyRefreshedSession(NextResponse.json({ detail: {
      error: denied ? "forbidden" : "llm_device_access_unavailable",
      reason: denied ? WORKSPACE_ACCESS_DENIED : "暂时无法核实设备权限，要求未发送。请稍后再试。",
      submission_effect: "not_submitted",
    } }, { status: denied ? 403 : 503, headers: { "Cache-Control": "no-store" } }), session);
  }
  return copyRefreshedSession(NextResponse.json(
    denied
      ? { error: "forbidden", detail: WORKSPACE_ACCESS_DENIED }
      : { error: "auth_dependency_unavailable", detail: "暂时无法核验工作区，请稍后重新读取。" },
    { status: denied ? 403 : 503, headers: { "Cache-Control": "no-store" } },
  ), session);
}

async function proxyApiRequest(
  request: NextRequest,
  accessToken: string | null,
  sessionResponse?: NextResponse,
) {
  const { pathname, search } = request.nextUrl;
  const apiUrl = `http://127.0.0.1:${API_PORT}${pathname}${search}`;
  const confirmationRead = isSectionCandidateConfirmationRead(request.method, pathname);

  try {
    const local = isLocalAuthMode();
    let headers = trustedApiHeaders(request.headers, accessToken);
    // This credential belongs to direct desktop-to-API calls.
    headers.delete("X-Yaohe-Desktop-Control");
    if (local) {
      const cookieName = localMemberTokenCookieName(request.nextUrl.protocol, request.nextUrl.port);
      headers = localNativeMediaHeaders(headers, request.cookies.get(cookieName)?.value, request.method, pathname);
    }

    if (confirmationRead) {
      const authenticated = local ? headers.get(LOCAL_MEMBER_TOKEN_HEADER)?.trim() : accessToken;
      if (!authenticated) {
        const missing = NextResponse.json({ detail: "请先登录当前成员，再读取候选。" }, {
          status: 401, headers: { "Cache-Control": "no-store" },
        });
        return sessionResponse ? copyRefreshedSession(missing, sessionResponse) : missing;
      }
    }
    const fetchOptions: RequestInit = { method: request.method, headers };
    if (confirmationRead) fetchOptions.cache = "no-store";

    if (request.method !== "GET" && request.method !== "HEAD" && request.body) {
      // Middleware owns the incoming request body. Cloning the NextRequest
      // before reading it enters the packaged Edge runtime's body tee path,
      // which can reject the request and turn an otherwise valid API call
      // into a misleading 502. Read the body once and forward the bytes.
      fetchOptions.body = await request.arrayBuffer();
      // The incoming content length describes the original request stream.
      // Once middleware has materialized the body as an ArrayBuffer, keeping
      // that header can disagree with the forwarded byte length and make the
      // packaged fetch implementation reject the request before it reaches
      // the API. Let fetch calculate the length for the new body.
      headers.delete("content-length");
    }

    const response = await fetch(apiUrl, fetchOptions);
    const proxied = new NextResponse(response.body, {
      status: response.status,
      statusText: response.statusText,
      headers: response.headers,
    });
    return sessionResponse
      ? copyRefreshedSession(proxied, sessionResponse)
      : proxied;
  } catch {
    return new NextResponse(
      JSON.stringify({ detail: "API server unreachable" }),
      { status: 502, headers: { "content-type": "application/json" } },
    );
  }
}

function rewriteNewDraftDocument(request: NextRequest, sessionResponse?: NextResponse) {
  if (request.method !== "GET" || request.nextUrl.pathname !== "/production"
    || request.headers.get("sec-fetch-dest") !== "document" || request.headers.has("rsc")
    || !needsInitialVideoDraft(request.nextUrl.searchParams)) {
    return null;
  }
  // A Route Handler can send a relative redirect before the React shell streams.
  const target = request.nextUrl.clone();
  target.pathname = "/production/draft-start";
  const response = NextResponse.rewrite(target);
  return sessionResponse ? copyRefreshedSession(response, sessionResponse) : response;
}

export async function middleware(request: NextRequest) {
  const { pathname } = request.nextUrl;

  if (isLocalAuthMode()) {
    if (pathname.startsWith("/api/")) {
      return proxyApiRequest(request, null);
    }

    if (pathname === "/signin" || pathname.startsWith("/auth/")) {
      return NextResponse.redirect(new URL("/", request.nextUrl));
    }

    return rewriteNewDraftDocument(request) ?? NextResponse.next();
  }

  if (pathname.startsWith("/api/")) {
    if (isPublicApiPath(pathname)) {
      return proxyApiRequest(request, null);
    }

    const session = await refreshSession(request);
    if (pathname === "/api/runtime/health" && (!session.userId || !session.accessToken)) {
      return copyRefreshedSession(
        NextResponse.json(
          { error: "authentication_required", detail: "Sign in before reading workspace diagnostics." },
          { status: 401 },
        ),
        session.response,
      );
    }
    if ((session.workspaceAccessDenied || session.onboardingReadFailed)
        && !isDeviceInviteAcceptApiPath(request.method, pathname)) {
      return blockedWorkspaceResponse(Boolean(session.workspaceAccessDenied), session.response, request);
    }
    if (
      shouldBlockOnboarding(
        session.userId,
        session.onboardingComplete,
        request.method,
        pathname,
      )
    ) {
      return NextResponse.json(
        { error: "onboarding_required", detail: "Complete onboarding first." },
        { status: 403 },
      );
    }
    const accessToken = isSectionCandidateConfirmationRead(request.method, pathname) && !session.userId
      ? null : session.accessToken;
    return proxyApiRequest(request, accessToken, session.response);
  }

  const session = await refreshSession(request);
  if (isPublicAuthPath(pathname)) {
    return session.response;
  }

  if (!session.userId) {
    const error = session.configurationError ? "configuration" : undefined;
    return redirectWithRefreshedCookies(
      signInRedirectUrl(request.nextUrl, error),
      session.response,
    );
  }

  if (session.workspaceAccessDenied || session.onboardingReadFailed) {
    if (request.method !== "GET" && request.method !== "HEAD") {
      return blockedWorkspaceResponse(Boolean(session.workspaceAccessDenied), session.response, request);
    }
    if (session.workspaceAccessDenied) {
      const target = new URL("/signin", request.nextUrl);
      target.searchParams.set("error", WORKSPACE_ACCESS_DENIED);
      return redirectWithRefreshedCookies(target, session.response);
    }

    const recoveryPath = "/onboarding/check-workspace";
    // A desktop server bound to 127.0.0.1 can receive the localhost rewrite
    // as a new request. Only the recovery page may render during that read.
    const response = pathname === recoveryPath
      ? session.response
      : copyRefreshedSession(
        NextResponse.rewrite(new URL(recoveryPath, request.nextUrl)),
        session.response,
      );
    response.headers.set("Cache-Control", "no-store");
    return response;
  }

  if (!session.onboardingComplete && !isOnboardingSupportPath(pathname)) {
    return redirectWithRefreshedCookies(
      new URL("/onboarding", request.nextUrl),
      session.response,
    );
  }

  return rewriteNewDraftDocument(request, session.response) ?? session.response;
}

export const config = {
  matcher: [
    "/api/:path*",
    "/((?!_next/static|_next/image|favicon.ico|favicon.svg|.*\\.(?:svg|png|jpg|jpeg|gif|webp)$).*)",
  ],
};
