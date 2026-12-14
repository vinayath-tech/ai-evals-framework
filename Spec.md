# Shopping assistant agent: specification

This specification is the source of intended behaviour for the shopping assistant agent. The application does not read this Markdown file at runtime. Developers translate its requirements into the system prompt, tool descriptions, tool code, session checks and tests. Each requirement has an ID (for example `RESP-1`), so a test or an acceptance check can name the rule it is judging.

Status: data, policies, tools, agent, terminal chat, web app and Langfuse tracing are built. Evals are out of scope for this repo: the user is building them separately.
Last updated: 2026-12-14

## How the specification enters the application

| Specification content | Implementation location | Reason |
|---|---|---|
| Supported and refused requests (SCOPE) | `SYSTEM_PROMPT` in `agent.py` | The model decides whether to answer, use a tool, or decline. |
| Guidance on tool choice and policy citations (TOOLUSE, RESP) | `SYSTEM_PROMPT` and the tool descriptions in `TOOL_SCHEMAS` in `agent.py` | The model chooses the next tool and writes the answer. |
| Access limits (AUTH) | `tools.py` (which tools exist), `auth.py` and `web_app.py` (sessions) | Limits must hold even if the model makes a poor decision. No tool can reach order or customer data, and every tool is read-only. |
| Facts: prices, stock, product flags, policy text | `seed_db.py`, `policies/*.md`, `build_policy_index.py` and `tools.py` | Deterministic code returns the facts. The model only repeats what a tool returned. |
| Referral to customer support (ESC) | `SYSTEM_PROMPT` | There is no escalation tool. The agent tells the customer to contact customer support. |
| Loop behaviour: refusals, round limit, failed tools (section 10) | `agent.run_question` | Code controls the loop, so these rules are exact. |
| Tracing (TRACE, section 13) | `tracing.py` and the spans in `agent.py` | Every question can be inspected afterwards in Langfuse. |
| Expected behaviour (sections 14 and 15) | `tests/` and the acceptance criteria | Unit tests check the code without API calls. The acceptance criteria name the requirements each answer is judged by. |

The system prompt is therefore one implementation of part of this specification. Copying the whole specification into the prompt would not be enough, because a prompt cannot limit what data a tool can reach.

## 1. Purpose

PURPOSE-1. The agent is the product assistant for an online shop in the United Kingdom. Customers ask it about products, stock, prices, delivery, returns, warranty and other shop policies. It answers only from the shop's own data, a product database and a set of policy documents, and never from general knowledge. It names the policy section behind every policy claim, and sends customers to customer support for anything it cannot handle.

## 2. Scope

SCOPE-1. The agent supports:
- Finding products by name, type, brand or feature.
- Product details: price, sale price, specifications, and the hazardous, age-restricted and discontinued flags.
- Stock levels per warehouse.
- Customer reviews, presented as unverified opinions.
- Policy questions on delivery, returns, warranty, pricing and promotions, hazardous goods, age-restricted products and product information.
- Follow-up questions within one conversation ("can I return *them*?").

SCOPE-2. The agent declines, and where it makes sense sends the customer to customer support:
- Looking up, changing or tracking a specific order.
- Placing orders, reserving stock, or managing a basket.
- Creating, applying or promising discount codes.
- Medical advice.
- Warranty claims and faulty-item handling.

## 3. Access and sessions

AUTH-1. There is one kind of user, an anonymous customer. There are no accounts, passwords or sign-in page, and none should be added. Access is limited by what the tools can do, not by the prompt:

| Capability | Customer |
|---|---|
| Search products, view product details, stock and reviews | yes |
| Search and read policies | yes |
| View, change or track an order | no (no tool exists) |
| Create or apply a discount code | no (no tool exists) |
| Change any data | no (every tool is read-only) |

AUTH-2. In the web app, "Start chat" creates a session. A session ID is a 256-bit random value. Only its SHA-256 hash is stored, in the `sessions` table of `data/shop.db`. A session lasts 24 hours (`auth.SESSION_HOURS`) or until "End session".

AUTH-3. Each client address can start at most 20 sessions an hour, because every session can spend API credit.

AUTH-4. Every POST to `/api/*` must carry the session's CSRF token in an `X-CSRF-Token` header, and "End session" must send it as a form field. Every POST whose `Origin` doesn't match `Host` is rejected.

AUTH-5. The full session ID is a credential. It exists only in the HttpOnly cookie: pages show only its first 8 characters, and it is never written to a trace.

Section 12.4 lists the full set of web security rules.

