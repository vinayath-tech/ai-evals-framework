"""Tests for tracing.py and the spans agent.py makes.

Spans are collected in memory, so these tests need neither Langfuse,
Docker nor the Claude API.
"""
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import agent
import tracing
from tests import test_agent
from tests import test_tools

# Reuse the temp database and policy index from test_tools.
setUpModule = test_tools.setUpModule
tearDownModule = test_tools.tearDownModule

LANGFUSE_VARIABLES = ["LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_TRACE_CONTENT"]


def environment_without_langfuse():
    """A copy of os.environ with every Langfuse variable removed."""
    copy = dict(os.environ)
    for name in LANGFUSE_VARIABLES:
        copy.pop(name, None)
    return copy


def tracing_client(responses):
    """The fake client from test_agent, plus the with_options() method the
    agent uses to pass the conversation ID to the SDK."""
    client, sent = test_agent.fake_client(responses)
    client.open_telemetry = {"traces": {"content_mode": "content"}}
    client.options_seen = []

    def with_options(open_telemetry):
        client.options_seen.append(open_telemetry)
        return client

    client.with_options = with_options
    return client, sent


def stock_question_responses():
    return [
        SimpleNamespace(stop_reason="tool_use", content=[
            test_agent.tool_block("t1", "check_stock", {"sku": "AUD-003"}),
            test_agent.tool_block("t2", "get_product", {"sku": "NOPE-999"}),
        ]),
        SimpleNamespace(stop_reason="end_turn", content=[test_agent.text_block("8 in Manchester.")]),
    ]


class TestTracingSwitch(unittest.TestCase):

    def test_off_without_langfuse_keys(self):
        with mock.patch.dict(os.environ, environment_without_langfuse(), clear=True):
            self.assertIsNone(tracing.langfuse_settings())
            self.assertFalse(tracing.start_tracing())
        self.assertFalse(tracing.is_enabled())
        self.assertIsNone(tracing.anthropic_client_options())

    def test_spans_do_nothing_when_off(self):
        # The agent opens spans even when tracing is off; they must be no-ops.
        span = tracing.get_tracer().start_span("anything")
        self.assertFalse(span.is_recording())
        span.end()

    def test_settings_need_all_three_values(self):
        values = environment_without_langfuse()
        values["LANGFUSE_PUBLIC_KEY"] = "pk-lf-test"
        values["LANGFUSE_HOST"] = "http://localhost:3000/"
        with mock.patch.dict(os.environ, values, clear=True):
            self.assertIsNone(tracing.langfuse_settings())
            os.environ["LANGFUSE_SECRET_KEY"] = "sk-lf-test"
            settings = tracing.langfuse_settings()
        # The trailing slash is removed so the endpoint path joins cleanly.
        self.assertEqual(settings["host"], "http://localhost:3000")

    def test_conversation_ids_are_random(self):
        first = tracing.new_conversation_id()
        second = tracing.new_conversation_id()
        self.assertTrue(first.startswith("conv-"))
        self.assertNotEqual(first, second)


