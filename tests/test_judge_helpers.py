"""Tests for analysis/helpers.py (HW5 judge calibration). No API calls."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from analysis import helpers  # noqa: E402


class TempStateTestCase(unittest.TestCase):
    """Point every helpers path at a temp folder so tests never touch analysis/state."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.saved = {}
        paths = {
            "STATE_DIR": root / "state",
            "REPORT_DIR": root / "report",
            "REVIEW_DATA_DIR": root / "review",
            "TRACE_INPUTS_PATH": root / "state" / "hw5_trace_inputs.json",
            "LABELS_DIR": root / "state" / "hw5_labels",
            "SPLITS_PATH": root / "state" / "splits.json",
            "JUDGES_DIR": root / "state" / "judges",
        }
        for name, value in paths.items():
            self.saved[name] = getattr(helpers, name)
            setattr(helpers, name, value)

    def tearDown(self):
        for name, value in self.saved.items():
            setattr(helpers, name, value)
        self.temp.cleanup()

    def write_labels(self, passes, fails):
        helpers.LABELS_DIR.mkdir(parents=True, exist_ok=True)
        with open(helpers.LABELS_DIR / "m.jsonl", "w", encoding="utf-8") as handle:
            for index in range(passes):
                handle.write(json.dumps({"trace_id": "p" + str(index), "label": 1}) + "\n")
            for index in range(fails):
                handle.write(json.dumps({"trace_id": "f" + str(index), "label": 0}) + "\n")


class TestSplit(TempStateTestCase):
    def test_allocation_is_stratified_and_exact(self):
        allocation = helpers.allocate_counts({1: 9, 0: 11}, [4, 8, 8])
        for index, total in enumerate([4, 8, 8]):
            self.assertEqual(allocation[1][index] + allocation[0][index], total)
        self.assertEqual(sum(allocation[1]), 9)
        self.assertEqual(sum(allocation[0]), 11)
        # Each split gets both classes.
        for index in range(3):
            self.assertGreater(allocation[1][index], 0)
            self.assertGreater(allocation[0][index], 0)

    def test_split_is_disjoint_complete_and_fixed(self):
        self.write_labels(10, 10)
        first = helpers.split_labels("m", counts=(4, 8, 8), seed=7)
        everything = first["splits"]["train"] + first["splits"]["dev"] + first["splits"]["test"]
        self.assertEqual(len(everything), 20)
        self.assertEqual(len(set(everything)), 20)
        self.assertEqual(first["class_counts"]["train"], {"pass": 2, "fail": 2})
        self.assertEqual(first["class_counts"]["dev"], {"pass": 4, "fail": 4})
        # A second call returns the saved split instead of re-splitting.
        self.write_labels(12, 8)
        second = helpers.split_labels("m", counts=(4, 8, 8), seed=99)
        self.assertEqual(first["splits"], second["splits"])

    def test_split_refuses_when_a_class_is_missing_from_a_split(self):
        self.write_labels(19, 1)
        with self.assertRaises(ValueError):
            helpers.split_labels("m", counts=(4, 8, 8), seed=7, min_per_class=1)

    def test_counts_must_match_labels(self):
        self.write_labels(5, 5)
        with self.assertRaises(ValueError):
            helpers.split_labels("m", counts=(4, 8, 8))


class TestJudges(TempStateTestCase):
    def test_register_versions_and_dedupes(self):
        first = helpers.register_judge("m", "prompt A", "gpt-4o-mini")
        again = helpers.register_judge("m", "prompt A", "gpt-4o-mini")
        second = helpers.register_judge("m", "prompt B", "gpt-4o-mini")
        self.assertEqual(first["judge_id"], again["judge_id"])
        self.assertEqual(first["version"], 0)
        self.assertEqual(second["version"], 1)

    def test_test_split_is_locked_until_frozen(self):
        record = helpers.register_judge("m", "prompt", "gpt-4o-mini")
        with self.assertRaises(PermissionError):
            helpers.run_judge(record["judge_id"], split="test")
        with self.assertRaises(PermissionError):
            helpers.judge_alignment(record["judge_id"], split="test")

    def test_only_one_frozen_judge_per_mode(self):
        first = helpers.register_judge("m", "prompt A", "gpt-4o-mini")
        second = helpers.register_judge("m", "prompt B", "gpt-4o-mini")
        helpers.freeze_judge(first["judge_id"])
        with self.assertRaises(ValueError):
            helpers.freeze_judge(second["judge_id"])


class TestRendering(unittest.TestCase):
    def test_final_reply_is_marked(self):
        trace = [
            {"role": "user", "content": "Is it in stock?"},
            {"role": "assistant", "content": "Which one?"},
            {"role": "user", "content": "The big one."},
            {"role": "assistant", "content": "Yes."},
        ]
        text = helpers.render_trace(trace)
        self.assertIn("ASSISTANT (turn 1):\nWhich one?", text)
        self.assertIn("ASSISTANT (turn 2) - FINAL REPLY BEING JUDGED:\nYes.", text)

    def test_all_replies_style_has_no_final_marker(self):
        trace = [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]
        text = helpers.render_trace(trace, "all_replies")
        self.assertIn("ASSISTANT (turn 1):\nHello", text)
        self.assertNotIn("FINAL REPLY", text)

    def test_prompt_braces_are_literal(self):
        prompt = helpers.build_judge_prompt("Output {\"result\": \"Pass\"}")
        self.assertTrue(prompt.startswith("{% raw %}"))
        self.assertIn("{{ input.trace_text }}", prompt)

    def test_normalise_verdict(self):
        self.assertEqual(helpers.normalise_verdict("Pass"), 1)
        self.assertEqual(helpers.normalise_verdict(" fail "), 0)
        self.assertIsNone(helpers.normalise_verdict("maybe"))


class TestMetrics(unittest.TestCase):
    def test_wilson_matches_handout_example(self):
        # Handout: 16 of 20 Fail cases detected -> TNR 0.80, CI about 0.58 to 0.92.
        low, high = helpers.wilson_interval(16, 20)
        self.assertAlmostEqual(low, 0.584, places=2)
        self.assertAlmostEqual(high, 0.919, places=2)
        self.assertEqual(helpers.wilson_interval(0, 0), (None, None))

    def test_alignment_code_counts_confusion_matrix(self):
        namespace = {}
        exec(helpers.ALIGNMENT_CODE, namespace)
        items = [
            {"human": 1, "judge": 1}, {"human": 1, "judge": 0},
            {"human": 0, "judge": 0}, {"human": 0, "judge": 0},
            {"human": 0, "judge": 1}, {"human": 1, "judge": None},
        ]
        result = namespace["transform"](items)
        self.assertEqual((result["tp"], result["fn"], result["tn"], result["fp"]), (1, 1, 2, 1))
        self.assertEqual(result["invalid_verdicts"], 1)
        self.assertEqual(result["tpr"], 0.5)
        self.assertAlmostEqual(result["tnr"], 0.6667, places=3)
        self.assertEqual(result["tpr_ci95"], list(helpers.wilson_interval(1, 2)))


if __name__ == "__main__":
    unittest.main()