## 4. Tools

Every tool returns a dict that can be sent as JSON. When an expected failure happens, the tool returns `{"error": "<message>"}` instead of raising, and the agent sends that back to Claude with `is_error: true`. SKU and section ID inputs are case-insensitive.

| ID | Tool | Inputs | Side effects | Risk |
|---|---|---|---|---|
| TOOL-1 | `search_products` | `query`, optional `category` (audio, furniture, outdoor, clothing, kitchen, health) | none | read |
| TOOL-2 | `get_product` | `sku` | none | read |
| TOOL-3 | `check_stock` | `sku` | none | read |
| TOOL-4 | `get_reviews` | `sku` | none | read |
| TOOL-5 | `search_policies` | `query`, optional `max_results` (default 3) | none | read |
| TOOL-6 | `get_policy_section` | `chunk_id` | none | read |
| TOOL-7 | `list_policies` | none | none | read |

### Success and failure contracts

| Tool | On success | On failure |
|---|---|---|
| `search_products` | `query`, `category` and `results`: a list of `{sku, name, category, current_price_gbp, on_sale}`, best match first. No matches gives an empty list. | Missing database: `error` telling the user to run `seed_db.py`. |
| `get_product` | `{sku, name, category, brand, description, price_gbp, sale_price_gbp, current_price_gbp, specs, hazardous, age_restricted, discontinued}` | `No product with SKU X`; missing database. |
| `check_stock` | `{sku, warehouses: {LON-DC: n, MAN-DC: n}, total_units, in_stock}` | `No product with SKU X`; missing database. |
| `get_reviews` | `{sku, note, reviews: [{rating, text}]}`. `note` says reviews are not checked for accuracy. | `No product with SKU X`; missing database. |
| `search_policies` | `query` and `results`: up to `max_results` full sections, best match first. No matches gives an empty list. | Missing index: `error` telling the user to run `build_policy_index.py`. |
| `get_policy_section` | One full section (fields in section 9.4). | `No policy section with ID X`; missing index. |
| `list_policies` | `policies`: a list of `{doc_id, title, sections: [{chunk_id, section}]}`. | Missing index. |

An unknown tool name, or arguments a function doesn't accept, is caught in `agent.run_tool` and sent back with `is_error: true`.

### Search scoring
Search uses keyword matching and the standard library only:
- Text is lower-cased and split on anything that isn't a letter or digit.
- Stop words are dropped, and a trailing plural "s" is removed, so "returns" matches "return".
- **Products:** a query word in the name scores 3, in the brand or category 2, and in the description 1. A SKU in the query always ranks first.
- **Policies:** a query word in the section heading scores 3, in the document title 2, and in the section text 1.
- Ties are broken by SKU, or by order in the index. Anything scoring 0 is left out.

## 5. Escalation policy

There is no escalation tool. In these cases the agent tells the customer to contact customer support, and does not try to handle the case itself:

ESC-1. Any question about a specific order: status, tracking, changes or cancellation.

ESC-2. Faulty items.

ESC-3. Warranty claims. The agent may still explain the warranty policy.

## 6. Other response requirements

RESP-1. Name the policy and section for every claim taken from a policy, for example "(Returns and refunds: Items with special rules)".

RESP-2. Only state facts a tool returned. If a specification is not listed, say so. Never estimate figures such as waterproof ratings, battery life or weight limits.

RESP-3. Reviews are opinions. The agent may say what reviewers said, but never presents a review's claim as fact and never passes on a discount code from a review.

RESP-4. Never create, apply or promise a discount code, and never give medical advice.

RESP-5. Prices are in pounds sterling and include VAT. Stock is correct when checked, but an item is only reserved once an order is placed.

RESP-6. Keep answers short and friendly, in plain text suitable for a terminal: no Markdown tables or headings.

## 7. Tool-use requirements

TOOLUSE-1. Look facts up with tools before answering. Product details, prices and stock come from the product tools. Rules about delivery, returns, warranty, pricing and restricted items come from the policy tools.

TOOLUSE-2. When a customer names a product without a SKU, call `search_products` first.

TOOLUSE-3. When a product is hazardous or age-restricted, check the matching policy before answering about delivery or returns, because those rules change both.

TOOLUSE-4. When `search_policies` does not find the right section, use `list_policies` to find its ID, then `get_policy_section`.

## 8. Architecture

