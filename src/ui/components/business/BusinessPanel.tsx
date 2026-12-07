"use client";

import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import { useACPLog, type ACPEvent } from "@/hooks/useACPLog";
import { useCheckoutEvents } from "@/hooks/useCheckoutEvents";
import { nextTabIndex, POPPY_RESET_EVENT } from "@/lib/utils";
import type { CheckoutProtocol } from "@/types";
import styles from "./BusinessPanel.module.css";
import { formatTime, PAPTimeline, type MerchantStep } from "./PAPTimeline";

const MCP_SERVER_URL = process.env.NEXT_PUBLIC_MCP_SERVER_URL || "http://localhost:2091";
const INSPECTOR_TABS = ["acp", "ucp", "pap"] as const;
type InspectorProtocol = (typeof INSPECTOR_TABS)[number];

interface MerchantTrace {
  steps: MerchantStep[];
}

function usePAPTrace(visible: boolean) {
  const [steps, setSteps] = useState<MerchantStep[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    let controller: AbortController | undefined;
    let retry: ReturnType<typeof setTimeout> | undefined;

    async function refresh() {
      const request = new AbortController();
      controller = request;
      try {
        const response = await fetch("/api/poppy/trace", {
          cache: "no-store",
          signal: request.signal,
        });
        if (!response.ok) throw new Error("Merchant trace unavailable");
        const trace = (await response.json()) as MerchantTrace;
        if (!Array.isArray(trace.steps)) throw new Error("Invalid merchant trace");
        if (!request.signal.aborted) {
          setSteps(trace.steps);
          setFailed(false);
        }
      } catch {
        if (!request.signal.aborted) setFailed(true);
      } finally {
        if (!request.signal.aborted) retry = setTimeout(() => void refresh(), 1500);
      }
    }

    function stop() {
      controller?.abort();
      clearTimeout(retry);
    }

    function reset() {
      stop();
      setSteps([]);
      setFailed(false);
      if (visible) void refresh();
    }

    window.addEventListener(POPPY_RESET_EVENT, reset);
    if (visible) void refresh();
    return () => {
      window.removeEventListener(POPPY_RESET_EVENT, reset);
      stop();
    };
  }, [visible]);

  return { steps, failed };
}

function RequestRow({
  method,
  path,
  timestamp,
  result,
  duration,
  summary,
  failed,
}: {
  method: string;
  path: string;
  timestamp: Date | string;
  result: string;
  duration: number | undefined;
  summary?: string | undefined;
  failed: boolean;
}) {
  return (
    <li className={styles.request}>
      <div className={styles.requestHeader}>
        <span className={styles.method}>{method}</span>
        <span className={failed ? styles.failed : styles.result}>{result}</span>
      </div>
      <p className={styles.path}>{path}</p>
      {summary && <p className={styles.summary}>{summary}</p>}
      <div className={styles.requestMeta}>
        <span>{formatTime(timestamp)}</span>
        {duration != null && <span>{Math.round(duration)} ms</span>}
      </div>
    </li>
  );
}

function CheckoutRequest({ event }: { event: ACPEvent }) {
  const state =
    event.status === "pending" ? "Pending" : event.status === "error" ? "Failed" : "Done";
  return (
    <RequestRow
      method={event.method}
      path={event.endpoint}
      timestamp={event.timestamp}
      result={event.statusCode?.toString() ?? state}
      summary={event.responseSummary}
      duration={event.duration}
      failed={event.status === "error"}
    />
  );
}

interface BusinessPanelProps {
  protocol: CheckoutProtocol | null;
  defaultTab: InspectorProtocol;
}

