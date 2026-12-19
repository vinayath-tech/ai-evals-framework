"""pass@k, pass^k and the CI decision for one evaluation case.

All three work from what was observed: n runs of a case, c of them passed.

- pass@k  (capability): the chance that at least one of k runs passes.
- pass^k  (reliability): the chance that all k runs pass.

Both are unbiased estimates that pick k runs out of the n observed without
replacement, rather than plugging c/n into a formula:

    pass@k = 1 - C(n - c, k) / C(n, k)
    pass^k = C(c, k) / C(n, k)

where C(a, b) is "a choose b", the number of ways to pick b runs out of a.
"""
from math import comb


def check_counts(n, c, k):
    if n < 1:
        raise ValueError("n must be at least 1")
    if c < 0 or c > n:
        raise ValueError("c must be between 0 and n")
    if k < 1 or k > n:
        # Picking k runs out of n needs at least k observed runs.
        raise ValueError("k must be between 1 and n")


def pass_at_k(n, c, k):
    """Estimated chance that at least one of k runs passes."""
    check_counts(n, c, k)
    # If fewer than k runs failed, every pick of k runs includes a pass.
    if n - c < k:
        return 1.0
    # 1 minus the chance that all k picked runs are failures.
    return 1.0 - comb(n - c, k) / comb(n, k)


def pass_hat_k(n, c, k):
    """Estimated chance that all k runs pass (pass^k)."""
    check_counts(n, c, k)
    # comb(c, k) is 0 when c < k: you can't pick k passes from fewer than k.
    return comb(c, k) / comb(n, k)


def case_passes(kind, passes, n, baseline_pass_rate=None):
    """The CI decision for one case.

    regression: it passed all five baseline runs, so any failed run now is a
        regression and blocks the pull request.
    capability: it is still being improved, so its results are reported
        but never block.

    Returns {"decision": "pass" | "block" | "report", "reason": ...}.
    """
    if n < 1:
        raise ValueError("a case needs at least one run")
    if passes < 0 or passes > n:
        raise ValueError("passes must be between 0 and n")

    if kind == "regression":
        if passes == n:
            return {"decision": "pass", "reason": "all " + str(n) + " runs passed"}
        failed = n - passes
        return {"decision": "block",
                "reason": str(failed) + " of " + str(n) + " runs failed on a regression case"}

    if kind == "capability":
        reason = str(passes) + " of " + str(n) + " runs passed"
        if baseline_pass_rate is not None:
            reason = reason + " (baseline " + "{:.1f}".format(baseline_pass_rate) + ")"
        return {"decision": "report", "reason": reason}

    raise ValueError("kind must be regression or capability, got " + repr(kind))
