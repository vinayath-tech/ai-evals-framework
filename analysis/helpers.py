"""Helpers for calibrating an LLM judge against human labels (HW5).

The handout calls helper functions from `analysis.helpers`. This repo didn't
have them, so they are written here with the same names and behaviour,
adapted to this project:

    export_labels(mode)          Label tab (labels.json) -> hw5_labels/<mode>.jsonl, 1 = Pass, 0 = Fail
    split_labels(mode, ...)      stratified train/dev/test split, saved once to state/splits.json
    register_judge(...)          save a prompt version + model as a judge record
    run_judge(judge_id, split)   run the judge over one split with DocETL (paid; cached per trace)
    judge_alignment(...)         confusion counts, TPR, TNR and 95% Wilson intervals (DocETL code step)
    freeze_judge(judge_id)       lock the final prompt; only then can the test split run

Files (all under analysis/):
    state/hw5_trace_inputs.json       judge inputs, one record per conversation
    state/hw5_labels/<mode>.jsonl     your labels, exported from the Label tab
    state/splits.json                 the split (never rewritten once made)
    state/judges/<judge_id>/          judge record + cached predictions per split
    prompts/<mode>-vN.txt             prompt versions
    report/dev-<judge_id>.json        development metrics per version
    report/test-<judge_id>.json       final test metrics

Pass is the positive class (1) and Fail the negative class (0):
    TPR = TP / (TP + FN)   how often the judge agrees with your Pass labels
    TNR = TN / (TN + FP)   how often the judge agrees with your Fail labels
"""

import contextlib
import hashlib
import io
import json
import math
import os
import random
import sys
from datetime import datetime, timezone
from pathlib import Path

ANALYSIS_DIR = Path(__file__).resolve().parent
STATE_DIR = ANALYSIS_DIR / "state"
PROMPTS_DIR = ANALYSIS_DIR / "prompts"
REPORT_DIR = ANALYSIS_DIR / "report"
REVIEW_DATA_DIR = ANALYSIS_DIR / "error_discovery_data"

TRACE_INPUTS_PATH = STATE_DIR / "hw5_trace_inputs.json"
LABELS_DIR = STATE_DIR / "hw5_labels"
SPLITS_PATH = STATE_DIR / "splits.json"
JUDGES_DIR = STATE_DIR / "judges"

# Mode id used in file names -> the failure mode's name in the review app.
MODE_NAMES = {
    "unrequested_information": "Unrequested information",
}

SPLIT_NAMES = ["train", "dev", "test"]
PASS = 1
FAIL = 0


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path, default=None):
    path = Path(path)
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write_json(path, data):
    # Temp file + rename, so an interrupted write never leaves half a file.
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
    temp_path.replace(path)


def read_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------

