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
    "GET /api/auth/me": () => json({ username: "amina", role: "accountant" }),
    "GET /api/conversations": () => json([CASH]),
    "GET /api/conversations/c1": () => json({ ...CASH, messages: SAVED, operations: [] }),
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
  routes["POST /api/auth/login"] = () => json({ username: "amina", role: "accountant" });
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

const PROPOSAL = {
  proposal_id: "p1",
  expires_at: new Date(Date.now() + 600_000).toISOString(),
  proposal: {
    title: "Create vendor bill",
    effect: "Creates a draft in Odoo.",
    company: { name: "Main Co", currency: "PKR" },
    facts: [
      { label: "Vendor", value: "ABC Company" },
      { label: "Total", value: "50000.00" },
    ],
    lines: [{ description: "Chairs", unit_price: "50000.00" }],
    warnings: ["There is no vendor reference."],
  },
};
const PREPARED = { name: "create_vendor_bill", is_error: false, data: PROPOSAL };
const operation = (status: string, more = {}) => ({
  id: "p1",
  status,
  expires_at: PROPOSAL.expires_at,
  result: null,
  error: null,
  ...more,
});
const withProposal = (state: object) => () =>
  json({
    ...CASH,
    messages: [{ role: "tool", text: "", unsupported_figures: [], results: [PREPARED] }],
    operations: [state],
  });

it("changes nothing until Confirm is clicked, then shows Odoo's record", async () => {
  routes["POST /api/chat"] = () =>
    sse(
      { type: "tool_started", id: "t", name: PREPARED.name, title: "" },
      { type: "tool_finished", id: "t", ...PREPARED },
      { type: "text", text: "Please check the card." },
      done,
    );
  let finish: (response: Response) => void = () => {};
  routes["POST /api/operations/p1/confirm"] = () => new Promise((resolve) => (finish = resolve));
  render(<App />);
  await userEvent.type(await input(), "Bill ABC{Enter}");
  const card = within(await screen.findByRole("region", { name: "Create vendor bill" }));
  expect(card.getByText("ABC Company")).toBeVisible();
  expect(card.getAllByText("50,000.00")).toHaveLength(2);
  expect(card.getByText("There is no vendor reference.")).toBeVisible();
  expect(calls.some((c) => c.route.includes("/operations/"))).toBe(false);

  await userEvent.click(card.getByRole("button", { name: "Confirm" }));
  expect(card.getByText(/Working in Odoo/)).toBeVisible();
  expect(card.queryByRole("button")).toBeNull();
  const result = { record_id: 7, reference: "draft #7", status: "draft", facts: [], notes: [] };
  finish(json(operation("done", { result })));
  expect(await card.findByText("Done: draft #7 (draft, ID 7)")).toBeVisible();
  expect(card.queryByRole("button")).toBeNull();
});

it.each([
  ["cancelled", {}, /Cancelled. Nothing was changed/],
  ["expired", {}, /Expired. Nothing was changed/],
  ["failed", { error: "The books are locked." }, /Not done. The books are locked/],
  ["unknown", { error: "Check in Odoo." }, /Check in Odoo/],
])("shows a %s change after a reload, without buttons", async (status, more, text) => {
  history.replaceState(null, "", "/#/c/c1");
  routes["GET /api/conversations/c1"] = withProposal(operation(status, more));
  render(<App />);
  const card = within(await screen.findByRole("region", { name: "Create vendor bill" }));
  expect(card.getByText(text)).toBeVisible();
  expect(card.queryByRole("button")).toBeNull();
});

it("asks the server what happened when the answer to Confirm is lost", async () => {
  history.replaceState(null, "", "/#/c/c1");
  routes["GET /api/conversations/c1"] = withProposal(operation("pending"));
  routes["POST /api/operations/p1/confirm"] = () => {
    routes["GET /api/conversations/c1"] = withProposal(operation("failed", { error: "Locked." }));
    return Promise.reject(new TypeError("network"));
  };
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "Confirm" }));
  expect(await screen.findByText(/Not done. Locked/)).toBeVisible();
  expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
});

it("tells a viewer that nothing can be changed", async () => {
  routes["GET /api/auth/me"] = () => json({ username: "amina", role: "viewer" });
  render(<App />);
  expect(await screen.findByText(/You can look things up, but not change them/)).toBeVisible();
});

it("explains a refused confirmation and leaves the change undone", async () => {
  history.replaceState(null, "", "/#/c/c1");
  routes["GET /api/conversations/c1"] = withProposal(operation("pending"));
  routes["POST /api/operations/p1/confirm"] = () =>
    json({ detail: "Your role does not allow this change." }, 403);
  render(<App />);
  await userEvent.click(await screen.findByRole("button", { name: "Confirm" }));
  expect(await screen.findByText("Your role does not allow this change.")).toBeVisible();
  expect(screen.queryByText(/^Done:/)).toBeNull();
});
