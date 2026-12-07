import { useEffect } from "react";
import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ACPLogProvider, useACPLog } from "@/hooks/useACPLog";
import { POPPY_RESET_EVENT } from "@/lib/utils";
import { BusinessPanel } from "./BusinessPanel";

vi.mock("@/hooks/useCheckoutEvents", () => ({ useCheckoutEvents: vi.fn() }));

function SeedCheckoutLogs() {
  const { logEvent, completeEvent } = useACPLog();

  useEffect(() => {
    completeEvent(
      logEvent("session_create", "POST", "/checkout_sessions"),
      "success",
      undefined,
      201
    );
    completeEvent(
      logEvent("session_create", "POST", "/a2a (message/send:create_checkout)", undefined, "ucp"),
      "success",
      undefined,
      200
    );
  }, [completeEvent, logEvent]);

  return null;
}

async function mockTrace() {
  return Response.json({
    steps: [
      {
        id: "discovery",
        kind: "discovery",
        title: "Poppy discovered Larkfield Supply Co.",
        detail: "Read poppy.json: PAP 1.0, Operations v3 approvals, UCP checkout.",
        status: "done",
        timestamp: "2026-11-23T10:50:39Z",
        duration_ms: 26.2,
        requests: [
          {
            id: "req-discovery",
            method: "GET",
            path: "/.well-known/poppy.json",
            status: 200,
            timestamp: "2026-11-23T10:50:39Z",
            duration_ms: 26.2,
          },
        ],
      },
      {
        id: "conversation",
        kind: "sign_in",
        title: "Exchange request · Sign-in required",
        detail: "Needs access to: Find your demo order.",
        status: "waiting",
        timestamp: "2026-11-23T10:50:40Z",
        duration_ms: 1230,
        requests: [
          {
            id: "req-message",
            method: "POST",
            path: "/poppy/conversations",
            status: 201,
            timestamp: "2026-11-23T10:50:40Z",
            duration_ms: 1227,
          },
          {
            id: "req-events",
            method: "GET",
            path: "/poppy/conversations/{id}/events",
            status: 503,
            timestamp: "2026-11-23T10:50:40Z",
            duration_ms: 3,
          },
        ],
      },
    ],
  });
}

afterEach(() => vi.unstubAllGlobals());

describe("BusinessPanel", () => {
  it("shows the merchant's PAP steps in order with their HTTP calls tucked away", async () => {
    const fetchTrace = vi.fn(mockTrace);
    vi.stubGlobal("fetch", fetchTrace);

    render(
      <ACPLogProvider>
        <BusinessPanel protocol="ucp" defaultTab="pap" />
      </ACPLogProvider>
    );

    const panel = screen.getByRole("region", { name: "Merchant Panel" });
    expect(within(panel).getByText("Checkout uses UCP")).toBeInTheDocument();
    expect(within(panel).getByRole("tab", { name: "PAP", selected: true })).toBeInTheDocument();
    expect(
      await within(panel).findByText("Exchange request · Sign-in required")
    ).toBeInTheDocument();
    expect(fetchTrace).toHaveBeenCalledWith(
      "/api/poppy/trace",
      expect.objectContaining({ cache: "no-store" })
    );
    expect(within(panel).getByText("2 steps")).toBeInTheDocument();

    const steps = within(
      within(panel).getByRole("list", { name: "Merchant protocol steps" })
    ).getAllByRole("listitem", { name: "" });
    const [discovery, signIn] = steps.filter((item) => item.dataset.status);
    expect(discovery).toHaveTextContent("Poppy discovered Larkfield Supply Co.");
    expect(discovery).toHaveTextContent("Done");
    expect(signIn).toHaveTextContent("Needs access to: Find your demo order.");
    expect(signIn).toHaveTextContent("Waiting on shopper");

    const calls = within(signIn!).getByText("2 HTTP calls · 1230 ms");
    expect(within(signIn!).getByText("/poppy/conversations/{id}/events")).not.toBeVisible();
    fireEvent.click(calls);
    expect(within(signIn!).getByText("/poppy/conversations/{id}/events")).toBeVisible();
    expect(within(signIn!).getByText("503")).toBeVisible();
  });

  it("filters checkout logs by tab independently of the checkout protocol", () => {
    render(
      <ACPLogProvider>
        <SeedCheckoutLogs />
        <BusinessPanel protocol={null} defaultTab="acp" />
      </ACPLogProvider>
    );

    expect(screen.getByText("/checkout_sessions")).toBeInTheDocument();
    expect(screen.queryByText(/\/a2a/)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "UCP" }));
    expect(screen.getByText("/a2a (message/send:create_checkout)")).toBeInTheDocument();
    expect(screen.queryByText("/checkout_sessions")).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "ACP" }));
    expect(screen.getByText("/checkout_sessions")).toBeInTheDocument();
  });

  it("returns to the mode's default tab when the mode changes", () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => Response.json({ steps: [] }))
    );
    const { rerender } = render(
      <ACPLogProvider>
        <BusinessPanel protocol={null} defaultTab="acp" />
      </ACPLogProvider>
    );

    fireEvent.click(screen.getByRole("tab", { name: "UCP" }));
    expect(screen.getByRole("tab", { name: "UCP", selected: true })).toBeInTheDocument();

    rerender(
      <ACPLogProvider>
        <BusinessPanel protocol="ucp" defaultTab="pap" />
      </ACPLogProvider>
    );
    expect(screen.getByRole("tab", { name: "PAP", selected: true })).toBeInTheDocument();
  });

  it("shows checkout guidance for the selected empty protocol log", () => {
    render(
      <ACPLogProvider>
        <BusinessPanel protocol="acp" defaultTab="acp" />
      </ACPLogProvider>
    );

    expect(screen.getByRole("heading", { name: "No active session" })).toBeInTheDocument();
    expect(
      screen.getByText(
        "Select a product from the Client Agent panel to start an ACP checkout session."
      )
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("tab", { name: "UCP" }));
    expect(screen.getByRole("heading", { name: "No active session" })).toBeInTheDocument();
    expect(
      screen.getByText(
        "Select a product from the Client Agent panel to start a UCP checkout session."
      )
    ).toBeInTheDocument();
  });

  it("refreshes on shopper reset and does not show the prior shopper's trace", async () => {
    const fetchTrace = vi.fn(mockTrace).mockImplementationOnce(mockTrace);
    fetchTrace.mockImplementation(() => Promise.resolve(Response.json({ steps: [] })));
    vi.stubGlobal("fetch", fetchTrace);

    render(
      <ACPLogProvider>
        <BusinessPanel protocol="ucp" defaultTab="pap" />
      </ACPLogProvider>
    );

    expect(await screen.findByText("Poppy discovered Larkfield Supply Co.")).toBeInTheDocument();

    act(() => window.dispatchEvent(new Event(POPPY_RESET_EVENT)));

    expect(screen.queryByText("Poppy discovered Larkfield Supply Co.")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "No active session" })).toBeInTheDocument();
    expect(
      await screen.findByText(
        "Send a message in Poppy to see what the merchant does for each request."
      )
    ).toBeInTheDocument();
    expect(fetchTrace).toHaveBeenCalledTimes(2);
  });
});