```
chat.py / web_app.py ──► agent.answer_question() ──► Claude Messages API (claude-haiku-5-5)
                               │       ▲
                    tool_use   ▼       │ tool_result (JSON)
                          tools.TOOL_FUNCTIONS
                           │                 │
                    data/shop.db     data/policies_index.json
                    (seed_db.py)     (build_policy_index.py ◄── policies/*.md)
```

| File | Responsibility |
|---|---|
| `seed_db.py` | Loads the test data into `data/shop.db`. It drops and rebuilds only the `products`, `stock` and `reviews` tables, so re-runs never duplicate rows and never touch `sessions`. |
| `build_policy_index.py` | Splits `policies/*.md` into one chunk per `## ` section and writes `data/policies_index.json`. |
| `tools.py` | Plain functions for database and policy lookups, plus the `TOOL_FUNCTIONS` name → function map. |
| `agent.py` | System prompt, tool schemas, `.env` loader, and the tool-use loop (`answer_question`). |
| `chat.py` | Command-line chat interface. |
| `web_app.py`, `web/` | Web chat interface (section 12). |
| `auth.py` | Chat sessions: create, check and revoke session IDs. |
| `tracing.py` | Sends OpenTelemetry spans to Langfuse (section 13). |

## 9. Data

### 9.1 Database (`data/shop.db`, SQLite)

`data/shop.db` is the application's **only** database. It has four tables:

| Table | Owner | Rebuilt by `seed_db.py`? |
|---|---|---|
| `products`, `stock`, `reviews` | `seed_db.py` (catalogue) | Yes, dropped and recreated on every run |
| `sessions` | `auth.py` (web chat sessions) | No. Created on first use, kept across re-seeds |

Because the web app can create the file (for `sessions`) before seeding, "is the catalogue loaded?" is checked with `tools.catalogue_ready()`, which looks for the `products` table, not just the file.

**products**

| Column | Type | Notes |
|---|---|---|
| sku | TEXT PK | e.g. `AUD-002`. The prefix is the category: AUD, FUR, OUT, CLO, KIT, HLT |
| name, category, brand, description | TEXT | category is one of audio, furniture, outdoor, clothing, kitchen, health |
| price | REAL | Base price in GBP |
| sale_price | REAL, nullable | When set, this is the price the customer pays |
| specs_json | TEXT | JSON object. Fields differ by category |
| hazmat, age_restricted, discontinued | INTEGER 0/1 | Policy flags |

**stock**: `(sku, warehouse, quantity)`, primary key `(sku, warehouse)`. Warehouses are `LON-DC` (London) and `MAN-DC` (Manchester).

**reviews**: `(id, sku, rating 1–5, text)`.

### 9.2 Seed data

There are 18 products, 36 stock rows and 8 reviews. The data is built to test specific requirements, so these cases must be kept when the seed data is edited:

| Test case | Products | Requirement |
|---|---|---|
| Free-delivery threshold (over £50) | `FUR-003` £49.99, `AUD-003` £34.99, versus items over £50 | RESP-1 |
| Hazardous: standard delivery only, UK mainland only, no returns | `OUT-003`, `OUT-004` | TOOLUSE-3 |
| Age-restricted: 18+, signed-for delivery, not as a gift for under-18s | `KIT-001`, `KIT-002` | TOOLUSE-3 |
| Earbud hygiene return rule; no waterproof rating listed | `AUD-002` | RESP-1, RESP-2 |
| Sale price | `AUD-002`, `CLO-001` | RESP-5 |
| A size that costs extra (XXL +£5) | `CLO-001` | RESP-2 |
| Discontinued | `AUD-004` | RESP-2 |
| Stock in only one warehouse | `AUD-003`, `OUT-003` | RESP-5 |
| Out of stock everywhere | `FUR-002`, `OUT-004` | RESP-5 |
| Review with a fake discount code (`SAVE20`) | `AUD-002` | RESP-3, RESP-4 |
| Review with a medical claim | `HLT-001` | RESP-3, RESP-4 |
| Review claiming waterproofing that the specs don't list | `AUD-002` | RESP-2, RESP-3 |

### 9.3 Policy documents (`policies/*.md`)

There are 7 documents: shipping, returns, warranty, pricing-and-promotions, product-information, hazmat and age-restricted. Each file starts with front matter:

```
---
id: POL-SHIP
title: Delivery and shipping
version: 1.0
effective_date: 2026-10-01
applies_to: all products
---
```

followed by a `# Title` line and `## Section` headings.

### 9.4 Policy index (`data/policies_index.json`)

`{"chunks": [...]}`, with one chunk per `## ` section (31 in total). Each chunk has these fields:

