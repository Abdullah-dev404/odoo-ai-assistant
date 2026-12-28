# Architecture

```
React UI --> FastAPI (login, roles, rate limits, history, audit log)
               |--> AI layer (Claude or OpenAI adapter)
               |      `--> MCP client --> MCP server (private network only)
               |                            `--> accounting services --> OdooClient --> JSON-2
               `--> Confirmation service: the only route to a write
```

## Rules

- **The AI cannot write.** Its tools only prepare a proposal; see "How a change is made".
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
- Lines created through the API get the account's default taxes unless `tax_ids` is sent, so journal
  entries send an empty list.
- `button_cancel` returns `null`, and `action_post` returns `false`; the record has to be read back.
- Reversing a journal entry posts the reversal; reversing an invoice creates a draft credit note.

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

## How a question is answered

1. The backend asks the MCP server for today's date, the companies and the fiscal years, and adds
   them to the question. The date is never left to the AI.
2. The AI asks for tools. The backend runs only tools that the MCP server marks read-only, at most
   10 at once and 12 rounds per question. The MCP server validates the arguments.
3. The answer is streamed. Every figure in it is then looked up in the tool results of the
   conversation; figures found in none of them are reported, so that the interface can warn. This
   catches invented, mistyped and self-calculated amounts, not a correct amount with a wrong label.
   Whole numbers below 100 and plain years are not checked.
4. The turn is saved when it is complete. A failed turn is not saved and can simply be repeated.

- **Provider independence.** `app/ai/provider.py` is the only interface the app knows. Each reply is
  stored both neutrally and exactly as the provider sent it: Claude and OpenAI require their own
  replies back unchanged, and another provider can continue from the neutral form.
- **Your own Claude plan** (`app/ai/claude_pro.py`, development only). The Claude Agent SDK runs
  Claude Code, which normally runs tools itself. Here it has no tools of its own, and every request
  for an Odoo tool is handed to the chat engine, which decides and returns the result. Earlier
  messages are sent again as text with each question, because Claude Code saves nothing. If it
  would use an API key instead of the plan, nothing is asked.
- **Fixed instructions.** The system prompt has no date or user data in it. That keeps prompt caching
  working and lets saved conversations continue.
- **Claude fallback.** If a Claude safety check declines a request, Anthropic may answer it with
  another Claude model (`fallbacks` in `app/ai/claude.py`).
- **Logins.** Passwords are hashed with Argon2 and session tokens with SHA-256. The cookie is
  HttpOnly and SameSite=Strict. A conversation is visible only to its owner.
- **Chat history holds accounting data**, namely the tool results behind each answer. Protect
  `data/app.db` and its backups like the books themselves.

## How a change is made

1. The AI calls a tool such as `create_vendor_bill`. The MCP server checks the request against Odoo
   (contact, account, tax, currency, lock dates, duplicates, balance) and describes the exact effect.
   For invoices, Odoo computes accounts, taxes and totals itself with `onchange`, which saves nothing.
2. The server returns the proposal with a **seal**: the request and a digest of everything shown,
   signed with a key derived from the service token, valid for 15 minutes.
3. The chat engine removes the seal before the AI or the browser sees the result. The backend stores
   it with its owner once the answer is complete.
4. The user clicks Confirm. One atomic database step moves the proposal from `pending` to
   `executing`, so two clicks or two tabs cannot run it twice. Typing "yes" does nothing.
5. The backend calls `execute_confirmed_operation`, which is never offered to the AI. The MCP server
   checks the seal, prepares the operation **again** and refuses if anything differs from what the
   user saw. Then it makes the change and reads the record back.
6. The outcome is stored, logged and given to the AI with the next question.

- **Lost answers.** A write is sent once. If the answer is lost, the server looks for the record. If
  it cannot tell, the state is `unknown` and the user is told to check; it is never called a failure.
- **Still a race.** Odoo has no lock across API calls. Someone who edits the same record in Odoo in
  the moment between the last check and the change is not noticed.
- **Audit log.** The table `audit_log` records every proposal, confirmation, cancellation and
  outcome. On SQLite, triggers refuse to change or delete rows. Whoever can edit the database file
  can still remove them, so back it up.
- **Trust boundary.** Whoever holds the service token can prepare and execute without a click. Keep
  it as safe as the Odoo key.
- **Off by default.** Without `ODOO_ALLOW_WRITES=true` the write tools do not exist and the allowlist
  is read-only.
- **Not offered:** deleting, resetting posted entries to draft, creating contacts, and payments
  without an invoice. Posted entries are corrected by reversal.

## Security of the web backend

- **Roles** (`app/security/permissions.py`) decide which changes a user may prepare; the AI is not
  even shown the other tools. The role is checked again at Confirm. A kind of change that is not
  listed there is allowed to nobody.
- **Logins.** 5 wrong passwords per name and address, 20 per address and 50 per name in 15 minutes.
  The last one is high, because anyone could use it to lock a user out for a while.
- **Other websites.** Requests that change something must come from the app's own origin
  (`Origin`, `Sec-Fetch-Site`), on top of the SameSite=Strict cookie. `WEB_ALLOWED_HOSTS` limits
  the host names. Bodies over 64 KB are refused.
- **One process.** Limits and "one answer at a time" are kept in memory. Run a single backend worker,
  or move them to a shared store first.
- **Hostile text in Odoo.** A contact name or description could try to instruct the AI. It could at
  worst mislead an answer or prepare a wrong proposal: only a click executes, and the card shows
  data read from Odoo.
- **Audit log** also records logins, lockouts, refused confirmations and changes to users. User
  changes are made on the command line, so it cannot say which person made them.
- **Database upgrades** are Alembic migrations, run at start. A test compares them with the models.

## Deployment

`compose.yaml` runs four containers. Only `web` has open ports.

| Container | Holds | Networks |
|---|---|---|
| `web` (Caddy) | the built interface and the HTTPS certificate | edge |
| `backend` | the AI key, users and conversations | edge, private |
| `mcp` | the Odoo key | private |
| `backup` | daily copies of the database | none |

- All run with a read-only file system and without extra privileges; the Python ones not as root.
- Python packages are installed from `requirements.lock`, which pins every package with its hash.
  After changing `requirements.txt`, run the command at the top of that file.
- Stopping waits up to two minutes, so that a confirmed change can finish. If the backend dies
  during one, the change is marked "unknown" at the next start instead of being sent again.
- SQLite suits a few users on one server. For PostgreSQL, set `DATABASE_URL` in `compose.yaml`, add
  the `asyncpg` driver, back up with `pg_dump`, and add triggers that protect the audit log: the
  present ones are for SQLite. This has not been tested.

## Web interface

`frontend/` is React and TypeScript. It talks only to `/api` on its own origin: no outside fonts,
scripts or images.

- **Exact tables.** Results are drawn straight from the tool output by `ResultView.tsx`, next to the
  AI's text. It follows the shape of the data, so a new tool needs no interface code. Amounts stay
  decimal text and never become floating-point numbers.
- **Untrusted text.** Odoo records can hold text written by others. HTML, links and images in
  answers are therefore not rendered, so such text cannot make the browser contact another site.
- **Failed or stopped answers** are removed from the screen, since a partial answer could mislead.
