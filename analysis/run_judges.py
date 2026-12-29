"""HW5: calibrate an LLM judge for one failure mode against your labels.

Steps (run from the project folder with the venv's python):

    python analysis/run_judges.py export-labels      # Label tab -> state/hw5_labels/<mode>.jsonl (free)
    python analysis/run_judges.py prepare             # traces -> state/hw5_trace_inputs.json (free)
    python analysis/run_judges.py split               # 4 / 8 / 8 stratified split, once (free)
    python analysis/run_judges.py dev --prompt analysis/prompts/unrequested_information-v0.txt
                                                      # shows model + trace count, then stops
    python analysis/run_judges.py dev --prompt ... --yes   # PAID: runs the dev split
    python analysis/run_judges.py test --judge-id <id>      # shows what would run, then stops
    python analysis/run_judges.py test --judge-id <id> --yes  # PAID: freezes the judge, runs test once
    python analysis/run_judges.py status               # labels, split counts, judges (free)

Paid commands never run without --yes, so each batch needs a deliberate go-ahead.

Demo settings (agreed with the user): 20 labelled traces, split 4 train /
8 dev / 8 test, judge model gpt-4o-mini. The handout's larger counts
(30 Pass + 30 Fail, min 10 per class) are deliberately not used.
"""

import argparse
import json
import os
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from analysis import helpers  # noqa: E402

MODE = "unrequested_information"
JUDGE_MODEL = "gpt-4o-mini"
SPLIT_COUNTS = (4, 8, 8)
SPLIT_SEED = 7
MIN_PER_CLASS = 1
BATCH_SIZE = 10

# The HW4 traces the review app was built from.
TRACE_SOURCE = PROJECT_DIR / "scenarios" / "pilot-results.jsonl"

# The failure definition says whether a detail was *requested* depends on the
# conversation, not on tool output, so tool calls stay out of the judge input.
# Set to True if you change that boundary rule.
INCLUDE_TOOL_MESSAGES = False


