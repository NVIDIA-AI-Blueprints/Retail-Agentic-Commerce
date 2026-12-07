import { afterEach, describe, it, expect, vi } from "vitest";
import { act, render, screen, within } from "@testing-library/react";
import { AgentActivityPanel } from "./AgentActivityPanel";
import { AgentActivityLogProvider, useAgentActivityLog } from "@/hooks/useAgentActivityLog";
import { POPPY_RESET_EVENT } from "@/lib/utils";

/** Logs the promotion agent's decision the way a Poppy product checkout does. */
function PromotionDecision() {
  const { addAgentEvent } = useAgentActivityLog();
  return (
    <button
      type="button"
      onClick={() =>
        addAgentEvent(
          "promotion",
          {
            productId: "prod_1",
            productName: "Classic Tee",
            stockCount: 120,
            basePrice: 2500,
            competitorPrice: null,
            inventoryPressure: "high",
            competitionPosition: "unknown",
            seasonalUrgency: "off_season",
            productLifecycle: "mature",
            demandVelocity: "flat",
          },
          {
            action: "DISCOUNT_10_PCT",
            discountAmount: 250,
            reasonCodes: ["HIGH_INVENTORY"],
            reasoning: "Inventory is high, so a 10% discount helps it move.",
          },
          "success"
        )
      }
    >
      Start checkout
    </button>
  );
}

// Wrapper component to provide required context
function renderWithProviders(ui: React.ReactElement) {
  return render(ui, { wrapper: AgentActivityLogProvider });
}

const workingExchange = {
  id: "exchange-1",
  request: "Find a lightweight black tee under $35.",
  reply: null,
  status: "working",
};
const repliedExchange = {
  ...workingExchange,
  reply: "I found two black tees that fit your budget.",
  status: "replied",
};

class MockEventSource {
  static instances: MockEventSource[] = [];

  static instance(index = 0) {
    const source = MockEventSource.instances[index];
    if (!source) throw new Error(`Activity stream ${index} was not opened`);
    return source;
  }

  onmessage: ((event: MessageEvent<string>) => void) | null = null;
  onerror: (() => void) | null = null;
  close = vi.fn();

  constructor(readonly url: string) {
    MockEventSource.instances.push(this);
  }

  publish(exchanges: (typeof workingExchange | typeof repliedExchange)[]) {
    this.onmessage?.(new MessageEvent("message", { data: JSON.stringify({ exchanges }) }));
  }
}

afterEach(() => {
  MockEventSource.instances = [];
  vi.unstubAllGlobals();
});

