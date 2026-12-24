import { ArrowUp, Square } from "lucide-react";
import { useLayoutEffect, useRef } from "react";

interface Props {
  value: string;
  busy: boolean;
  onChange: (value: string) => void;
  onSend: () => void;
  onStop: () => void;
}

const MAX_LENGTH = 4000; // the backend's limit

export function Composer({ value, busy, onChange, onSend, onStop }: Props) {
  const input = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    const element = input.current;
    if (!element) return;
    element.style.height = "auto";
    element.style.height = `${element.scrollHeight}px`;
  }, [value]);

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault();
        onSend();
      }}
      className="flex items-end gap-2 rounded-2xl border border-line bg-page p-2 shadow-sm focus-within:border-brand"
    >
      <textarea
        ref={input}
        rows={1}
        autoFocus
        value={value}
        maxLength={MAX_LENGTH}
        aria-label="Your question"
        placeholder="Ask about your accounting"
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          // During composition, Enter picks a character in languages such as Chinese.
          if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
          event.preventDefault();
          onSend();
        }}
        className="max-h-48 min-h-10 flex-1 resize-none bg-transparent px-2 py-2 text-base outline-none placeholder:text-soft"
      />
      {busy ? (
        // The keys stop React from turning Stop into Send during the click, which would send.
        <button
          key="stop"
          type="button"
          onClick={onStop}
          aria-label="Stop"
          className="grid size-10 place-items-center rounded-xl bg-ink text-page"
        >
          <Square size={16} fill="currentColor" aria-hidden />
        </button>
      ) : (
        <button
          key="send"
          aria-label="Send"
          disabled={!value.trim()}
          className="grid size-10 place-items-center rounded-xl bg-brand text-on-brand disabled:opacity-40"
        >
          <ArrowUp size={20} aria-hidden />
        </button>
      )}
    </form>
  );
}
