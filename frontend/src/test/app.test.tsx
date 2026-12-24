import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, it, vi } from "vitest";
import { App } from "../App";
import type { ConversationInfo } from "../api";

const CASH: ConversationInfo = { id: "c1", title: "Cash?", created_at: "", updated_at: "" };
const SAVED = [
  { role: "user", text: "Cash?", unsupported_figures: [], results: [] },
  { role: "assistant", text: "Cash is 300.00.", unsupported_figures: [], results: [] },
];
const json = (body: unknown, status = 200) => Response.json(body, { status });
const sse = (...events: object[]) =>
  new Response(events.map((event) => `data: ${JSON.stringify(event)}\n\n`).join(""));
const done = { type: "done", conversation: CASH, unsupported_figures: [] };

type Route = (init?: RequestInit) => Response | Promise<Response>;
let routes: Record<string, Route>;
let calls: { route: string; body: unknown }[];

beforeEach(() => {
  calls = [];
  routes = {
    "GET /api/auth/me": () => json({ username: "amina" }),
    "GET /api/conversations": () => json([CASH]),
    "GET /api/conversations/c1": () => json({ ...CASH, messages: SAVED }),
  };
  vi.stubGlobal("fetch", async (path: string, init?: RequestInit) => {
    const route = `${init?.method ?? "GET"} ${path}`;
    calls.push({ route, body: init?.body ? JSON.parse(String(init.body)) : null });
    const handler = routes[route];
    if (!handler) throw new Error(`unexpected ${route}`);
    return handler(init);
  });
});

const input = () => screen.findByLabelText("Your question");

it("asks for a login and explains a wrong password", async () => {
  routes["GET /api/auth/me"] = () => json({ detail: "Please log in." }, 401);
  routes["POST /api/auth/login"] = () => json({ detail: "Wrong user name or password." }, 401);
  render(<App />);
  await userEvent.type(await screen.findByLabelText("User name"), "amina");
  await userEvent.type(screen.getByLabelText("Password"), "secret{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent("Wrong user name or password.");
  routes["POST /api/auth/login"] = () => json({ username: "amina" });
  await userEvent.click(screen.getByRole("button", { name: "Log in" }));
  expect(await input()).toBeVisible();
});

it("shows the answer with its source and continues the same conversation", async () => {
  const data = { closing_balance: "300.00" };
  routes["POST /api/chat"] = () =>
    sse(
      { type: "tool_started", id: "t", name: "get_cash_balance", title: "" },
      { type: "tool_finished", id: "t", name: "get_cash_balance", is_error: false, data },
      { type: "text", text: "Cash is " },
      { type: "text", text: "**999.00**." },
      { ...done, unsupported_figures: ["999.00"] },
    );
  render(<App />);
  await userEvent.type(await input(), "Cash?{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent("999.00");
  expect(screen.getByText("Cash balance")).toBeVisible();
  expect(location.hash).toBe("#/c/c1");
  await userEvent.type(await input(), "And now?{Enter}");
  await waitFor(() =>
    expect(calls.filter((c) => c.route === "POST /api/chat").map((c) => c.body)).toEqual([
      { message: "Cash?", conversation_id: null },
      { message: "And now?", conversation_id: "c1" },
    ]),
  );
});

it("keeps nothing of a failed answer and can try again", async () => {
  routes["POST /api/chat"] = () =>
    sse({ type: "text", text: "Cash is 12" }, { type: "error", code: "x", message: "AI is busy." });
  render(<App />);
  await userEvent.type(await input(), "Cash?{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent("AI is busy.");
  expect(screen.queryByText(/Cash is 12/)).toBeNull();
  routes["POST /api/chat"] = () => sse({ type: "text", text: "Cash is 300.00." }, done);
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Cash is 300.00.")).toBeVisible();
  expect(screen.queryByRole("alert")).toBeNull();
});

it("reopens the conversation in the address and deletes it only after confirmation", async () => {
  history.replaceState(null, "", "/#/c/c1");
  routes["DELETE /api/conversations/c1"] = () => new Response(null, { status: 204 });
  render(<App />);
  expect(await screen.findByText("Cash is 300.00.")).toBeVisible();
  const bin = await screen.findByRole("button", { name: "Delete conversation: Cash?" });
  await userEvent.click(bin);
  await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel" }));
  expect(calls.some((c) => c.route.startsWith("DELETE"))).toBe(false);
  await userEvent.click(bin);
  await userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Delete" }));
  expect(await screen.findByText("What do you want to know?")).toBeVisible();
  expect(calls.some((c) => c.route.startsWith("DELETE"))).toBe(true);
});

it("stops an answer, returns the question, and warns before leaving", async () => {
  let aborted = false;
  routes["POST /api/chat"] = (init) =>
    new Promise((_, reject) => {
      init?.signal?.addEventListener("abort", () => {
        aborted = true;
        reject(new DOMException("", "AbortError"));
      });
    });
  render(<App />);
  await userEvent.type(await input(), "Cash?{Enter}");
  await userEvent.click(await screen.findByRole("button", { name: "New conversation" }));
  expect(aborted).toBe(false);
  await userEvent.click(screen.getByRole("button", { name: "Stay" }));
  await userEvent.click(screen.getByRole("button", { name: "Stop" }));
  expect(aborted).toBe(true);
  expect(await input()).toHaveValue("Cash?");
  expect(calls.filter((c) => c.route === "POST /api/chat")).toHaveLength(1);
});

it("returns to the login when the session has ended", async () => {
  routes["POST /api/chat"] = () => json({ detail: "Please log in." }, 401);
  render(<App />);
  await userEvent.type(await input(), "Cash?{Enter}");
  expect(await screen.findByLabelText("Password")).toBeVisible();
});

it("switches the theme and remembers it", async () => {
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "Dark theme" }));
  expect(document.documentElement).toHaveClass("dark");
  expect(localStorage.getItem("theme")).toBe("dark");
});
