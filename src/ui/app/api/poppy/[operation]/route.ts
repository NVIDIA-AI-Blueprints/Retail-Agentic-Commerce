import { NextRequest, NextResponse } from "next/server";
import { isSameOrigin } from "@/lib/same-origin";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const OPERATIONS = {
  activity: { method: "GET", path: "/poppy/demo/activity", gateway: true },
  turn: { method: "POST", path: "/poppy/demo/turn", gateway: true },
  choose: { method: "POST", path: "/poppy/demo/choose", gateway: true },
  approval: { method: "POST", path: "/poppy/demo/approval", gateway: true },
  consent: { method: "POST", path: "/poppy/demo/consent", gateway: true },
  reset: { method: "POST", path: "/poppy/demo/reset", gateway: true },
  session: { method: "GET", path: "/poppy/demo/session", gateway: true },
  trace: { method: "GET", path: "/poppy/demo/trace", gateway: true },
  checkout: { method: "POST", path: "/poppy/demo/checkout", gateway: true },
  client: { method: "GET", path: "/poppy/agent.json", gateway: false },
  jwks: { method: "GET", path: "/poppy/jwks.json", gateway: false },
  platform: { method: "GET", path: "/poppy/platform", gateway: false },
} as const;
const SHOPPER_COOKIE = "poppy_shopper";
// Operations that stream when asked: activity as server-sent events, turn as JSON lines.
const STREAMED: ReadonlySet<string> = new Set(["activity", "turn"]);
const STREAM_TYPES = ["text/event-stream", "application/x-ndjson"];
const FORWARD_HEADERS = [
  "request-id",
  "idempotency-key",
  "api-version",
  "content-type",
  "ucp-agent",
  "x-a2a-extensions",
] as const;

async function forward(request: NextRequest, context: { params: Promise<{ operation: string }> }) {
  const { operation } = await context.params;
  if (!Object.hasOwn(OPERATIONS, operation)) {
    return NextResponse.json({ error: "Poppy operation not found" }, { status: 404 });
  }
  const { method, path, gateway } = OPERATIONS[operation as keyof typeof OPERATIONS];
  if (request.method !== method) {
    return NextResponse.json(
      { error: "Method not allowed" },
      { status: 405, headers: { Allow: method } }
    );
  }

  const key = process.env.MERCHANT_API_KEY;
  if (gateway && !key) {
    return NextResponse.json({ error: "Poppy is not configured" }, { status: 503 });
  }

  try {
    if (method === "POST" && !isSameOrigin(request)) {
      return NextResponse.json({ error: "Request origin not allowed" }, { status: 403 });
    }

    const base = (process.env.MERCHANT_API_URL || "http://localhost:8000").replace(/\/+$/, "");
    const headers = new Headers();
    if (gateway) {
      headers.set("authorization", `Bearer ${key}`);
      const cookie = request.cookies.get(SHOPPER_COOKIE);
      if (cookie) headers.set("cookie", `${SHOPPER_COOKIE}=${encodeURIComponent(cookie.value)}`);
    }
    for (const name of FORWARD_HEADERS) {
      const value = request.headers.get(name);
      if (value) headers.set(name, value);
    }
    const accept = request.headers.get("accept");
    if (STREAMED.has(operation) && accept) headers.set("accept", accept);

    const response = await fetch(`${base}${path}`, {
      method,
      headers,
      ...(method === "POST" ? { body: await request.arrayBuffer() } : {}),
      cache: "no-store",
      redirect: "manual",
      signal: request.signal,
    });
    if (response.status >= 300 && response.status < 400) {
      return NextResponse.json({ error: "Unexpected Poppy redirect" }, { status: 502 });
    }

    const responseHeaders = new Headers({ "cache-control": "no-store" });
    const contentType = response.headers.get("content-type");
    if (contentType) responseHeaders.set("content-type", contentType);
    if (STREAMED.has(operation)) {
      responseHeaders.set("vary", "accept");
      if (STREAM_TYPES.some((type) => contentType?.startsWith(type))) {
        responseHeaders.set("cache-control", "no-store, no-transform");
        responseHeaders.set("x-accel-buffering", "no");
      }
    }
    if (gateway) {
      for (const value of response.headers.getSetCookie()) {
        if (value.startsWith(`${SHOPPER_COOKIE}=`)) responseHeaders.append("set-cookie", value);
      }
    }

    return new NextResponse(response.body, { status: response.status, headers: responseHeaders });
  } catch {
    return NextResponse.json({ error: "The Poppy service is unavailable" }, { status: 502 });
  }
}

export const GET = forward;
export const POST = forward;
