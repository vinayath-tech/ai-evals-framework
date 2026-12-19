"""Write the HW6 pass@k comparison (after 5, 10 and 15 runs) for one capability case."""
import argparse
import sys
from pathlib import Path

# Run as "python scripts/analyze_harbor_job.py": make the project folder importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harbor_adapter.analysis import analyze_capability_job, write_analysis  # noqa: E402
from replay.rollout import load_cases  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("--case", required=True, dest="case_id")
    parser.add_argument("--cases", type=Path, default=None)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()

    case = None
    for candidate in load_cases(args.cases):
        if candidate["id"] == args.case_id:
            case = candidate
    if case is None:
        parser.error("unknown case id: " + args.case_id)
    if case["kind"] != "capability":
        parser.error(args.case_id + " is not a capability case")

    analysis = analyze_capability_job(args.job_dir, args.case_id)
    write_analysis(args.out, analysis)
    for row in analysis["comparisons"]:
        parts = []
        for k in row["pass_at_k"]:
            parts.append("pass@" + k + " " + "{:.3f}".format(row["pass_at_k"][k]))
        print("n=" + str(row["n"]).rjust(2) + "  passes " + str(row["successes"]).rjust(2)
              + "  " + "  ".join(parts))
    print("Wrote", args.out)


if __name__ == "__main__":
    main()
