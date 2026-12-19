"""Generate Harbor tasks from eval_cases/cases.jsonl into .harbor/tasks/."""
import argparse
import sys
from pathlib import Path

# Run as "python scripts/export_harbor_tasks.py": make the project folder importable.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from harbor_adapter.export import DEFAULT_OUTPUT, export_tasks  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cases", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--baseline", action="store_true",
                        help="export cases before their five-run classification")
    parser.add_argument("--case", action="append", dest="case_ids",
                        help="export one case id; repeat to select more cases")
    args = parser.parse_args()

    case_ids = None
    if args.case_ids:
        case_ids = set(args.case_ids)
    tasks = export_tasks(args.cases, args.output, baseline=args.baseline, case_ids=case_ids)
    print("Generated", len(tasks), "Harbor tasks in", args.output)


if __name__ == "__main__":
    main()
