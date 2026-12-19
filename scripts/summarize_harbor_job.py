"""Print a Harbor job summary, and exit 1 if a regression case failed."""
import argparse
import sys
from pathlib import Path

# Run as "python scripts/summarize_harbor_job.py": make the project folder importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harbor_adapter.summary import summarize_job, write_github_summary  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("job_dir", type=Path)
    parser.add_argument("--cases", type=Path, default=None)
    parser.add_argument("--expected-attempts", type=int, default=None)
    parser.add_argument("--classify", action="store_true",
                        help="report regression or capability from five unclassified baseline runs")
    args = parser.parse_args()

    markdown, passed = summarize_job(args.job_dir, cases_path=args.cases,
                                     expected_attempts=args.expected_attempts,
                                     classify=args.classify)
    print(markdown, end="")
    write_github_summary(markdown)
    if passed:
        raise SystemExit(0)
    raise SystemExit(1)


if __name__ == "__main__":
    main()
