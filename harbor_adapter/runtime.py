"""Run one evaluation case inside a Harbor container and save the evidence.

Called by ShopAgent as:  python -m harbor_adapter.runtime --case ... --output ... --model ...
"""
import argparse
import json
import os
from pathlib import Path

from replay.rollout import fresh_world, run_case


def run(case_path, output_path, model):
    case = json.loads(Path(case_path).read_text(encoding="utf-8"))
    # Every run seeds its own database and policy index (initial_state.world = "reseed").
    fresh_world(Path("/app/data"))
    transcript = run_case(case, model)
    evidence = {
        "case_id": case["id"],
        "kind": case.get("kind", "unclassified"),
        "transcript": transcript,
    }
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False) + "\n",
                           encoding="utf-8")
    return evidence


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", default="/app/case.json")
    parser.add_argument("--output", default="/app/shop-result.json")
    parser.add_argument("--model", default=os.environ.get("CLAUDE_MODEL"))
    args = parser.parse_args()
    if not args.model:
        parser.error("pass --model or set CLAUDE_MODEL")
    run(args.case, args.output, args.model)


if __name__ == "__main__":
    main()
