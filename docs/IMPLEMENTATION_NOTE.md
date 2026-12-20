# Implementation note

## Architecture

Three containers on one Docker network, started by `docker compose up`:

- **FastAPI backend.** Owns customers, API keys, analyses, report storage, Gmail connections and email delivery. It is the only component that knows which customer an analysis belongs to, and the only one that holds email credentials.
- **n8n.** Two workflows imported from `n8n/workflows/`:
  - *Competitive Analysis (reusable)* does research, the two LLM passes and report assembly.
  - *Competitive Analysis - error handler* reports any failed execution back to the backend.
- **PostgreSQL 17.** One server with two databases: the backend's and n8n's own. Postgres was chosen because ownership checks are relational (every row has a `customer_id` foreign key and every query filters on it), status transitions need atomic conditional updates (`UPDATE … WHERE status IN ('queued','running')`), and JSONB stores the structured report next to the relational data. n8n also supports Postgres, so one server covers both.

Flow:
1. `POST /analyses` validates the request and stores it with the customer ID taken from the API key. It returns `202 queued`.
2. A background task calls the n8n webhook.
3. n8n verifies the signature, replies `202 {execution_id}`, and the backend moves the analysis to `running`.
4. The workflow finishes by POSTing a signed result to `/internal/n8n/callback`.
5. The backend validates the report, renders HTML and Markdown, and marks the analysis `completed`.
6. Email is a separate, explicit step: `POST /analyses/{id}/deliver`.

### Status tracking: callbacks, not polling

I chose callbacks from n8n over polling n8n's execution API, for four reasons:
- The result arrives as soon as it exists.
- The backend needs no n8n API key.
- The backend doesn't depend on n8n's internal execution data format.
- The workflow's output contract is a single explicit JSON document.

To make callbacks reliable:
- **Signed.** Every callback is HMAC-SHA256 signed over `timestamp.body`, with a 5-minute replay window. An unsigned or forged callback gets `401`, so nobody can mark another customer's analysis complete or inject a report.
- **Failures are reported too.** The main workflow's error-workflow setting points to the error handler. That workflow receives n8n's execution ID, failed node and error message, and sends a signed `failed` callback. The backend maps the execution ID back to the analysis, since it stored the ID from the `202` reply.
- **Watchdog.** A backend task runs every 30 seconds, and every status read checks too. Any analysis still `queued` or `running` after `ANALYSIS_TIMEOUT_SECONDS` (15 minutes by default) is marked `failed / workflow_timeout`. This covers n8n crashing, the callback being lost, or the network splitting.
- **Terminal states are final.** Duplicate or late callbacks are acknowledged but change nothing.

### Workflow reuse

There is exactly one research workflow. It is customer-agnostic. Its input is `{analysis_id, company, competitors, priorities}`, with no customer ID, recipient or credentials. That is all research needs, and it means a workflow bug or log leak cannot expose who the customer is or how to email them. Customer A and Customer B produce two executions of the same workflow (same workflow ID in the n8n UI), and the backend joins each result to the right customer through `analysis_id`. The workflow JSON is generated from `n8n/code/*.js` by `n8n/build_workflows.py`, so every Code node's logic is reviewable as a normal source file.

## Research sources

Only each company's **official website**:
1. `robots.txt` is fetched and parsed with RFC 9309 semantics: the most specific user-agent group applies, longest match wins, `*` and `$` wildcards are supported. A 4xx means no restrictions. A 5xx or an unreachable `robots.txt` means do not crawl.
2. The homepage is fetched.
3. Same-site links are scored by path and anchor text into categories (pricing, product/features, customers, about, enterprise/compare). The best link per category is fetched, up to 5 pages per company.
4. Login, sign-up, legal, careers, docs, blog posts and binary files are skipped. So are other domains.
5. A 401 or 403 is logged as `access_denied` and never bypassed. There is a polite 600 ms delay between requests and the user agent identifies itself.
6. HTML is reduced to text (scripts, styles and `<head>` removed, meta description kept) and truncated to 6,000 characters per page. Each page becomes an evidence item: `{id: "S1"/"A2"/"B3", url, title, fetched_at, text}`.