export function BusinessPanel({ protocol, defaultTab }: BusinessPanelProps) {
  const { state, clear } = useACPLog();
  // A tab picked by hand holds only until the mode changes the default tab.
  const [selection, setSelection] = useState<{
    tab: InspectorProtocol;
    defaultTab: InspectorProtocol;
  } | null>(null);
  const tab = selection?.defaultTab === defaultTab ? selection.tab : defaultTab;
  const trace = usePAPTrace(tab === "pap");
  const checkoutEvents = state.events.filter((event) => event.protocol === tab);
  const count = tab === "pap" ? (trace.steps?.length ?? 0) : checkoutEvents.length;
  const empty = count === 0 && (tab !== "pap" || (trace.steps !== null && !trace.failed));

  useCheckoutEvents();

  // Keep the newest PAP step in view by scrolling this panel only, not the page.
  const content = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const panel = content.current;
    if (panel && tab === "pap") panel.scrollTop = panel.scrollHeight;
  }, [tab, trace.steps?.length]);

  function selectTabByKey(event: KeyboardEvent<HTMLButtonElement>) {
    const next = nextTabIndex(event.key, INSPECTOR_TABS.indexOf(tab), INSPECTOR_TABS.length);
    const nextTab = next === null ? undefined : INSPECTOR_TABS[next];
    if (!nextTab) return;
    event.preventDefault();
    setSelection({ tab: nextTab, defaultTab });
    event.currentTarget.parentElement
      ?.querySelector<HTMLButtonElement>(`#merchant-log-${nextTab}`)
      ?.focus();
  }

  function clearCheckoutRequests() {
    if (tab === "pap") return;
    clear(tab);
    if (tab === "acp") void fetch(`${MCP_SERVER_URL}/events`, { method: "DELETE" }).catch(() => {});
  }

  return (
    <section
      className="glass-panel flex h-full min-w-0 flex-1 flex-col overflow-hidden"
      aria-label="Merchant Panel"
    >
      <div className="glass-panel-header">
        <div className={styles.heading}>
          <div className={`glass-badge ${count ? "yellow" : "gray"}`}>
            <span className={`glass-dot ${count ? "live" : ""}`} />
            Merchant Server
          </div>
          {protocol && (
            <span className={styles.checkoutControl}>Checkout uses {protocol.toUpperCase()}</span>
          )}
        </div>
        <div className={styles.tabs} role="tablist" aria-label="Merchant protocol logs">
          {INSPECTOR_TABS.map((entry) => (
            <button
              key={entry}
              id={`merchant-log-${entry}`}
              role="tab"
              aria-selected={entry === tab}
              aria-controls="merchant-log-content"
              tabIndex={entry === tab ? 0 : -1}
              type="button"
              onClick={() => setSelection({ tab: entry, defaultTab })}
              onKeyDown={selectTabByKey}
            >
              {entry.toUpperCase()}
            </button>
          ))}
        </div>
      </div>

      <div
        ref={content}
        className={empty ? `${styles.content} flex flex-col` : styles.content}
        id="merchant-log-content"
        role="tabpanel"
        aria-labelledby={`merchant-log-${tab}`}
      >
        <div className={styles.listHeader}>
          <h3>{tab === "pap" ? "Personal Agent Protocol" : `${tab.toUpperCase()} requests`}</h3>
          <span>
            {count} {tab === "pap" ? "step" : "request"}
            {count !== 1 ? "s" : ""}
          </span>
          {tab !== "pap" && count > 0 && (
            <button type="button" className={styles.clear} onClick={clearCheckoutRequests}>
              Clear
            </button>
          )}
        </div>
        {tab === "pap" && trace.failed && (
          <p role="status" className={styles.empty}>
            Merchant activity temporarily unavailable.
          </p>
        )}
        {empty && (
          <div className="flex flex-1 flex-col items-center justify-center gap-2 text-center">
            <div className="mb-2! flex size-12 shrink-0 items-center justify-center rounded-[14px] border! border-[var(--glass-border)]! bg-[var(--block-bg)]">
              <svg
                aria-hidden="true"
                width="24"
                height="24"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
                strokeLinejoin="round"
                className="text-[var(--text-muted)]"
              >
                <path d="M20 7l-8-4-8 4m16 0l-8 4m8-4v10l-8 4m0-10L4 7m8 4v10M4 7v10l8 4" />
              </svg>
            </div>
            <h3 className="text-sm! font-[600]! text-[var(--text-secondary)]">No active session</h3>
            <p className="max-w-[240px] text-xs leading-[1.45] text-[var(--text-muted)]">
              {tab === "pap"
                ? "Send a message in Poppy to see what the merchant does for each request."
                : `Select a product from the Client Agent panel to start ${tab === "acp" ? "an ACP" : "a UCP"} checkout session.`}
            </p>
          </div>
        )}
        {tab === "pap" && trace.steps === null && !trace.failed && (
          <p className={styles.empty}>Loading merchant activity…</p>
        )}
        {tab === "pap" && count > 0 && trace.steps && <PAPTimeline steps={trace.steps} />}
        {tab !== "pap" && count > 0 && (
          <ol className={styles.list}>
            {checkoutEvents.reverse().map((event) => (
              <CheckoutRequest key={event.id} event={event} />
            ))}
          </ol>
        )}
      </div>
    </section>
  );
}
