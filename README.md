# Shop agent and evaluation framework

A chat agent for an online shop, plus the tooling used to evaluate it.

Customers ask the agent about products, stock, prices, delivery, returns, warranty and other shop policies. It answers only from two sources:

- a SQLite database of test products, stock and reviews (`data/shop.db`)
- the shop's policy documents (`policies/*.md`)

It cites the policy section behind each policy claim. It sends customers to customer support for anything it can't handle, such as questions about a specific order. The full intended behaviour is in [Spec.md](Spec.md).

The agent calls Claude through the Messages API with a hand-written tool-use loop. Claude picks a tool, Python runs it, and the result goes back to Claude until it gives a final answer.

## Setup

You need Python 3.12 or newer. Docker is optional and only needed for Langfuse tracing and Harbor runs.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
copy .env.example .env        # then fill in the keys
```

Use the `.venv` Python. The `anthropic` SDK must be version 2.x.

`.env` settings (the file is git-ignored, so never commit it):

| Variable | Used for |
|---|---|
| `ANTHROPIC_API_KEY`, `CLAUDE_MODEL` | The agent (e.g. `claude-haiku-5-5`) |
| `OPENAI_API_KEY` | The HW5 LLM judge (`gpt-4o-mini`) |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_HOST` | Optional tracing, written by `langfuse/create_env.py` |

Build the data once:

```powershell
python seed_db.py               # products, stock and reviews -> data/shop.db (safe to re-run)
python build_policy_index.py    # policies/*.md -> data/policies_index.json
```

Run `build_policy_index.py` again whenever you edit a policy file.

## Running the agent

```powershell
python chat.py                  # terminal chat
python chat.py --debug          # terminal chat that prints each tool call
python web_app.py               # web UI at http://127.0.0.1:8000, then click "Start chat"
```

The web app has no accounts. "Start chat" creates a session cookie that lasts 24 hours. Each client address can start up to 20 sessions an hour, because every session spends API credit.

## Project layout

| Path | Contents |
|---|---|
| `agent.py` | System prompt, tool schemas and the tool-use loop |
| `tools.py` | Read-only tool functions: product search, stock, reviews, policy lookup |
| `seed_db.py`, `build_policy_index.py` | Build `data/` |
| `policies/` | Policy documents with front matter, split into sections at `## ` headings |
| `chat.py` | Terminal chat |
| `web_app.py`, `auth.py`, `web/` | Web app built on `http.server` (sessions, CSRF, strict CSP) |
| `tracing.py`, `langfuse/` | OpenTelemetry tracing to a self-hosted Langfuse |
| `scenarios/` | Synthetic customer conversations, run against the agent to produce traces |
| `analysis/` | Error discovery review app and HW5 LLM judge calibration |
| `eval_cases/`, `replay/`, `harbor_adapter/`, `scripts/`, `tests/eval/` | HW6 evaluation cases run in CI with Harbor |
| `tests/` | Unit tests (no API calls) |

The seed data is built to exercise specific policy rules. It includes hazardous canisters, age-restricted knives, earbuds with no waterproof rating, a fake discount code and a medical claim in reviews, and stock held in only one warehouse.

## Tests

```powershell
python -m unittest discover tests
python -m unittest tests.test_tools.TestTools.test_check_stock   # one test
```

The unit tests build their own temporary database and policy index, and they stub out the agent. They need neither the API nor Docker.

## Tracing with Langfuse

Langfuse runs locally in Docker under the Compose project name `shop-agent-langfuse`.

```powershell
python langfuse/create_env.py   # once: writes langfuse/.env and adds the keys to .env
cd langfuse
docker compose up -d            # UI at http://localhost:3000
docker compose stop             # stop, keeping data
```

- **Login:** use `LANGFUSE_INIT_USER_EMAIL` and `LANGFUSE_INIT_USER_PASSWORD` from `langfuse/.env`.
- **Volumes:** don't regenerate `langfuse/.env` while the volumes exist, because the databases keep their first passwords. `docker compose down -v` deletes all trace data.
- **Ports:** the stack binds ports 3000, 3030, 5432, 6379, 8123, 9000 and 9090/9091 on 127.0.0.1. Stop any other Langfuse stack that uses these ports first.

