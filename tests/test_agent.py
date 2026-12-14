"""Tests for agent.py that never call the Claude API.

A fake client returns scripted responses, so we can check the tool loop:
tools get run, results go back with the right IDs, and the history is
left in a sensible state.
"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import agent
import tools
from tests import test_tools

# Reuse the temp database and policy index from test_tools.
setUpModule = test_tools.setUpModule
tearDownModule = test_tools.tearDownModule


def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_block(block_id, name, tool_input):
    return SimpleNamespace(type="tool_use", id=block_id, name=name, input=tool_input)


def fake_client(responses):
    """A stand-in for anthropic.Anthropic() that returns the given
    responses in order and records every request it was sent."""
    sent_requests = []
    remaining = list(responses)

    def create(**kwargs):
        # Copy the message list: the agent keeps appending to the real one.
        request = dict(kwargs)
        request["messages"] = list(kwargs["messages"])
        sent_requests.append(request)
        return remaining.pop(0)

    client = SimpleNamespace(messages=SimpleNamespace(create=create))
    return client, sent_requests


class TestLoadEnvFile(unittest.TestCase):

    def test_reads_values_and_skips_comments(self):
        folder = Path(tempfile.mkdtemp())
        env_path = folder / ".env"
        env_path.write_text("# comment\nTEST_ENV_A=hello\nTEST_ENV_B=\"quoted\"\nTEST_ENV_EMPTY=\n", encoding="utf-8")
        try:
            agent.load_env_file(env_path)
            self.assertEqual(os.environ["TEST_ENV_A"], "hello")
            self.assertEqual(os.environ["TEST_ENV_B"], "quoted")
            self.assertNotIn("TEST_ENV_EMPTY", os.environ)
        finally:
            for key in ("TEST_ENV_A", "TEST_ENV_B"):
                os.environ.pop(key, None)
            env_path.unlink()
            folder.rmdir()

    def test_real_environment_wins(self):
        folder = Path(tempfile.mkdtemp())
        env_path = folder / ".env"
        env_path.write_text("TEST_ENV_C=from_file\n", encoding="utf-8")
        os.environ["TEST_ENV_C"] = "from_shell"
        try:
            agent.load_env_file(env_path)
            self.assertEqual(os.environ["TEST_ENV_C"], "from_shell")
        finally:
            os.environ.pop("TEST_ENV_C", None)
            env_path.unlink()
            folder.rmdir()


class TestRunTool(unittest.TestCase):

    def test_runs_tool(self):
        text, is_error = agent.run_tool("check_stock", {"sku": "AUD-003"})
        self.assertFalse(is_error)
        self.assertEqual(json.loads(text)["total_units"], 8)

    def test_unknown_tool(self):
        text, is_error = agent.run_tool("delete_everything", {})
        self.assertTrue(is_error)

    def test_bad_arguments(self):
        text, is_error = agent.run_tool("get_product", {"colour": "red"})
        self.assertTrue(is_error)

    def test_tool_error_is_flagged(self):
        text, is_error = agent.run_tool("get_product", {"sku": "NOPE-1"})
        self.assertTrue(is_error)

    def test_every_schema_has_a_function(self):
        for schema in agent.TOOL_SCHEMAS:
            self.assertIn(schema["name"], tools.TOOL_FUNCTIONS)


class TestAnswerQuestion(unittest.TestCase):

    def test_tool_loop(self):
        responses = [
            SimpleNamespace(stop_reason="tool_use", content=[
                tool_block("t1", "check_stock", {"sku": "AUD-003"}),
                tool_block("t2", "get_product", {"sku": "AUD-003"}),
            ]),
            SimpleNamespace(stop_reason="end_turn", content=[text_block("8 in Manchester.")]),
        ]
        client, sent = fake_client(responses)
        messages = []

        result = agent.answer_question(client, messages, "Is the mini speaker in stock?")

        self.assertEqual(result["text"], "8 in Manchester.")
        self.assertEqual(len(result["tool_calls"]), 2)
        # Both tool results go back in ONE user message, matched by ID.
        tool_message = sent[1]["messages"][-1]
        self.assertEqual(tool_message["role"], "user")
        self.assertEqual(tool_message["content"][0]["tool_use_id"], "t1")
        self.assertEqual(tool_message["content"][1]["tool_use_id"], "t2")
        # question, assistant tool call, tool results, final answer
        self.assertEqual(len(messages), 4)

    def test_refusal_rolls_back_history(self):
        responses = [SimpleNamespace(stop_reason="refusal", content=[])]
        client, sent = fake_client(responses)
        messages = [{"role": "user", "content": "earlier"}, {"role": "assistant", "content": "ok"}]

        result = agent.answer_question(client, messages, "something bad")

        self.assertEqual(result["stop_reason"], "refusal")
        self.assertEqual(len(messages), 2)

    def test_stops_after_too_many_tool_rounds(self):
        responses = []
        for number in range(agent.MAX_TOOL_ROUNDS + 1):
            responses.append(SimpleNamespace(stop_reason="tool_use", content=[
                tool_block("t" + str(number), "list_policies", {}),
            ]))
        client, sent = fake_client(responses)
        messages = []

        result = agent.answer_question(client, messages, "loop forever")

        self.assertEqual(result["stop_reason"], "too_many_tool_calls")
        self.assertEqual(messages, [])


if __name__ == "__main__":
    unittest.main()
