import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { PAPTimeline, type MerchantStep } from "./PAPTimeline";

const step: MerchantStep = {
  id: "step-1",
  kind: "proposal",
  title: "Exchange request · Terms proposed, awaiting approval",
  detail: "Exchange the V-Neck Tee (size S) for size M.",
  status: "waiting",
  timestamp: "2026-12-01T10:00:00Z",
  duration_ms: 1200,
  requests: [],
  tools: [
    "find_orders: 2 orders",
    "check_exchange: V-Neck Tee: eligible",
    "propose: proposal attached",
  ],
};

describe("PAPTimeline", () => {
  it("lists the merchant agent's tool calls for a step", () => {
    render(<PAPTimeline steps={[step]} />);

    const tools = screen.getByRole("list", { name: "Agent tool calls" });
    expect(
      within(tools)
        .getAllByRole("listitem")
        .map((item) => item.textContent)
    ).toEqual(step.tools);
  });

  it("omits the tool list when the step had no tool calls", () => {
    render(<PAPTimeline steps={[{ ...step, tools: [] }]} />);

    expect(screen.queryByRole("list", { name: "Agent tool calls" })).toBeNull();
  });
});
