/**
 * Shopping Assistant Proxy API Route
 *
 * The Apps SDK tab's host assistant: it chats with the shopper and decides when to
 * call the merchant's search tool. The model runs as the `apps_assistant` stage of
 * the Poppy agent service.
 */

import { NextRequest, NextResponse } from "next/server";
import { isSameOrigin } from "@/lib/same-origin";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const POPPY_AGENT_URL = process.env.POPPY_AGENT_URL || "http://localhost:8006";
// The store whose catalog the merchant app searches.
const STORE_NAME = "Larkfield Supply Co.";
const MAX_MESSAGE = 1000;
const MAX_HISTORY = 8;

interface Turn {
  role: "user" | "assistant";
  text: string;
}

interface AssistantTurn {
  reply: string;
  search: string | null;
}

function parseBody(body: unknown): { message: string; history: Turn[] } | null {
  if (!body || typeof body !== "object") return null;
  const { message, history } = body as { message?: unknown; history?: unknown };
  if (typeof message !== "string" || !message.trim() || message.length > MAX_MESSAGE) {
    return null;
  }
  if (history !== undefined && !Array.isArray(history)) return null;
  const turns = (history ?? []).filter(
    (turn): turn is Turn =>
      typeof turn === "object" &&
      turn !== null &&
      (turn.role === "user" || turn.role === "assistant") &&
      typeof turn.text === "string" &&
      turn.text.trim().length > 0
  );
  return {
    message: message.trim(),
    history: turns
      .slice(-MAX_HISTORY)
      .map((turn) => ({ role: turn.role, text: turn.text.slice(0, MAX_MESSAGE) })),
  };
}

/**
 * POST /api/agents/shopping-assistant
 *
 * Body: `{ message, history }`. Returns `{ reply, search }`, where `search` is the
 * catalog query to run, or null when the message isn't a shopping request.
 */
export async function POST(request: NextRequest) {
  if (!isSameOrigin(request)) {
    return NextResponse.json({ error: "Request origin not allowed" }, { status: 403 });
  }
  const parsed = parseBody(await request.json().catch(() => null));
  if (!parsed) {
    return NextResponse.json({ error: "A nonempty message is required" }, { status: 400 });
  }

  try {
    const response = await fetch(`${POPPY_AGENT_URL.replace(/\/+$/, "")}/generate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        input_message: JSON.stringify({
          role: "apps_assistant",
          message: parsed.message,
          history: parsed.history,
          facts: { store: STORE_NAME },
        }),
      }),
      cache: "no-store",
      signal: request.signal,
    });
    if (!response.ok) {
      return NextResponse.json({ error: "The assistant is unavailable" }, { status: 503 });
    }
    const { value } = (await response.json()) as { value: string };
    const turn = JSON.parse(value) as { reply?: unknown; search?: unknown };
    if (typeof turn.reply !== "string" || !turn.reply.trim()) {
      return NextResponse.json({ error: "The assistant returned no reply" }, { status: 502 });
    }
    const result: AssistantTurn = {
      reply: turn.reply,
      search: typeof turn.search === "string" && turn.search.trim() ? turn.search.trim() : null,
    };
    return NextResponse.json(result, { headers: { "Cache-Control": "no-store" } });
  } catch {
    return NextResponse.json({ error: "The assistant is unavailable" }, { status: 503 });
  }
}
