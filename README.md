# Competitive Analysis Workflow (PoC)

A FastAPI backend drives **one reusable n8n workflow** that researches a company and two competitors on their official websites, uses Claude to compare them, and returns an evidence-backed report as JSON, HTML and Markdown. The backend then emails the report **from the customer's own connected Gmail account** to a recipient the customer chose for that analysis.

The two core capabilities:

| Requirement | How it is met |
|---|---|
| Backend and n8n integration | `POST /analyses` creates a record and calls the n8n webhook (HMAC-signed). n8n replies `202` with its execution ID, then POSTs the result to a signed callback. The backend tracks `queued → running → completed / failed`, with a watchdog for executions that never report back. |
| Customer-specific email account | Each customer connects Gmail through Google OAuth (`gmail.send` scope). The refresh token is stored encrypted and bound to that customer. At send time the sender is looked up from the authenticated customer only; nothing in a request can choose it. |

More detail on design decisions: [docs/IMPLEMENTATION_NOTE.md](docs/IMPLEMENTATION_NOTE.md).

```mermaid
sequenceDiagram
    participant C as Customer (API key)
    participant B as FastAPI backend
    participant DB as Postgres
    participant N as n8n (reusable workflow)
    participant W as Official websites
    participant L as Claude API
    participant G as Gmail API

    C->>B: POST /analyses (company, 2 competitors, priorities, recipient)
    B->>DB: analysis(customer_id from API key, status=queued)
    B->>N: webhook (analysis_id + research inputs, HMAC-signed)
    N-->>B: 202 {execution_id}  -> status=running
    N->>W: robots.txt, homepage, pricing/product/about pages
    N->>L: pass 1: cited facts per company (structured JSON)
    N->>N: drop claims citing evidence that was not collected
    N->>L: pass 2: interpretation and recommendations
    N->>B: signed callback {analysis_id, report}
    B->>DB: validate, render HTML/Markdown, status=completed
    C->>B: POST /analyses/{id}/deliver
    B->>G: send as the customer's connected Gmail -> recipient
    B->>DB: email_delivery(status=sent, gmail message id) or failed
```

## Repository layout

```
backend/                 FastAPI app (Python 3.12)
  app/routers/           analyses, email connection + OAuth callback, n8n callback
  app/services/          n8n trigger, Gmail OAuth/send, delivery, report validation/rendering
  app/templates/         report HTML (email-safe) and Markdown templates
  tests/                 pytest suite (isolation, signatures, OAuth state, delivery, watchdog)
n8n/
  code/*.js              source of every n8n Code node (reviewable)
  build_workflows.py     inlines code/*.js into the importable workflow JSON
  workflows/             exported workflows: main + error handler (no secrets inside)
postgres/init/           creates the n8n database next to the app database
samples/                 example analysis requests for Customer A and Customer B
scripts/                 generate_env.py (random secrets), demo.sh (curl walkthrough)
docs/IMPLEMENTATION_NOTE.md
```

## Setup

Prerequisites: Docker with Compose v2, Python 3 (only for `scripts/generate_env.py`), `curl` and `jq`, a Google Cloud project, and an Anthropic API key.

### 1. Google OAuth client (Gmail)

1. In Google Cloud Console, create or choose a project and **enable the Gmail API**.
2. **OAuth consent screen**: user type *External*, publishing status *Testing*. Add these scopes: `openid`, `.../auth/userinfo.email`, `.../auth/gmail.send`.
3. **Test users**: add both sender Gmail accounts (Customer A's and Customer B's).
4. **Credentials → Create OAuth client ID → Web application**. Authorised redirect URI: `http://localhost:8000/oauth/google/callback`.
5. Copy the client ID and secret into `.env` (next step).