def export_labels(mode):
    """Copy your Label-tab labels for one mode to hw5_labels/<mode>.jsonl.

    Each row: {"trace_id", "label" (1 Pass / 0 Fail), "evidence"}. Evidence is
    your error-analysis notes linking that trace to this mode. Labels stay in
    the review app too; this file is the HW5 copy. Returns the rows.
    """
    mode_name = MODE_NAMES[mode]
    labels = read_json(REVIEW_DATA_DIR / "labels.json", {"labels": {}})["labels"]
    annotations = read_json(REVIEW_DATA_DIR / "annotations.json", {"annotations": []})["annotations"]
    patterns = read_json(REVIEW_DATA_DIR / "patterns.json", {"modes": {}})["modes"]

    # Notes the axial coding placed in this mode, grouped by trace.
    mode_note_ids = set(patterns.get(mode_name, {}).get("annotation_ids", []))
    evidence_by_trace = {}
    for annotation in annotations:
        if annotation["id"] in mode_note_ids:
            evidence = {"quote": annotation["quote"], "note": annotation["note"],
                        "segment": annotation["segment"]}
            evidence_by_trace.setdefault(annotation["record_id"], []).append(evidence)

    rows = []
    for trace_id in sorted(labels.keys()):
        value = labels[trace_id].get(mode_name)
        if value not in ("pass", "fail"):
            continue
        rows.append({
            "trace_id": trace_id,
            "label": PASS if value == "pass" else FAIL,
            "evidence": evidence_by_trace.get(trace_id, []),
        })

    LABELS_DIR.mkdir(parents=True, exist_ok=True)
    path = LABELS_DIR / (mode + ".jsonl")
    with open(path, "w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    return rows


def load_labels(mode):
    """Return {trace_id: 1 or 0} from hw5_labels/<mode>.jsonl."""
    path = LABELS_DIR / (mode + ".jsonl")
    if not path.exists():
        raise FileNotFoundError("No labels yet. Run export_labels('" + mode + "') first.")
    labels = {}
    for row in read_jsonl(path):
        labels[row["trace_id"]] = int(row["label"])
    return labels


# ---------------------------------------------------------------------------
# Splitting
# ---------------------------------------------------------------------------

def allocate_counts(class_sizes, split_totals):
    """Decide how many of each class go to each split.

    class_sizes:  {1: pass count, 0: fail count}
    split_totals: [train, dev, test] totals that must add up to all labels.
    Each split gets each class roughly in proportion (stratified), and the
    split totals come out exact.
    """
    total = 0
    for size in class_sizes.values():
        total = total + size

    allocation = {}
    for label in class_sizes:
        allocation[label] = [0, 0, 0]

    # Round each class's share down, then hand out the leftover places to
    # the class/split pairs that lost the most in rounding.
    leftovers = []
    for label, size in class_sizes.items():
        for index in range(3):
            exact = size * split_totals[index] / total
            allocation[label][index] = int(math.floor(exact))
            leftovers.append((exact - math.floor(exact), label, index))
    leftovers.sort(reverse=True)

    for _, label, index in leftovers:
        placed_in_split = 0
        for other in class_sizes:
            placed_in_split = placed_in_split + allocation[other][index]
        placed_in_class = 0
        for split_index in range(3):
            placed_in_class = placed_in_class + allocation[label][split_index]
        if placed_in_split < split_totals[index] and placed_in_class < class_sizes[label]:
            allocation[label][index] = allocation[label][index] + 1
    return allocation


def split_labels(mode, counts=(4, 8, 8), seed=7, min_per_class=1, eligible_trace_ids=None):
    """Stratified train/dev/test split, saved to state/splits.json.

    The handout uses fractions (0.2, 0.4, 0.4) and min_per_class=10 for 60+
    labels. This demo uses 20 traces, so the split is given as fixed counts
    (4 / 8 / 8, the same 20/40/40 proportions) and needs at least
    `min_per_class` Pass and Fail in every split.

    The split is made once. If splits.json already exists it is returned
    unchanged, because the handout says to keep it fixed during development.
    """
    existing = read_json(SPLITS_PATH)
    if existing is not None:
        if existing["mode"] != mode:
            raise ValueError("splits.json already holds a split for " + existing["mode"])
        return existing

    labels = load_labels(mode)
    if eligible_trace_ids is not None:
        eligible = set(eligible_trace_ids)
        filtered = {}
        for trace_id, label in labels.items():
            if trace_id in eligible:
                filtered[trace_id] = label
        labels = filtered

    split_totals = list(counts)
    total_wanted = split_totals[0] + split_totals[1] + split_totals[2]
    if total_wanted != len(labels):
        raise ValueError("counts add up to " + str(total_wanted) + " but there are "
                         + str(len(labels)) + " eligible labels")

    by_class = {PASS: [], FAIL: []}
    for trace_id in sorted(labels.keys()):
        by_class[labels[trace_id]].append(trace_id)

    rng = random.Random(seed)
    for label in by_class:
        rng.shuffle(by_class[label])

    class_sizes = {PASS: len(by_class[PASS]), FAIL: len(by_class[FAIL])}
    allocation = allocate_counts(class_sizes, split_totals)

    splits = {"train": [], "dev": [], "test": []}
    class_counts = {}
    for index in range(3):
        name = SPLIT_NAMES[index]
        class_counts[name] = {"pass": 0, "fail": 0}
    for label in (PASS, FAIL):
        position = 0
        for index in range(3):
            name = SPLIT_NAMES[index]
            take = allocation[label][index]
            chosen = by_class[label][position:position + take]
            position = position + take
            for trace_id in chosen:
                splits[name].append(trace_id)
            class_counts[name]["pass" if label == PASS else "fail"] = len(chosen)

    for name in SPLIT_NAMES:
        splits[name].sort()
        for class_name in ("pass", "fail"):
            if class_counts[name][class_name] < min_per_class:
                raise ValueError(name + " split has only " + str(class_counts[name][class_name])
                                 + " " + class_name + " labels (need " + str(min_per_class) + ")")

    result = {
        "mode": mode,
        "seed": seed,
        "counts": split_totals,
        "created_at": now_iso(),
        "class_counts": class_counts,
        "splits": splits,
    }
    write_json(SPLITS_PATH, result)
    return result


def split_ids(split):
    data = read_json(SPLITS_PATH)
    if data is None:
        raise FileNotFoundError("No split yet. Run split_data first.")
    return data["splits"][split]


# ---------------------------------------------------------------------------
# Judges
# ---------------------------------------------------------------------------

def judge_dir(judge_id):
    return JUDGES_DIR / judge_id


def load_judge(judge_id):
    record = read_json(judge_dir(judge_id) / "record.json")
    if record is None:
        raise FileNotFoundError("Unknown judge " + judge_id)
    return record


def list_judges(mode=None):
    records = []
    if not JUDGES_DIR.exists():
        return records
    for path in sorted(JUDGES_DIR.iterdir()):
        record = read_json(path / "record.json")
        if record is None:
            continue
        if mode is None or record["mode"] == mode:
            records.append(record)
    return records


RENDER_STYLES = ("final_reply", "all_replies")


def register_judge(mode, prompt_text, judge_model, render_style="final_reply"):
    """Save a prompt version as a judge. Re-registering the same prompt,
    model and render style returns the existing record instead of a duplicate.

    render_style says how the trace is shown to the judge: "final_reply"
    marks the last assistant reply as the one being judged; "all_replies"
    shows every reply the same way, for prompts that judge all of them.
    """
    if render_style not in RENDER_STYLES:
        raise ValueError("render_style must be one of " + ", ".join(RENDER_STYLES))
    key = judge_model + "\n" + prompt_text
    if render_style != "final_reply":
        key = key + "\nrender:" + render_style  # keeps v0/v1 digests unchanged
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    existing = list_judges(mode)
    for record in existing:
        if record["prompt_sha256"] == digest:
            return record

    version = len(existing)
    judge_id = mode + "-v" + str(version) + "-" + digest[:8]
    record = {
        "judge_id": judge_id,
        "mode": mode,
        "version": version,
        "judge_model": judge_model,
        "prompt_text": prompt_text,
        "prompt_sha256": digest,
        "render_style": render_style,
        "created_at": now_iso(),
        "frozen": False,
        "frozen_at": None,
    }
    write_json(judge_dir(judge_id) / "record.json", record)
    return record


def freeze_judge(judge_id):
    """Mark the chosen judge as final. Only one judge per mode can be frozen."""
    record = load_judge(judge_id)
    if record["frozen"]:
        return record
    for other in list_judges(record["mode"]):
        if other["frozen"] and other["judge_id"] != judge_id:
            raise ValueError(other["judge_id"] + " is already frozen for this mode")
    record["frozen"] = True
    record["frozen_at"] = now_iso()
    write_json(judge_dir(judge_id) / "record.json", record)
    return record


def guard_test_split(record, split):
    # The handout: don't look at test predictions while choosing the prompt.
    if split == "test" and not record["frozen"]:
        raise PermissionError("Freeze this judge before running or scoring the test split.")


def render_trace(trace, render_style="final_reply"):
    """Turn a trace's message list into the text the judge reads.

    With "final_reply" the last assistant message is labelled as the reply
    being judged. With "all_replies" every assistant message looks the same.
    """
    last_assistant = -1
    for index in range(len(trace)):
        if trace[index]["role"] == "assistant":
            last_assistant = index

    lines = []
    turn = 0
    for index in range(len(trace)):
        message = trace[index]
        role = message["role"]
        if role == "user":
            turn = turn + 1
            lines.append("CUSTOMER (turn " + str(turn) + "):\n" + message["content"])
        elif role == "assistant":
            label = "ASSISTANT (turn " + str(turn) + ")"
            if index == last_assistant and render_style == "final_reply":
                label = label + " - FINAL REPLY BEING JUDGED"
            lines.append(label + ":\n" + message["content"])
        elif role == "tool":
            lines.append("TOOL CALL " + message.get("name", "") + " (turn " + str(turn) + "):\n"
                         + "input: " + json.dumps(message.get("input", {}), ensure_ascii=False)
                         + "\nresult: " + str(message.get("result", "")))
    return "\n\n".join(lines)


def build_judge_prompt(prompt_text):
    """The DocETL prompt: your prompt text, then the trace.

    The prompt text is wrapped in {% raw %} so any braces in it are taken
    literally rather than as template code.
    """
    return ("{% raw %}" + prompt_text + "{% endraw %}\n\n"
            "<trace>\n{{ input.trace_text }}\n</trace>")


def normalise_verdict(value):
    """'Pass'/'Fail' from the judge -> 1/0, or None if it said something else."""
    text = str(value or "").strip().lower()
    if text.startswith("pass"):
        return PASS
    if text.startswith("fail"):
        return FAIL
    return None


def predictions_path(judge_id, split):
    return judge_dir(judge_id) / ("predictions-" + split + ".json")


def load_predictions(judge_id, split):
    return read_json(predictions_path(judge_id, split), {})


def run_docetl_quietly(config, max_threads):
    """Run a DocETL pipeline without its progress, step and cost printout.

    DocETL writes a lot to the console. We capture it, and print it only if
    the run fails, so errors are never hidden. Returns DocETL's cost in USD.
    """
    from docetl.runner import DSLRunner  # imported here so the free helpers don't need it

    captured = io.StringIO()
    try:
        with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
            runner = DSLRunner(config, max_threads=max_threads)
            cost = runner.load_run_save()
    except Exception:
        sys.stderr.write(captured.getvalue())
        raise
    return cost


def run_docetl_judge(record, rows, work_dir):
    """Run one batch through DocETL. Returns (outputs, cost in USD)."""

    work_dir.mkdir(parents=True, exist_ok=True)
    input_path = work_dir / "batch-input.json"
    output_path = work_dir / "batch-output.json"
    write_json(input_path, rows)
    config = {
        "default_model": record["judge_model"],
        "datasets": {"traces": {"type": "file", "path": str(input_path)}},
        "operations": [{
            "name": "judge",
            "type": "map",
            "model": record["judge_model"],
            "prompt": build_judge_prompt(record["prompt_text"]),
            "output": {"schema": {"critique": "string", "result": "string"}},
        }],
        "pipeline": {
            "steps": [{"name": "judge_step", "input": "traces", "operations": ["judge"]}],
            "output": {"type": "file", "path": str(output_path)},
        },
    }
    cost = run_docetl_quietly(config, max_threads=4)
    return read_json(output_path, []), cost


def run_judge(judge_id, split="dev", batch_size=10):
    """Run the judge on every trace in a split that has no cached prediction.

    Paid: one model call per trace. Results are cached after each batch, so
    a rerun after an interruption only pays for the missing traces.
    Returns a summary dict.
    """
    record = load_judge(judge_id)
    guard_test_split(record, split)

    inputs = read_json(TRACE_INPUTS_PATH)
    if inputs is None:
        raise FileNotFoundError("No judge inputs. Run prepare_inputs first.")
    input_by_id = {}
    for item in inputs:
        input_by_id[item["trace_id"]] = item

    predictions = load_predictions(judge_id, split)
    missing = []
    for trace_id in split_ids(split):
        if trace_id not in predictions:
            missing.append(trace_id)

    total_cost = 0.0
    for start in range(0, len(missing), batch_size):
        batch_ids = missing[start:start + batch_size]
        rows = []
        for trace_id in batch_ids:
            rows.append({"trace_id": trace_id,
                         "trace_text": render_trace(input_by_id[trace_id]["trace"],
                                                    record.get("render_style", "final_reply"))})
        outputs, cost = run_docetl_judge(record, rows, judge_dir(judge_id) / "work")
        total_cost = total_cost + (cost or 0.0)
        for output in outputs:
            predictions[output["trace_id"]] = {
                "verdict": normalise_verdict(output.get("result")),
                "raw_result": output.get("result"),
                "critique": output.get("critique", ""),
                "predicted_at": now_iso(),
            }
        write_json(predictions_path(judge_id, split), predictions)

    return {"judge_id": judge_id, "split": split, "predicted_now": len(missing),
            "cached": len(split_ids(split)) - len(missing), "cost_usd": round(total_cost, 6)}


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------

def wilson_interval(successes, total, z=1.96):
    """95% Wilson score interval for a rate. (None, None) when total is 0."""
    if total == 0:
        return None, None
    rate = successes / total
    denominator = 1 + z * z / total
    centre = (rate + z * z / (2 * total)) / denominator
    half_width = z * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total * total)) / denominator
    return round(centre - half_width, 4), round(centre + half_width, 4)