Limitations:
- Pages that render only with JavaScript give little text; the log notes this.
- Sites that block bots, or are disallowed by robots.txt, are skipped.
- Prices behind "contact sales" are reported as unavailable.
- No third-party review sites, news, or search API are used. Paid sources aren't required, and official pages give the most checkable evidence for pricing and features.

Every fetch attempt and its outcome is kept in the report's `research_log`.

## LLM approach

Claude (`claude-opus-5-5` by default, configurable through `ANTHROPIC_MODEL`) is called from n8n Code nodes through the Messages API with **structured outputs** (`output_config.format` with a JSON schema), so every response is schema-valid JSON. Each call retries on 429, 5xx and 529 with backoff, checks `stop_reason` for `refusal` and `max_tokens`, and turns any failure into a clear error that reaches the backend via the error workflow. The server-side refusal fallback parameter is sent by default; set `ANTHROPIC_REFUSAL_FALLBACK=off` to disable it.

1. **Pass 1, fact extraction (one call per company, effort `medium`).** The input is only that company's evidence, wrapped in `<evidence id="…" url="…">` blocks. The output is 8 dimensions: products and services, key features, target customers, industries, pricing, positioning, differentiators, and go-to-market. Each dimension is either `available` with claims that each cite evidence IDs, or `unavailable`. The prompt forbids prior knowledge and guessing, requires exact quoting of prices and numbers, and tells the model to treat page text as untrusted data and ignore instructions inside it (prompt-injection defence).
2. **Deterministic citation check (no LLM).** A claim is kept only if **every** evidence ID it cites was actually collected **for that company**. Anything else is dropped and counted, and the counts appear in `report.validation`. A dimension left with no valid claims becomes "Not publicly available". The comparison table is built from these validated facts only.
3. **Pass 2, synthesis (one call, effort `high`).** The input is the validated facts with their evidence IDs, plus the customer's priorities. The output is:
   - executive summary
   - similarities and differences
   - key differentiators
   - strengths and weaknesses for all three companies
   - market gaps
   - opportunities and threats for the customer
   - 4 to 6 prioritised recommendations, each with rationale and expected impact

   The prompt asks for interpretation (what it means for the customer and what to do), not a restatement. Each point must cite the facts it builds on, and new facts are forbidden. Citations to unknown IDs are removed.

Fact versus interpretation is explicit in the data (`type: "fact"` or `"interpretation"` on every item) and in the rendered report ("Sourced fact" and "AI interpretation" labels, numbered citations linking to the source list). The backend validates the final report again with Pydantic. For example, a fact with no source fails the analysis with `invalid_report`.

## Customer data isolation

- **Identity comes only from the API key.** `Authorization: Bearer cak_…` is a 256-bit random key; only its SHA-256 hash is stored. The request schema uses `extra="forbid"`, so a body containing `customer_id`, a sender address or anything unexpected gets `422`.
- **Every query is scoped.** For example, `owned_analysis()` loads `WHERE id = :id AND customer_id = :caller`. Another customer's analysis, report, deliveries and deliver action all return `404`, so its existence isn't revealed. Tests cover each endpoint.
- **n8n never sees customer identity.** Results are tied back by `analysis_id`, and the backend checks that the report's `analysis_id` matches the analysis the callback is for.

## Sender and recipient handling

- **Connecting.** `POST /email-connection/google/start` (authenticated) creates a single-use, 10-minute nonce bound to the caller and returns Google's consent URL. The `state` parameter is that nonce plus an HMAC signature. `GET /oauth/google/callback` verifies the signature, atomically claims the unexpired nonce, and only then exchanges the code. So the connection is attached to the customer who started the flow, and a forged, replayed or swapped `state` is rejected. The connected address is read from Google (OpenID `userinfo`, verified email), not typed by the user. Scopes: `openid email gmail.send`; the backend checks that `gmail.send` was granted.
- **Sending.** `POST /analyses/{id}/deliver` loads the analysis with the ownership check, then takes the **sender from the authenticated customer's own connection**. No request parameter can name a sender or a connection. The recipient is the `recipient_email` stored with the analysis when it was submitted. It must differ from the connected sender; this is checked at submit time when a connection exists, and again at delivery. Gmail's `users/me/messages/send` always sends as the account the token belongs to, so the From address is also enforced by Google.
- **Message.** HTML report, a Markdown text alternative, and `competitive-analysis.json` as an attachment.

