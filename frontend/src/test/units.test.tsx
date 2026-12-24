import { render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ask, type ChatEvent } from "../api";
import { ResultView, scopeText } from "../components/ResultView";
import { ThreadItem } from "../components/Thread";
import { formatAmount } from "../format";

const NONE = { states: {}, working: new Set<string>(), onDecide: () => {} };

describe("formatAmount", () => {
  it.each([
    ["1234567.50", "1,234,567.50"],
    ["-1000.00", "\u22121,000.00"],
    ["0.00", "0.00"],
    ["12345678901234567890.12", "12,345,678,901,234,567,890.12"], // beyond floating point
    ["INV/2026/00010", "INV/2026/00010"],
  ])("%s -> %s", (value, shown) => expect(formatAmount(value)).toBe(shown));
});

describe("ask", () => {
  afterEach(() => vi.unstubAllGlobals());

  async function events(...chunks: Uint8Array[]): Promise<ChatEvent[]> {
    const body = new ReadableStream({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(chunk);
        controller.close();
      },
    });
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(new Response(body)));
    const received = [];
    for await (const event of ask("Hi", null, new AbortController().signal)) received.push(event);
    return received;
  }
  const encode = (text: string) => new TextEncoder().encode(text);

  it("joins events that arrive in pieces, even inside a character", async () => {
    const all = encode(
      ': ping\n\ndata: {"type":"text","text":"₨ 5"}\n\ndata: {"type":"error","code":"x","message":"m"}\n\n',
    );
    const pieces = Array.from(all, (byte) => Uint8Array.of(byte));
    expect(await events(...pieces)).toEqual([
      { type: "text", text: "₨ 5" },
      { type: "error", code: "x", message: "m" },
    ]);
  });

  it("reports a stream that breaks off", async () => {
    const received = await events(encode('data: {"type":"text","text":"Your bal'));
    expect(received).toMatchObject([{ type: "error", code: "offline" }]);
  });
});

const SCOPE = {
  company: { id: 1, name: "Main Co", currency: "PKR" },
  date_from: "2026-12-01",
  date_to: "2026-12-31",
  entries: "Posted entries only",
};

describe("ResultView", () => {
  it("draws rows as a table with exact amounts and hides internal ids", () => {
    const data = {
      scope: SCOPE,
      total: "1250000.50",
      partners: [{ partner_id: 987, name: "Azure", balance: "1250000.50", account_type: "a_b" }],
      notes: ["A note"],
      truncated: true,
    };
    render(<ResultView data={data} />);
    const row = within(screen.getByRole("table")).getAllByRole("row")[1];
    expect(row).toHaveTextContent("Azure1,250,000.50A b");
    expect(screen.queryByText(/987/)).toBeNull();
    expect(screen.getByText("A note")).toBeVisible();
    expect(screen.getByText(/Only part/)).toBeVisible();
    expect(scopeText(data)).toBe("Main Co · PKR · 1 Dec 2026 – 31 Dec 2026 · Posted entries only");
  });

  it("names a ledger's account once, above its lines", () => {
    const summary = { account: { id: 5, code: "1010", name: "Bank" }, closing_balance: "9.00" };
    const lines = [{ date: "2026-12-03", account: "1010 Bank", debit: "5.00" }];
    render(<ResultView data={{ accounts: [{ summary, lines }], notes: ["not_paid"] }} />);
    expect(screen.getAllByText("1010 Bank")).toHaveLength(1);
    expect(screen.getByRole("table")).toHaveTextContent("DateDebit3 Dec 20265.00");
    expect(screen.getByText("not paid")).toBeVisible();
  });

  it("warns when a report does not balance", () => {
    render(<ResultView data={{ scope: SCOPE, is_balanced: false, total: "1.00" }} />);
    expect(screen.getByRole("alert")).toHaveTextContent("does not balance");
  });
});

describe("answers", () => {
  it("shows Markdown tables but no HTML, links or images", () => {
    const text =
      '| A | B |\n|---|---:|\n| Cash | 5 |\n\n<img src="https://evil.test/a"> ' +
      "![pic](https://evil.test/b) [click](https://evil.test/c)";
    const { container } = render(
      <ThreadItem
        item={{ kind: "assistant", text, unsupported: ["5,000"] }}
        finished
        operations={NONE}
      />,
    );
    expect(screen.getByRole("table")).toHaveTextContent("Cash");
    expect(container.querySelector("img, a")).toBeNull();
    expect(screen.getByRole("alert")).toHaveTextContent("5,000");
  });
});
