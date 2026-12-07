"use client";

import type { FormEvent, Ref } from "react";

interface ChatComposerProps {
  /** The form's accessible name, such as "Message Poppy". */
  label: string;
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
  onSend: (message: string) => void;
  /** Blocks sending, for example while a reply is pending. */
  disabled?: boolean;
  /** Blocks typing as well, for example while the chat resets. */
  inputDisabled?: boolean;
  ref?: Ref<HTMLInputElement>;
}

/** The message box and Send button shared by the chat apps on the phone. */
export function ChatComposer({
  label,
  placeholder,
  value,
  onChange,
  onSend,
  disabled = false,
  inputDisabled = false,
  ref,
}: ChatComposerProps) {
  const canSend = !disabled && value.trim().length > 0;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (canSend) onSend(value);
  }

  return (
    <form aria-label={label} onSubmit={submit} className="flex items-center gap-2">
      <div className="nv-input nv-text-input-root min-w-0 flex-1">
        <input
          ref={ref}
          value={value}
          onChange={(event) => onChange(event.target.value)}
          maxLength={1000}
          aria-label="Message"
          placeholder={placeholder}
          className="nv-text-input-element placeholder:text-white/45"
          disabled={inputDisabled}
        />
      </div>
      <button
        type="submit"
        disabled={!canSend}
        className="nv-button nv-button--primary nv-button--brand text-xs font-semibold disabled:opacity-50"
      >
        Send
      </button>
    </form>
  );
}
