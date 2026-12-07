import { fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AppsSdkChat } from "./AppsSdkChat";

vi.mock("./MerchantIframeContainer", () => ({
  MerchantIframeContainer: ({ searchRequest }: { searchRequest: { query: string } }) => (
    <div data-testid="merchant-widget">Results for {searchRequest.query}</div>
  ),
}));

afterEach(() => vi.unstubAllGlobals());

function type(text: string) {
  fireEvent.change(screen.getByRole("textbox", { name: "Message" }), {
    target: { value: text },
  });
}

function send(text: string) {
  type(text);
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
}

describe("AppsSdkChat", () => {
  it("chats without searching, then searches only for a shopping request", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        Response.json({ reply: "Hi! I can find apparel at Larkfield Supply Co.", search: null })
      )
      .mockResolvedValueOnce(
        Response.json({ reply: "Here's what Larkfield Supply Co. has.", search: "jackets" })
      );
    vi.stubGlobal("fetch", fetchMock);
    render(<AppsSdkChat onCheckoutComplete={vi.fn()} />);

    expect(screen.getByRole("form", { name: "Message the shopping assistant" })).toBeVisible();
    send("hi");
    expect(await screen.findByText("Hi! I can find apparel at Larkfield Supply Co.")).toBeVisible();
    expect(screen.queryByTestId("merchant-widget")).toBeNull();

    // Picking a suggestion keeps what the user was typing.
    type("Unsent idea");
    fireEvent.click(screen.getByRole("button", { name: "I'm looking for jackets" }));
    expect(await screen.findByText("Results for jackets")).toBeVisible();
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("Unsent idea");
    const second = JSON.parse(fetchMock.mock.calls[1]![1].body as string);
    expect(second).toEqual({
      message: "I'm looking for jackets",
      history: [
        { role: "user", text: "hi" },
        { role: "assistant", text: "Hi! I can find apparel at Larkfield Supply Co." },
      ],
    });
  });

  it("keeps one merchant widget and refreshes it for later searches", async () => {
    vi.stubGlobal(
      "fetch",
      vi
        .fn()
        .mockResolvedValueOnce(Response.json({ reply: "Here are jackets.", search: "jackets" }))
        .mockResolvedValueOnce(Response.json({ reply: "Here are shoes.", search: "shoes" }))
    );
    render(<AppsSdkChat onCheckoutComplete={vi.fn()} />);

    send("jackets please");
    const widget = await screen.findByTestId("merchant-widget");
    send("now shoes");
    expect(await screen.findByText("Results for shoes")).toBe(widget);
    expect(screen.getAllByTestId("merchant-widget")).toHaveLength(1);

    const log = screen.getByRole("log", { name: "Shopping assistant chat" });
    expect(within(log).getAllByRole("article")).toHaveLength(4);
    expect(within(log).queryByTestId("merchant-widget")).toBeNull();
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("returns the text to the composer when the assistant fails", async () => {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response("busy", { status: 503 })));
    render(<AppsSdkChat onCheckoutComplete={vi.fn()} />);

    send("hello?");

    expect(await screen.findByRole("alert")).toHaveTextContent("couldn’t respond");
    expect(screen.getByRole("textbox", { name: "Message" })).toHaveValue("hello?");
    const log = screen.getByRole("log", { name: "Shopping assistant chat" });
    expect(within(log).queryByText("hello?")).toBeNull();
  });
});
