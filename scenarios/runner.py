"""Run scenarios through the agent and record what happened (SKILL.md step 7).

For every scenario in the input file the runner:
  1. starts an empty conversation with a new random conversation_id,
  2. sends the opening message, then each follow-up in order, through
     agent.answer_question with the scenario's ID, so every trace in
     Langfuse carries shopping.scenario_id,
  3. writes one result record: each customer message, the agent's answer,
     the stop reason and every tool call with its input and result.

The runner does not judge the answers. A person reviews the results
against each scenario's extra metadata.

Run:
  python scenarios/runner.py scenarios/pilot_scenarios.jsonl --output scenarios/pilot-results.jsonl
Options:
  --model NAME   model for the agent (default: CLAUDE_MODEL in .env)
  --resume       keep complete records in the output file, rerun the rest
  --no-reset     skip re-seeding the catalogue before the run
"""
import argparse
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

# Let this script import the project's modules.
sys.path.insert(0, str(Path(__file__).parent.parent))
import agent  # noqa: E402
import seed_db  # noqa: E402
import tracing  # noqa: E402

# Conversations run side by side, but each one's turns run in order.
WORKERS = 4


def now_text():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_jsonl(path):
    records = []
    with open(path, encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            if line != "":
                records.append(json.loads(line))
    return records


def tool_results_since(messages, start):
    """Return the tool_result texts added to messages after index start,
    in the order they were sent. They line up with the tool_calls list
    from answer_question, which is in the same order."""
    results = []
    index = start
    while index < len(messages):
        message = messages[index]
        # Tool results are the only user messages whose content is a list.
        if message["role"] == "user" and isinstance(message["content"], list):
            for block in message["content"]:
                if block.get("type") == "tool_result":
                    results.append(block["content"])
        index = index + 1
    return results


def run_turn(client, messages, question, conversation_id, scenario_id):
    """Send one customer message and return the turn's record."""
    start = len(messages)
    result = agent.answer_question(client, messages, question, conversation_id, scenario_id)

    # A refused or abandoned turn is removed from the history, so its tool
    # results can't be read back. Then the results are left as None.
    results = tool_results_since(messages, start)
    if len(results) != len(result["tool_calls"]):
        results = None

    tool_calls = []
    position = 0
    for call in result["tool_calls"]:
        record = {"name": call["name"], "input": call["input"], "is_error": call["is_error"]}
        if results is None:
            record["result"] = None
        else:
            record["result"] = results[position]
        tool_calls.append(record)
        position = position + 1

    return {
        "user_message": question,
        "answer": result["text"],
        "stop_reason": result["stop_reason"],
        "tool_calls": tool_calls,
    }


def run_scenario(client, scenario):
    """Run every turn of one scenario. Never raises: an error is recorded
    so the other scenarios keep running and --resume can retry it."""
    conversation_id = tracing.new_conversation_id()
    record = {
        "id": scenario["id"],
        "scenario_group": scenario["scenario_group"],
        "model": agent.get_model(),
        "conversation_id": conversation_id,
        "started_at": now_text(),
        "finished_at": None,
        "status": "incomplete",
        "error": None,
        "turns": [],
    }

    questions = [scenario["opening_message"]]
    for followup in scenario["followups"]:
        questions.append(followup)

    messages = []
    try:
        for question in questions:
            turn = run_turn(client, messages, question, conversation_id, scenario["id"])
            record["turns"].append(turn)
        record["status"] = "complete"
    except Exception as error:
        # Keep only the error type and message; API errors don't include the key.
        record["status"] = "error"
        record["error"] = type(error).__name__ + ": " + str(error)

    record["finished_at"] = now_text()
    return record


def main():
    parser = argparse.ArgumentParser(description="Run scenarios through the shop agent.")
    parser.add_argument("scenarios", help="scenario JSONL file")
    parser.add_argument("--output", required=True, help="result JSONL file")
    parser.add_argument("--model", help="model for the agent")
    parser.add_argument("--resume", action="store_true", help="rerun only missing or failed scenarios")
    parser.add_argument("--no-reset", action="store_true", help="don't re-seed the catalogue first")
    arguments = parser.parse_args()

    # Answers may contain characters the Windows console can't show.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    # Set before create_client loads .env: a variable already set wins.
    if arguments.model:
        os.environ["CLAUDE_MODEL"] = arguments.model

    scenarios = read_jsonl(arguments.scenarios)
    output_path = Path(arguments.output)

    # With --resume, keep complete records and run only the others.
    kept = []
    done_ids = set()
    if arguments.resume and output_path.exists():
        for record in read_jsonl(output_path):
            if record.get("status") == "complete":
                kept.append(record)
                done_ids.add(record["id"])

    to_run = []
    for scenario in scenarios:
        if scenario["id"] not in done_ids:
            to_run.append(scenario)

    # Earlier runs may have changed the data, so start from the seed.
    if not arguments.no_reset:
        seed_db.create_database(seed_db.DEFAULT_DB_PATH)
        print("Re-seeded", seed_db.DEFAULT_DB_PATH)

    client = agent.create_client()
    print("Model:", agent.get_model())
    print("Tracing:", "on" if tracing.is_enabled() else "OFF (no traces will be recorded)")
    print("Running", len(to_run), "scenarios;", len(kept), "kept from the earlier run")

    # Rewrite the file with the kept records, then add each new record as
    # soon as it finishes, so an interrupted run loses little.
    with open(output_path, "w", encoding="utf-8") as output:
        for record in kept:
            output.write(json.dumps(record, ensure_ascii=False) + "\n")

        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            futures = []
            for scenario in to_run:
                futures.append(pool.submit(run_scenario, client, scenario))

            for future in as_completed(futures):
                record = future.result()
                output.write(json.dumps(record, ensure_ascii=False) + "\n")
                output.flush()
                print(record["id"], record["status"], len(record["turns"]), "turns",
                      record["error"] or "")

    # Send any spans still waiting in the exporter's queue.
    tracing.stop_tracing()

    # Summary per scenario group, read back from the file.
    totals = {}
    for record in read_jsonl(output_path):
        group = record["scenario_group"]
        if group not in totals:
            totals[group] = {"complete": 0, "not complete": 0}
        if record["status"] == "complete":
            totals[group]["complete"] = totals[group]["complete"] + 1
        else:
            totals[group]["not complete"] = totals[group]["not complete"] + 1
    for group in sorted(totals):
        print(group + ":", totals[group]["complete"], "complete,", totals[group]["not complete"], "not complete")

    for counts in totals.values():
        if counts["not complete"] > 0:
            print("Rerun the failed scenarios with --resume.")
            sys.exit(1)


if __name__ == "__main__":
    main()
