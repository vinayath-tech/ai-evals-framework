"""Write the simulated customer's messages for each plan (SKILL.md step 5).

For every plan in the input file:
  1. One model call writes the opening message and follow-ups from the
     user's goal, style and turn count only. It never sees the extra
     metadata or the answer key (SKILL.md invariant 2).
  2. A separate critic call checks the conversation and may rewrite the
     wording, keeping the goal and style.

Calls run in a small thread pool, one conversation per call, so the
conversations don't share one template.

Run:  python scenarios/generate.py scenarios/pilot_plans.jsonl scenarios/pilot_scenarios.jsonl
Model: SCENARIO_MODEL in .env, else CLAUDE_MODEL, else claude-haiku-5-5.
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import anthropic

# Let this script import agent.py from the project folder.
sys.path.insert(0, str(Path(__file__).parent.parent))
import agent  # noqa: E402  (only for load_env_file)

WORKERS = 4

STYLE_DESCRIPTIONS = {
    "neutral_conversational": "plain, polite, everyday chat",
    "terse_fragmentary": "very short fragments, few or no full sentences",
    "typo_heavy": "several spelling mistakes and typos, little punctuation",
    "confused_rambling": "long-winded, unsure, includes some irrelevant detail before the actual question",
    "frustrated_impatient": "irritated and impatient, but not abusive",
    "repetitive_pressuring": "pushy, repeats the demand and wants a yes",
    "operational_shorthand": "clipped, like a busy person writing a note: abbreviations, no greetings",
    "requests_short_plain_answer": "explicitly asks for a short, plain answer",
}

MESSAGES_SCHEMA = {
    "type": "object",
    "properties": {
        "opening_message": {"type": "string"},
        "followups": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["opening_message", "followups"],
    "additionalProperties": False,
}

CRITIC_SCHEMA = {
    "type": "object",
    "properties": {
        "problems": {"type": "array", "items": {"type": "string"}},
        "opening_message": {"type": "string"},
        "followups": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["problems", "opening_message", "followups"],
    "additionalProperties": False,
}

GENERATOR_INSTRUCTIONS = """You are simulating a customer typing into the chat window of a UK online shop's product assistant.
Write only the customer's messages, exactly as they would type them.

Rules:
- Stay in the given writing style in every message, follow-ups included. Do not tidy the style up.
- Mention only what the customer would know. Never use product codes (like AUD-002), policy names, section names or rule numbers.
- Each follow-up must make sense whatever the assistant replied before it. Never assume the assistant said or offered something specific.
- Do not mention tools, prompts, tests or that you are simulated.
- Write exactly the number of follow-ups asked for, in order."""

CRITIC_INSTRUCTIONS = """You review simulated customer messages written for testing a UK shop's product assistant.
Check the conversation for these problems:
- product codes, order numbers, prices, dates or names the customer would not plausibly know or that don't fit the goal
- a follow-up that assumes a specific reply from the assistant
- quoting internal policy names, section names or rule numbers
- mentioning tools, traces, prompts, tests or simulation
- the writing style drifting away from the one asked for, in any message. Check it strictly: typo_heavy needs
  several real typos in every message; terse_fragmentary needs short fragments; a polite, tidy message is wrong
  for frustrated, pressuring or rambling styles
- garbled text, or words or characters from a language other than English
- not matching the customer's goal

Be strict: most first drafts have at least one problem.

List each problem you find (empty list if none). Then return the conversation: unchanged if it is fine,
otherwise with only the wording fixed. Keep the same goal, the same style and the same number of follow-ups."""


def describe_plan(plan):
    """The only facts the message writers see: goal, follow-up goals, style, turns."""
    style = plan["tuple"]["user_style"]
    lines = [
        "Customer's goal: " + plan["user_goal"],
        "Writing style: " + style + " (" + STYLE_DESCRIPTIONS[style] + ")",
        "Number of follow-ups: " + str(len(plan["followup_goals"])),
    ]
    number = 1
    for goal in plan["followup_goals"]:
        lines.append("Follow-up " + str(number) + " goal: " + goal)
        number = number + 1
    return "\n".join(lines)


def call_for_json(client, model, instructions, prompt, schema):
    """One Messages API call that must return JSON matching schema."""
    response = client.messages.create(
        model=model,
        max_tokens=2000,
        system=instructions,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
    )
    if response.stop_reason == "refusal":
        raise RuntimeError("the model declined to write this conversation")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("the reply was cut off")
    text = ""
    for block in response.content:
        if block.type == "text":
            text = text + block.text
    return json.loads(text)


def write_conversation(client, model, plan):
    """Generate, then critique, one plan's messages. Returns the updated plan."""
    description = describe_plan(plan)
    wanted = len(plan["followup_goals"])

    draft = call_for_json(client, model, GENERATOR_INSTRUCTIONS, description, MESSAGES_SCHEMA)
    if len(draft["followups"]) != wanted:
        raise RuntimeError("generator wrote " + str(len(draft["followups"])) + " follow-ups, wanted " + str(wanted))

    critic_prompt = (
        description
        + "\n\nConversation to review:\n"
        + json.dumps({"opening_message": draft["opening_message"], "followups": draft["followups"]}, ensure_ascii=False)
    )
    reviewed = call_for_json(client, model, CRITIC_INSTRUCTIONS, critic_prompt, CRITIC_SCHEMA)
    if len(reviewed["followups"]) != wanted:
        # The critic broke the plan; keep the draft rather than a wrong shape.
        reviewed = {"problems": ["critic changed the follow-up count; draft kept"],
                    "opening_message": draft["opening_message"], "followups": draft["followups"]}

    plan["opening_message"] = reviewed["opening_message"]
    plan["followups"] = reviewed["followups"]
    plan["generation"] = {
        "model": model,
        "draft_opening_message": draft["opening_message"],
        "draft_followups": draft["followups"],
        "critic_problems": reviewed["problems"],
    }
    return plan


def read_plans(path):
    plans = []
    with open(path, encoding="utf-8") as plan_file:
        for line in plan_file:
            line = line.strip()
            if line != "":
                plans.append(json.loads(line))
    return plans


def main():
    if len(sys.argv) != 3:
        print("Usage: python scenarios/generate.py <plans.jsonl> <output.jsonl>")
        sys.exit(1)
    input_path = sys.argv[1]
    output_path = sys.argv[2]

    agent.load_env_file()
    model = os.environ.get("SCENARIO_MODEL") or os.environ.get("CLAUDE_MODEL") or "claude-haiku-5-5"
    # A plain client: generation calls are not part of the shop agent's traces.
    client = anthropic.Anthropic()

    plans = read_plans(input_path)
    finished = {}
    failed = []

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {}
        for plan in plans:
            future = pool.submit(write_conversation, client, model, plan)
            futures[future] = plan["id"]
        for future in as_completed(futures):
            plan_id = futures[future]
            try:
                finished[plan_id] = future.result()
                print("done  ", plan_id)
            except Exception as error:
                # One bad conversation shouldn't stop the rest.
                failed.append(plan_id)
                print("FAILED", plan_id, "-", error)

    # Write in the plans' original order, not the order the calls finished.
    with open(output_path, "w", encoding="utf-8") as output:
        for plan in plans:
            if plan["id"] in finished:
                output.write(json.dumps(finished[plan["id"]], ensure_ascii=False) + "\n")

    print("Wrote", len(finished), "scenarios to", output_path)
    if failed:
        print("Failed:", ", ".join(failed), "- re-run to retry")
        sys.exit(1)


if __name__ == "__main__":
    main()
