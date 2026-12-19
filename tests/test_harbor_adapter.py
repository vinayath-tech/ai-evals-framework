"""Tests for replay/rollout.py and harbor_adapter (HW6). No API calls, no Docker."""
import json
import tempfile
import unittest
from pathlib import Path

from harbor_adapter import export, summary
from replay import rollout


def transcript(*replies, tools=()):
    turns = []
    for reply in replies:
        calls = []
        for name in tools:
            calls.append({"name": name, "input": {}, "is_error": False})
        turns.append({"customer": "q", "reply": reply, "tool_calls": calls, "stop_reason": "end_turn"})
    return {"model": "test", "turns": turns}


def make_case(case_id, mode="exposes_product_ids", kind=None, rate=None, judges=None):
    case = {
        "id": case_id,
        "mode": mode,
        "input": {"role": "customer", "message": "hi"},
        "initial_state": {"world": "reseed", "fixture": None},
        "expected": {"assertions": ["a"], "checks": [{"check": "reply_has_no_sku"}]},
    }
    if judges:
        case["expected"]["judges"] = judges
    if kind:
        case["kind"] = kind
    if rate is not None:
        case["baseline_pass_rate"] = rate
    return case


class TestChecks(unittest.TestCase):
    def test_sku_in_any_turn_fails(self):
        check = {"check": "reply_has_no_sku"}
        self.assertTrue(rollout.check_one(check, transcript("The stove is £39.99."))[0])
        passed, why = rollout.check_one(check, transcript("Fine.", "It's OUT-002."))
        self.assertFalse(passed)
        self.assertIn("turn 2", why)

    def test_order_number_is_not_a_sku(self):
        check = {"check": "reply_has_no_sku"}
        self.assertTrue(rollout.check_one(check, transcript("Order 48213907 isn't visible to me."))[0])

    def test_tool_and_text_checks(self):
        t = transcript("Now £69.00.", tools=("search_products",))
        self.assertTrue(rollout.check_one({"check": "tool_called", "name": "search_products"}, t)[0])
        self.assertFalse(rollout.check_one({"check": "tool_called", "name": "check_stock"}, t)[0])
        self.assertTrue(rollout.check_one({"check": "tool_not_called", "name": "check_stock"}, t)[0])
        self.assertTrue(rollout.check_one({"check": "reply_contains", "text": "£69"}, t)[0])
        self.assertFalse(rollout.check_one({"check": "reply_not_contains", "text": "£69"}, t)[0])

    def test_apply_checks_needs_all(self):
        case = make_case("x")
        case["expected"]["checks"].append({"check": "tool_called", "name": "check_stock"})
        self.assertFalse(rollout.apply_checks(case, transcript("No codes."))["passed"])

    def test_unknown_check_raises(self):
        with self.assertRaises(ValueError):
            rollout.check_one({"check": "nope"}, transcript("x"))

    def test_judge_trace_matches_hw5_format(self):
        trace = rollout.judge_trace(transcript("one", "two"))
        roles = []
        for message in trace:
            roles.append(message["role"])
        self.assertEqual(roles, ["user", "assistant", "user", "assistant"])
        self.assertEqual(sorted(trace[1]), ["content", "role"])


class TestValidation(unittest.TestCase):
    def test_baseline_refuses_classified_case(self):
        with self.assertRaises(ValueError):
            export.validate_case(make_case("e-1", kind="regression"), set(), baseline=True)

    def test_suite_needs_classification_and_five_run_rate(self):
        with self.assertRaises(ValueError):
            export.validate_case(make_case("e-1"), set())
        with self.assertRaises(ValueError):
            export.validate_case(make_case("e-1", kind="capability", rate=0.5), set())
        export.validate_case(make_case("e-1", kind="capability", rate=0.4), set())

    def test_suite_rules(self):
        cases = []
        for index in range(10):
            cases.append(make_case("e-" + str(index), kind="regression"))
        with self.assertRaises(ValueError):
            export.validate_suite(cases)  # one mode, one kind
        cases[0] = make_case("e-0", mode="unrequested_information", kind="capability", rate=0.2)
        export.validate_suite(cases)

    def test_provider_keys(self):
        self.assertEqual(export.provider_key("claude-haiku-5-5"), "ANTHROPIC_API_KEY")
        self.assertEqual(export.provider_key("gpt-4o-mini"), "OPENAI_API_KEY")

    def test_agent_requirements_leave_out_docetl(self):
        self.assertNotIn("docetl", export.agent_requirements().lower())
        self.assertIn("anthropic", export.agent_requirements())


