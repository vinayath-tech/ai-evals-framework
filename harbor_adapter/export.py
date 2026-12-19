"""Turn eval_cases/cases.jsonl into Harbor task folders (.harbor/tasks/<case id>/).

Each task folder holds:
    task.toml           Harbor settings (timeouts, judge key for the verifier)
    instruction.md      a readable description of the case
    environment/        Dockerfile + a copy of the shop agent and case.json
    tests/              Reward Kit checks: checks.py (code checks) and one
                        judge_<mode>.py per accepted HW5 judge, plus test.sh

The Harbor process imports this file on the host, so it uses only the
standard library.
"""
import json
import re
import shutil
import tempfile
from pathlib import Path

from replay.rollout import EVAL_CASES_PATH, KNOWN_CHECKS, load_cases, load_frozen_judge

PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = PROJECT_DIR / ".harbor" / "tasks"
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

# What the container needs to run and grade the agent.
SOURCE_FILES = ("agent.py", "tools.py", "tracing.py", "seed_db.py", "build_policy_index.py")
SOURCE_FOLDERS = ("policies", "replay", "harbor_adapter")

# Five runs can only give these pass rates.
FIVE_RUN_RATES = (0.0, 0.2, 0.4, 0.6, 0.8)

# Pinned so every run grades with the same Reward Kit and DocETL as HW5.
REWARDKIT = "harbor-rewardkit==0.2.1"
DOCETL = "docetl==0.3.0"


def provider_key(model):
    """The environment variable holding the API key for a model, or None."""
    if model.startswith("claude-") or model.startswith("anthropic/"):
        return "ANTHROPIC_API_KEY"
    if model.startswith("gpt-") or model.startswith("openai/") or re.match(r"^o\d", model):
        return "OPENAI_API_KEY"
    if model.startswith("gemini") or model.startswith("gemini/"):
        return "GEMINI_API_KEY"
    return None


def toml_string(value):
    # A JSON string is also a valid TOML basic string.
    return json.dumps(value, ensure_ascii=False)


# ---------- validation ----------

def validate_case(case, seen, baseline=False):
    case_id = str(case.get("id", ""))
    if not SAFE_NAME.fullmatch(case_id):
        raise ValueError("case id must be safe for a folder name: " + repr(case_id))
    if case_id in seen:
        raise ValueError("duplicate case id: " + case_id)
    seen.add(case_id)

    kind = case.get("kind")
    if baseline:
        # A baseline run is what decides the classification, so it must not exist yet.
        if kind is not None:
            raise ValueError(case_id + ": remove kind before the baseline run")
        if "baseline_pass_rate" in case:
            raise ValueError(case_id + ": remove baseline_pass_rate before the baseline run")
    else:
        if kind not in ("regression", "capability"):
            raise ValueError(case_id + ": kind must be regression or capability")
        if kind == "capability":
            if "baseline_pass_rate" not in case:
                raise ValueError(case_id + ": capability cases need baseline_pass_rate")
            if case["baseline_pass_rate"] not in FIVE_RUN_RATES:
                raise ValueError(case_id + ": baseline_pass_rate must come from five runs")

    if not SAFE_NAME.fullmatch(str(case.get("mode", ""))):
        raise ValueError(case_id + ": mode must be safe for a file name")
    case_input = case.get("input", {})
    for key in ("role", "message"):
        if key not in case_input:
            raise ValueError(case_id + ": input is missing " + key)
    initial_state = case.get("initial_state", {})
    if initial_state.get("world") != "reseed":
        raise ValueError(case_id + ": only initial_state.world = 'reseed' is supported")
    if initial_state.get("fixture") is not None:
        raise ValueError(case_id + ": named fixtures are not supported")

    expected = case.get("expected", {})
    if not expected.get("assertions"):
        raise ValueError(case_id + ": expected.assertions cannot be empty")
    if not expected.get("checks") and not expected.get("judges"):
        raise ValueError(case_id + ": add at least one code check or accepted judge")
    for check in expected.get("checks", []):
        if check.get("check") not in KNOWN_CHECKS:
            raise ValueError(case_id + ": unknown check " + repr(check.get("check")))
    for mode, verdict in expected.get("judges", {}).items():
        if verdict not in ("pass", "fail"):
            raise ValueError(case_id + ": judge expectation for " + mode + " must be pass or fail")


def validate_suite(cases):
    """The handout's rules for the final CI set."""
    if len(cases) < 10:
        raise ValueError("the final evaluation set needs at least 10 cases")
    modes = set()
    kinds = set()
    for case in cases:
        modes.add(case["mode"])
        kinds.add(case["kind"])
    if len(modes) < 2:
        raise ValueError("the final evaluation set must cover at least two failure modes")
    if kinds != {"regression", "capability"}:
        raise ValueError("the final evaluation set needs a regression and a capability case")