Limitations of Testing mode: only listed test users can connect, Google shows an "unverified app" warning, and refresh tokens for apps in Testing status expire after about 7 days (per Google's OAuth documentation; check it for current rules). After that, reconnect the account.

### 2. Environment

```bash
python3 scripts/generate_env.py
```

This writes `.env` with random values for every internal secret. Then edit `.env` and fill in `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `ANTHROPIC_API_KEY`. `.env` is git-ignored. Never commit it.

| Variable | Used by | Purpose |
|---|---|---|
| `POSTGRES_USER`, `POSTGRES_PASSWORD` | postgres, backend, n8n | Database credentials |
| `TOKEN_ENCRYPTION_KEY` | backend | Fernet key that encrypts Gmail refresh tokens at rest |
| `OAUTH_STATE_SECRET` | backend | Signs the OAuth `state` parameter |
| `N8N_WEBHOOK_SECRET` | backend, n8n | HMAC key for backend → n8n trigger requests |
| `N8N_CALLBACK_SECRET` | backend, n8n | HMAC key for n8n → backend callbacks |
| `N8N_ENCRYPTION_KEY` | n8n | n8n's own encryption key |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` | backend | Google OAuth web client |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_MODEL` | n8n | Claude access (default model `claude-opus-5-5`) |
| `ANTHROPIC_REFUSAL_FALLBACK` | n8n | `default` sends the server-side refusal fallback parameter; `off` disables it |
| `ANALYSIS_TIMEOUT_SECONDS` | backend | Watchdog limit (default 900) |
| `RESEARCH_MAX_PAGES_PER_COMPANY`, `RESEARCH_MAX_CHARS_PER_PAGE` | n8n | Crawl limits (default 5 pages, 6000 characters each) |

### 3. Start the stack

```bash
docker compose up --build -d
docker compose ps        # n8n-init should show "exited (0)"
```

This starts:
- Postgres 17, holding two databases: `competitive_analysis` and `n8n`.
- A one-shot `n8n-init` container that imports both workflows from `n8n/workflows/` and publishes them.
- n8n at http://localhost:5678. The UI is only needed to look at executions; create the owner account on first visit.
- The backend at http://localhost:8000, with interactive API docs at http://localhost:8000/docs.

Tables are created on startup. There are no migrations; this is a proof of concept.

### 4. Create the two customers

```bash
docker compose exec backend python -m app.scripts.create_customer "Customer A"
docker compose exec backend python -m app.scripts.create_customer "Customer B"
```

Each command prints an `api_key=cak_...` value **once**. Only its SHA-256 hash is stored. Export them:

```bash
export KEY_A=cak_...   # Customer A
export KEY_B=cak_...   # Customer B
```

### 5. Connect each customer's Gmail (sender account)

```bash
curl -s -X POST localhost:8000/email-connection/google/start -H "Authorization: Bearer $KEY_A" | jq -r .authorization_url
```

Open the URL in a browser, sign in as **Customer A's Gmail**, and approve. The callback page confirms which address was connected. Repeat with `$KEY_B` and Customer B's Gmail. A private browser window makes it easy to switch Google accounts. Check the result:

```bash
curl -s localhost:8000/me -H "Authorization: Bearer $KEY_A" | jq
```

## Using the API

All customer endpoints need `Authorization: Bearer <customer API key>`.

| Method and path | Purpose |
|---|---|
| `GET /me` | Caller's customer record and connected sender (never tokens) |
| `POST /email-connection/google/start` | Returns the Google consent URL bound to the caller |
| `GET /oauth/google/callback` | OAuth redirect target. Identifies the customer from the signed, single-use `state` |
| `GET /email-connection` / `DELETE /email-connection` | Show or disconnect (and revoke) the sender account |
| `POST /analyses` | Submit an analysis (`202`, status `queued`) |
| `GET /analyses` / `GET /analyses/{id}` | Status, error and latest email delivery |
| `GET /analyses/{id}/report?format=json\|html\|markdown` | The report (`409` until completed) |
| `POST /analyses/{id}/deliver` | Email the report from the caller's Gmail to the analysis recipient |
| `GET /analyses/{id}/deliveries` | All delivery attempts (sent / failed, Gmail message ID, error) |
| `POST /internal/n8n/callback` | n8n only. Requires an HMAC signature |

Submit an analysis (edit the recipient address in the sample first):

```bash
curl -s -X POST localhost:8000/analyses \
  -H "Authorization: Bearer $KEY_A" -H 'content-type: application/json' \
  -d @samples/customer_a_request.json | jq
```

```json
{ "id": "3f0c...", "status": "queued", "links": { "self": "/analyses/3f0c...", "deliveries": "/analyses/3f0c.../deliveries" } }
```

Poll until `completed`. A run usually takes a few minutes, most of it the two Claude passes.

```bash
curl -s localhost:8000/analyses/$ID -H "Authorization: Bearer $KEY_A" | jq '{status, error, delivery}'
curl -s "localhost:8000/analyses/$ID/report?format=html" -H "Authorization: Bearer $KEY_A" > report.html
```

Send it:

```bash
curl -s -X POST localhost:8000/analyses/$ID/deliver -H "Authorization: Bearer $KEY_A" | jq
```

```json
{ "status": "sent", "from_address": "customer.a@gmail.com", "to_address": "manager.a@example.com", "provider_message_id": "18c9...", "error": null }
```

Request body fields: `company` (`name`, `website`, optional `description`), exactly two `competitors` (`name`, `website`), optional `priorities` (any of `pricing`, `features`, `positioning`, `target_customers`, `go_to_market`, `strengths_weaknesses`), and `recipient_email`. Unknown fields such as `customer_id` or `sender` are rejected with `422`. Websites must be public http(s) hostnames: IP addresses, `localhost` and internal names are rejected, because n8n fetches them.

## Demo walkthrough

`scripts/demo.sh` runs the whole demonstration with curl once both customers have connected Gmail and the recipient addresses in `samples/` are filled in:

```bash
KEY_A=$KEY_A KEY_B=$KEY_B ./scripts/demo.sh
```

It shows:
1. Both customers and their connected sender addresses.
2. Two different analyses submitted through the same backend. In the n8n UI, both executions belong to the single workflow *Competitive Analysis (reusable)*.
3. Status polling.
4. Customer A requesting Customer B's report or delivery and getting `404`.
5. Each report emailed from its own customer's Gmail. As evidence, check the *Sent* folder of each Gmail account and the recipient inboxes; the Gmail message ID is stored in the delivery record.

### Failure demonstrations

| Scenario | How to trigger | What the API shows |
|---|---|---|
| LLM API failure | Set `ANTHROPIC_API_KEY=invalid` in `.env`, run `docker compose up -d n8n`, submit an analysis | `status: failed`, `error.code: workflow_failed`, `error.message: "[extract …] Anthropic API error HTTP 401: …"`, `error.detail.node` = the n8n node that failed |
| n8n down | `docker compose stop n8n`, submit an analysis | `status: failed`, `error.code: workflow_trigger_failed` ("n8n is unreachable") |
| n8n dies mid-run | Stop n8n while an analysis is `running` | After `ANALYSIS_TIMEOUT_SECONDS`, the watchdog sets `status: failed`, `error.code: workflow_timeout` |
| Email authorisation revoked | Remove the app at https://myaccount.google.com/permissions for that Gmail, then call `/deliver` | Delivery `status: failed`, `error.code: email_authorization_failed`. **The analysis stays `completed`.** The connection becomes `needs_reconnect` and further sends are refused (`409`) until the customer reconnects |
| Recipient equals sender | Submit with `recipient_email` set to the connected Gmail address | `422` on submit (or `409 recipient_is_sender` on deliver) |

A delivery is recorded as `sent` only after Gmail returns a message ID. Any exception results in `failed` with the reason.

## Tests

```bash
cd backend
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q
```

The suite (18 tests, SQLite, n8n and Google mocked) covers:
- Customer isolation (`404` across customers).
- Rejection of body fields that try to pick a customer or sender.
- HMAC callback verification and replay window.
- Report validation: a fact without a source, or a report for another analysis, fails the run.
- OAuth `state` signing, single use and tampering.
- Correct sender per customer.
- Gmail failure kept separate from analysis status.
- Watchdog timeout and log redaction.

To change n8n logic, edit `n8n/code/*.js`, then run `python3 n8n/build_workflows.py` and `docker compose up -d --force-recreate n8n-init n8n`.

## Known limitations

- Research uses official websites only, with no search or news API. Sites that render content only with JavaScript, or that block bots, give little or no text; that is logged in the report's `research_log` and the affected cells show "Not publicly available".
- Google OAuth in Testing mode: test users only, an unverified-app warning, and roughly 7-day refresh tokens (see setup step 1).
- One sender account per customer, Gmail only.
- No migrations, no rate limiting and no API-key rotation endpoint: proof-of-concept scope.
- The model and API version are configurable (`ANTHROPIC_MODEL`, `ANTHROPIC_VERSION`). Cost per analysis depends on page sizes; it is roughly four Claude calls per run.