class TestAgentSpans(unittest.TestCase):

    def setUp(self):
        # Swap in a provider that keeps finished spans in memory.
        self.exporter = InMemorySpanExporter()
        tracing.TRACER_PROVIDER = tracing.make_provider(SimpleSpanProcessor(self.exporter))
        tracing.RECORD_CONTENT = True

    def tearDown(self):
        tracing.TRACER_PROVIDER.shutdown()
        tracing.TRACER_PROVIDER = None
        tracing.RECORD_CONTENT = True

    def spans_by_name(self):
        spans = {}
        for span in self.exporter.get_finished_spans():
            spans[span.name] = span
        return spans

    def test_question_span_contains_one_span_per_tool(self):
        client, sent = tracing_client(stock_question_responses())
        agent.answer_question(client, [], "Is the mini speaker in stock?", "conv-test1")

        spans = self.spans_by_name()
        self.assertEqual(sorted(spans), ["chat.question", "tool.check_stock", "tool.get_product"])
        root = spans["chat.question"]
        self.assertIsNone(root.parent)
        for name in ("tool.check_stock", "tool.get_product"):
            self.assertEqual(spans[name].parent.span_id, root.context.span_id)
            self.assertEqual(spans[name].attributes["langfuse.observation.type"], "tool")

        # Langfuse v4 filters on each span, so every span carries the session and trace name.
        for span in spans.values():
            self.assertEqual(span.attributes["langfuse.session.id"], "conv-test1")
            self.assertEqual(span.attributes["langfuse.trace.name"], "chat.question")

        self.assertEqual(root.attributes["langfuse.observation.input"], "Is the mini speaker in stock?")
        self.assertEqual(root.attributes["langfuse.observation.output"], "8 in Manchester.")
        self.assertEqual(root.attributes["shop.tool_call_count"], 2)
        self.assertIn("AUD-003", spans["tool.check_stock"].attributes["langfuse.observation.input"])

    def test_failed_tool_is_marked_as_error(self):
        client, sent = tracing_client(stock_question_responses())
        agent.answer_question(client, [], "Is the mini speaker in stock?", "conv-test2")

        spans = self.spans_by_name()
        bad = spans["tool.get_product"]
        self.assertTrue(bad.attributes["shop.tool.is_error"])
        self.assertEqual(bad.attributes["langfuse.observation.level"], "ERROR")
        self.assertFalse(spans["tool.check_stock"].attributes["shop.tool.is_error"])

    def test_conversation_id_is_passed_to_the_sdk(self):
        client, sent = tracing_client(stock_question_responses())
        agent.answer_question(client, [], "Is the mini speaker in stock?", "conv-test3")
        self.assertEqual(len(client.options_seen), 1)
        options = client.options_seen[0]
        self.assertEqual(options["conversation_id"], "conv-test3")
        # The client's other tracing options are kept, not replaced.
        self.assertEqual(options["traces"], {"content_mode": "content"})

    def test_content_can_be_switched_off(self):
        tracing.RECORD_CONTENT = False
        client, sent = tracing_client(stock_question_responses())
        agent.answer_question(client, [], "Is the mini speaker in stock?", "conv-test4")
        for span in self.exporter.get_finished_spans():
            self.assertNotIn("langfuse.observation.input", span.attributes)
            self.assertNotIn("langfuse.observation.output", span.attributes)

    def test_other_libraries_spans_inherit_trace_name_and_session(self):
        # Stands in for the anthropic SDK, which makes its own span per Claude
        # call without any Langfuse attributes.
        sdk_tracer = tracing.TRACER_PROVIDER.get_tracer("pretend-anthropic-sdk")
        with tracing.get_tracer().start_as_current_span("chat.question") as root:
            tracing.set_common_attributes(root, "conv-test5")
            with sdk_tracer.start_as_current_span("anthropic.messages.create"):
                pass
        spans = self.spans_by_name()
        child = spans["anthropic.messages.create"]
        self.assertEqual(child.attributes["langfuse.trace.name"], "chat.question")
        self.assertEqual(child.attributes["langfuse.session.id"], "conv-test5")

    def test_scenario_id_reaches_every_span(self):
        client, sent = tracing_client(stock_question_responses())
        agent.answer_question(client, [], "Is the mini speaker in stock?", "conv-test6", "pilot-0001")
        spans = self.exporter.get_finished_spans()
        self.assertEqual(len(spans), 3)
        for span in spans:
            self.assertEqual(span.attributes["shopping.scenario_id"], "pilot-0001")
            self.assertEqual(span.attributes["langfuse.trace.metadata.scenario_id"], "pilot-0001")

    def test_no_scenario_id_outside_scenario_runs(self):
        client, sent = tracing_client(stock_question_responses())
        agent.answer_question(client, [], "Is the mini speaker in stock?", "conv-test7")
        for span in self.exporter.get_finished_spans():
            self.assertNotIn("shopping.scenario_id", span.attributes)

    def test_long_tool_results_are_shortened(self):
        long_text = "x" * (tracing.MAX_ATTRIBUTE_CHARS + 500)
        self.assertEqual(len(tracing.shorten(long_text)), tracing.MAX_ATTRIBUTE_CHARS + len("... (cut)"))
        self.assertEqual(tracing.shorten("short"), "short")


if __name__ == "__main__":
    unittest.main()