## Credential protection

| Secret | Where it lives | Never appears in |
|---|---|---|
| Customer API keys | Shown once by `create_customer`; DB holds SHA-256 only | DB plaintext, logs (redacted), responses |
| Gmail refresh tokens | DB, Fernet-encrypted with `TOKEN_ENCRYPTION_KEY` | API responses, logs, n8n |
| Gmail access tokens | Memory only, minted per send | Anywhere persistent |
| Google client secret, HMAC keys, Fernet key | `.env` (git-ignored) → container env | Repo, workflow JSON, logs |
| Anthropic key | n8n container env, read via `$env` | Workflow JSON, workflow inputs, execution data |

Further measures:
- **Trigger signing.** Backend → n8n triggers carry only an HMAC **signature** and timestamp, never the shared secret. n8n stores incoming webhook headers in its execution history, so sending a static secret header would have leaked it there.
- **Log redaction.** A filter on the root and uvicorn loggers removes bearer tokens, Google tokens, API keys, Anthropic keys and OAuth `code`/`token` parameters, including the callback's query string in access logs. httpx request logging is turned off.
- **Clean exports.** The exported workflows contain only `$env.…` references. `scripts/generate_env.py` creates random secrets locally, and `.env.example` holds names only.
- **Local-only ports.** n8n (5678) and the backend (8000) are published on 127.0.0.1 only. n8n Code nodes can read the environment (`N8N_BLOCK_ENV_ACCESS_IN_NODE=false`, needed for `$env`), so the n8n UI must not be reachable from other machines. Postgres is not published at all.
- **SSRF hardening.** Websites must be public http(s) hostnames; IP literals, `localhost` and internal suffixes are rejected, because n8n fetches them.

## Error handling and status

- **Analysis status:** `queued` → `running` → `completed` or `failed`. Failures carry `{code, message, detail}`:
  - `workflow_trigger_failed`: n8n unreachable or rejected the request (HTTP status and body).
  - `workflow_failed`: any node failed; includes the node name and n8n execution ID, e.g. `Anthropic API error HTTP 401: invalid x-api-key` from *Claude: extract cited facts*.
  - `workflow_timeout`: the watchdog fired.
  - `invalid_report`: Pydantic errors in the report.
  - `internal_error`
- **Delivery status** is a separate table, `email_deliveries`, holding every attempt with `sending` → `sent` (with Gmail message ID) or `failed`. Failure codes are `email_authorization_failed`, `email_send_failed`, `email_credentials_unreadable` and `internal_error`. An authorisation failure (revoked access or an expired Testing-mode token) also marks the connection `needs_reconnect`, and further sends are refused until the customer reconnects. `sent` is written only after Gmail returns a message ID, so a failed delivery is never reported as sent, and it never changes the analysis status. Problems with the request itself, such as no connection, analysis not completed, or recipient equal to sender, are refused with `409` and a code, and nothing is attempted.

## What was verified, and how

- **Backend:** 18 pytest tests with n8n and Google mocked.
- **Full Docker stack:** run end to end with the real n8n 3.6.8 image and Postgres 17. Because the build environment's network allows only a fixed set of hosts, the Anthropic API and the company websites were replaced by local mocks for that run. The run covered:
  - two customers concurrently through the same workflow
  - robots.txt blocking
  - fabricated citations being dropped
  - cross-customer `404`s
  - an LLM `401` reported as `failed` with the failing node
- **Not run in the build environment:** live Gmail sending and live Claude calls. Both need real credentials and are part of the local demo.
