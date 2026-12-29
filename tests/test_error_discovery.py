"""Tests for the error-discovery tooling in analysis/ (no server, no API)."""

import sys
import unittest
from pathlib import Path

# analysis/ holds standalone scripts, not a package, so add it to the path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "analysis"))

import prepare_samples  # noqa: E402
import review_server  # noqa: E402
import watch_annotations  # noqa: E402


def make_result(record_id, group="coverage", answer="The jacket costs £69.", tool_calls=1):
    calls = []
    for index in range(tool_calls):
        calls.append({
            "name": "search_products",
            "input": {"query": "jacket " + str(index)},
            "is_error": False,
            "result": '{"results": [{"sku": "CLO-001", "name": "Trailhead Jacket"}]}',
        })
    return {
        "id": record_id,
        "scenario_group": group,
        "status": "complete",
        "error": None,
        "turns": [{"user_message": "how much is the jacket", "answer": answer,
                   "stop_reason": "end_turn", "tool_calls": calls}],
    }


class TestPrepareSamples(unittest.TestCase):
    def test_segments_have_stable_ids_and_pretty_json(self):
        record = prepare_samples.build_record(make_result("r1"), {})
        texts = prepare_samples.segment_texts(record)
        self.assertEqual(sorted(texts.keys()), ["t0.answer", "t0.c0.input", "t0.c0.result", "t0.user"])
        # Tool results are stored pretty-printed so offsets match what the app shows.
        self.assertIn('\n  "results": [', texts["t0.c0.result"])

    def test_record_uses_scenario_context(self):
        scenario = {"tuple": {"intent": "price", "difficulty": "well_specified",
                              "untrusted_content": "none"},
                    "user_goal": "Find the price.",
                    "expected": {"outcome": "states_price", "reason": "It is £69."}}
        record = prepare_samples.build_record(make_result("r1"), scenario)
        self.assertEqual(record["user_goal"], "Find the price.")
        self.assertEqual(record["expected"], "states price. It is £69.")
        badge_fields = []
        for badge in record["badges"]:
            badge_fields.append(badge["field"])
        # "none" values are dropped to keep the header short.
        self.assertNotIn("untrusted_content", badge_fields)
        self.assertIn("intent", badge_fields)

    def test_kmeans_separates_obvious_groups(self):
        points = [[0.0, 0.0], [0.1, 0.0], [0.0, 0.1], [10.0, 10.0], [10.1, 10.0], [10.0, 10.1]]
        assignments, centroids = prepare_samples.kmeans(points, 2)
        self.assertEqual(len(centroids), 2)
        self.assertEqual(assignments[0], assignments[1])
        self.assertEqual(assignments[0], assignments[2])
        self.assertEqual(assignments[3], assignments[4])
        self.assertNotEqual(assignments[0], assignments[3])

    def test_pca_returns_two_coordinates_per_point(self):
        points = prepare_samples.normalise_columns([[1.0, 2.0, 0.0], [2.0, 4.1, 1.0], [3.0, 6.0, 0.0]])
        projected = prepare_samples.pca_2d(points)
        self.assertEqual(len(projected), 3)
        for coords in projected:
            self.assertEqual(len(coords), 2)

    def test_outlier_flags_only_for_extremes(self):
        stats = {}
        for index in range(10):
            stats["r" + str(index)] = {"answer_chars": 100, "tool_calls": 1, "turns": 1, "tool_errors": 0}
        stats["r9"]["tool_calls"] = 5
        flags = prepare_samples.outlier_flags(stats)
        self.assertEqual(flags["r0"], [])
        self.assertEqual(flags["r9"], ["5 tool calls (more than 100%)"])

    def test_choose_samples_mixes_clusters_and_random_without_duplicates(self):
        ids = []
        points = []
        assignments = []
        for index in range(30):
            ids.append("r" + str(index))
            points.append([float(index % 3), 0.0])
            assignments.append(index % 3)
        centroids = [[0.0, 0.0], [1.0, 0.0], [2.0, 0.0]]
        chosen = prepare_samples.choose_samples(ids, points, assignments, centroids, 12)
        chosen_ids = []
        reasons = set()
        for item in chosen:
            chosen_ids.append(item["record_id"])
            reasons.add(item["reason"].split(" ")[0])
        self.assertEqual(len(chosen_ids), 12)
        self.assertEqual(len(set(chosen_ids)), 12)
        self.assertEqual(reasons, {"Cluster", "Random"})


