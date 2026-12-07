import { NextRequest } from "next/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { POST } from "./route";

function post(body: unknown) {
  return POST(
    new NextRequest("http://localhost/api/agents/shopping-assistant", {
      method: "POST",
      body: JSON.stringify(body),
      headers: { "Content-Type": "application/json", origin: "http://localhost:3000" },
    })
  );
}

function agentReply(value: object) {
  return Response.json({ value: JSON.stringify(value) });
}

afterEach(() => vi.unstubAllGlobals());

describe("shopping assistant route", () => {
  it("asks the apps_assistant stage and returns its reply and search", async () => {
    const fetchMock = vi.fn(async () =>
      agentReply({ reply: "Here's what Larkfield Supply Co. has.", search: "rain jackets" })
    );
    vi.stubGlobal("fetch", fetchMock);

    const response = await post({
      message: " I need a jacket for the rain ",
      history: [
        { role: "user", text: "hi" },
        { role: "bogus", text: "dropped" },
      ],
    });

    expect(await response.json()).toEqual({
      reply: "Here's what Larkfield Supply Co. has.",
      search: "rain jackets",
    });
    const [, init] = fetchMock.mock.calls[0] as unknown as [string, RequestInit];
    const sent = JSON.parse(JSON.parse(init.body as string).input_message);
    expect(sent).toEqual({
      role: "apps_assistant",
      message: "I need a jacket for the rain",
      history: [{ role: "user", text: "hi" }],
      facts: { store: "Larkfield Supply Co." },
    });
  });

  it("returns no search for small talk", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        agentReply({ reply: "Hi! I can find apparel at Larkfield Supply Co.", search: " " })
      )
    );

    expect(await (await post({ message: "hi" })).json()).toEqual({
      reply: "Hi! I can find apparel at Larkfield Supply Co.",
      search: null,
    });
  });

  it("rejects an empty message and reports an unavailable agent", async () => {
    const fetchMock = vi.fn(async () => new Response("busy", { status: 422 }));
    vi.stubGlobal("fetch", fetchMock);

    expect((await post({ message: "  " })).status).toBe(400);
    expect(fetchMock).not.toHaveBeenCalled();
    expect((await post({ message: "hi" })).status).toBe(503);
  });

  it("refuses a request from another site", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const response = await POST(
      new NextRequest("http://localhost/api/agents/shopping-assistant", {
        method: "POST",
        body: JSON.stringify({ message: "hi" }),
        headers: { "Content-Type": "application/json", origin: "https://elsewhere.example" },
      })
    );

    expect(response.status).toBe(403);
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