# Runs inside DocETL's code_reduce step. It is kept self-contained (its own
# imports and Wilson formula) because DocETL executes it as separate code.
ALIGNMENT_CODE = '''
def transform(items):
    import math

    def wilson(successes, total):
        if total == 0:
            return [None, None]
        z = 1.96
        rate = successes / total
        denominator = 1 + z * z / total
        centre = (rate + z * z / (2 * total)) / denominator
        half = z * math.sqrt(rate * (1 - rate) / total + z * z / (4 * total * total)) / denominator
        return [round(centre - half, 4), round(centre + half, 4)]

    tp = fp = fn = tn = 0
    invalid = 0
    for item in items:
        human = item["human"]
        judge = item["judge"]
        if judge is None:
            invalid = invalid + 1
            continue
        if human == 1 and judge == 1:
            tp = tp + 1
        elif human == 0 and judge == 1:
            fp = fp + 1
        elif human == 1 and judge == 0:
            fn = fn + 1
        else:
            tn = tn + 1

    tpr = round(tp / (tp + fn), 4) if (tp + fn) > 0 else None
    tnr = round(tn / (tn + fp), 4) if (tn + fp) > 0 else None
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "invalid_verdicts": invalid,
        "human_pass": tp + fn, "human_fail": tn + fp,
        "tpr": tpr, "tpr_ci95": wilson(tp, tp + fn),
        "tnr": tnr, "tnr_ci95": wilson(tn, tn + fp),
    }
'''