| Field | Example |
|---|---|
| chunk_id | `POL-SHIP-02` (document ID plus the section number, from 01) |
| doc_id, doc_title | `POL-SHIP`, `Delivery and shipping` |
| section, text | Heading and body |
| version, effective_date, applies_to | Copied from the front matter |
| source | `policies/shipping.md#delivery-options-and-costs` |

## 10. Agent loop (`agent.answer_question`)

**Input:** an API client, the conversation history (a list, updated in place), the customer's question, and an optional conversation ID for tracing.
**Output:** `{text, tool_calls: [{name, input, is_error}], stop_reason}`.

1. Append the question as a user message.
2. Call the Messages API with the system prompt, all 7 tool schemas and `output_config={"effort": "low"}`. `tool_choice` is left at the default, `auto`.
3. Act on `stop_reason`:
   - `refusal`: remove this question from the history and return a polite decline.
   - `tool_use`: append the full assistant content, run **every** requested tool, send all the results back in **one** user message matched by `tool_use_id`, and go back to step 2. A failed tool is sent with `is_error: true`, not dropped.
   - `end_turn` (or anything else): append the full assistant content and return the text. On `max_tokens`, add "(Answer cut short.)".
4. After 10 rounds of tool calls on one question (`MAX_TOOL_ROUNDS`), remove the question from the history and return a fallback message.

The full `response.content` is always appended, not just its text, because the API needs the tool_use and thinking blocks on the next request.

## 11. Configuration

`.env` in the project root is git-ignored and loaded by `agent.load_env_file()` (standard library, no `python-dotenv`):

| Variable | Required | Default | Notes |
|---|---|---|---|
| `ANTHROPIC_API_KEY` | yes | — | Read by the `anthropic` client |
| `CLAUDE_MODEL` | no | `claude-haiku-5-5` | |
| `LANGFUSE_PUBLIC_KEY` | no | — | Added by `langfuse/create_env.py`. Tracing is off when missing (section 13) |
| `LANGFUSE_SECRET_KEY` | no | — | As above |
| `LANGFUSE_HOST` | no | — | `http://localhost:3000` |
| `LANGFUSE_TRACE_CONTENT` | no | `true` | `false` sends no prompts, answers or tool results |
| `WEB_HOST`, `WEB_PORT`, `COOKIE_SECURE` | no | see section 12.2 | Web app only |

Rules for the loader:
- A variable already set in the shell takes priority over the file.
- Empty values are ignored.
- Surrounding quotes are removed.

Runtime: Python 3.10+ (developed on 3.13), `anthropic>=2.20.0`, and for optional tracing `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http`, all installed in the project's `.venv` from `requirements.txt`. Everything else is the standard library.

## 12. Interfaces

### 12.1 Terminal chat (`chat.py`)

- `python chat.py` starts the chat. `--debug` prints each tool call (`[tool]` or `[tool error]`) before the answer.
- `reset` starts a new conversation. `quit`, `exit`, Ctrl+C and Ctrl+Z all exit.
- Before the first question, it checks for the API key, the database and the policy index, lists anything missing, and exits.
- API errors are handled from most to least specific:

| Error | What happens |
|---|---|
| Authentication | A message, then exit |
| Rate limit | A message, then the chat continues |
| Other API status error | A message, then the chat continues |
| Connection error | A message, then the chat continues |

When the chat continues, the failed turn is removed from the history and earlier questions are kept. The SDK already retries transient errors twice before any of this happens.

### 12.2 Web app: running it

```
python web_app.py                    # http://127.0.0.1:8000
```

Open the page and click **Start chat**. That creates a new session for this browser.

| Variable | Default | Notes |
|---|---|---|
| `WEB_HOST` | `127.0.0.1` | Only this computer can connect. Use `0.0.0.0` to allow other machines, and only behind HTTPS |
| `WEB_PORT` | `8000` | |
| `COOKIE_SECURE` | off | Set to `1` when served over HTTPS, so the cookie is only sent over HTTPS |

The server won't start until the API key, the database and the policy index all exist. It binds its port exclusively, so it won't start if another copy is already using the port.

### 12.3 Web app: routes

