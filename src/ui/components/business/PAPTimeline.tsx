"use client";

import styles from "./BusinessPanel.module.css";

interface MerchantCall {
  id: string;
  method: string;
  path: string;
  status: number;
  timestamp: string;
  duration_ms: number;
}

type StepStatus = "done" | "waiting" | "declined" | "failed";

export interface MerchantStep {
  id: string;
  kind: "discovery" | "conversation" | "sign_in" | "proposal" | "order_change" | "checkout";
  title: string;
  detail?: string | null;
  status: StepStatus;
  timestamp: string;
  duration_ms: number;
  requests: MerchantCall[];
  /** The merchant agent's tool calls behind this step, such as "find_orders: 2 orders". */
  tools?: string[];
}

const KIND_LABELS: Record<MerchantStep["kind"], string> = {
  discovery: "Discovery",
  conversation: "Conversation",
  sign_in: "Account",
  proposal: "Proposal",
  order_change: "Order change",
  checkout: "Checkout",
};

const STATUS_LABELS: Record<StepStatus, string> = {
  done: "Done",
  waiting: "Waiting on shopper",
  declined: "Declined",
  failed: "Failed",
};

export function formatTime(date: Date | string): string {
  return new Date(date).toLocaleTimeString("en-US", {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function StepRequests({ requests, duration }: { requests: MerchantCall[]; duration: number }) {
  if (requests.length === 0) return null;
  return (
    <details className={styles.stepRequests}>
      <summary>
        {requests.length} HTTP call{requests.length !== 1 ? "s" : ""} · {Math.round(duration)} ms
      </summary>
      <ul>
        {requests.map((call) => (
          <li key={call.id}>
            <span className={styles.method}>{call.method}</span>
            <span className={styles.path}>{call.path}</span>
            <span className={call.status >= 400 || call.status <= 0 ? styles.failed : undefined}>
              {call.status > 0 ? call.status : "Failed"}
            </span>
            <span>{Math.round(call.duration_ms)} ms</span>
          </li>
        ))}
      </ul>
    </details>
  );
}

/**
 * What the merchant did for the shopper's agent, in order, with the raw HTTP
 * calls behind each step tucked away for anyone who wants the wire detail.
 */
export function PAPTimeline({ steps }: { steps: MerchantStep[] }) {
  return (
    <ol className={styles.timeline} aria-label="Merchant protocol steps">
      {steps.map((step) => (
        <li key={step.id} className={styles.step} data-status={step.status}>
          <span className={styles.stepMarker} aria-hidden="true" />
          <div className={styles.stepBody}>
            <div className={styles.stepHeader}>
              <span className={styles.stepKind}>{KIND_LABELS[step.kind] ?? step.kind}</span>
              <span className={styles.stepStatus}>{STATUS_LABELS[step.status]}</span>
            </div>
            <p className={styles.stepTitle}>{step.title}</p>
            {step.detail && <p className={styles.stepDetail}>{step.detail}</p>}
            {step.tools && step.tools.length > 0 && (
              <ol className={styles.stepTools} aria-label="Agent tool calls">
                {step.tools.map((tool, position) => (
                  <li key={position}>{tool}</li>
                ))}
              </ol>
            )}
            <div className={styles.stepMeta}>
              <time dateTime={step.timestamp}>{formatTime(step.timestamp)}</time>
              <StepRequests requests={step.requests} duration={step.duration_ms} />
            </div>
          </div>
        </li>
      ))}
    </ol>
  );
}