describe("AgentActivityPanel", () => {
  it("renders the Agent Activity badge", () => {
    renderWithProviders(<AgentActivityPanel />);
    expect(screen.getByText("Agent Activity")).toBeInTheDocument();
  });

  it("renders with section aria-label", () => {
    renderWithProviders(<AgentActivityPanel />);
    expect(screen.getByRole("region", { name: "Agent Activity Panel" })).toBeInTheDocument();
  });

  it("renders empty state with waiting message", () => {
    renderWithProviders(<AgentActivityPanel />);
    expect(screen.getByText("Waiting to observe")).toBeInTheDocument();
    expect(
      screen.getByText(
        "When you start a checkout, the AI agent will evaluate the context and make real-time decisions here."
      )
    ).toBeInTheDocument();
  });

  it("shows the merchant receiving, composing, and replying as events arrive", () => {
    vi.stubGlobal("EventSource", MockEventSource);
    const { rerender } = renderWithProviders(<AgentActivityPanel showPoppy />);
    expect(MockEventSource.instances).toHaveLength(0);

    rerender(<AgentActivityPanel showPoppy poppyReady />);
    const source = MockEventSource.instance();
    expect(source.url).toBe("/api/poppy/activity");
    act(() => source.publish([]));
    expect(screen.getByRole("heading", { name: "Waiting to observe" })).toBeInTheDocument();
    expect(screen.getByText(/send a message in Poppy/i)).toBeInTheDocument();

    act(() => source.publish([workingExchange]));
    expect(screen.queryByRole("heading", { name: "Waiting to observe" })).toBeNull();

    const log = within(screen.getByRole("log", { name: "Merchant conversation" }));
    expect(log.getByText("Poppy → Merchant agent")).toBeInTheDocument();
    expect(log.getByText(workingExchange.request)).toBeInTheDocument();
    expect(log.getByText("Merchant agent reviewing request…")).toBeInTheDocument();
    expect(log.queryByText("Merchant agent → Poppy")).toBeNull();

    act(() => source.publish([{ ...workingExchange, status: "composing" }]));
    expect(log.queryByText("Merchant agent reviewing request…")).toBeNull();
    expect(log.getByText("Merchant agent composing…")).toBeInTheDocument();
    expect(log.queryByText("Merchant agent → Poppy")).toBeNull();

    act(() => source.publish([repliedExchange]));
    expect(log.getByText("Merchant agent → Poppy")).toBeInTheDocument();
    expect(log.getByText(repliedExchange.reply)).toBeInTheDocument();
    expect(log.queryByText("Merchant agent composing…")).toBeNull();
  });

  it("clears merchant messages on reset and ignores late events from the old session", () => {
    vi.stubGlobal("EventSource", MockEventSource);
    renderWithProviders(<AgentActivityPanel showPoppy poppyReady />);
    const previous = MockEventSource.instance();
    act(() => previous.publish([repliedExchange]));
    expect(screen.getByText(workingExchange.request)).toBeInTheDocument();

    act(() => {
      window.dispatchEvent(new Event(POPPY_RESET_EVENT));
      previous.publish([repliedExchange]);
      previous.onerror?.();
    });

    expect(previous.close).toHaveBeenCalledOnce();
    expect(MockEventSource.instances).toHaveLength(2);
    expect(screen.queryByText(workingExchange.request)).toBeNull();
    expect(screen.getByRole("heading", { name: "Waiting to observe" })).toBeInTheDocument();
    expect(screen.queryByRole("status")).toBeNull();

    const current = MockEventSource.instance(1);
    const newRequest = "Return one of the black tees.";
    act(() => current.publish([{ ...workingExchange, id: "exchange-2", request: newRequest }]));
    expect(screen.getByText(newRequest)).toBeInTheDocument();
  });

  it("keeps the transcript during a disconnect and closes the stream when hidden", () => {
    vi.stubGlobal("EventSource", MockEventSource);
    const { rerender } = renderWithProviders(<AgentActivityPanel showPoppy poppyReady />);
    const source = MockEventSource.instance();
    act(() => source.publish([workingExchange]));
    act(() => source.onerror?.());
    expect(screen.getByRole("status")).toHaveTextContent("temporarily unavailable");
    expect(screen.getByText(workingExchange.request)).toBeInTheDocument();

    act(() => source.publish([repliedExchange]));
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.getByText(repliedExchange.reply)).toBeInTheDocument();
    expect(source.close).not.toHaveBeenCalled();

    rerender(<AgentActivityPanel poppyReady />);
    expect(source.close).toHaveBeenCalledOnce();
    expect(screen.getByText("Waiting to observe")).toBeInTheDocument();

    rerender(<AgentActivityPanel showPoppy poppyReady />);
    expect(MockEventSource.instances).toHaveLength(2);
  });
  it("shows the promotion agent's checkout decision alongside the Poppy conversation", () => {
    vi.stubGlobal("EventSource", MockEventSource);
    renderWithProviders(
      <>
        <PromotionDecision />
        <AgentActivityPanel showPoppy poppyReady />
      </>
    );
    act(() => MockEventSource.instance().publish([repliedExchange]));
    expect(screen.queryByRole("log", { name: "Autonomous decisions" })).toBeNull();

    act(() => screen.getByRole("button", { name: "Start checkout" }).click());

    expect(screen.getByRole("log", { name: "Merchant conversation" })).toBeInTheDocument();
    const decisions = within(screen.getByRole("log", { name: "Autonomous decisions" }));
    expect(
      decisions.getByText("Inventory is high, so a 10% discount helps it move.")
    ).toBeInTheDocument();
  });
});