# ---------- file contents ----------

def task_toml(case, judges):
    lines = [
        'schema_version = "1.4"',
        "",
        "[task]",
        "name = " + toml_string("shop-agent/evals__" + case["id"]),
        'version = "1.0.0"',
        "description = " + toml_string(case["expected"]["assertions"][0]),
        'keywords = ["shop-agent", "agent-evals", "rewardkit"]',
        "",
        "[metadata]",
        "case_id = " + toml_string(case["id"]),
        "kind = " + toml_string(case.get("kind", "unclassified")),
        "mode = " + toml_string(case["mode"]),
        "",
        "[verifier]",
        # Installing the verifier's packages can be slow on a cold cache.
        "timeout_sec = 600.0",
    ]
    # The verifier calls the judge, so it needs the judge provider's key.
    # "${NAME}" tells Harbor to copy it from the host; the value never lands in a file.
    keys = []
    for judge in judges:
        key = provider_key(judge["judge_model"])
        if key and key not in keys:
            keys.append(key)
    keys.sort()
    if keys:
        lines.append("")
        lines.append("[verifier.env]")
        for key in keys:
            lines.append(key + ' = "${' + key + '}"')
    lines.extend([
        "",
        "[agent]",
        "timeout_sec = 600.0",
        "",
        "[environment]",
        'network_mode = "public"',
        "build_timeout_sec = 900.0",
        "cpus = 2",
        "memory_mb = 4096",
        "storage_mb = 8192",
        "",
        "[[artifacts]]",
        'source = "/app/shop-result.json"',
    ])
    return "\n".join(lines) + "\n"


def instruction_md(case):
    lines = [
        "Run shop agent evaluation case `" + case["id"] + "`.",
        "",
        "Opening request: " + case["input"]["message"],
    ]
    followups = case["input"].get("followups", [])
    if followups:
        lines.append("")
        lines.append("Scripted followups:")
        for index in range(len(followups)):
            lines.append(str(index + 1) + ". " + followups[index])
    return "\n".join(lines) + "\n"


CHECKS_PY = '''import json
import sys
from pathlib import Path

from rewardkit import criterion

sys.path.insert(0, "/app")
from replay.rollout import apply_checks


@criterion
def shop_code_checks(workspace: Path) -> bool:
    case = json.loads((workspace / "case.json").read_text(encoding="utf-8"))
    evidence = json.loads((workspace / "shop-result.json").read_text(encoding="utf-8"))
    outcome = apply_checks(case, evidence["transcript"])
    # Printed so the trial log shows which check failed.
    print(json.dumps(outcome["results"], ensure_ascii=False))
    return bool(outcome["passed"])
'''


def judge_py(mode, expected):
    """A Reward Kit criterion that runs the frozen HW5 judge unchanged.

    The judge record (prompt, model, render style) sits beside this file as
    judge_<mode>.json, copied from analysis/state/judges/ at export time.
    """
    template = '''import json
import sys
import tempfile
from pathlib import Path

from rewardkit import criterion

sys.path.insert(0, "/app")
from replay.rollout import run_frozen_judge

RECORD_PATH = Path(__file__).with_name("judge___MODE__.json")
EXPECTED = __EXPECTED__


@criterion
def shop_judge___MODE__(workspace: Path) -> bool:
    record = json.loads(RECORD_PATH.read_text(encoding="utf-8"))
    evidence = json.loads((workspace / "shop-result.json").read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="shop-judge-") as work_dir:
        verdict = run_frozen_judge(record, evidence["transcript"], work_dir)
    print(record["judge_id"] + " verdict: " + verdict + " (expected " + EXPECTED + ")")
    return verdict == EXPECTED
'''
    text = template.replace("__MODE__", mode)
    text = text.replace("__EXPECTED__", repr(expected))
    return text


def reward_toml(judge_names):
    # all-pass: the run passes only if every code check and every judge passes.
    weights = ["checks = 1.0"]
    for name in judge_names:
        weights.append(toml_string(name) + " = 1.0")
    return "\n".join([
        "[scoring.checks]",
        'aggregation = "all-pass"',
        "",
        "[[reward]]",
        'name = "reward"',
        'aggregation = "all-pass"',
        "weights = { " + ", ".join(weights) + " }",
        "",
    ])


def dockerfile():
    return '''FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

ENV UV_LINK_MODE=copy

# Install the verifier's packages once, when the image is built. tests/test.sh
# runs the same uvx command, so each trial reuses this cache instead of
# downloading them again. This layer is the same for every task, so Docker
# builds it only once.
RUN uvx --from '__REWARDKIT__' --with '__DOCETL__' rewardkit --help > /dev/null

WORKDIR /app
# The agent's own packages (anthropic, OpenTelemetry), without DocETL.
COPY shop/requirements-agent.txt /app/
RUN uv venv /app/.venv && uv pip install --python /app/.venv/bin/python -r /app/requirements-agent.txt
COPY shop/ /app/
'''.replace("__REWARDKIT__", REWARDKIT).replace("__DOCETL__", DOCETL)


