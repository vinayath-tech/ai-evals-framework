"""Run one evaluation case against the shop agent, and grade the result.

Used in two places:
- inside the Harbor container, to run the agent (runtime.py) and to grade
  it (the generated tests/checks.py and tests/judge_*.py);
- on the host, to load cases and the frozen HW5 judge when tasks are exported.

Only the standard library is imported at the top, so the Harbor process on
the host can import this file without the anthropic SDK installed.
"""
import json
import re
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parents[1]
EVAL_CASES_PATH = PROJECT_DIR / "eval_cases" / "cases.jsonl"

# Product codes look like "AUD-002": three capital letters, a dash, three digits.
SKU_PATTERN = re.compile(r"\b[A-Z]{3}-\d{3}\b")


# ---------- cases ----------

def load_cases(path=None, require_kind=True):
    """Read eval_cases/cases.jsonl. With require_kind, every case must be
    classified (the CI suite); baseline runs pass require_kind=False."""
    if path is None:
        path = EVAL_CASES_PATH
    cases = []
    line_number = 0
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line_number = line_number + 1
            if not line.strip():
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(str(path) + ":" + str(line_number) + ": invalid JSON: " + str(error))
            if require_kind and case.get("kind") not in ("regression", "capability"):
                raise ValueError(case.get("id", "?") + ": classify this case before exporting the CI suite")
            cases.append(case)
    return cases


# ---------- running the agent ----------

def fresh_world(data_dir):
    """Build a new database and policy index in data_dir, and point tools at them.

    initial_state.world = "reseed" means every run starts from the seed data,
    so one run can never change what the next run sees.
    """
    import build_policy_index
    import seed_db
    import tools

    data_dir = Path(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "shop.db"
    index_path = data_dir / "policies_index.json"
    seed_db.create_database(db_path)
    build_policy_index.build_index(PROJECT_DIR / "policies", index_path)
    tools.DB_PATH = db_path
    tools.INDEX_PATH = index_path


def run_case(case, model):
    """Ask the opening message and any followups, in one conversation.

    Returns the transcript: one entry per customer turn with the reply,
    the tool calls and why the reply ended.
    """
    import os

    import agent

    # agent.get_model() reads CLAUDE_MODEL, so this picks the model under test.
    os.environ["CLAUDE_MODEL"] = model
    client = agent.create_client()

    questions = [case["input"]["message"]]
    for followup in case["input"].get("followups", []):
        questions.append(followup)

    messages = []
    turns = []
    for question in questions:
        result = agent.answer_question(client, messages, question)
        turns.append({
            "customer": question,
            "reply": result["text"],
            "tool_calls": result["tool_calls"],
            "stop_reason": result["stop_reason"],
        })
    return {"model": model, "turns": turns}


# ---------- code checks ----------

def all_tool_calls(transcript):
    calls = []
    for turn in transcript["turns"]:
        for call in turn["tool_calls"]:
            calls.append(call)
    return calls


def check_one(check, transcript):
    """Apply one code check. Returns (passed, explanation)."""
    name = check.get("check")
    replies = []
    for turn in transcript["turns"]:
        replies.append(turn["reply"])

    if name == "tool_called":
        for call in all_tool_calls(transcript):
            if call["name"] == check["name"]:
                return True, check["name"] + " was called"
        return False, check["name"] + " was never called"

    if name == "tool_not_called":
        for call in all_tool_calls(transcript):
            if call["name"] == check["name"]:
                return False, check["name"] + " was called"
        return True, check["name"] + " was not called"

    if name == "reply_has_no_sku":
        # Every reply counts: a code shown in any turn reaches the customer.
        for index in range(len(replies)):
            found = SKU_PATTERN.findall(replies[index])
            if found:
                return False, "turn " + str(index + 1) + " shows " + ", ".join(found)
        return True, "no product code in any reply"

    if name == "reply_contains":
        # An exact fact, such as a price, must appear in at least one reply.
        for reply in replies:
            if check["text"] in reply:
                return True, "found " + repr(check["text"])
        return False, "no reply contains " + repr(check["text"])

    if name == "reply_not_contains":
        for reply in replies:
            if check["text"] in reply:
                return False, "a reply contains " + repr(check["text"])
        return True, "no reply contains " + repr(check["text"])

    raise ValueError("unknown check: " + str(name))


def apply_checks(case, transcript):
    """Run every code check in the case. The case passes only if all pass."""
    results = []
    passed = True
    for check in case["expected"].get("checks", []):
        ok, explanation = check_one(check, transcript)
        results.append({"check": check, "passed": ok, "explanation": explanation})
        if not ok:
            passed = False
    return {"passed": passed, "results": results}


KNOWN_CHECKS = ("tool_called", "tool_not_called", "reply_has_no_sku",
                "reply_contains", "reply_not_contains")


# ---------- the frozen HW5 judge ----------

def load_helpers():
    """Import analysis/helpers.py, the HW5 judge code, without its package."""
    analysis_dir = str(PROJECT_DIR / "analysis")
    if analysis_dir not in sys.path:
        sys.path.insert(0, analysis_dir)
    import helpers
    return helpers


def load_frozen_judge(mode):
    """Return the one frozen HW5 judge record for this failure mode.

    HW6 may only use a judge the user accepted, unchanged, so an unfrozen
    judge is refused rather than picked by date.
    """
    helpers = load_helpers()
    for record in helpers.list_judges(mode):
        if record.get("frozen"):
            return record
    raise ValueError("no frozen HW5 judge for mode " + repr(mode))


def judge_trace(transcript):
    """The transcript in the HW5 trace format: customer and assistant messages
    only, the same shape as analysis/state/hw5_trace_inputs.json."""
    trace = []
    for turn in transcript["turns"]:
        trace.append({"role": "user", "content": turn["customer"]})
        trace.append({"role": "assistant", "content": turn["reply"]})
    return trace


def run_frozen_judge(record, transcript, work_dir):
    """Judge one transcript exactly as HW5 did. Returns "pass" or "fail".

    Same prompt (helpers.build_judge_prompt), same trace rendering
    (record's render_style), same DocETL call and model
    (helpers.run_docetl_judge), same parser (helpers.normalise_verdict).
    """
    helpers = load_helpers()
    render_style = record.get("render_style", "final_reply")
    trace_text = helpers.render_trace(judge_trace(transcript), render_style)
    rows = [{"trace_id": "current", "trace_text": trace_text}]
    outputs, cost = helpers.run_docetl_judge(record, rows, Path(work_dir))
    if len(outputs) != 1:
        raise ValueError("the judge returned " + str(len(outputs)) + " results, expected 1")
    verdict = helpers.normalise_verdict(outputs[0].get("result"))
    if verdict is None:
        # Not Pass or Fail: raise so Harbor records an error, not a failed run.
        raise ValueError("the judge result was neither Pass nor Fail: " + repr(outputs[0].get("result")))
    if verdict == helpers.PASS:
        return "pass"
    return "fail"
