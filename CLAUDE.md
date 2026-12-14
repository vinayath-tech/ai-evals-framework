# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

A chat agent for a shopping cart platform. Customers ask it about products, stock, delivery/shipping and returns. The agent answers from two sources only:

1. **A SQLite database** (`data/shop.db`) with seeded test products and stock.
2. **Policy documents** (`policies/*.md`). Each file has YAML-style front matter (`id`, `title`, `version`, `effective_date`, `applies_to`) and is split into sections by `## ` headings.

The agent calls Claude through the Messages API with a hand-written tool-use loop. Claude decides which tool to call; Python code runs the tool and sends the result back. Questions about a specific customer order are out of scope (the shipping policy hands them to customer support).

## Coding style rules (beginner-to-mid level)

These rules apply to all code in this repo.

- Write the project in Python.
- Prioritise readability over cleverness. Write explicit, step-by-step logic instead of dense one-liners.
- Use standard `for` and `while` loops. Prefer them over nested list/dict comprehensions, `map()`, `filter()` and `lambda`.
- Keep the architecture flat. Use simple functions and basic data structures (`list`, `dict`, `set`). Avoid custom classes, inheritance, decorators, metaclasses, generators and async/await unless strictly necessary.
- Stick to the standard library (`sqlite3`, `csv`, `json`, `pathlib`, `datetime`, `unittest`) rather than external frameworks unless requested. The agreed exceptions are the `anthropic` SDK, used only in `agent.py` to call Claude, and the OpenTelemetry SDK and exporter, used in `tracing.py`.
- Add brief "why" comments on non-obvious steps to explain the logic, not just what the syntax does.

## Planned layout

```
seed_db.py              # creates data/shop.db and inserts test data (safe to re-run)
build_policy_index.py   # splits policies/*.md into section chunks -> data/policies_index.json
tools.py                # plain functions the agent can call (DB queries, policy lookup)
agent.py                # tool definitions, system prompt, Messages API tool-use loop
chat.py                 # command-line chat loop
policies/               # policy markdown files
tests/                  # unittest tests for tools.py and the seed/index scripts
```

Evals are out of scope for this repo: the user is building their own. Don't create `evals/`, `run_evals.py` or eval scoring, and don't suggest them as a next step.

Data flow: `seed_db.py` and `build_policy_index.py` run once to build `data/`. `chat.py` takes a question, then `agent.py` sends it to Claude with the tool list. When Claude asks for a tool, `agent.py` looks the name up in a plain dict of tool name -> function in `tools.py`, runs it, and returns the result as JSON. This repeats until Claude gives a final answer.

Web app (`web_app.py`, `auth.py`, `web/`):
- Built on the standard library's `http.server`. `RequestHandler` is one of only two classes in the project, because `http.server` requires one. The other is `tracing.CopyLangfuseAttributes`, because OpenTelemetry requires span processors to be classes. Its methods only route requests; the logic lives in plain functions such as `handle_chat`.
- **No accounts and no sign-in.** This is deliberate, so don't add users, passwords or a sign-in page.
  - `/` without a valid session shows `web/start.html`, which has a "Start chat" button.
  - `POST /start` creates a session ID, sets it as an HttpOnly, SameSite=Strict cookie and redirects to `/`.
  - Each client address can start at most 20 sessions an hour (`allow_session_start`), because every session can spend API credit.
- **The app has exactly one database, `data/shop.db`.** Don't add another database file.
  - `seed_db.py` owns the `products`, `stock` and `reviews` tables, and re-seeding drops and rebuilds only those (`CATALOGUE_TABLES`).
  - `auth.py` owns the `sessions` table and creates it on first use.
  - `seed_db.DEFAULT_DB_PATH`, `tools.DB_PATH` and `auth.DB_PATH` must all name this file; a test checks this.
  - Because sessions can create the file before seeding, check `tools.catalogue_ready()` rather than whether the file exists.
- Only a SHA-256 hash of each session ID is stored. Sessions expire after 24 hours (`auth.SESSION_HOURS`).
- The chat page shows only the first 8 characters of the session ID; never render the full ID into a page.
- Every POST to `/api/*` must also send the session's CSRF token in an `X-CSRF-Token` header. "End session" (`POST /logout`) sends it as a form field and revokes the session.
- The Content-Security-Policy blocks inline scripts and styles. Keep JavaScript in `web/app.js` and CSS in `web/style.css`, and pass values to JavaScript through `<meta>` tags.
- Templates fill `{{name}}` placeholders with HTML-escaped values. `app.js` displays answers with `textContent`, never `innerHTML`.
- Only files listed in `STATIC_FILES` are served.
- Every POST is rejected if its `Origin` doesn't match `Host` (`same_origin`). For that reason `Referrer-Policy` must stay `same-origin`: `no-referrer` makes browsers send `Origin: null` on the app's own posts, which blocks every button.
- Conversation history is kept in memory per session ID (`CONVERSATIONS`), so restarting the server clears conversations but not sessions. `tests/test_web_app.py` swaps in a fake `web_app.ask_agent`, so it makes no API calls.