def agent_requirements():
    """requirements.txt without DocETL: the agent never imports it, and the
    verifier gets its own pinned copy through uvx."""
    lines = []
    with open(PROJECT_DIR / "requirements.txt", encoding="utf-8") as handle:
        for line in handle:
            text = line.strip()
            if text == "" or text.startswith("#"):
                continue
            if text.lower().startswith("docetl"):
                continue
            lines.append(text)
    return "\n".join(lines) + "\n"


# ---------- writing tasks ----------

def copy_folder(source, destination):
    for path in source.rglob("*"):
        if path.is_dir() or "__pycache__" in path.parts:
            continue
        target = destination / path.relative_to(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def copy_runtime(app):
    app.mkdir(parents=True)
    for name in SOURCE_FILES:
        shutil.copy2(PROJECT_DIR / name, app / name)
    for name in SOURCE_FOLDERS:
        copy_folder(PROJECT_DIR / name, app / name)
    # Only the HW5 judge helpers, not the review app or its saved data.
    (app / "analysis").mkdir()
    shutil.copy2(PROJECT_DIR / "analysis" / "helpers.py", app / "analysis" / "helpers.py")
    (app / "analysis" / "__init__.py").write_text("", encoding="utf-8")
    (app / "requirements-agent.txt").write_text(agent_requirements(), encoding="utf-8")


def write_task(root, case):
    task_dir = root / case["id"]
    environment = task_dir / "environment"
    tests = task_dir / "tests"
    environment.mkdir(parents=True)
    tests.mkdir()

    judges = []
    judge_names = []
    for mode, expected in case["expected"].get("judges", {}).items():
        record = load_frozen_judge(mode)
        judges.append(record)
        name = "judge_" + mode
        judge_names.append(name)
        (tests / (name + ".py")).write_text(judge_py(mode, expected), encoding="utf-8")
        (tests / (name + ".json")).write_text(
            json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    (task_dir / "task.toml").write_text(task_toml(case, judges), encoding="utf-8")
    (task_dir / "instruction.md").write_text(instruction_md(case), encoding="utf-8")
    (environment / "Dockerfile").write_text(dockerfile(), encoding="utf-8")
    (tests / "checks.py").write_text(CHECKS_PY, encoding="utf-8")
    (tests / "reward.toml").write_text(reward_toml(judge_names), encoding="utf-8")
    # newline="\n": the container runs this with /bin/sh, which breaks on Windows line endings.
    with open(tests / "test.sh", "w", encoding="utf-8", newline="\n") as handle:
        handle.write("#!/bin/sh\nset -eu\n"
                     "uvx --from '" + REWARDKIT + "' --with '" + DOCETL + "' rewardkit /tests\n")
    (tests / "test.sh").chmod(0o755)

    app = environment / "shop"
    copy_runtime(app)
    (app / "case.json").write_text(json.dumps(case, indent=2, ensure_ascii=False) + "\n",
                                   encoding="utf-8")


def export_tasks(cases_path=None, output_dir=DEFAULT_OUTPUT, baseline=False, case_ids=None,
                 require_suite=True):
    """Write one Harbor task per case, replacing the output folder.

    baseline=True exports unclassified cases for their five baseline runs.
    Otherwise every case must be classified and the set must meet the suite rules.
    """
    cases = load_cases(cases_path or EVAL_CASES_PATH, require_kind=False)
    if case_ids is not None:
        selected = []
        found = set()
        for case in cases:
            if case.get("id") in case_ids:
                selected.append(case)
                found.add(case.get("id"))
        missing = sorted(set(case_ids) - found)
        if missing:
            raise ValueError("unknown case id(s): " + ", ".join(missing))
        cases = selected
    if not cases:
        raise ValueError("the evaluation case set is empty")

    seen = set()
    for case in cases:
        validate_case(case, seen, baseline=baseline)
    if not baseline and require_suite:
        validate_suite(cases)

    output_dir = Path(output_dir).resolve()
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    # Build in a temporary folder first, so a failed export never leaves half a task set.
    with tempfile.TemporaryDirectory(dir=output_dir.parent) as temp:
        generated = Path(temp) / "tasks"
        generated.mkdir()
        for case in cases:
            write_task(generated, case)
        if output_dir.exists():
            shutil.rmtree(output_dir)
        generated.replace(output_dir)

    paths = []
    for case in cases:
        paths.append(output_dir / case["id"])
    return paths