Tracing is off unless all three `LANGFUSE_*` variables are set. Each question becomes a `chat.question` trace, with one span per Claude call and one per tool call. A conversation's traces are grouped into a Langfuse session by a random conversation ID. Prompts, answers and tool results are recorded. Set `LANGFUSE_TRACE_CONTENT=false` to send only names, timings and token counts.

## Evaluation workflow

### 1. Synthetic scenarios (`scenarios/`)

This step generates realistic customer conversations, runs them against the agent, and produces traces for review. It follows [scenarios/skill/SKILL.MD](scenarios/skill/SKILL.MD), and the dimensions are in [scenarios/dimensions.md](scenarios/dimensions.md).

```powershell
python scenarios/build_plans.py                                   # plans + answer keys from the data
python scenarios/generate.py scenarios/pilot_plans.jsonl scenarios/pilot_scenarios.jsonl   # PAID
python scenarios/validate.py scenarios/pilot_scenarios.jsonl
python scenarios/runner.py scenarios/pilot_scenarios.jsonl --output scenarios/pilot-results.jsonl   # PAID
```

Answer keys come from the database and policy index, never from a model. The model that writes the customer messages never sees them.

### 2. Error discovery (`analysis/`)

This step uses a local review app to read traces, take notes and group failures into failure modes. It follows [analysis/skill/SKILL.md](analysis/skill/SKILL.md).

```powershell
python analysis/prepare_samples.py --results scenarios/pilot-results.jsonl   # -> analysis/error_discovery_data/
python analysis/review_server.py            # http://127.0.0.1:8765
python analysis/watch_annotations.py        # optional: prints note changes
```

### 3. LLM judge calibration, HW5 (`analysis/run_judges.py`)

This step calibrates one judge for the `unrequested_information` failure mode against hand labels. The labels use a stratified dev/test split. Prompt versions are in `analysis/prompts/`, and results are in `analysis/report/`.

```powershell
python analysis/run_judges.py export-labels
python analysis/run_judges.py prepare
python analysis/run_judges.py split
python analysis/run_judges.py dev --prompt analysis/prompts/<prompt>.md          # shows model + count, stops
python analysis/run_judges.py dev --prompt analysis/prompts/<prompt>.md --yes    # PAID
python analysis/run_judges.py test --judge-id <id> --yes                         # PAID, only after freezing the judge
```

Paid steps stop and show the model and trace count until you pass `--yes`.

### 4. CI evaluation cases, HW6

[eval_cases/cases.jsonl](eval_cases/cases.jsonl) holds the cases. Each one is marked either `regression` or `capability`.

- `replay/rollout.py` runs a case against the agent and grades it.
- Code checks decide exact facts.
- Anything that needs interpretation uses the frozen HW5 judge, unchanged.

The [.github/workflows/evals.yml](.github/workflows/evals.yml) workflow runs on every pull request:

1. `scripts/export_harbor_tasks.py` turns the cases into Harbor tasks in `.harbor/tasks/`.
2. Harbor 0.23.0 runs each case five times in fresh Docker containers through `harbor_adapter.agent:ShopAgent`.
3. `scripts/summarize_harbor_job.py` writes a per-case table and applies the gate. A regression case blocks the PR if any of its runs fails. A capability case is reported but never blocks.

pass@k and pass^k are in [tests/eval/passk.py](tests/eval/passk.py). `scripts/analyze_harbor_job.py` compares pass@k after 5, 10 and 15 runs for one capability case.

The CI workflow needs repository settings:

- variable: `CLAUDE_MODEL`
- secrets: `ANTHROPIC_API_KEY` and `OPENAI_API_KEY`

Locally, Harbor is installed as a `uv tool`, not in `.venv`, because its dependencies clash with DocETL's.

## Dependencies

The project uses the standard library except for these agreed exceptions:

- `anthropic`: the Claude API, used in `agent.py` and the scenario scripts
- `opentelemetry-sdk` and the OTLP exporter: tracing
- `docetl`: judge batches in `analysis/`. The agent and web app don't import it.
