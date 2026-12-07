import type { NextRequest } from "next/server";

/**
 * Whether a browser request came from this UI: its Origin is the configured UI origin
 * (POPPY_UI_ORIGIN), or the host the page was loaded from (such as 127.0.0.1 or a LAN
 * address). A cross-site page sends its own origin, which matches neither, and a
 * request without an Origin header is refused.
 */
export function isSameOrigin(request: NextRequest): boolean {
  const origin = request.headers.get("origin");
  if (origin === null) return false;
  if (origin === new URL(process.env.POPPY_UI_ORIGIN || "http://localhost:3000").origin) {
    return true;
  }
  const host = request.headers.get("host");
  const protocol =
    request.headers.get("x-forwarded-proto") ?? request.nextUrl.protocol.replace(/:$/, "");
  return host !== null && origin === `${protocol}://${host}`;
}