Tool conventions in `tools.py`:
- Every tool returns a JSON-ready dict. On failure it returns `{"error": "..."}` instead of raising, so `agent.py` can send it back with `is_error: true`.
- To add a tool, write the function, add it to `TOOL_FUNCTIONS`, and add its schema in `agent.py`.
- Search is keyword scoring with no external libraries: words are lower-cased, plurals lose their "s", and stop words are dropped.
- `tools.DB_PATH` and `tools.INDEX_PATH` are module-level so tests can point them at temp files. `tests/test_tools.py` builds its own database and index, so it never touches `data/`.
- The seed data is built to test policy rules: hazardous canisters, age-restricted knives, earbuds with no waterproof rating, a fake discount code and a medical claim in reviews, stock held in only one warehouse. Keep those cases when you edit `seed_db.py`.

## Commands

The project uses a virtual environment in `.venv` with `anthropic` 2.x. The system Python has an old 0.46 SDK that doesn't support `output_config`. Activate it first (`.\.venv\Scripts\Activate.ps1`), or run `.\.venv\Scripts\python.exe` instead of `python`. To set it up from scratch: `python -m venv .venv` then `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.

```
python web_app.py                         # web UI at http://127.0.0.1:8000 (click Start chat)
python chat.py --debug                    # terminal chat, printing each tool call
python seed_db.py                         # build the test database
python build_policy_index.py              # rebuild the policy index after editing policies/
python chat.py                            # start the chat agent
python -m unittest discover tests         # run all unit tests
python -m unittest tests.test_tools.TestTools.test_check_stock   # run one test
```

Tracing with Langfuse (`langfuse/`), self-hosted in Docker:
- `langfuse/docker-compose.yml` is Langfuse's official file with three local changes, listed at its top: ports bound to 127.0.0.1, the AI gateway service removed (Docker Compose 2.6 here can't parse it), and the project name `shop-agent-langfuse`. Keep that name, because another, unrelated Langfuse stack on this machine uses the default name `langfuse`. Both stacks use the same ports, so only one can run at a time.
- Secrets live in `langfuse/.env`, made once by `python langfuse/create_env.py`. The script also appends `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_HOST` to the app's `.env`. Don't regenerate the file while volumes exist: Postgres and ClickHouse keep their first passwords.
- Langfuse's own Postgres, ClickHouse, Redis and MinIO are Langfuse internals inside Docker. They don't count against the one-database rule.
- Start it with `cd langfuse; docker compose up -d`. The UI is at http://localhost:3000; the login is `LANGFUSE_INIT_USER_EMAIL` / `LANGFUSE_INIT_USER_PASSWORD` in `langfuse/.env`. Stop it with `docker compose stop`. `docker compose down -v` deletes all trace data.
- `tracing.py` sends OpenTelemetry spans to `http://localhost:3000/api/public/otel`. It is off unless the three `LANGFUSE_*` variables are set, and then `get_tracer()` returns a no-op tracer, so `agent.py` always opens spans without checking. `agent.create_client()` starts tracing before it builds the client, because the anthropic SDK picks up the tracer provider when the client is made. The SDK then adds its own `anthropic.messages.create` span per Claude call, with the model and tokens.
- `agent.answer_question` opens a `chat.question` span. `run_tool_traced` opens one `tool.<name>` span per tool call. Langfuse v4 filters on each span, so every span must carry `langfuse.session.id` and `langfuse.trace.name`. Our spans set them (`tracing.set_common_attributes`). The SDK's spans can't be given attributes, so `tracing.CopyLangfuseAttributes` copies both from the parent span as each span starts. Without it, the Claude-call rows show an empty Trace Name. The SDK also gets the conversation ID as `gen_ai.conversation.id`, through `client.with_options(open_telemetry=...)`. Build providers with `tracing.make_provider()` so the copy step is included.
- A chat is grouped into a Langfuse session by a random `conversation_id` (`tracing.new_conversation_id()`): `web_app.CONVERSATION_IDS` per session, and one per run or `reset` in `chat.py`. Never trace the web session ID, because it is a credential.
- Prompts, answers and tool results are recorded (SDK content mode `content`). Set `LANGFUSE_TRACE_CONTENT=false` to send only names, timings and token counts.
- Tests set `tracing.TRACER_PROVIDER` to a provider with an in-memory exporter (`tests/test_tracing.py`), so they need neither Docker nor the API.
- This Langfuse runs v4 in events-only mode: `/api/public/traces` and `/api/public/observations` return 404. Read data back with `/api/public/v2/observations` (add `fields=core,basic,usage,model` for tokens and model).

Credentials: the API key lives in `.env` (`ANTHROPIC_API_KEY=...`), which is git-ignored. Load it with a small stdlib function that reads the file line by line and sets `os.environ` (no `python-dotenv`); the `anthropic` client then picks the key up on its own. Never print or log the key. Unit tests must not call the API.

## Claude API notes

- Model: `claude-haiku-5-5` (latest Haiku), read from `CLAUDE_MODEL` in `.env`. Use `output_config={"effort": "low"}` for chat turns (Haiku 5.5 defaults to `medium`).
- Use `tool_choice` `auto` and steer from the system prompt.
- Do not send `temperature`, `top_p` or assistant prefill; non-default values are rejected.
- Check `stop_reason` before reading content: `tool_use` (run tools, loop again), `end_turn` (done), `refusal` (show a polite message; Haiku has no server-side fallback model).
- Append the full `response.content` to the message history, not just the text.
- Return every `tool_result` from one assistant turn in a single user message. A failed tool returns `is_error: true` instead of being dropped.
