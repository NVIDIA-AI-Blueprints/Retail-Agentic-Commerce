"use client";

export interface SuggestedPrompt {
  /** Short text shown on a chip. */
  label: string;
  /** The full message sent when picked; a chip shows it as a tooltip. */
  text: string;
}

/**
 * Sample requests, shared by every chat app on the phone. Before the first message
 * they sit in a greeting bubble; afterwards they shrink to quick-reply chips above
 * the message box.
 */
export function SuggestedPrompts({
  prompts,
  greeting,
  onPick,
  compact = false,
  disabled = false,
}: {
  prompts: SuggestedPrompt[];
  greeting?: string;
  onPick: (text: string) => void;
  compact?: boolean;
  disabled?: boolean;
}) {
  if (prompts.length === 0) return null;

  const buttons = prompts.map(({ label, text }) => {
    const shown = compact ? label : text;
    return (
      <li key={text}>
        <button
          type="button"
          className="suggested-prompt"
          title={shown === text ? undefined : text}
          onClick={() => onPick(text)}
          disabled={disabled}
        >
          {shown}
        </button>
      </li>
    );
  });

  if (compact) {
    return (
      <ul className="suggested-prompt-chips" aria-label="Suggested messages">
        {buttons}
      </ul>
    );
  }

  return (
    <section className="suggested-prompt-bubble" aria-label="Suggested messages">
      {greeting && <p>{greeting}</p>}
      <ul>{buttons}</ul>
    </section>
  );
}
