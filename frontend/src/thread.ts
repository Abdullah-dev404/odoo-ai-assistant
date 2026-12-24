/** The state of the open conversation, and how each streamed event changes it. */

import type { ChatEvent, MessageView } from "./api";

export type Item =
  | { kind: "user"; text: string }
  | { kind: "assistant"; text: string; unsupported: string[] }
  | { kind: "tool"; id: string; name: string; status: "running" | "ok" | "error"; data: unknown };

export function fromSaved(messages: MessageView[]): Item[] {
  return messages.flatMap((message, m): Item[] => {
    if (message.role === "user") return [{ kind: "user", text: message.text }];
    if (message.role === "tool")
      return message.results.map((result, r) => ({
        kind: "tool",
        id: `${m}-${r}`,
        name: result.name,
        status: result.is_error ? "error" : "ok",
        data: result.data,
      }));
    return message.text
      ? [{ kind: "assistant", text: message.text, unsupported: message.unsupported_figures }]
      : [];
  });
}

export function applyEvent(items: Item[], event: ChatEvent): Item[] {
  const last = items.at(-1);
  switch (event.type) {
    case "text":
      return last?.kind === "assistant"
        ? [...items.slice(0, -1), { ...last, text: last.text + event.text }]
        : [...items, { kind: "assistant", text: event.text, unsupported: [] }];
    case "tool_started":
      return [
        ...items,
        { kind: "tool", id: event.id, name: event.name, status: "running", data: null },
      ];
    case "tool_finished":
      return items.map((item) =>
        item.kind === "tool" && item.id === event.id
          ? { ...item, status: event.is_error ? "error" : "ok", data: event.data }
          : item,
      );
    case "done":
      return last?.kind === "assistant"
        ? [...items.slice(0, -1), { ...last, unsupported: event.unsupported_figures }]
        : items;
    case "error":
      return items;
  }
}