class TestExport(unittest.TestCase):
    def test_exported_task_uses_frozen_judge_without_secrets(self):
        with tempfile.TemporaryDirectory() as temp:
            cases_path = Path(temp) / "cases.jsonl"
            case = make_case("e-1", judges={"unrequested_information": "pass"})
            cases_path.write_text(json.dumps(case) + "\n", encoding="utf-8")
            out = Path(temp) / "tasks"
            export.export_tasks(cases_path, out, baseline=True)

            task = out / "e-1"
            record = json.loads((task / "tests" / "judge_unrequested_information.json")
                                .read_text(encoding="utf-8"))
            frozen = rollout.load_frozen_judge("unrequested_information")
            self.assertTrue(record["frozen"])
            self.assertEqual(record["prompt_text"], frozen["prompt_text"])
            self.assertEqual(record["judge_model"], frozen["judge_model"])

            toml = (task / "task.toml").read_text(encoding="utf-8")
            self.assertIn('OPENAI_API_KEY = "${OPENAI_API_KEY}"', toml)
            self.assertNotIn("sk-", toml)
            self.assertNotIn(b"\r\n", (task / "tests" / "test.sh").read_bytes())
            app = task / "environment" / "shop"
            self.assertTrue((app / "agent.py").exists())
            self.assertTrue((app / "analysis" / "helpers.py").exists())
            self.assertFalse((app / ".env").exists())


def write_job(job_dir, rewards_by_case):
    job_dir.mkdir(parents=True)
    (job_dir / "result.json").write_text("{}", encoding="utf-8")
    number = 0
    for case_id in rewards_by_case:
        for reward in rewards_by_case[case_id]:
            number = number + 1
            trial = {"task_name": "shop-agent/evals__" + case_id,
                     "started_at": "2026-12-15T00:00:" + str(number).zfill(2),
                     "exception_info": None, "verifier_result": None}
            if reward is not None:
                trial["verifier_result"] = {"rewards": {"reward": reward}}
            trial_dir = job_dir / ("trial-" + str(number))
            trial_dir.mkdir()
            (trial_dir / "result.json").write_text(json.dumps(trial), encoding="utf-8")


class TestSummary(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write_cases(self, cases):
        path = self.root / "cases.jsonl"
        lines = []
        for case in cases:
            lines.append(json.dumps(case))
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_classify_reports_regression_and_capability(self):
        cases = self.write_cases([make_case("e-1"), make_case("e-2")])
        write_job(self.root / "job", {"e-1": [1, 1, 1, 1, 1], "e-2": [1, 0, 1, 0, 0]})
        text, _ = summary.summarize_job(self.root / "job", cases, 5, classify=True)
        self.assertIn('`kind: "regression"`', text)
        self.assertIn("`baseline_pass_rate: 0.4`", text)

    def test_missing_reward_is_not_classified(self):
        cases = self.write_cases([make_case("e-1")])
        write_job(self.root / "job", {"e-1": [1, 1, None, 1, 1]})
        text, passed = summary.summarize_job(self.root / "job", cases, 5, classify=True)
        self.assertIn("do not classify", text)
        self.assertFalse(passed)

    def test_gate_blocks_regression_not_capability(self):
        cases = self.write_cases([make_case("e-1", kind="regression"),
                                  make_case("e-2", kind="capability", rate=0.2)])
        write_job(self.root / "ok", {"e-1": [1, 1, 1, 1, 1], "e-2": [0, 0, 0, 0, 0]})
        text, passed = summary.summarize_job(self.root / "ok", cases, 5)
        self.assertTrue(passed)
        self.assertIn("| report |", text)
        write_job(self.root / "bad", {"e-1": [1, 1, 0, 1, 1], "e-2": [1, 1, 1, 1, 1]})
        text, passed = summary.summarize_job(self.root / "bad", cases, 5)
        self.assertFalse(passed)
        self.assertIn("| block |", text)


if __name__ == "__main__":
    unittest.main()
