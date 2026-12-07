"use client";

import { useEffect, useRef, useState } from "react";
import { useAgentActivityLog } from "@/hooks/useAgentActivityLog";
import { POPPY_RESET_EVENT } from "@/lib/utils";
import { AgentActivityItem } from "./AgentActivityItem";

interface PoppyExchange {
  id: string;
  request: string;
  reply: string | null;
  status: "working" | "composing" | "replied" | "failed";
}

function usePoppyActivity(enabled: boolean) {
  const [exchanges, setExchanges] = useState<PoppyExchange[] | null>(null);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    let current: EventSource | undefined;

    function connect() {
      const source = new EventSource("/api/poppy/activity");
      current = source;
      source.onmessage = (event: MessageEvent<string>) => {
        if (current !== source) return;
        try {
          const activity = JSON.parse(event.data) as { exchanges: PoppyExchange[] };
          if (!Array.isArray(activity.exchanges)) throw new Error("Invalid merchant activity");
          setExchanges(activity.exchanges);
          setUnavailable(false);
        } catch {
          setUnavailable(true);
        }
      };
      source.onerror = () => {
        if (current === source) setUnavailable(true);
      };
    }

    function disconnect() {
      current?.close();
      current = undefined;
    }

    function reset() {
      disconnect();
      setExchanges([]);
      setUnavailable(false);
      if (enabled) connect();
    }

    window.addEventListener(POPPY_RESET_EVENT, reset);
    if (enabled) connect();
    return () => {
      window.removeEventListener(POPPY_RESET_EVENT, reset);
      disconnect();
    };
  }, [enabled]);

  return { exchanges, unavailable };
}

