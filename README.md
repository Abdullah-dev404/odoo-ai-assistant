# Odoo AI Accounting Assistant

A personal chatbot for Odoo Accounting. Target: Odoo 20 on Odoo Online, through the JSON-2 API.
See [docs/architecture.md](docs/architecture.md) for the design.

**Status:** Phases 1-7 of 10 are done: the assistant answers questions in the browser. It only reads;
creating and changing records follows in Phase 8. Until Phase 9 adds rate limits,
keep the backend on your own machine (`127.0.0.1`).
There is no chat interface yet, and nothing can write to Odoo.

## 1. Prepare Odoo

External API access on Odoo Online needs a **Custom** pricing plan.

1. Create a dedicated internal user, e.g. *AI Assistant*, with Accounting rights only. Do not use
   an administrator.
2. Allow longer-lived keys. Odoo limits a normal user's API keys to **1 day** by default. With
   developer mode on, create a group (Settings > Users & Companies > Groups), set *API Keys maximum
   duration days* to at most 90, and add only the assistant user to it.
3. Log in as that user and open My Preferences > Security > **Create Read-only API Key**. Odoo then
   blocks every write itself. A normal key is needed only from Phase 8.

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

Set `ANTHROPIC_API_KEY` in `.env` (or `AI_PROVIDER=openai` with `OPENAI_API_KEY` and
`OPENAI_MODEL`). The accounting data needed for an answer is sent to that provider, which bills each
question. With the MCP server from step 3 running:

```bash
.venv/bin/python -m app.try_chat                            # chat in the terminal
.venv/bin/python -m app.try_chat "How much do customers owe us?"
.venv/bin/python -m app.check_ai                            # 11 questions: right tools and figures?
```

The web backend has logins and saved conversations. Create a user before you log in:

```bash
.venv/bin/python -m app.create_user amina                   # asks for a password
.venv/bin/uvicorn --factory app.main:create_app --port 8000
```

In development, http://127.0.0.1:8000/docs lists its endpoints.

For the web interface you need Node 22 or later. With the MCP server and the web backend running:

```bash
cd frontend
npm ci
npm run dev                 # then open http://127.0.0.1:5173
```

## 5. Test

```bash
.venv/bin/pytest            # integration tests are skipped unless configured
.venv/bin/ruff check . && .venv/bin/mypy app
```

```bash
cd frontend && npm test && npm run lint && npm run build
```

### Integration tests

These need a real Odoo that is **not production**: a duplicate of your database, or a throwaway
Community server with demo data:

```bash
docker network create odoo-it
docker run -d --name it-db --network odoo-it -e POSTGRES_USER=odoo -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres postgres:16
docker run -d --name it-odoo --network odoo-it -p 127.0.0.1:18069:8069 -e HOST=it-db -e USER=odoo -e PASSWORD=odoo odoo:20.0 odoo -d ittest -i account --with-demo
```

Create the user and keys as in step 1, export the `ODOO_TEST_*` variables listed in
`.env.example`, and run `pytest` again. One test attempts to create an entry that Odoo must refuse.
