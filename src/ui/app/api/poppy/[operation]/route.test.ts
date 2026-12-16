import { NextRequest } from "next/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GET, POST } from "./route";

const SHOPPER_COOKIE = "poppy_shopper=opaque";
const UI_ORIGIN = "https://shopper.example";

function params(operation: string) {
  return { params: Promise.resolve({ operation }) };
}

beforeEach(() => {
  vi.stubEnv("MERCHANT_API_URL", "http://merchant:8000");
  vi.stubEnv("MERCHANT_API_KEY", "merchant-key");
  vi.stubEnv("POPPY_UI_ORIGIN", UI_ORIGIN);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});

describe("Poppy gateway", () => {
  it("forwards the checkout payload, protocol headers and only the shopper cookie", async () => {
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ result: {} }));
    vi.stubGlobal("fetch", fetchMock);
    const response = await POST(
      new NextRequest(`${UI_ORIGIN}/api/poppy/checkout`, {
        method: "POST",
        body: JSON.stringify({ jsonrpc: "2.0" }),
        headers: {
          authorization: "Bearer untrusted",
          cookie: `${SHOPPER_COOKIE}; unrelated=private`,
          origin: UI_ORIGIN,
          "ucp-agent": 'profile="https://shopper.example/api/poppy/platform"',
        },
      }),
      params("checkout")
    );

    expect(response.status).toBe(200);
    const [upstream, init] = fetchMock.mock.calls[0]!;
    expect(String(upstream)).toBe("http://merchant:8000/poppy/demo/checkout");
    expect(init.headers.get("authorization")).toBe("Bearer merchant-key");
    expect(init.headers.get("cookie")).toBe(SHOPPER_COOKIE);
    expect(init.headers.get("ucp-agent")).toContain("/api/poppy/platform");
    expect(new TextDecoder().decode(init.body)).toBe('{"jsonrpc":"2.0"}');
  });

  it("returns client metadata without forwarding shopper or gateway credentials", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValue(Response.json({ jwks_uri: "https://shopper.example/api/poppy/jwks" }));
    vi.stubGlobal("fetch", fetchMock);
    const response = await GET(
      new NextRequest(`${UI_ORIGIN}/api/poppy/client`, {
        headers: { cookie: SHOPPER_COOKIE },
      }),
      params("client")
    );

    expect(response.status).toBe(200);
    const [upstream, init] = fetchMock.mock.calls[0]!;
    expect(String(upstream)).toBe("http://merchant:8000/poppy/agent.json");
    expect(init.headers.get("cookie")).toBeNull();
    expect(init.headers.get("authorization")).toBeNull();
  });

  it("requires a same-origin browser approval and forwards the exact operation and revision", async () => {
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ reply: "Requested" }));
    vi.stubGlobal("fetch", fetchMock);
    const url = `${UI_ORIGIN}/api/poppy/approval`;
    const body = JSON.stringify({ operation_id: "operation-1", revision: "revision-2" });
    const disallowed = await POST(
      new NextRequest(url, { method: "POST", body }),
      params("approval")
    );
    expect(disallowed.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();

    const allowed = await POST(
      new NextRequest(url, {
        method: "POST",
        body,
        headers: { origin: UI_ORIGIN, cookie: SHOPPER_COOKIE },
      }),
      params("approval")
    );
    expect(allowed.status).toBe(200);
    const [upstream, init] = fetchMock.mock.calls[0]!;
    expect(String(upstream)).toBe("http://merchant:8000/poppy/demo/approval");
    expect(init.headers.get("cookie")).toBe(SHOPPER_COOKIE);
    expect(new TextDecoder().decode(init.body)).toBe(body);
  });

  it.each(["turn", "consent", "reset", "checkout"])(
    "requires same-origin POST for %s",
    async (operation) => {
      const headers = {
        "set-cookie": "poppy_shopper=fresh; Path=/; HttpOnly; SameSite=Lax",
      };
      const fetchMock = vi.fn().mockResolvedValue(Response.json({ signed_in: false }, { headers }));
      vi.stubGlobal("fetch", fetchMock);
      const url = `${UI_ORIGIN}/api/poppy/${operation}`;
      expect((await POST(new NextRequest(url, { method: "POST" }), params(operation))).status).toBe(
        403
      );
      expect(fetchMock).not.toHaveBeenCalled();
      const response = await POST(
        new NextRequest(url, {
          method: "POST",
          headers: { origin: UI_ORIGIN, cookie: SHOPPER_COOKIE },
        }),
        params(operation)
      );
      expect(String(fetchMock.mock.calls[0]?.[0])).toBe(
        `http://merchant:8000/poppy/demo/${operation}`
      );
      expect(response.headers.get("set-cookie")).toContain("poppy_shopper=fresh");
    }
  );

  it.each(["trace", "activity"])(
    "fetches %s for the current shopper and prevents response caching",
    async (operation) => {
      const fetchMock = vi.fn().mockResolvedValue(Response.json({}));
      vi.stubGlobal("fetch", fetchMock);
      const response = await GET(
        new NextRequest(`${UI_ORIGIN}/api/poppy/${operation}?shopper=someone-else`, {
          headers: { cookie: SHOPPER_COOKIE },
        }),
        params(operation)
      );
      const [upstream, init] = fetchMock.mock.calls[0]!;
      expect(String(upstream)).toBe(`http://merchant:8000/poppy/demo/${operation}`);
      expect(init.headers.get("cookie")).toBe(SHOPPER_COOKIE);
      expect(response.headers.get("cache-control")).toBe("no-store");
    }
  );

  it("forwards the activity event stream without waiting for it to finish", async () => {
    const encoder = new TextEncoder();
    const decoder = new TextDecoder();
    const working = 'data: {"exchanges":[{"status":"working"}]}\n\n';
    const replied = 'data: {"exchanges":[{"status":"replied"}]}\n\n';
    let upstreamStream!: ReadableStreamDefaultController<Uint8Array>;
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(
        new ReadableStream<Uint8Array>({
          start(controller) {
            upstreamStream = controller;
            controller.enqueue(encoder.encode(working));
          },
        }),
        { headers: { "content-type": "text/event-stream; charset=utf-8" } }
      )
    );
    vi.stubGlobal("fetch", fetchMock);
    const response = await GET(
      new NextRequest(`${UI_ORIGIN}/api/poppy/activity`, {
        headers: { cookie: SHOPPER_COOKIE, accept: "text/event-stream" },
      }),
      params("activity")
    );

    const [, init] = fetchMock.mock.calls[0]!;
    expect(init.headers.get("accept")).toBe("text/event-stream");
    expect(init.headers.get("cookie")).toBe(SHOPPER_COOKIE);
    expect(response.headers.get("content-type")).toContain("text/event-stream");
    expect(response.headers.get("x-accel-buffering")).toBe("no");
    expect(response.headers.get("cache-control")).toBe("no-store, no-transform");
    const reader = response.body!.getReader();
    expect(decoder.decode((await reader.read()).value)).toBe(working);

    upstreamStream.enqueue(encoder.encode(replied));
    upstreamStream.close();
    expect(decoder.decode((await reader.read()).value)).toBe(replied);
    expect((await reader.read()).done).toBe(true);
  });

  it("streams a turn's JSON lines when the chat asks for them", async () => {
    const lines = '{"ack":"Asking."}\n{"reply":"Done."}\n';
    const fetchMock = vi
      .fn()
      .mockResolvedValue(
        new Response(lines, { headers: { "content-type": "application/x-ndjson" } })
      );
    vi.stubGlobal("fetch", fetchMock);
    const response = await POST(
      new NextRequest(`${UI_ORIGIN}/api/poppy/turn`, {
        method: "POST",
        body: JSON.stringify({ message: "Find a tee" }),
        headers: { cookie: SHOPPER_COOKIE, origin: UI_ORIGIN, accept: "application/x-ndjson" },
      }),
      params("turn")
    );

    const [, init] = fetchMock.mock.calls[0]!;
    expect(init.headers.get("accept")).toBe("application/x-ndjson");
    expect(response.headers.get("cache-control")).toBe("no-store, no-transform");
    expect(await response.text()).toBe(lines);
  });

  it("does not pass an upstream redirect to the browser", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(Response.redirect("https://elsewhere.example/", 303))
    );
    const response = await GET(
      new NextRequest(`${UI_ORIGIN}/api/poppy/session`, { headers: { cookie: SHOPPER_COOKIE } }),
      params("session")
    );

    expect(response.status).toBe(502);
    expect(response.headers.get("location")).toBeNull();
  });

  it("accepts the local UI origin behind a different bind host", async () => {
    vi.stubEnv("POPPY_UI_ORIGIN", undefined);
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(Response.json({ reply: "Hi" })));
    const response = await POST(
      new NextRequest("http://0.0.0.0:3000/api/poppy/turn", {
        method: "POST",
        headers: { origin: "http://localhost:3000" },
      }),
      params("turn")
    );

    expect(response.status).toBe(200);
  });

  it("accepts a page opened at another local address, but not a cross-site page", async () => {
    vi.stubEnv("POPPY_UI_ORIGIN", undefined);
    const fetchMock = vi.fn().mockResolvedValue(Response.json({ reply: "Hi" }));
    vi.stubGlobal("fetch", fetchMock);
    const send = (origin: string) =>
      POST(
        new NextRequest("http://127.0.0.1:3000/api/poppy/turn", {
          method: "POST",
          headers: { origin, host: "127.0.0.1:3000" },
        }),
        params("turn")
      );

    expect((await send("http://127.0.0.1:3000")).status).toBe(200);
    expect((await send("https://elsewhere.example")).status).toBe(403);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it("rejects cross-origin checkout and unknown operations before calling the merchant", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const crossOrigin = await POST(
      new NextRequest(`${UI_ORIGIN}/api/poppy/checkout`, {
        method: "POST",
        headers: { origin: "https://elsewhere.example" },
      }),
      params("checkout")
    );
    const unknownPath = await GET(
      new NextRequest(`${UI_ORIGIN}/api/poppy/toString`),
      params("toString")
    );

    expect(crossOrigin.status).toBe(403);
    expect(unknownPath.status).toBe(404);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
