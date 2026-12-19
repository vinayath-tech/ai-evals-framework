"""The HW6 trial-count comparison: pass@k after 5, 10 and 15 runs of one case."""
import json
from pathlib import Path

from harbor_adapter.summary import load_trial_results, trial_reward
from tests.eval.passk import pass_at_k


def analyze_capability_job(job_dir, case_id, expected_attempts=15):
    """Return the ordered results and pass@k estimates for one capability case."""
    trials = []
    for trial in load_trial_results(job_dir):
        if str(trial.get("task_name", "")).endswith(case_id):
            trials.append(trial)
    if len(trials) != expected_attempts:
        raise ValueError(case_id + ": expected " + str(expected_attempts)
                         + " trials, found " + str(len(trials)))

    rewards = []
    trial_records = []
    models = set()
    for trial in trials:
        name = str(trial.get("trial_name", ""))
        # Errors are not evidence about the agent; fix and rerun instead of counting them.
        if trial.get("exception_info") is not None:
            raise ValueError(case_id + ": trial " + name + " has an error")
        reward = trial_reward(trial)
        if reward is None:
            raise ValueError(case_id + ": trial " + name + " has no reward")
        passed = 0
        if reward >= 1.0:
            passed = 1
        rewards.append(passed)
        trial_records.append({"trial_name": name, "passed": passed})

        model_info = (trial.get("agent_info") or {}).get("model_info") or {}
        if model_info.get("name"):
            models.add(str(model_info["name"]))
    # Comparing trial counts only makes sense if one model made every run.
    if len(models) > 1:
        raise ValueError(case_id + ": expected one agent model, found " + ", ".join(sorted(models)))

    comparisons = []
    for n in (5, 10, 15):
        # The first n runs, in the order they started.
        observed = rewards[:n]
        successes = sum(observed)
        ks = [1, 3, 5]
        if n == 15:
            ks.extend([10, 15])
        estimates = {}
        for k in ks:
            estimates[str(k)] = pass_at_k(n, successes, k)
        comparisons.append({"n": n, "successes": successes, "pass_at_k": estimates})

    model = None
    if models:
        model = sorted(models)[0]
    return {
        "case_id": case_id,
        "model": model,
        "trial_order": "trial start time",
        "trials": trial_records,
        "rewards": rewards,
        "n": len(rewards),
        "successes": sum(rewards),
        "comparisons": comparisons,
    }


def write_analysis(path, analysis):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(analysis, indent=2) + "\n", encoding="utf-8")
