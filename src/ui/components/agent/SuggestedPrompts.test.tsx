import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SuggestedPrompts } from "./SuggestedPrompts";

const prompts = ["Find a lightweight tee under $35 at Larkfield Supply Co.", "I need some pants"];

describe("SuggestedPrompts", () => {
  it("offers the full requests in a greeting bubble and sends the one picked", () => {
    const onPick = vi.fn();
    render(<SuggestedPrompts prompts={prompts} greeting="Hi! Try one:" onPick={onPick} />);

    const bubble = screen.getByRole("region", { name: "Suggested messages" });
    expect(within(bubble).getByText("Hi! Try one:")).toBeVisible();
    expect(within(bubble).getByText(prompts[0]!)).toBeVisible();

    fireEvent.click(within(bubble).getByRole("button", { name: prompts[0]! }));
    expect(onPick).toHaveBeenCalledWith(prompts[0]!);
  });

  it("disables the prompts while a reply is pending", () => {
    render(<SuggestedPrompts prompts={prompts} greeting="Hi!" onPick={vi.fn()} disabled />);

    for (const button of screen.getAllByRole("button")) expect(button).toBeDisabled();
  });
});
