# Odoo AI Accounting Assistant

A personal chatbot for Odoo Accounting. Target: Odoo 20 on Odoo Online, through the JSON-2 API.
See [docs/architecture.md](docs/architecture.md) for the design.

It answers questions in the browser and, if you switch it on, makes changes that you confirm.

- **On a server:** do step 1, then [Install on a server](#install-on-a-server).
- **To try it on your own computer:** do step 1, then [Try it on your computer](#try-it-on-your-computer).
- **For development:** follow steps 1 to 6.

## 1. Prepare Odoo

External API access on Odoo Online needs a **Custom** pricing plan.

1. Create a dedicated internal user, e.g. *AI Assistant*, with Accounting rights only. Do not use
   an administrator.
2. Allow longer-lived keys. Odoo limits a normal user's API keys to **1 day** by default. With
   developer mode on, create a group (Settings > Users & Companies > Groups), set *API Keys maximum
   duration days* to at most 90, and add only the assistant user to it.
3. Log in as that user and open My Preferences > Security > **Create Read-only API Key**. Odoo then
   blocks every write itself. A normal key is needed only to make changes; see step 5.

## 2. Configure

```bash
cp .env.example .env    # then fill in ODOO_URL, ODOO_DATABASE and ODOO_API_KEY
```

`.env` is ignored by git. Never commit it or paste keys into a chat.

## 3. Install and check the connection

```bash
cd backend
python3.12 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m app.check_odoo
```

This prints the Odoo version, companies, access rights and any warnings. It changes nothing.

Run the MCP server. It needs `MCP_SERVICE_TOKEN` in `.env` (`openssl rand -hex 32`). Keep it on a
private network; it must never be reachable from the internet.

```bash
.venv/bin/uvicorn --factory app.mcp.server:create_mcp_app --port 8100
```

In a second terminal, call it as the chatbot will:

```bash
.venv/bin/python -m app.mcp.try_tool                                          # list the tools
.venv/bin/python -m app.mcp.try_tool get_chart_of_accounts '{"search": "bank"}'
.venv/bin/python -m app.mcp.try_tool get_account_balance '{"account_code": "101401"}'
.venv/bin/python -m app.mcp.try_tool get_trial_balance '{"date_from": "2026-12-01"}'
.venv/bin/python -m app.mcp.try_tool get_unpaid_invoices '{"kind": "vendor", "min_total": 50000}'
```

## 4. Ask questions

Choose the AI in `.env`. The accounting data needed for an answer is sent to that provider.

| `AI_PROVIDER` | Needs | For |
|---|---|---|
| `claude` | `ANTHROPIC_API_KEY`; each question is billed | production, or several users |
| `claude_pro` | your Claude Pro or Max plan; uses its limits | only you, on your own computer |
| `openai` | `OPENAI_API_KEY` and `OPENAI_MODEL`; each question is billed | production, or several users |

For `claude_pro`, log in once. The login stays in your home folder; the app never sees it.

```bash
.venv/bin/python -m app.claude_login
```

`claude_pro` refuses to start with `APP_ENV=production`, which includes Docker: Anthropic allows a
plan to be used only by its owner
([terms](https://code.claude.com/docs/en/legal-and-compliance)). Do not give other people a login
while you use it.

With the MCP server from step 3 running:

```bash
.venv/bin/python -m app.try_chat                            # chat in the terminal
.venv/bin/python -m app.try_chat "How much do customers owe us?"
.venv/bin/python -m app.check_ai                            # 11 questions: right tools and figures?
```

The web backend has logins and saved conversations. Create a user before you log in:

```bash
.venv/bin/python -m app.users add amina --role accountant   # asks for a password
.venv/bin/uvicorn --factory app.main:create_app --port 8000
```

Each user has a role. New users are viewers unless you say otherwise, and so are users created
before roles existed.

| Role | Look things up | Drafts: create, change, cancel | Post, pay, reverse, reconcile |
|---|---|---|---|
| `viewer` | yes | no | no |
| `drafter` | yes | yes | no |
| `accountant` | yes | yes | yes |

```bash
.venv/bin/python -m app.users list
.venv/bin/python -m app.users role amina drafter            # takes effect at once
.venv/bin/python -m app.users password amina                # also ends the user's logins
.venv/bin/python -m app.users disable amina
```

Five wrong passwords block that name at that address for 15 minutes. Questions are limited per user
with `QUESTIONS_PER_MINUTE` and `QUESTIONS_PER_DAY` in `.env`, because each one is billed. Restarting
the backend resets these counters. The database is upgraded when the backend starts; back up
`data/app.db` before you install a new version.

In development, http://127.0.0.1:8000/docs lists its endpoints.

For the web interface you need Node 22 or later. With the MCP server and the web backend running:

```bash
cd frontend
npm ci
npm run dev                 # then open http://127.0.0.1:5173
```

## 5. Make changes (off by default)

The assistant can prepare invoices, bills, payments, journal entries, postings, reversals and
reconciliations. Each one appears as a card and happens only when you click **Confirm**. Try it on
a duplicate of your database first.

1. In Odoo, log in as the assistant's user and create a normal API key instead of the read-only one.
2. In `.env`, set the new `ODOO_API_KEY` and `ODOO_ALLOW_WRITES=true`, and restart the MCP server.

| Ask for | What Confirm does |
|---|---|
| New invoice, bill or journal entry | Creates a **draft** |
| Change or cancel an invoice or bill | Drafts only |
| Post | Puts a draft in the books |
| Reverse | Entry: posts the opposite entry. Invoice or bill: creates a draft credit note |
| Payment | Records it against one posted invoice or bill, at most the amount due |
| Reconcile | Matches open items of one account |

- A proposal expires after 15 minutes, works once, and is refused if the data in Odoo has changed.
- If the outcome is **not certain**, look in Odoo before you try again.
- Contacts, products and accounts are not created, and nothing is ever deleted. Bank statement
  lines are matched in Odoo's own bank reconciliation screen.
- Your chat user needs the role `drafter` or `accountant`. The terminal chat only reads.

See who prepared, confirmed or cancelled what, and how it ended:

```bash
.venv/bin/python -m app.audit_log 20
```

## 6. Test

```bash
.venv/bin/pytest            # integration tests are skipped unless configured
.venv/bin/ruff check . && .venv/bin/mypy app
```

```bash
cd frontend && npm test && npm run lint && npm run build
```

GitHub runs the same checks on every push, and weekly looks for known flaws in the dependencies
(`.github/workflows/checks.yml`).

### Integration tests

These need a real Odoo that is **not production**: a duplicate of your database, or a throwaway
Community server with demo data:

```bash
docker network create odoo-it
docker run -d --name it-db --network odoo-it -e POSTGRES_USER=odoo -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres postgres:16
docker run -d --name it-odoo --network odoo-it -p 127.0.0.1:18069:8069 -e HOST=it-db -e USER=odoo -e PASSWORD=odoo odoo:20.0 odoo -d ittest -i account --with-demo
```

Create the user and keys as in step 1, export the `ODOO_TEST_*` variables listed in
`.env.example`, and run `pytest` again. `test_live_operations.py` **writes** to that database: it
creates and posts bills, payments and entries.

## Try it on your computer

You need Docker (Docker Desktop on Windows or Mac), and ports 80 and 443 must be free. Follow
[Install on a server](#install-on-a-server) with `SITE_DOMAIN=localhost` in `.env`, then open
https://localhost. The browser warns about the certificate, because it is made on your computer and
not by a public authority; for this address you can continue. To stop, run `docker compose stop`.

## Install on a server

You need a Linux server with Docker (Compose 2.24 or later), about 2 GB of memory, and a domain
name whose DNS points to it. Ports 80 and 443 must be open, and nothing else may use them. Caddy
gets and renews the HTTPS certificate itself.

**1. Get the code and fill in the settings.**

```bash
git clone https://github.com/Abdullah-dev404/odoo-ai-assistant.git && cd odoo-ai-assistant
```

```bash
cp .env.example .env && chmod 600 .env && nano .env
```

Fill in `SITE_DOMAIN`, `ODOO_URL`, `ODOO_DATABASE`, `ODOO_API_KEY`, `ODOO_API_KEY_EXPIRES_ON`,
`MCP_SERVICE_TOKEN` (from `openssl rand -hex 32`) and `ANTHROPIC_API_KEY`. Leave
`ODOO_ALLOW_WRITES=false` for now.

**2. Start it.**

```bash
docker compose up -d --build --wait
```

**3. Check Odoo and the AI, then create your user.** The AI check asks 11 billed questions.

```bash
docker compose exec mcp python -m app.check_odoo
```

```bash
docker compose exec backend python -m app.check_ai
```

```bash
docker compose exec backend python -m app.users add amina --role accountant
```

Open `https://` followed by your domain and log in. Compare a few figures with Odoo before you rely
on them. To allow changes, see step 5 above, then run `docker compose up -d` again.

### Look after it

| Task | Command |
|---|---|
| Update | `git pull && docker compose up -d --build --wait` |
| Apply a change in `.env`, such as a new Odoo key | `docker compose up -d` |
| See problems | `docker compose ps` and `docker compose logs --tail 100` |
| See who changed what | `docker compose exec backend python -m app.audit_log 20` |
| Manage users | `docker compose exec backend python -m app.users list` |
| Back up now | `docker compose exec backup python -m app.backup now` |

Replace the Odoo key before it expires (90 days at most), or the assistant stops working.
Never run `docker compose down -v`: `-v` deletes the conversations, the audit log and the backups.

### Backups

A backup of the users, conversations and audit log is made every day, and the newest 14 are kept.
Your accounting data is in Odoo and is not part of it. The backups are on the same server, so copy
them somewhere else regularly, together with `.env`, and protect both: they are confidential.

```bash
docker compose cp backup:/backups ./backups
```

To restore, pick a name from `docker compose exec backup python -m app.backup list`, then:

```bash
docker compose stop backend
```

```bash
docker compose run --rm --no-deps backup python -m app.backup restore NAME
```

```bash
docker compose up -d --wait
```

The database that is replaced is kept among the backups.
