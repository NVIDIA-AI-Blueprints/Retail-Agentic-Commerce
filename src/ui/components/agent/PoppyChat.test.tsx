import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { PoppyChat } from "./PoppyChat";

/** The chat is ready once its session has loaded and Reset chat is enabled. */
async function waitForSession() {
  await waitFor(() => expect(screen.getByRole("button", { name: "Reset chat" })).toBeEnabled());
}

const product = { id: "prod_1", name: "Classic Tee", price: 2400, member_price: 2160 };
const operation = {
  operation_id: "exchange-1",
  revision: "revision-1",
  summary: "Exchange the small V-Neck Tee for a medium at no charge. Send back the original.",
  expires_at: "2026-12-31T00:00:00Z",
  terms: {
    action: "exchange",
    order_id: "L1001-7F3A",
    item_name: "V-Neck Tee",
    quantity: 1,
    original_size: "S",
    replacement_size: "M",
    price_difference: { amount: 0, currency: "USD" },
  },
};
const merchantTurn = { products: [], needs_sign_in: false, signed_in: true };

function renderChat(onSelect = vi.fn(), onReset = vi.fn(), onSessionReady = vi.fn()) {
  render(<PoppyChat onSelect={onSelect} onReset={onReset} onSessionReady={onSessionReady} />);
  return onSelect;
}

afterEach(() => vi.unstubAllGlobals());