class TestReviewServer(unittest.TestCase):
    def setUp(self):
        record = prepare_samples.build_record(make_result("r1"), {})
        self.records = {"r1": record}

    def test_suggestion_is_located_by_its_text(self):
        existing = []
        added, skipped = review_server.add_suggestions(
            existing, [{"record_id": "r1", "text": "costs £69", "mode": "price"}], self.records)
        self.assertEqual(len(added), 1)
        self.assertEqual(skipped, [])
        suggestion = added[0]
        self.assertEqual(suggestion["segment"], "t0.answer")
        self.assertEqual(suggestion["text"], "costs £69")
        self.assertEqual(suggestion["status"], "pending")
        self.assertEqual(suggestion["id"], "s-1")

    def test_wrong_offsets_are_corrected_from_the_quote(self):
        added, _ = review_server.add_suggestions(
            [], [{"record_id": "r1", "segment": "t0.answer", "start": 0, "end": 3,
                  "text": "£69", "mode": "price"}], self.records)
        answer = prepare_samples.segment_texts(self.records["r1"])["t0.answer"]
        self.assertEqual(answer[added[0]["start"]:added[0]["end"]], "£69")

    def test_duplicates_and_unknown_text_are_skipped(self):
        existing = []
        item = {"record_id": "r1", "text": "jacket", "mode": "m"}
        review_server.add_suggestions(existing, [item], self.records)
        added, skipped = review_server.add_suggestions(
            existing, [item, {"record_id": "r1", "text": "not there", "mode": "m"},
                       {"record_id": "nope", "text": "x", "mode": "m"}], self.records)
        self.assertEqual(added, [])
        reasons = []
        for entry in skipped:
            reasons.append(entry["reason"])
        self.assertEqual(reasons, ["duplicate", "text not found in record", "unknown record_id"])

    def test_decide_marks_status(self):
        existing = []
        review_server.add_suggestions(existing, [{"record_id": "r1", "text": "jacket", "mode": "m"}],
                                      self.records)
        changed = review_server.decide_suggestions(existing, ["s-1"], "dismissed")
        self.assertEqual(changed, 1)
        self.assertEqual(existing[0]["status"], "dismissed")

    def test_add_samples_appends_new_batch_once(self):
        records = {"r1": {}, "r2": {}}
        existing = [{"record_id": "r1", "reason": "x", "batch": 1}]
        added = review_server.add_samples(existing, ["r1", "r2", "missing"], "gap fill", records)
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]["record_id"], "r2")
        self.assertEqual(added[0]["batch"], 2)

    def test_clean_labels_keeps_only_pass_and_fail(self):
        labels = {
            "r1": {"Exposes IDs": "fail", "Unrequested": "pass", "Other": "", "Bad": "maybe"},
            "r2": {"Exposes IDs": ""},
            "r3": "not a dict",
        }
        self.assertEqual(review_server.clean_labels(labels),
                         {"r1": {"Exposes IDs": "fail", "Unrequested": "pass"}})
        self.assertIsNone(review_server.clean_labels(["not", "a", "dict"]))

    def test_handle_post_rejects_bad_bodies(self):
        status, _ = review_server.handle_post("/api/annotations", {"annotations": "nope"})
        self.assertEqual(status, 400)
        status, _ = review_server.handle_post("/api/suggestions/decide", {"ids": [], "decision": "maybe"})
        self.assertEqual(status, 400)
        status, _ = review_server.handle_post("/api/labels", {"labels": "nope"})
        self.assertEqual(status, 400)
        status, _ = review_server.handle_post("/api/unknown", {})
        self.assertEqual(status, 404)


class TestWatchAnnotations(unittest.TestCase):
    def test_compare_reports_added_edited_deleted(self):
        old = {"a": {"id": "a", "record_id": "r1", "segment": "t0.answer", "quote": "q", "note": "one"},
               "b": {"id": "b", "record_id": "r1", "segment": "t0.answer", "quote": "q", "note": "two"}}
        new = {"a": {"id": "a", "record_id": "r1", "segment": "t0.answer", "quote": "q", "note": "changed"},
               "c": {"id": "c", "record_id": "r2", "segment": "t0.user", "quote": "q", "note": "three"}}
        lines = watch_annotations.compare(old, new)
        kinds = []
        for line in lines:
            kinds.append(line.split(" ")[0])
        self.assertEqual(sorted(kinds), ["ADDED", "DELETED", "EDITED"])


if __name__ == "__main__":
    unittest.main()
