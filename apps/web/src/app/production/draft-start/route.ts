import { initialVideoDraftHref } from "@/lib/preflight-draft-url";

export function GET(request: Request): Response {
  const href = initialVideoDraftHref(new URL(request.url).searchParams);
  if (!href) return new Response(null, { status: 404 });

  return new Response(null, {
    status: 307,
    headers: { Location: href, "Cache-Control": "no-store" },
  });
}
