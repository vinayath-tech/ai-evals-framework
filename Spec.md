# Shopping assistant agent: specification

This specification is the source of intended behaviour for the shopping assistant agent. The application does not read this Markdown file at runtime. Developers translate its requirements into the system prompt, tool descriptions, tool code, session checks and tests. Each requirement has an ID (for example `RESP-1`), so a test can name the rule it is judging.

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
| Expected behaviour (section 8) | `tests/` and the acceptance criteria | Unit tests check the code without API calls. The acceptance criteria name the requirements each answer is judged by. |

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
| `get_policy_section` | One full section: `chunk_id`, `doc_id`, `doc_title`, `section`, `text`, `version`, `effective_date`, `applies_to` and `source`. | `No policy section with ID X`; missing index. |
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

## 8. Acceptance criteria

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
