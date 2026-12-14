"""Command-line chat with the shopping assistant.

Run:          python chat.py
Show tools:   python chat.py --debug   (prints each tool Claude calls)

Type "reset" to start a new conversation, or "quit" to exit.
"""
import os
import sys

import anthropic

import agent
import tools
import tracing
from pathlib import Path


def check_setup():
    """Return a list of problems that would stop the agent working."""
    problems = []
    if not os.environ.get("ANTHROPIC_API_KEY"):
        problems.append("No API key found. Add ANTHROPIC_API_KEY=... to the .env file.")
    if not tools.catalogue_ready():
        problems.append("No product data. Run: python seed_db.py")
    if not Path(tools.INDEX_PATH).exists():
        problems.append("No policy index. Run: python build_policy_index.py")
    return problems


def print_tool_calls(tool_calls):
    for call in tool_calls:
        marker = "  [tool]"
        if call["is_error"]:
            marker = "  [tool error]"
        print(marker, call["name"], call["input"])


def main():
    debug = "--debug" in sys.argv

    client = agent.create_client()
    problems = check_setup()
    if len(problems) > 0:
        for problem in problems:
            print(problem)
        return

    print("Shop assistant (model: " + agent.get_model() + ")")
    print('Ask about products, stock, delivery or returns. Type "reset" or "quit".')
    print()

    messages = []
    # Groups this chat's traces into one Langfuse session (if tracing is on).
    conversation_id = tracing.new_conversation_id()
    while True:
        try:
            question = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            # Ctrl+C / Ctrl+Z: leave quietly instead of showing a traceback.
            print()
            break

        if question == "":
            continue
        if question.lower() in ("quit", "exit"):
            break
        if question.lower() == "reset":
            messages = []
            conversation_id = tracing.new_conversation_id()
            print("(New conversation started.)\n")
            continue

        # Most specific errors first, so each gets a helpful message.
        # The SDK already retries rate limits and network blips twice.
        # On an error, the half-finished turn is cut off the history
        # (del messages[history_length:]) so earlier questions are kept.
        history_length = len(messages)
        try:
            result = agent.answer_question(client, messages, question, conversation_id)
        except anthropic.AuthenticationError:
            print("The API key was rejected. Check ANTHROPIC_API_KEY in .env.")
            break
        except anthropic.RateLimitError:
            print("Too many requests right now. Wait a moment and try again.\n")
            del messages[history_length:]
            continue
        except anthropic.APIStatusError as error:
            print("The API returned an error (" + str(error.status_code) + "): " + str(error.message) + "\n")
            del messages[history_length:]
            continue
        except anthropic.APIConnectionError:
            print("Could not reach the API. Check your internet connection.\n")
            del messages[history_length:]
            continue

        if debug:
            print_tool_calls(result["tool_calls"])
        print("Assistant:", result["text"])
        print()


if __name__ == "__main__":
    main()
