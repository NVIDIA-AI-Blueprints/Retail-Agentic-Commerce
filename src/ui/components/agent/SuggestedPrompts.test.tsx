import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { SuggestedPrompts } from "./SuggestedPrompts";

const prompts = [
  { label: "Find a tee", text: "Find a lightweight tee under $35 at Larkfield Supply Co." },
  { label: "I need some pants", text: "I need some pants" },
];

describe("SuggestedPrompts", () => {
  it("offers the full requests in a greeting bubble and sends the one picked", () => {
    const onPick = vi.fn();
    render(<SuggestedPrompts prompts={prompts} greeting="Hi! Try one:" onPick={onPick} />);

    const bubble = screen.getByRole("region", { name: "Suggested messages" });
    expect(within(bubble).getByText("Hi! Try one:")).toBeVisible();
    expect(within(bubble).getByText(prompts[0]!.text)).toBeVisible();

    fireEvent.click(within(bubble).getByRole("button", { name: prompts[0]!.text }));
    expect(onPick).toHaveBeenCalledWith(prompts[0]!.text);
  });

  it("shows short chips that still send the full request", () => {
    const onPick = vi.fn();
    render(<SuggestedPrompts prompts={prompts} greeting="Hi!" onPick={onPick} compact />);

    const chips = screen.getByRole("list", { name: "Suggested messages" });
    expect(screen.queryByText("Hi!")).toBeNull();
    const chip = within(chips).getByRole("button", { name: "Find a tee" });
    expect(chip).toHaveAttribute("title", prompts[0]!.text);
    expect(within(chips).getByRole("button", { name: "I need some pants" })).not.toHaveAttribute(
      "title"
    );

    fireEvent.click(chip);
    expect(onPick).toHaveBeenCalledWith(prompts[0]!.text);
  });

  it("disables the prompts while a reply is pending", () => {
    render(<SuggestedPrompts prompts={prompts} greeting="Hi!" onPick={vi.fn()} disabled />);

    for (const button of screen.getAllByRole("button")) expect(button).toBeDisabled();
  });
});