def run_docetl_alignment(rows, work_dir):
    """Compute the confusion matrix and rates with a DocETL code step (free)."""

    work_dir.mkdir(parents=True, exist_ok=True)
    input_path = work_dir / "alignment-input.json"
    output_path = work_dir / "alignment-output.json"
    write_json(input_path, rows)
    config = {
        "default_model": "gpt-4o-mini",  # required by DocETL; a code step never calls it
        "datasets": {"pairs": {"type": "file", "path": str(input_path)}},
        "operations": [{"name": "alignment", "type": "code_reduce", "reduce_key": "_all",
                        "code": ALIGNMENT_CODE}],
        "pipeline": {
            "steps": [{"name": "alignment_step", "input": "pairs", "operations": ["alignment"]}],
            "output": {"type": "file", "path": str(output_path)},
        },
    }
    run_docetl_quietly(config, max_threads=1)
    output = read_json(output_path, [])
    result = dict(output[0]) if output else {}
    for key in list(result.keys()):
        if key.startswith("_counts_prereduce"):
            del result[key]
    return result


def judge_alignment(judge_id, split="dev"):
    """Compare the judge's verdicts with your labels on one split.

    Returns metrics plus every disagreement (trace, your label, judge verdict,
    critique). Raises for the test split until the judge is frozen.
    """
    record = load_judge(judge_id)
    guard_test_split(record, split)
    labels = load_labels(record["mode"])
    predictions = load_predictions(judge_id, split)

    rows = []
    disagreements = []
    missing = []
    for trace_id in split_ids(split):
        if trace_id not in predictions:
            missing.append(trace_id)
            continue
        prediction = predictions[trace_id]
        rows.append({"trace_id": trace_id, "human": labels[trace_id], "judge": prediction["verdict"]})
        if prediction["verdict"] != labels[trace_id]:
            disagreements.append({
                "trace_id": trace_id,
                "human": labels[trace_id],
                "judge": prediction["verdict"],
                "kind": disagreement_kind(labels[trace_id], prediction["verdict"]),
                "critique": prediction["critique"],
            })

    metrics = run_docetl_alignment(rows, judge_dir(judge_id) / "work") if rows else {}
    return {
        "judge_id": judge_id,
        "mode": record["mode"],
        "judge_model": record["judge_model"],
        "split": split,
        "computed_at": now_iso(),
        "traces_scored": len(rows),
        "traces_missing_prediction": missing,
        "metrics": metrics,
        "disagreements": disagreements,
    }


def disagreement_kind(human, judge):
    if judge is None:
        return "invalid verdict"
    if human == FAIL and judge == PASS:
        return "missed failure (judge too lenient)"
    return "false failure (judge too strict)"
