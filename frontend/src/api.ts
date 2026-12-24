/** The backend API. The session cookie is HttpOnly, so this code never sees the login token. */

export interface ConversationInfo {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
}

export interface MessageView {
  role: "user" | "assistant" | "tool";
  text: string;
  unsupported_figures: string[];
  results: { name: string; is_error: boolean; data: unknown }[];
}

export interface ConversationView extends ConversationInfo {
  messages: MessageView[];
  operations: OperationView[];
}

export interface Fact {
  label: string;
  value: string;
}

/** A change the assistant prepared. Nothing has happened in Odoo yet. */
export interface PreparedOperation {
  proposal_id: string;
  expires_at: string;
  proposal: {
    title: string;
    effect: string;
    company: { name: string; currency: string };
    facts: Fact[];
    lines: Record<string, unknown>[];
    warnings: string[];
  };
}

export interface OperationView {
  id: string;
  status: "pending" | "expired" | "cancelled" | "executing" | "done" | "failed" | "unknown";
  expires_at: string;
  result: {
    record_id: number;
    reference: string;
    status: string;
    facts: Fact[];
    notes: string[];
  } | null;
  error: string | null;
}

export type ChatEvent =
  | { type: "text"; text: string }
  | { type: "tool_started"; id: string; name: string; title: string }
  | { type: "tool_finished"; id: string; name: string; is_error: boolean; data: unknown }
  | { type: "done"; conversation: ConversationInfo; unsupported_figures: string[] }
  | { type: "error"; code: string; message: string };

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

const OFFLINE = "The assistant cannot be reached. Check your connection and try again.";

async function request(path: string, init: RequestInit = {}): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: init.body ? { "Content-Type": "application/json" } : undefined,
    });
  } catch (error) {
    if (init.signal?.aborted) throw error;
    throw new ApiError(0, OFFLINE);
  }
  if (response.ok) return response;
  const body: unknown = await response.json().catch(() => null);
  const detail = (body as { detail?: unknown } | null)?.detail;
  const fallback = response.status >= 500 ? OFFLINE : "The request was not accepted.";
  throw new ApiError(response.status, typeof detail === "string" ? detail : fallback);
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  return (await (await request(path, init)).json()) as T;
}

export interface User {
  username: string;
  role: "viewer" | "drafter" | "accountant";
}

export const me = () => json<User>("/api/auth/me");
export const login = (username: string, password: string) =>
  json<User>("/api/auth/login", {
    method: "POST",
    body: JSON.stringify({ username, password }),
  });
export const logout = () => request("/api/auth/logout", { method: "POST" });
export const listConversations = () => json<ConversationInfo[]>("/api/conversations");
export const getConversation = (id: string) =>
  json<ConversationView>(`/api/conversations/${encodeURIComponent(id)}`);
export const deleteConversation = (id: string) =>
  request(`/api/conversations/${encodeURIComponent(id)}`, { method: "DELETE" });

/** The only way to make or refuse a proposed change. The answer is what became of it. */
export const decide = (id: string, decision: "confirm" | "cancel") =>
  json<OperationView>(`/api/operations/${encodeURIComponent(id)}/${decision}`, { method: "POST" });

/** Ask a question and receive the answer piece by piece. Always ends with `done` or `error`. */
export async function* ask(
  message: string,
  conversationId: string | null,
  signal: AbortSignal,
): AsyncGenerator<ChatEvent> {
  const response = await request("/api/chat", {
    method: "POST",
    body: JSON.stringify({ message, conversation_id: conversationId }),
    signal,
  });
  const lost: ChatEvent = { type: "error", code: "offline", message: OFFLINE };
  if (!response.body) {
    yield lost;
    return;
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += value;
      const blocks = buffer.split(/\r?\n\r?\n/);
      buffer = blocks.pop() ?? "";
      for (const block of blocks) {
        const data = block
          .split(/\r?\n/)
          .filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).trimStart())
          .join("\n");
        if (!data) continue; // keep-alive comment
        const event = JSON.parse(data) as ChatEvent;
        yield event;
        if (event.type === "done" || event.type === "error") return;
      }
    }
  } catch (error) {
    if (signal.aborted) throw error;
  }
  yield lost; // the stream ended without a last event
}