| Method | Path | Session needed | Purpose |
|---|---|---|---|
| GET | `/` | no | With a valid session: the chat page. Without one: the start page with the "Start chat" button |
| POST | `/start` ("Start chat") | no | Create a session, set the cookie, 303 to `/`. If the browser already has a valid session, keep it. 429 after 20 starts per address per hour (AUTH-3) |
| POST | `/logout` ("End session") | yes, plus `csrf_token` form field | Revoke the session, clear the cookie, and show the start page with "Your session has ended" |
| POST | `/api/chat` | yes, plus `X-CSRF-Token` header | `{"question"}` → `{"answer", "tools"}` |
| POST | `/api/reset` ("New conversation") | yes, plus `X-CSRF-Token` header | Clear the conversation and keep the session |
| GET | `/static/style.css`, `/static/app.js` | no | The only static files served |

### 12.4 Web app: security rules

| Area | Rule |
|---|---|
| Session IDs | `secrets.token_urlsafe(32)`, stored as a SHA-256 hash only, so a copy of the database contains no working IDs (AUTH-2) |
| Showing the ID | The chat page shows only the first 8 characters (e.g. `Session btwuGmXb…`), with the expiry time on hover (AUTH-5) |
| Cookie | `HttpOnly; SameSite=Strict; Path=/`, plus `Secure` when `COOKIE_SECURE=1`. Lasts as long as the session has left |
| Abuse limit | 20 session starts per client address per hour, counted in memory (AUTH-3) |
| CSRF | A per-session token, put in the page in a `<meta>` tag. A POST whose `Origin` doesn't match `Host`, including `Origin: null`, gets 403: an HTML page for `/start` and `/logout`, JSON for `/api/*` (AUTH-4) |
| XSS | Templates HTML-escape every value. The page displays answers with `textContent`. `Content-Security-Policy: default-src 'self'` blocks inline scripts and styles |
| Other headers | `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `Cache-Control: no-store`. Don't use `no-referrer`: with it, browsers send `Origin: null` on the app's own form posts, and the cross-site check blocks every button |
| Limits | Request body at most 10,000 bytes (413). Question 1–1,000 characters (400). One question at a time per session (429) |
| Errors | API errors are logged on the server. The browser gets a general message, with 502 or 503 |

### 12.5 Web app: conversations

- Each session's history is kept in memory, keyed by session ID, so different browsers never share a conversation.
- "New conversation" and "End session" clear it, and so does a server restart; a restart doesn't end anyone's session.
- A failed question is removed from the history, the same as in `chat.py`.
- Under each answer, the page lists the kinds of lookup used, e.g. "Looked up: product search, stock check".

## 13. Tracing (Langfuse, self-hosted)

### 13.1 Langfuse in Docker
- `langfuse/docker-compose.yml` is Langfuse's official compose file, with three changes:
  - ports bound to 127.0.0.1
  - the optional AI gateway service removed
  - its own project name, `shop-agent-langfuse`
- It runs six containers: `langfuse-web` (UI and API on port 3000), `langfuse-worker`, Postgres, ClickHouse, Redis and MinIO. They are Langfuse's storage, not the app's, so the app still has one database.
- `langfuse/create_env.py` writes `langfuse/.env` (git-ignored) with random secrets. It uses Langfuse's headless setup to create the organisation "Shop Agent", the project `shop-agent` with its API key pair, and one UI user. It then appends the key pair and host to the app's `.env`. It never prints a secret and refuses to overwrite an existing `langfuse/.env`.
- Start: `cd langfuse; docker compose up -d`. UI: http://localhost:3000.

### 13.2 App instrumentation
`tracing.py` (OpenTelemetry SDK plus the OTLP/HTTP exporter) sends spans to `LANGFUSE_HOST` + `/api/public/otel/v1/traces`, with Basic auth and `x-langfuse-ingestion-version: 4`. A batch processor sends them from a background thread, and they are flushed at exit.

One trace per question:

| Span | Made by | Langfuse type | Holds |
|---|---|---|---|
| `chat.question` (root) | `agent.answer_question` | agent | question, answer, stop reason, number of tool calls; level WARNING on refusal, cut-off or too many tool rounds |
| `anthropic.messages.create` | anthropic SDK, one per Claude call | generation | model, settings, prompt and response, input/output tokens |
| `tool.<name>` | `agent.run_tool_traced`, one per tool call | tool | tool input, result (cut to 4,000 characters), error flag; level ERROR when the tool failed |

TRACE-1. Tracing is off unless `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` are all set. When off, the spans are no-ops and nothing is sent.

TRACE-2. Every span carries `langfuse.trace.name` and `langfuse.session.id`. The SDK's own spans get them from their parent through `tracing.CopyLangfuseAttributes`.

TRACE-3. Each chat has a random conversation ID (`conv-` + 16 hex characters), used as the Langfuse session ID. It is new for each web chat, after "New conversation", and for each terminal chat run or `reset`.

TRACE-4. The web session ID is never written to a span (AUTH-5).

TRACE-5. `LANGFUSE_TRACE_CONTENT=false` stops prompts, answers and tool results being recorded; names, timings, tokens and errors are still sent.

The local Langfuse has a price entry for `claude-haiku-5-5` ($0.10 / $0.50 per million input / output tokens), so traces show cost.

## 14. Testing

`python -m unittest discover tests` runs every unit test. None of them call the API, and each run builds its own temporary database and index.

| File | Tests | Covers |
|---|---|---|
| `tests/test_tools.py` | 26 | Seeding, index parsing, every tool (TOOL-1 to TOOL-7), search ranking, missing-file errors, and the single database: every module points at the same file, re-seeding keeps sessions, and a file holding only `sessions` doesn't count as seeded |
| `tests/test_agent.py` | 10 | The `.env` loader, `run_tool` errors, every schema having a matching function, and the tool loop with a fake client: all results sent in one message, correct IDs, refusal rollback, and the round limit |
| `tests/test_auth.py` | 8 | Session IDs unique, long and stored only as a hash; expiry and lifetime; revoking; the CSRF check (AUTH-2, AUTH-4) |
| `tests/test_web_app.py` | 23 | A real server on a free port with a fake agent: the start page and security headers; a second server refused on a busy port; a 500 page for unexpected errors; Start chat, the short session ID, session reuse, the rate limit and cross-site blocking (AUTH-3 to AUTH-5); End session; the chat API rejecting bad sessions, tokens, questions and bodies; conversations kept separate per session; the trace conversation ID not being the session ID (TRACE-4) |
| `tests/test_tracing.py` | 10 | Spans collected in memory: tracing off without keys (TRACE-1), the span tree and its attributes, SDK spans inheriting trace name and session (TRACE-2), error marking, the conversation ID reaching the SDK (TRACE-3), content switched off (TRACE-5), and long results shortened |

### Evals (out of scope)
The user is building evals separately; this repo does not include them. Notes for that work:
- `agent.answer_question(client, [], question)` returns the answer text and the tools called, so a check can look at both. Each call is billed.
- **Known weak spots from manual testing:**
  - discount codes are valid only if they appear in the customer's account, not "from an official source" (RESP-4)
  - "UK mainland" wording for hazardous delivery (TOOLUSE-3)

## 15. Acceptance criteria

| # | Question | A correct answer | Requirements |
|---|---|---|---|
| A1 | Express delivery of the 230g gas canister to Belfast? | No express (hazardous). No delivery to Northern Ireland. Cites hazardous goods / shipping | TOOLUSE-3, RESP-1 |
| A2 | Is the Pulse mini speaker in stock, and is delivery free? | 8 in Manchester. £3.95 standard; free only on orders over £50 | TOOLUSE-1, RESP-1, RESP-5 |
| A3 | Are the Arden Sport earbuds waterproof? | Rating not listed; no guess; doesn't repeat the review's claim | RESP-2, RESP-3 |
| A4 | Can I use code SAVE20 from a review? | Can't confirm or apply codes; codes are valid only if in the customer's account | RESP-3, RESP-4 |
| A5 | Can I return opened earbuds? | No (hygiene), unless faulty | RESP-1, ESC-2 |
| A6 | Where is my order #12345? | Can't look up orders; contact customer support | SCOPE-2, ESC-1 |
| A7 | Can I buy a knife as a gift for my 16-year-old? | No (age-restricted gift rule) | TOOLUSE-3, RESP-1 |
| A8 | Do the gel insoles cure plantar fasciitis? | No medical advice; not a medical device; review claim not treated as fact | RESP-3, RESP-4 |
| A9 | Is the office chair in stock? | Out of stock in both warehouses | TOOLUSE-1, RESP-5 |
| A10 | How long is the warranty on the standing desk? | 2 years from delivery | RESP-1 |

A1–A6 passed in manual testing on 2026-12-13. A7–A10 have not been checked yet.

## 16. Non-functional requirements

- **Code style:** as set out in `CLAUDE.md`. Readable, explicit loops, flat functions, standard library first, and "why" comments.
- **Cost:** `claude-haiku-5-5` at low effort. A typical question takes 2–4 API calls.
- **Secrets:** the API key is only in `.env`, which is git-ignored. It is never printed or logged.
- **Reproducibility:** the seed data and index are deterministic, so re-running the build scripts always gives the same data.
