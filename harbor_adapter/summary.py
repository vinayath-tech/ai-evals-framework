"""Summarize a Harbor job and apply the CI gate.

Two modes:
- classify (baseline runs): reports what to record for each case after its
  five runs, regression or capability. The user writes it into the case.
- CI (classified cases): reports pass@1, pass@3, pass@5 and pass^5 per case,
  and fails the job if any run of a regression case failed.
"""
import json
import os
from pathlib import Path

from replay.rollout import load_cases
from tests.eval.passk import case_passes, pass_at_k, pass_hat_k


def case_id_for(task_name, known_ids):
    """Harbor names tasks "shop-agent/evals__<case id>". Pick the longest
    matching id, so e-01 is never mistaken for e-011."""
    best = None
    for case_id in known_ids:
        if task_name.endswith(case_id):
            if best is None or len(case_id) > len(best):
                best = case_id
    return best


def trial_reward(trial):
    """The trial's reward as a number, or None if the verifier gave none."""
    verifier = trial.get("verifier_result")
    if not isinstance(verifier, dict):
        return None
    rewards = verifier.get("rewards")
    if not isinstance(rewards, dict):
        return None
    value = rewards.get("reward")
    # bool is a kind of int in Python, so rule it out explicitly.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def started_at(trial):
    return str(trial.get("started_at", ""))


def load_trial_results(job_dir):
    """Every trial result in a Harbor job folder, in the order they started.

    Older Harbor versions list trials in the job's result.json under
    "trial_results"; Harbor 0.23 writes one result.json per trial folder.
    """
    job_dir = Path(job_dir)
    result_path = job_dir / "result.json"
    if not result_path.exists():
        raise FileNotFoundError("Harbor result not found: " + str(result_path))
    result = json.loads(result_path.read_text(encoding="utf-8"))
    if "trial_results" in result:
        return result["trial_results"]

    trials = []
    for trial_file in job_dir.glob("*/result.json"):
        trials.append(json.loads(trial_file.read_text(encoding="utf-8")))
    trials.sort(key=started_at)
    return trials


def show(value):
    if value is None:
        return "n/a"
    return "{:.3f}".format(value)


def summarize_job(job_dir, cases_path=None, expected_attempts=None, classify=False):
    """Return (Markdown summary, whether the CI gate passes)."""
    cases = load_cases(cases_path, require_kind=not classify)
    known_ids = set()
    for case in cases:
        known_ids.add(case["id"])

    trials_by_case = {}
    unknown = []
    for trial in load_trial_results(job_dir):
        task_name = str(trial.get("task_name", ""))
        case_id = case_id_for(task_name, known_ids)
        if case_id is None:
            unknown.append(task_name)
            continue
        if case_id not in trials_by_case:
            trials_by_case[case_id] = []
        trials_by_case[case_id].append(trial)

    if classify:
        lines = ["## Shop agent baseline results", "",
                 "| Case | Passed | Trials | Record in the case |",
                 "| --- | ---: | ---: | --- |"]
    else:
        lines = ["## Shop agent evaluation results", "",
                 "| Case | Kind | Passed | Trials | pass@1 | pass@3 | pass@5 | pass^5 | CI decision |",
                 "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]

    gate_passes = len(unknown) == 0
    problems = []
    reported = 0
    for case in cases:
        trials = trials_by_case.get(case["id"], [])
        if classify and not trials:
            # A baseline job runs only some cases; skip the rest.
            continue
        reported = reported + 1

        n = len(trials)
        passes = 0
        errors = 0
        for trial in trials:
            reward = trial_reward(trial)
            # A trial with no reward or an exception is an infrastructure problem,
            # not evidence about the agent, so it is never counted as a fail.
            if reward is None or trial.get("exception_info") is not None:
                errors = errors + 1
            elif reward >= 1.0:
                passes = passes + 1
        if expected_attempts is not None and n != expected_attempts:
            problems.append(case["id"] + ": expected " + str(expected_attempts)
                            + " trials, found " + str(n))
        if errors:
            problems.append(case["id"] + ": " + str(errors) + " trial(s) did not produce a reward")

        if classify:
            if n != 5 or errors:
                record = "do not classify; complete five valid trials"
            elif passes == 5:
                record = '`kind: "regression"`'
            else:
                record = ('`kind: "capability"`, `baseline_pass_rate: '
                          + "{:.1f}".format(passes / n) + "`")
            lines.append("| `" + case["id"] + "` | " + str(passes) + " | " + str(n)
                         + " | " + record + " |")
            continue

        if n == 0:
            gate_passes = False
            lines.append("| `" + case["id"] + "` | " + case["kind"]
                         + " | 0 | 0 | n/a | n/a | n/a | n/a | incomplete |")
            continue

        decision = case_passes(case["kind"], passes, n, case.get("baseline_pass_rate"))
        if decision["decision"] == "block":
            gate_passes = False
        pass_1 = pass_at_k(n, passes, 1)
        pass_3 = None
        pass_5 = None
        reliability_5 = None
        if n >= 3:
            pass_3 = pass_at_k(n, passes, 3)
        if n >= 5:
            pass_5 = pass_at_k(n, passes, 5)
            reliability_5 = pass_hat_k(n, passes, 5)
        lines.append("| `" + case["id"] + "` | " + case["kind"] + " | " + str(passes) + " | "
                     + str(n) + " | " + show(pass_1) + " | " + show(pass_3) + " | "
                     + show(pass_5) + " | " + show(reliability_5) + " | "
                     + decision["decision"] + " |")

    if unknown:
        problems.append("unknown Harbor tasks: " + ", ".join(sorted(unknown)))
    if classify and reported == 0:
        problems.append("no baseline trials matched a case in the case file")
    if problems:
        gate_passes = False
        lines.append("")
        lines.append("Infrastructure problems:")
        for problem in problems:
            lines.append("- " + problem)

    lines.append("")
    if classify:
        lines.append("Add the reported classification to each case before exporting the CI suite.")
    else:
        lines.append("Regression cases block on any failed trial. Capability cases do not block.")
    return "\n".join(lines) + "\n", gate_passes


def write_github_summary(markdown):
    """Append to the GitHub Actions job summary, when running in Actions."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(markdown)