function PoppyActivity({ exchanges, unavailable }: ReturnType<typeof usePoppyActivity>) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const latest = exchanges?.at(-1);

  useEffect(() => {
    const scroll = scrollRef.current;
    if (scroll) scroll.scrollTop = scroll.scrollHeight;
  }, [latest?.id, latest?.status]);

  if (!unavailable && exchanges?.length === 0) {
    return (
      <EmptyState description="Send a message in Poppy to see what the merchant receives and how its agent replies." />
    );
  }

  return (
    <div className="glass-content flex min-h-0 flex-1 flex-col gap-3 overflow-hidden!">
      <h2 className="font-semibold text-[var(--text-primary)]">Merchant conversation</h2>
      {unavailable && (
        <p role="status" className="text-sm text-[var(--text-secondary)]">
          Merchant activity is temporarily unavailable.
        </p>
      )}
      {!unavailable && exchanges === null && (
        <p className="text-sm text-[var(--text-secondary)]">Loading merchant activity…</p>
      )}
      <div
        ref={scrollRef}
        role="log"
        aria-label="Merchant conversation"
        tabIndex={exchanges?.length ? 0 : undefined}
        className="overflow-y-auto"
      >
        <ol className="flex flex-col gap-4">
          {exchanges?.map(({ id, request, reply, status }) => (
            <li key={id} className="flex flex-col gap-2 text-sm">
              <div className="mr-3! rounded-xl border! border-[var(--glass-border)]! bg-[var(--block-bg)] p-3!">
                <p className="mb-1! text-xs font-semibold text-[var(--text-secondary)]">
                  Poppy → Merchant agent
                </p>
                <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{request}</p>
              </div>
              {reply && (
                <div className="ml-3! rounded-xl border! border-[var(--accent-green-border)]! bg-[var(--accent-green-bg)] p-3!">
                  <p className="mb-1! text-xs font-semibold text-[var(--text-primary)]">
                    Merchant agent → Poppy
                  </p>
                  <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{reply}</p>
                </div>
              )}
              {(status === "working" || status === "composing") && (
                <p className="ml-3! text-xs text-[var(--text-secondary)]">
                  {status === "working"
                    ? "Merchant agent reviewing request…"
                    : "Merchant agent composing…"}
                </p>
              )}
              {status === "failed" && (
                <p className="ml-3! text-xs text-[var(--text-secondary)]">
                  The merchant agent could not send a reply.
                </p>
              )}
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}

/**
 * Empty state - shows agent waiting state
 */
function EmptyState({
  description = "When you start a checkout, the AI agent will evaluate the context and make real-time decisions here.",
}: {
  description?: string;
}) {
  return (
    <div
      className="glass-content"
      style={{
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        flex: 1,
        padding: "48px 24px",
        textAlign: "center",
      }}
    >
      {/* Icon */}
      <div
        style={{
          width: "48px",
          height: "48px",
          borderRadius: "14px",
          background: "var(--block-bg)",
          border: "1px solid var(--glass-border)",
          display: "flex",
          alignItems: "center",
          justifyContent: "center",
          marginBottom: "16px",
        }}
      >
        <svg
          width="24"
          height="24"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeLinejoin="round"
          style={{ color: "var(--text-muted)" }}
        >
          <path d="M9.663 17h4.673M12 3v1m6.364 1.636l-.707.707M21 12h-1M4 12H3m3.343-5.657l-.707-.707m2.828 9.9a5 5 0 117.072 0l-.548.547A3.374 3.374 0 0014 18.469V19a2 2 0 11-4 0v-.531c0-.895-.356-1.754-.988-2.386l-.548-.547z" />
        </svg>
      </div>
      <h3
        style={{
          margin: "0 0 8px",
          fontSize: "14px",
          fontWeight: "600",
          color: "var(--text-secondary)",
        }}
      >
        Waiting to observe
      </h3>
      <p
        style={{
          margin: 0,
          fontSize: "12px",
          color: "var(--text-muted)",
          lineHeight: "1.45",
          maxWidth: "260px",
        }}
      >
        {description}
      </p>
    </div>
  );
}

/**
 * Get agent state label
 */
function getAgentState(events: ReturnType<typeof useAgentActivityLog>["state"]["events"]): {
  label: string;
  pillClass: string;
} {
  if (events.length === 0) return { label: "Idle", pillClass: "glass-pill green" };
  const lastEvent = events[events.length - 1];
  if (!lastEvent) return { label: "Idle", pillClass: "glass-pill green" };
  if (lastEvent.status === "pending") return { label: "Reasoning", pillClass: "glass-pill green" };
  if (lastEvent.status === "error") return { label: "Error", pillClass: "glass-pill" };
  return { label: "Complete", pillClass: "glass-pill green" };
}

/**
 * Active session view with agent activity decisions
 */
function ActiveAgentActivity({ fill = false }: { fill?: boolean }) {
  const { state } = useAgentActivityLog();
  const scrollRef = useRef<HTMLDivElement>(null);
  const agentState = getAgentState(state.events);

  // Auto-scroll to top when new events arrive (newest first)
  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = 0;
    }
  }, [state.events.length]);

  return (
    <div className={fill ? "glass-content flex min-h-0 flex-1 flex-col" : "glass-content"}>
      {/* Title Section */}
      <div
        style={{
          display: "flex",
          alignItems: "flex-start",
          justifyContent: "space-between",
          gap: "12px",
          marginBottom: "12px",
        }}
      >
        <div>
          <h2
            style={{
              margin: 0,
              fontSize: "16px",
              letterSpacing: "0.2px",
              color: "var(--text-primary)",
            }}
          >
            Autonomous Decisions
          </h2>
        </div>
        <div className={agentState.pillClass}>{agentState.label}</div>
      </div>

      {/* Decision cards - newest first */}
      <div
        ref={scrollRef}
        role="log"
        aria-label="Autonomous decisions"
        style={
          fill
            ? { flex: 1, minHeight: 0, overflowY: "auto" }
            : { maxHeight: "calc(100vh - 200px)", overflowY: "auto" }
        }
      >
        {[...state.events].reverse().map((event, index, arr) => (
          <AgentActivityItem key={event.id} event={event} isLast={index === arr.length - 1} />
        ))}
      </div>
    </div>
  );
}

/**
 * Agent Activity Panel - displays merchant conversations or checkout decisions.
 */
export function AgentActivityPanel({
  showPoppy = false,
  poppyReady = false,
}: {
  showPoppy?: boolean;
  poppyReady?: boolean;
}) {
  const { state } = useAgentActivityLog();
  const poppy = usePoppyActivity(showPoppy && poppyReady);
  const hasEvents = state.events.length > 0 || (showPoppy && Boolean(poppy.exchanges?.length));

  return (
    <section
      className="glass-panel flex h-full min-w-0 flex-1 flex-col overflow-hidden"
      aria-label="Agent Activity Panel"
    >
      {/* Glass Panel Header */}
      <div className="glass-panel-header">
        <div className={`glass-badge ${hasEvents ? "green" : "gray"}`}>
          <span className={`glass-dot ${hasEvents ? "live" : ""}`}></span>
          Agent Activity
        </div>
      </div>

      {showPoppy ? (
        <div className="flex min-h-0 flex-1 flex-col">
          <PoppyActivity {...poppy} />
          {/* Checkout from a Poppy product card runs the same merchant agents. */}
          {state.events.length > 0 && <ActiveAgentActivity fill />}
        </div>
      ) : hasEvents ? (
        <ActiveAgentActivity />
      ) : (
        <EmptyState />
      )}
    </section>
  );
}
