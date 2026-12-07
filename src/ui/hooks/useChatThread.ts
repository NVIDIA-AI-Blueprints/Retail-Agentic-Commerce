"use client";

import { useState } from "react";
import { chatMessage } from "@/lib/utils";
import type { ChatMessage } from "@/types";

/**
 * The messages and unsent draft of a chat app on the phone.
 *
 * `send` shows the user's message right away and clears the draft only when the draft
 * is what was sent, so picking a suggested message keeps what the user typed. If
 * `deliver` throws, the message is withdrawn and its text goes back to an empty
 * composer, so a resend doesn't show it twice. It resolves to whether delivery worked.
 */
export function useChatThread() {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [draft, setDraft] = useState("");

  async function send(text: string, deliver: (text: string) => Promise<void>): Promise<boolean> {
    const sent = chatMessage("user", text);
    setMessages((current) => [...current, sent]);
    setDraft((current) => (current.trim() === text ? "" : current));
    try {
      await deliver(text);
      return true;
    } catch {
      setMessages((current) => current.filter((message) => message.id !== sent.id));
      setDraft((current) => current || text);
      return false;
    }
  }

  return { messages, setMessages, draft, setDraft, send };
}
