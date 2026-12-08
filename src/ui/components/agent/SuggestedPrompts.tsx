"use client";

/**
 * Sample requests in a greeting bubble, shared by every chat app on the phone. The
 * bubble shows only before the first message, so the conversation keeps the space.
 */
export function SuggestedPrompts({
  prompts,
  greeting,
  onPick,
  disabled = false,
}: {
  prompts: string[];
  greeting?: string;
  onPick: (text: string) => void;
  disabled?: boolean;
}) {
  if (prompts.length === 0) return null;

  return (
    <section className="suggested-prompt-bubble" aria-label="Suggested messages">
      {greeting && <p>{greeting}</p>}
      <ul>
        {prompts.map((text) => (
          <li key={text}>
            <button
              type="button"
              className="suggested-prompt"
              onClick={() => onPick(text)}
              disabled={disabled}
            >
              {text}
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}
