"use client";

import { useEffect, useRef, useState } from "react";
import { useChatThread } from "@/hooks/useChatThread";
import { chatMessage } from "@/lib/utils";
import { ChatComposer } from "./ChatComposer";
import { ChatMessage } from "./ChatMessage";
import { MerchantIframeContainer } from "./MerchantIframeContainer";
import { PhoneAppBar } from "./PhoneFrame";
import { SuggestedPrompts, type SuggestedPrompt } from "./SuggestedPrompts";

interface AssistantTurn {
  reply: string;
  search: string | null;
}

const PROMPTS: SuggestedPrompt[] = [
  "Show me some shoes",
  "I need some pants",
  "I'm looking for jackets",
].map((text) => ({ label: text, text }));
const GREETING = "Hi! What are you shopping for today? Try one of these:";

/**
 * The Apps SDK tab as a chat app. A host assistant answers every message and only
 * calls the merchant's search tool for shopping requests. The merchant's widget
 * appears below the conversation after the first search and refreshes in place for
 * later ones.
 */
export function AppsSdkChat({ onCheckoutComplete }: { onCheckoutComplete: (id: string) => void }) {
  const { messages, setMessages, draft, setDraft, send: sendMessage } = useChatThread();
  const [thinking, setThinking] = useState(false);
  const [error, setError] = useState("");
  const [searchRequest, setSearchRequest] = useState<{ query: string; requestId: number } | null>(
    null
  );
  const conversation = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (conversation.current) conversation.current.scrollTop = conversation.current.scrollHeight;
  }, [messages, searchRequest, thinking, error]);

  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || thinking) return;
    const history = messages.slice(-8).map((message) => ({
      role: message.role === "user" ? "user" : "assistant",
      text: message.content,
    }));
    setError("");
    setThinking(true);
    const delivered = await sendMessage(trimmed, async (message) => {
      const response = await fetch("/api/agents/shopping-assistant", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message, history }),
      });
      if (!response.ok) throw new Error("The assistant could not answer");
      const turn = (await response.json()) as AssistantTurn;
      setMessages((current) => [...current, chatMessage("agent", turn.reply)]);
      if (turn.search) setSearchRequest({ query: turn.search, requestId: Date.now() });
    });
    if (!delivered) setError("The assistant couldn’t respond. Try sending your message again.");
    setThinking(false);
  }

  return (
    <>
      <PhoneAppBar title="Shopping Assistant" subtitle="Chat with the Larkfield Supply Co. app" />
      <div ref={conversation} className="apps-sdk-conversation">
        {messages.length === 0 && (
          <SuggestedPrompts
            prompts={PROMPTS}
            greeting={GREETING}
            onPick={(text) => void send(text)}
            disabled={thinking}
          />
        )}
        <div role="log" aria-label="Shopping assistant chat" className="apps-sdk-messages">
          {messages.map((message) => (
            <ChatMessage key={message.id} message={message} />
          ))}
        </div>
        {searchRequest && (
          <MerchantIframeContainer
            onCheckoutComplete={onCheckoutComplete}
            searchRequest={searchRequest}
          />
        )}
        <p role="status" className="apps-sdk-thinking">
          {thinking && "Assistant is typing…"}
        </p>
        {error && (
          <p role="alert" className="apps-sdk-error">
            {error}
          </p>
        )}
      </div>
      <div className="chat-composer">
        {messages.length > 0 && (
          <SuggestedPrompts
            prompts={PROMPTS}
            onPick={(text) => void send(text)}
            disabled={thinking}
            compact
          />
        )}
        <ChatComposer
          label="Message the shopping assistant"
          placeholder="Message the assistant"
          value={draft}
          onChange={setDraft}
          onSend={(text) => void send(text)}
          disabled={thinking}
        />
      </div>
    </>
  );
}
