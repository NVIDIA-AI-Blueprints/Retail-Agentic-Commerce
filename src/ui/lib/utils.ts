import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";
import type { ChatMessage } from "@/types";

/**
 * Utility function to merge Tailwind CSS classes with proper precedence
 */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}

/**
 * Format currency amount (cents to dollars)
 */
export function formatCurrency(cents: number, currency = "usd"): string {
  const dollars = cents / 100;
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: currency.toUpperCase(),
  }).format(dollars);
}

/** Window event fired when the Poppy chat resets, so the inspectors clear too. */
export const POPPY_RESET_EVENT = "poppy-reset";

/** The tab a Home, End, or arrow key moves to in a tab list, or null for other keys. */
export function nextTabIndex(key: string, index: number, count: number): number | null {
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  if (key === "ArrowLeft") return (index - 1 + count) % count;
  if (key === "ArrowRight") return (index + 1) % count;
  return null;
}

/** A chat message stamped with a fresh id and the current time. */
export function chatMessage(role: ChatMessage["role"], content: string): ChatMessage {
  return { id: generateId("chat"), role, content, timestamp: new Date().toISOString() };
}

/** Reads a response body of newline-delimited JSON, one value per line. */
export async function* jsonLines<T>(body: ReadableStream<Uint8Array>): AsyncGenerator<T> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buffered = "";
  for (;;) {
    const { done, value } = await reader.read();
    buffered += decoder.decode(value, { stream: !done });
    const lines = buffered.split("\n");
    buffered = done ? "" : (lines.pop() ?? "");
    for (const line of lines) {
      if (line.trim()) yield JSON.parse(line) as T;
    }
    if (done) return;
  }
}

/**
 * Generate a random ID for demo purposes
 */
export function generateId(prefix: string): string {
  const random = Math.random().toString(36).substring(2, 9);
  return `${prefix}_${random}`;
}
