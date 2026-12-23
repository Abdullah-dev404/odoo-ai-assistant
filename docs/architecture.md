# Architecture

```
React UI --> FastAPI (login, roles, rate limits, history, audit log)
               |--> AI layer (Claude or OpenAI adapter)
               |      `--> MCP client --> MCP server (private network only)
               |                            `--> accounting services --> OdooClient --> JSON-2
               `--> Confirmation service: the only route to a write
```

## Rules

- **The AI cannot write.** Write tools only prepare a proposal. The backend stores it with a
  fingerprint, expiry and owner; the user's click on Confirm issues a single-use approval that the
  AI never sees.
- **Allowlist.** `app/services/odoo_policy.py` lists every model and method that may be called.
  Anything else is refused before a request is made.
- **One process holds the Odoo key.** Only the MCP server has it. It accepts requests only with the
  shared service token, and the web backend runs without Odoo credentials.
- **Unknown tool arguments are errors.** The MCP SDK drops them silently, which could turn a
  filtered question into an unfiltered total.
- **Never guess.** With several companies, a tool asks which one instead of choosing.
- **Writes are never retried.** Each JSON-2 call is its own transaction. If the answer is lost,
  `OdooUnknownOutcomeError` tells the caller to look for the record first.
- **Exact amounts.** Decimal numbers from Odoo are parsed to `Decimal`, never `float`. The AI
  explains figures; it does not calculate them.
- **No leaks.** Request bodies, keys and Odoo tracebacks are never logged or shown.

## Facts about Odoo 20 checked against a live server

- `/json/version` returns the version without a key.
- Business rule errors arrive as `odoo.exceptions.*` with a user-readable message; programming
  errors arrive as status 500.
- A write with a read-only key fails with `psycopg2.errors.ReadOnlySqlTransaction` (500).
- API key lifetime is the largest `api_key_duration` of the user's groups, or 1 day if none is set.

- Sums over no lines come back as `false`, not 0.
- Income and expense accounts restart each fiscal year, so their opening balance counts only from
  the start of the fiscal year. Other accounts carry their whole history.

## Still to verify on Odoo Online

- That Enterprise's report engine (trial balance, P&L, balance sheet) can be called through JSON-2.
  The test server is Community, which does not include it.

## How the reports are calculated

- Odoo sums the ledger lines on its side; Python combines those totals as exact decimals.
- Trial balance, profit and loss, and balance sheet use Odoo's account types and fiscal year end.
  They are labelled as calculated by the assistant: customised Enterprise layouts are not reflected.
- Profit of earlier years that was never moved to equity is shown on its own line, as in Odoo.
- Trial balance and balance sheet check themselves. If they do not balance (for example because a
  record rule hides entries from the integration user), the result says so instead of hiding it.
- "How much do customers owe us" reads the receivable accounts, not the invoice list, so credit notes
  and advance payments count.
- Invoice amount filters and totals use company currency; each document also shows its own currency.
- Invoices with instalments count as overdue only after their last due date.