describe("Poppy shopper", () => {
  it("shows the merchant challenge and lets the shopper continue at the guest price", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          signed_in: false,
          merchant_name: "Larkfield Supply Co.",
        })
      )
      .mockResolvedValueOnce(
        Response.json({
          ack: "I'll ask Larkfield Supply Co. about member pricing.",
          reply: "I found a Classic Tee.",
          merchant_reply: "The Classic Tee matches. Sign in to see member pricing.",
          products: [product],
          needs_sign_in: true,
          signed_in: false,
          sign_in_scope: "dev.ucp.shopping.checkout:manage",
          sign_in_purpose: "Check out with demo member pricing.",
        })
      );
    vi.stubGlobal("fetch", fetchMock);
    const onSelect = renderChat();

    await waitForSession();
    fireEvent.change(screen.getByRole("textbox", { name: "Message" }), {
      target: { value: "Check my member price" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(
      await screen.findByRole("heading", { name: "Sign in to Larkfield Supply Co." })
    ).toBeVisible();
    // Poppy's own words reach the user; the retailer's text stays in the PAP trace.
    expect(screen.getByText("I'll ask Larkfield Supply Co. about member pricing.")).toBeVisible();
    expect(screen.getByText("I found a Classic Tee.")).toBeVisible();
    expect(screen.queryByText(/Sign in to see member pricing/)).toBeNull();
    expect(screen.getByText("Check out with demo member pricing.")).toBeVisible();
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/poppy/turn",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ message: "Check my member price" }),
      })
    );

    fireEvent.click(screen.getByRole("button", { name: "Continue as guest" }));
    expect(screen.queryByRole("heading", { name: "Sign in to Larkfield Supply Co." })).toBeNull();
    expect(screen.getByRole("status")).toHaveTextContent("You’re shopping as a guest.");
    fireEvent.click(screen.getByRole("button", { name: "Select Classic Tee - $24.00" }));
    const selected = onSelect.mock.calls[0]?.[0];
    expect(selected).toMatchObject({ id: "prod_1", basePrice: 2400 });
    expect(selected).not.toHaveProperty("memberPrice");
  });

  it("sends a suggested prompt and signs in inline without losing the chat", async () => {
    const prompt =
      "Find a lightweight tee under $35 at Larkfield Supply Co. and check my member price";
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          signed_in: false,
          retailers: [{ name: "Larkfield Supply Co.", domain: "shop.example" }],
        })
      )
      .mockResolvedValueOnce(
        Response.json({
          reply: "These products are available.",
          products: [product],
          needs_sign_in: true,
          signed_in: false,
          merchant_name: "Larkfield Supply Co.",
        })
      )
      .mockResolvedValueOnce(
        Response.json({
          signed_in: true,
          merchant_name: "Larkfield Supply Co.",
          products: [product],
        })
      );
    vi.stubGlobal("fetch", fetchMock);
    renderChat();

    await waitForSession();
    fireEvent.click(screen.getByRole("button", { name: prompt }));
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/poppy/turn",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ message: prompt }),
      })
    );
    const consent = await screen.findByRole("button", { name: "Sign in with demo account" });
    expect(screen.getByRole("heading", { name: "Sign in to Larkfield Supply Co." })).toBeVisible();
    expect(screen.getByText("Demo account · No credentials needed")).toBeVisible();
    // Once the chat starts, the suggestions leave the room to the conversation.
    expect(screen.queryByRole("button", { name: prompt })).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    fireEvent.click(consent);

    expect(await screen.findByText("Account connected")).toBeVisible();
    expect(screen.getByRole("article", { name: "user message" })).toHaveTextContent(prompt);
    expect(
      screen.getByRole("button", { name: "Select Classic Tee - $21.60 member price" })
    ).toBeVisible();
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/poppy/consent",
      expect.objectContaining({
        method: "POST",
      })
    );
  });

  it("asks for order consent while signed in and resumes the pending exchange in the chat", async () => {
    const prompt = "Exchange my Larkfield Supply Co. V-Neck Tee for a medium";
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          signed_in: true,
          merchant_name: "Larkfield Supply Co.",
          retailers: [{ name: "Larkfield Supply Co.", domain: "localhost:8000" }],
        })
      )
      .mockResolvedValueOnce(
        Response.json({
          ...merchantTurn,
          reply: "Larkfield Supply Co. needs you to sign in so they can find your order.",
          needs_sign_in: true,
          sign_in_scope: "poppy:orders:manage",
          sign_in_purpose: "Find your demo order and request returns or exchanges.",
        })
      )
      .mockResolvedValueOnce(
        Response.json({
          signed_in: true,
          merchant_name: "Larkfield Supply Co.",
          operation,
          operation_reply: "Review the exact exchange terms.",
        })
      );
    vi.stubGlobal("fetch", fetchMock);
    renderChat();

    await screen.findByText("Account connected");
    fireEvent.click(screen.getByRole("button", { name: prompt }));
    expect(
      await screen.findByRole("heading", { name: "Sign in to Larkfield Supply Co." })
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Approve exchange" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Sign in with demo account" }));
    expect(await screen.findByRole("button", { name: "Approve exchange" })).toBeVisible();
    expect(screen.getByText("Review the exact exchange terms.")).toBeVisible();
    expect(screen.getByRole("article", { name: "user message" })).toHaveTextContent(prompt);
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/poppy/consent",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ scope: "poppy:orders:manage" }),
      })
    );
  });

  it("starts a fresh guest session and shows clickable prompts again after reset", async () => {
    const prompt = "Return the Classic Tee from my Larkfield Supply Co. order";
    const onReset = vi.fn();
    const onSessionReady = vi.fn();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          signed_in: true,
          merchant_name: "Larkfield Supply Co.",
          operation,
          operation_reply: "These are the exchange terms.",
        })
      )
      .mockResolvedValueOnce(
        Response.json({
          signed_in: false,
          retailers: [{ name: "Larkfield Supply Co.", domain: "localhost:8000" }],
        })
      )
      .mockResolvedValueOnce(
        Response.json({
          signed_in: false,
          needs_sign_in: true,
          sign_in_scope: "poppy:orders:manage",
          products: [],
          reply: "Connect your account for this return.",
        })
      );
    vi.stubGlobal("fetch", fetchMock);
    renderChat(vi.fn(), onReset, onSessionReady);

    await screen.findByRole("button", { name: "Approve exchange" });
    expect(onSessionReady).toHaveBeenCalledOnce();
    fireEvent.change(screen.getByRole("textbox", { name: "Message" }), {
      target: { value: "Unsent draft" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Reset chat" }));
    await waitFor(() => expect(screen.queryByText("Account connected")).toBeNull());
    expect(fetchMock).toHaveBeenLastCalledWith("/api/poppy/reset", { method: "POST" });
    expect(onSessionReady).toHaveBeenCalledTimes(2);
    expect(onReset).toHaveBeenCalledOnce();
    expect(screen.queryByText("These are the exchange terms.")).toBeNull();
    expect(screen.queryByRole("button", { name: "Approve exchange" })).toBeNull();
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("");
    fireEvent.click(screen.getByRole("button", { name: prompt }));
    expect(await screen.findByText("Connect your account for this return.")).toBeVisible();
  });

  it("waits for an explicit click on the exact revision and asks again for revised terms", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          signed_in: true,
          merchant_name: "Larkfield Supply Co.",
          operation,
          operation_reply: "Here are the exchange terms.",
        })
      )
      .mockResolvedValueOnce(
        Response.json({
          ...merchantTurn,
          reply: "Here is a new offer.",
          operation: {
            ...operation,
            revision: "revision-2",
            summary: "Exchange the small V-Neck Tee for a large at no charge.",
            terms: { ...operation.terms, replacement_size: "L" },
          },
        })
      )
      .mockResolvedValueOnce(
        Response.json({
          ...merchantTurn,
          reply: "Your exchange was requested.",
          operation: null,
          order_change: { status: "exchange_requested" },
        })
      );
    vi.stubGlobal("fetch", fetchMock);
    renderChat();

    expect(
      await screen.findByRole("region", { name: "Larkfield Supply Co. exchange proposal" })
    ).toBeVisible();
    expect(screen.getByText(operation.summary)).toBeVisible();
    expect(screen.getByText("L1001-7F3A")).toBeVisible();
    expect(screen.getByText("1 × V-Neck Tee (S)")).toBeVisible();
    expect(screen.getByText("$0.00")).toBeVisible();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole("button", { name: "Approve exchange" }));
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/poppy/approval",
      expect.objectContaining({
        method: "POST",
        body: JSON.stringify({ operation_id: "exchange-1", revision: "revision-1" }),
      })
    );
    expect(
      await screen.findByText("Exchange the small V-Neck Tee for a large at no charge.")
    ).toBeVisible();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    fireEvent.click(screen.getByRole("button", { name: "Approve exchange" }));
    expect(fetchMock).toHaveBeenLastCalledWith(
      "/api/poppy/approval",
      expect.objectContaining({
        body: JSON.stringify({ operation_id: "exchange-1", revision: "revision-2" }),
      })
    );
    expect(await screen.findByText("Your exchange was requested.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Approve exchange" })).toBeNull();
  });

  it("retries the same approval after a failed response", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(Response.json({ signed_in: true, operation }))
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(
        Response.json({ ...merchantTurn, reply: "Your exchange was requested.", operation: null })
      );
    vi.stubGlobal("fetch", fetchMock);
    renderChat();

    fireEvent.click(await screen.findByRole("button", { name: "Approve exchange" }));
    fireEvent.click(await screen.findByRole("button", { name: "Retry approval" }));
    expect(await screen.findByText("Your exchange was requested.")).toBeVisible();
    expect(fetchMock.mock.calls[2]?.[1].body).toBe(fetchMock.mock.calls[1]?.[1].body);
  });

  it("shows a resent message once after a failed turn", async () => {
    const prompt = "Exchange my Larkfield Supply Co. V-Neck Tee for a medium";
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          signed_in: false,
          retailers: [{ name: "Larkfield Supply Co.", domain: "localhost:8000" }],
        })
      )
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(
        Response.json({
          ...merchantTurn,
          signed_in: false,
          reply: "Larkfield Supply Co. needs you to sign in so they can find your order.",
        })
      );
    vi.stubGlobal("fetch", fetchMock);
    renderChat();

    fireEvent.click(await screen.findByRole("button", { name: prompt }));
    expect(await screen.findByRole("alert")).toHaveTextContent("couldn’t respond");
    expect(screen.queryAllByRole("article", { name: "user message" })).toHaveLength(0);
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue(prompt);

    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    expect(
      await screen.findByText(
        "Larkfield Supply Co. needs you to sign in so they can find your order."
      )
    ).toBeVisible();
    const sent = screen.getAllByRole("article", { name: "user message" });
    expect(sent).toHaveLength(1);
    expect(sent[0]).toHaveTextContent(prompt);
  });

  it("shows the return refund and dismisses it without sending approval", async () => {
    const summary = "Return the Classic Tee for $25.00 after Larkfield Supply Co. receives it.";
    const fetchMock = vi.fn().mockResolvedValue(
      Response.json({
        signed_in: true,
        merchant_name: "Larkfield Supply Co.",
        operation: {
          ...operation,
          summary,
          terms: {
            action: "return",
            order_id: "L1001-7F3A",
            item_name: "Classic Tee",
            quantity: 1,
            refund: { amount: 2500, currency: "USD" },
          },
        },
      })
    );
    vi.stubGlobal("fetch", fetchMock);
    renderChat();

    expect(await screen.findByRole("button", { name: "Approve return" })).toBeVisible();
    expect(screen.getByText(summary)).toBeVisible();
    expect(screen.getByText("$25.00")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(screen.getByRole("status")).toHaveTextContent("Approval dismissed.");
    expect(screen.queryByRole("button", { name: "Approve return" })).toBeNull();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
  it("asks which store without naming a retailer when the user didn't", async () => {
    const request = "Exchange my V-Neck Tee for medium";
    const question = "Which store did you buy your V-Neck Tee from?";
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({
          signed_in: false,
          retailers: [{ name: "Larkfield Supply Co.", domain: "localhost:8000" }],
        })
      )
      .mockResolvedValueOnce(
        Response.json({ ...merchantTurn, signed_in: false, reply: question, ack: null })
      );
    vi.stubGlobal("fetch", fetchMock);
    renderChat();

    await waitForSession();
    // Every sample request names a store Poppy can reach.
    for (const prompt of [
      "Find a lightweight tee under $35 at Larkfield Supply Co. and check my member price",
      "Return the Classic Tee from my Larkfield Supply Co. order",
      "Exchange my Larkfield Supply Co. V-Neck Tee for a medium",
    ]) {
      expect(screen.getByRole("button", { name: prompt })).toBeVisible();
    }
    fireEvent.change(screen.getByRole("textbox", { name: "Message" }), {
      target: { value: request },
    });
    fireEvent.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByText(question)).toBeVisible();
    expect(screen.getAllByRole("article", { name: "agent message" })).toHaveLength(1);
    expect(screen.queryByRole("button", { name: "Sign in with demo account" })).toBeNull();
  });
});