def load_env():
    """Read .env into os.environ (stdlib only, same format as agent.py).
    Values are never printed."""
    env_path = PROJECT_DIR / ".env"
    if not env_path.exists():
        return
    with open(env_path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            name = name.strip()
            value = value.strip().strip('"').strip("'")
            if name and name not in os.environ:
                os.environ[name] = value


# ---------------------------------------------------------------------------
# Part B: inputs and split
# ---------------------------------------------------------------------------

def trace_messages(result):
    """One conversation -> list of messages with role and text/tool data.

    Only what the conversation contains: no scenario metadata, labels or
    review notes, because those would leak the answer to the judge.
    """
    messages = []
    for turn in result.get("turns", []):
        messages.append({"role": "user", "content": turn.get("user_message") or ""})
        if INCLUDE_TOOL_MESSAGES:
            for call in turn.get("tool_calls", []):
                messages.append({"role": "tool", "name": call.get("name"),
                                 "input": call.get("input", {}), "result": call.get("result", "")})
        messages.append({"role": "assistant", "content": turn.get("answer") or ""})
    return messages


def prepare_inputs():
    """Write state/hw5_trace_inputs.json: one record per labelled conversation.

    Refuses to rewrite the file once a judge exists, because every prompt
    version must be scored on the same inputs.
    """
    if helpers.TRACE_INPUTS_PATH.exists() and helpers.list_judges(MODE):
        print("Kept", helpers.TRACE_INPUTS_PATH, "unchanged: judges already use it.")
        return helpers.read_json(helpers.TRACE_INPUTS_PATH)

    labels = helpers.load_labels(MODE)
    records = []
    found = set()
    for result in helpers.read_jsonl(TRACE_SOURCE):
        if result["id"] not in labels:
            continue
        records.append({"trace_id": result["id"], "trace": trace_messages(result)})
        found.add(result["id"])

    missing = []
    for trace_id in labels:
        if trace_id not in found:
            missing.append(trace_id)
    if missing:
        raise ValueError("Labels with no trace in " + str(TRACE_SOURCE) + ": " + ", ".join(sorted(missing)))

    helpers.write_json(helpers.TRACE_INPUTS_PATH, records)
    print("Wrote", len(records), "judge inputs (one per labelled trace) to", helpers.TRACE_INPUTS_PATH)
    return records


def split_data(mode=MODE):
    """Split the labels 4 / 8 / 8 (train / dev / test), stratified, seed 7."""
    records = helpers.read_json(helpers.TRACE_INPUTS_PATH)
    if records is None:
        raise FileNotFoundError("Run prepare first.")
    eligible = []
    for record in records:
        eligible.append(record["trace_id"])
    result = helpers.split_labels(mode, counts=SPLIT_COUNTS, seed=SPLIT_SEED,
                                  min_per_class=MIN_PER_CLASS, eligible_trace_ids=eligible)
    print("Split (seed " + str(result["seed"]) + "):")
    for name in helpers.SPLIT_NAMES:
        counts = result["class_counts"][name]
        print("  " + name.ljust(5), str(len(result["splits"][name])).rjust(2), "traces:",
              counts["pass"], "Pass,", counts["fail"], "Fail")
    print("Training traces (prompt examples come only from these):", ", ".join(result["splits"]["train"]))
    return result


# ---------------------------------------------------------------------------
# Parts C and D: development runs and the final test
# ---------------------------------------------------------------------------

def show_batch_plan(split, prompt_label, count):
    print("Paid batch plan")
    print("  judge model :", JUDGE_MODEL)
    print("  split       :", split)
    print("  traces      :", count, "(one model call each)")
    print("  prompt      :", prompt_label)


def run_development(mode, prompt_path, confirmed=False, render_style="final_reply"):
    """Register the prompt, run it on the dev split and save the metrics."""
    prompt_text = Path(prompt_path).read_text(encoding="utf-8")
    dev_ids = helpers.split_ids("dev")
    if not confirmed:
        show_batch_plan("dev", prompt_path + " (trace shown as: " + render_style + ")", len(dev_ids))
        print("Not run. Add --yes once the user has approved this batch.")
        return None

    load_env()
    if not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY is not set (add it to .env).")
    record = helpers.register_judge(mode=mode, prompt_text=prompt_text, judge_model=JUDGE_MODEL,
                                    render_style=render_style)
    judge_id = record["judge_id"]
    run_summary = helpers.run_judge(judge_id, split="dev", batch_size=BATCH_SIZE)
    development = helpers.judge_alignment(judge_id, split="dev")
    development["prompt_path"] = str(prompt_path)
    development["run"] = run_summary
    report_path = helpers.REPORT_DIR / ("dev-" + judge_id + ".json")
    helpers.write_json(report_path, development)
    print_metrics(development)
    return development


def run_test(judge_id, confirmed=False):
    """Freeze the chosen judge, run it once on the test split, save metrics."""
    record = helpers.load_judge(judge_id)
    test_ids = helpers.split_ids("test")
    if not confirmed:
        show_batch_plan("test", judge_id + " (will be FROZEN first)", len(test_ids))
        print("Not run. Add --yes once the user has frozen this judge and approved the batch.")
        return None

    load_env()
    if not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("OPENAI_API_KEY is not set (add it to .env).")
    helpers.freeze_judge(judge_id)
    run_summary = helpers.run_judge(judge_id, split="test", batch_size=BATCH_SIZE)
    test = helpers.judge_alignment(judge_id, split="test")
    test["run"] = run_summary
    test["class_counts"] = helpers.read_json(helpers.SPLITS_PATH)["class_counts"]["test"]
    report_path = helpers.REPORT_DIR / ("test-" + judge_id + ".json")
    helpers.write_json(report_path, test)
    print_metrics(test)
    return test


def format_rate(rate, interval):
    if rate is None:
        return "n/a (no labels of this class)"
    return "{:.2f}  (95% Wilson CI {:.2f} to {:.2f})".format(rate, interval[0], interval[1])


def print_metrics(report):
    """Print only the confusion matrix, TPR and TNR with their 95% CIs."""
    metrics = report["metrics"]
    print()
    print(report["judge_id"] + " | " + report["split"] + " split | " + str(report["traces_scored"]) + " traces")
    # Warn rather than stay silent: missing or unreadable verdicts change the numbers.
    if report["traces_missing_prediction"]:
        print("  Missing predictions:", len(report["traces_missing_prediction"]))
    if not metrics:
        return
    print("              Human Pass  Human Fail")
    print("  Judge Pass  TP " + str(metrics["tp"]).rjust(3) + "     FP " + str(metrics["fp"]).rjust(3))
    print("  Judge Fail  FN " + str(metrics["fn"]).rjust(3) + "     TN " + str(metrics["tn"]).rjust(3))
    print("  TPR:", format_rate(metrics["tpr"], metrics["tpr_ci95"]))
    print("  TNR:", format_rate(metrics["tnr"], metrics["tnr_ci95"]))
    if metrics.get("invalid_verdicts"):
        print("  Invalid verdicts:", metrics["invalid_verdicts"])


def show_scores(judge_id=None, split="dev"):
    """Re-score saved predictions against the current labels. Free: no model calls."""
    if judge_id:
        records = [helpers.load_judge(judge_id)]
    else:
        records = helpers.list_judges(MODE)
    if not records:
        print("No judges yet.")
        return
    for record in records:
        # judge_alignment refuses the test split until the judge is frozen.
        try:
            report = helpers.judge_alignment(record["judge_id"], split=split)
        except PermissionError as error:
            print(record["judge_id"] + ": " + str(error))
            continue
        print_metrics(report)


def status():
    path = helpers.LABELS_DIR / (MODE + ".jsonl")
    if path.exists():
        labels = helpers.load_labels(MODE)
        passes = 0
        for value in labels.values():
            passes = passes + value
        print("Labels:", len(labels), "(" + str(passes) + " Pass, " + str(len(labels) - passes) + " Fail)")
    else:
        print("Labels: not exported yet")
    splits = helpers.read_json(helpers.SPLITS_PATH)
    if splits:
        for name in helpers.SPLIT_NAMES:
            counts = splits["class_counts"][name]
            print("Split", name.ljust(5), counts["pass"], "Pass,", counts["fail"], "Fail")
    else:
        print("Split: not made yet")
    for record in helpers.list_judges(MODE):
        print("Judge", record["judge_id"], "| model", record["judge_model"],
              "| frozen" if record["frozen"] else "| not frozen")


def main():
    # DocETL prints symbols the Windows console code page can't encode.
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="HW5 judge calibration for " + MODE)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("export-labels", help="copy Label-tab labels to hw5_labels (free)")
    commands.add_parser("prepare", help="write judge inputs (free)")
    commands.add_parser("split", help="make the 4/8/8 split once (free)")
    dev = commands.add_parser("dev", help="run a prompt on the dev split (paid with --yes)")
    dev.add_argument("--prompt", required=True)
    dev.add_argument("--yes", action="store_true", help="the user approved this paid batch")
    dev.add_argument("--render", default="final_reply", choices=helpers.RENDER_STYLES,
                     help="all_replies for prompts that judge every assistant reply")
    test = commands.add_parser("test", help="freeze a judge and run the test split (paid with --yes)")
    test.add_argument("--judge-id", required=True)
    test.add_argument("--yes", action="store_true", help="the user froze the judge and approved")
    commands.add_parser("status", help="show labels, split and judges (free)")
    scores = commands.add_parser("scores", help="show TPR/TNR and CIs from saved predictions (free)")
    scores.add_argument("--judge-id", help="one judge; default is every judge")
    scores.add_argument("--split", default="dev", choices=["dev", "test"],
                        help="test works only for a frozen judge")
    args = parser.parse_args()

    if args.command == "export-labels":
        rows = helpers.export_labels(MODE)
        passes = 0
        for row in rows:
            passes = passes + row["label"]
        print("Exported", len(rows), "labels (" + str(passes) + " Pass, " + str(len(rows) - passes)
              + " Fail) to", helpers.LABELS_DIR / (MODE + ".jsonl"))
    elif args.command == "prepare":
        prepare_inputs()
    elif args.command == "split":
        split_data(MODE)
    elif args.command == "dev":
        run_development(MODE, args.prompt, confirmed=args.yes, render_style=args.render)
    elif args.command == "test":
        run_test(args.judge_id, confirmed=args.yes)
    elif args.command == "status":
        status()
    elif args.command == "scores":
        show_scores(args.judge_id, args.split)


if __name__ == "__main__":
    main()
