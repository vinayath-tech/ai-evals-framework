"""Prepare agent traces for the error-discovery review app.

Reads the runner's results file (and, if given, the scenarios file for extra
context), then writes these files into analysis/error_discovery_data/:

    records.json   every trace, split into annotatable text segments
    graph.json     a 2D PCA projection plus a KMeans cluster per record
    samples.json   the initial review sample (only written if missing,
                   so re-running never throws away the review queue)

Annotation, pattern, suggestion and label files are created empty if
missing and are never overwritten.

Usage:
    python analysis/prepare_samples.py
    python analysis/prepare_samples.py --results scenarios/pilot-results.jsonl \
        --scenarios scenarios/pilot_scenarios.jsonl --reset-samples
"""

import argparse
import json
import math
import random
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(__file__).resolve().parent / "error_discovery_data"

DEFAULT_RESULTS = ROOT / "scenarios" / "pilot-results.jsonl"
DEFAULT_SCENARIOS = ROOT / "scenarios" / "pilot_scenarios.jsonl"

# Tool results longer than this start collapsed in the UI.
COLLAPSE_RESULT_CHARS = 600

# Scenario tuple fields shown as badges in the record header. Values that
# mean "nothing special" are skipped so the header stays short.
BADGE_FIELDS = [
    "intent",
    "difficulty",
    "user_style",
    "product_condition",
    "untrusted_content",
    "followup_pattern",
    "out_of_scope_type",
    "applicable_policy",
]
BORING_BADGE_VALUES = {"none", "normal", "None", ""}

RANDOM_SEED = 7


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def write_json(path, data):
    # Write to a temp file and rename, so a reader never sees half a file.
    temp_path = path.with_suffix(path.suffix + ".tmp")
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
    temp_path.replace(path)


# ---------------------------------------------------------------------------
# Turning a trace into segments
# ---------------------------------------------------------------------------

def pretty_json_text(raw):
    """Pretty-print a JSON string or object. Fall back to the raw text.

    Annotation offsets are stored against this pretty text, so it must be
    produced once here and never re-formatted in the browser.
    """
    value = raw
    if isinstance(raw, str):
        try:
            value = json.loads(raw)
        except ValueError:
            return raw
    return json.dumps(value, indent=2, ensure_ascii=False)


def summarise_result(raw_text):
    """One line shown on a collapsed tool result."""
    try:
        value = json.loads(raw_text)
    except (ValueError, TypeError):
        first_line = str(raw_text).splitlines()[0] if raw_text else ""
        return first_line[:90]

    if isinstance(value, dict):
        if "error" in value:
            return "error: " + str(value["error"])[:80]
        if isinstance(value.get("results"), list):
            count = len(value["results"])
            return str(count) + " result" + ("" if count == 1 else "s")
        if "name" in value:
            return str(value["name"])[:90]
        keys = list(value.keys())[:4]
        return "keys: " + ", ".join(keys)
    if isinstance(value, list):
        return str(len(value)) + " items"
    return str(value)[:90]


def build_segments(result):
    """Split one trace into turns, each holding ordered blocks.

    Every piece of text the reviewer can highlight gets a stable segment id,
    e.g. "t0.user", "t0.c1.result", "t0.answer".
    """
    turns = []
    turn_index = 0
    for turn in result.get("turns", []):
        prefix = "t" + str(turn_index)
        blocks = []

        blocks.append({
            "kind": "user",
            "segment": prefix + ".user",
            "text": turn.get("user_message") or "",
        })

        call_index = 0
        for call in turn.get("tool_calls", []):
            call_prefix = prefix + ".c" + str(call_index)
            result_text = pretty_json_text(call.get("result", ""))
            blocks.append({
                "kind": "tool",
                "name": call.get("name", "?"),
                "is_error": bool(call.get("is_error")),
                "input": {
                    "segment": call_prefix + ".input",
                    "text": pretty_json_text(call.get("input", {})),
                },
                "result": {
                    "segment": call_prefix + ".result",
                    "text": result_text,
                    "summary": summarise_result(call.get("result", "")),
                    "collapsed": len(result_text) > COLLAPSE_RESULT_CHARS,
                },
            })
            call_index = call_index + 1

        blocks.append({
            "kind": "assistant",
            "segment": prefix + ".answer",
            "text": turn.get("answer") or "",
            "stop_reason": turn.get("stop_reason"),
        })

        turns.append({"index": turn_index, "blocks": blocks})
        turn_index = turn_index + 1
    return turns


def segment_texts(record):
    """Return {segment_id: text} for every annotatable segment of a record."""
    texts = {}
    if record.get("error_text"):
        texts["error"] = record["error_text"]
    for turn in record["turns"]:
        for block in turn["blocks"]:
            if block["kind"] == "tool":
                texts[block["input"]["segment"]] = block["input"]["text"]
                texts[block["result"]["segment"]] = block["result"]["text"]
            else:
                texts[block["segment"]] = block["text"]
    return texts


def expected_text(scenario):
    """Short description of what a good answer looks like, if known."""
    expected = scenario.get("expected") or {}
    if expected.get("criterion"):
        return expected["criterion"]
    parts = []
    if expected.get("outcome"):
        parts.append(str(expected["outcome"]).replace("_", " "))
    if expected.get("reason"):
        parts.append(expected["reason"])
    return ". ".join(parts)


def build_record(result, scenario):
    tuple_fields = scenario.get("tuple", {}) if scenario else {}

    badges = []
    for field in BADGE_FIELDS:
        value = tuple_fields.get(field)
        if value is None or str(value) in BORING_BADGE_VALUES:
            continue
        badges.append({"field": field, "value": str(value)})

    first_message = ""
    if result.get("turns"):
        first_message = result["turns"][0].get("user_message") or ""
    title = first_message if len(first_message) <= 90 else first_message[:87] + "..."

    record = {
        "id": result["id"],
        "title": title,
        "group": result.get("scenario_group", "unknown"),
        "model": result.get("model"),
        "status": result.get("status"),
        "error_text": result.get("error") or "",
        "badges": badges,
        "user_goal": scenario.get("user_goal", "") if scenario else "",
        "followup_goals": scenario.get("followup_goals", []) if scenario else [],
        "expected": expected_text(scenario) if scenario else "",
        "turns": build_segments(result),
    }
    return record


# ---------------------------------------------------------------------------
# Features, outlier flags, clustering and projection (stdlib only)
# ---------------------------------------------------------------------------

def structural_stats(result):
    turns = result.get("turns", [])
    tool_calls = 0
    tool_errors = 0
    answer_chars = 0
    tool_names = set()
    for turn in turns:
        answer_chars = answer_chars + len(turn.get("answer") or "")
        for call in turn.get("tool_calls", []):
            tool_calls = tool_calls + 1
            tool_names.add(call.get("name"))
            if call.get("is_error"):
                tool_errors = tool_errors + 1
    return {
        "turns": len(turns),
        "tool_calls": tool_calls,
        "tool_errors": tool_errors,
        "answer_chars": answer_chars,
        "tool_names": tool_names,
    }


def feature_vector(result, scenario):
    """Numbers describing a trace, used only for clustering and the map."""
    stats = structural_stats(result)
    tuple_fields = scenario.get("tuple", {}) if scenario else {}
    names = stats["tool_names"]

    def flag(condition):
        return 1.0 if condition else 0.0

    return [
        float(stats["turns"]),
        float(stats["tool_calls"]),
        float(len(names)),
        # Log so one very long answer doesn't dominate the distance.
        math.log(stats["answer_chars"] + 1),
        flag("search_policies" in names),
        flag("get_product" in names or "search_products" in names),
        flag("check_stock" in names),
        flag("get_reviews" in names),
        flag(result.get("scenario_group") == "challenge"),
        flag(tuple_fields.get("difficulty", "well_specified") != "well_specified"),
        flag(tuple_fields.get("untrusted_content", "none") != "none"),
        flag(tuple_fields.get("out_of_scope_type") is not None),
        flag(tuple_fields.get("followup_pattern", "none") != "none"),
        flag(result.get("status") != "complete"),
    ]


def normalise_columns(rows):
    """Z-score each column. Constant columns become all zeros."""
    column_count = len(rows[0])
    means = []
    spreads = []
    for col in range(column_count):
        total = 0.0
        for row in rows:
            total = total + row[col]
        mean = total / len(rows)
        squares = 0.0
        for row in rows:
            squares = squares + (row[col] - mean) ** 2
        spread = math.sqrt(squares / len(rows))
        means.append(mean)
        spreads.append(spread)

    normalised = []
    for row in rows:
        new_row = []
        for col in range(column_count):
            if spreads[col] == 0:
                new_row.append(0.0)
            else:
                new_row.append((row[col] - means[col]) / spreads[col])
        normalised.append(new_row)
    return normalised


def squared_distance(a, b):
    total = 0.0
    for i in range(len(a)):
        total = total + (a[i] - b[i]) ** 2
    return total


def kmeans_once(points, k, rng):
    # k-means++ start: spread the first centroids out so runs are stable.
    centroids = [list(points[rng.randrange(len(points))])]
    while len(centroids) < k:
        weights = []
        for point in points:
            nearest = None
            for centroid in centroids:
                d = squared_distance(point, centroid)
                if nearest is None or d < nearest:
                    nearest = d
            weights.append(nearest)
        total = sum(weights)
        if total == 0:
            centroids.append(list(points[rng.randrange(len(points))]))
            continue
        target = rng.random() * total
        running = 0.0
        for index in range(len(points)):
            running = running + weights[index]
            if running >= target:
                centroids.append(list(points[index]))
                break

    assignments = [0] * len(points)
    for _ in range(100):
        changed = False
        for index in range(len(points)):
            best = 0
            best_distance = None
            for c in range(k):
                d = squared_distance(points[index], centroids[c])
                if best_distance is None or d < best_distance:
                    best = c
                    best_distance = d
            if assignments[index] != best:
                assignments[index] = best
                changed = True

        # Move each centroid to the mean of its members.
        for c in range(k):
            members = []
            for index in range(len(points)):
                if assignments[index] == c:
                    members.append(points[index])
            if not members:
                continue
            new_centroid = []
            for col in range(len(points[0])):
                total = 0.0
                for member in members:
                    total = total + member[col]
                new_centroid.append(total / len(members))
            centroids[c] = new_centroid
        if not changed:
            break

    inertia = 0.0
    for index in range(len(points)):
        inertia = inertia + squared_distance(points[index], centroids[assignments[index]])
    return assignments, centroids, inertia


def kmeans(points, k, restarts=10, seed=RANDOM_SEED):
    """Plain KMeans with restarts; keeps the run with the lowest inertia."""
    rng = random.Random(seed)
    best = None
    for _ in range(restarts):
        run = kmeans_once(points, k, rng)
        if best is None or run[2] < best[2]:
            best = run
    assignments, centroids, _ = best

    # Renumber clusters 0..n-1 in order of first appearance, dropping empties.
    renumber = {}
    for cluster in assignments:
        if cluster not in renumber:
            renumber[cluster] = len(renumber)
    new_assignments = []
    for cluster in assignments:
        new_assignments.append(renumber[cluster])
    new_centroids = [None] * len(renumber)
    for old, new in renumber.items():
        new_centroids[new] = centroids[old]
    return new_assignments, new_centroids


def top_component(matrix, rng):
    """Largest eigenvector of a symmetric matrix by power iteration."""
    size = len(matrix)
    vector = []
    for _ in range(size):
        vector.append(rng.random() + 0.1)
    for _ in range(500):
        product = []
        for i in range(size):
            total = 0.0
            for j in range(size):
                total = total + matrix[i][j] * vector[j]
            product.append(total)
        squares = 0.0
        for value in product:
            squares = squares + value * value
        length = math.sqrt(squares)
        if length == 0:
            return vector, 0.0
        next_vector = []
        for value in product:
            next_vector.append(value / length)
        vector = next_vector
    eigenvalue = 0.0
    for i in range(size):
        total = 0.0
        for j in range(size):
            total = total + matrix[i][j] * vector[j]
        eigenvalue = eigenvalue + vector[i] * total
    return vector, eigenvalue


def pca_2d(points):
    """Project normalised points onto their first two principal components."""
    size = len(points[0])
    count = len(points)
    covariance = []
    for i in range(size):
        row = []
        for j in range(size):
            total = 0.0
            for point in points:
                total = total + point[i] * point[j]
            row.append(total / count)
        covariance.append(row)

    rng = random.Random(RANDOM_SEED)
    components = []
    for _ in range(2):
        vector, eigenvalue = top_component(covariance, rng)
        components.append(vector)
        # Deflate: remove this direction so the next run finds the second one.
        for i in range(size):
            for j in range(size):
                covariance[i][j] = covariance[i][j] - eigenvalue * vector[i] * vector[j]

    projected = []
    for point in points:
        coords = []
        for vector in components:
            total = 0.0
            for i in range(size):
                total = total + point[i] * vector[i]
            coords.append(round(total, 4))
        projected.append(coords)
    return projected


def percent_below(value, others):
    if not others:
        return 0
    count = 0
    for other in others:
        if other < value:
            count = count + 1
    return round(100 * count / len(others))


def percent_above(value, others):
    if not others:
        return 0
    count = 0
    for other in others:
        if other > value:
            count = count + 1
    return round(100 * count / len(others))


def outlier_flags(all_stats, threshold=90):
    """Header badges for records in the top or bottom tenth on a feature."""
    features = [
        ("answer_chars", "chars of answer", "longer", "shorter"),
        ("tool_calls", "tool calls", "more", "fewer"),
        ("turns", "turns", "more", "fewer"),
        ("tool_errors", "tool errors", "more", "fewer"),
    ]
    flags_by_id = {}
    ids = list(all_stats.keys())
    for record_id in ids:
        flags = []
        for key, unit, high_word, low_word in features:
            value = all_stats[record_id][key]
            others = []
            for other_id in ids:
                if other_id != record_id:
                    others.append(all_stats[other_id][key])
            below = percent_below(value, others)
            above = percent_above(value, others)
            if below >= threshold:
                flags.append(str(value) + " " + unit + " (" + high_word + " than " + str(below) + "%)")
            elif above >= threshold:
                flags.append(str(value) + " " + unit + " (" + low_word + " than " + str(above) + "%)")
        flags_by_id[record_id] = flags
    return flags_by_id


# ---------------------------------------------------------------------------
# Sample selection
# ---------------------------------------------------------------------------

def choose_samples(ids, points, assignments, centroids, target, seed=RANDOM_SEED):
    """Pick cluster representatives first, then random records.

    Returns a list of {record_id, reason}. About two thirds come from
    clusters (closest to each centroid) and the rest are random, because the
    clustering may miss dimensions that matter.
    """
    rng = random.Random(seed)
    target = min(target, len(ids))
    cluster_quota = max(1, round(target * 0.65))

    # Rank members of each cluster by distance to its centroid.
    ranked_by_cluster = []
    for c in range(len(centroids)):
        members = []
        for index in range(len(ids)):
            if assignments[index] == c:
                distance = squared_distance(points[index], centroids[c])
                members.append((distance, ids[index]))
        members.sort()
        ranked_by_cluster.append(members)

    chosen = []
    chosen_ids = set()
    # Round-robin over clusters: the closest member of each, then the next.
    for rank in range(2):
        for c in range(len(ranked_by_cluster)):
            if len(chosen) >= cluster_quota:
                break
            members = ranked_by_cluster[c]
            if rank < len(members):
                record_id = members[rank][1]
                if record_id not in chosen_ids:
                    chosen.append({
                        "record_id": record_id,
                        "reason": "Cluster " + str(c + 1) + " representative",
                    })
                    chosen_ids.add(record_id)

    remaining = []
    for record_id in ids:
        if record_id not in chosen_ids:
            remaining.append(record_id)
    rng.shuffle(remaining)
    for record_id in remaining:
        if len(chosen) >= target:
            break
        chosen.append({"record_id": record_id, "reason": "Random pick"})
        chosen_ids.add(record_id)
    return chosen


def result_id(result):
    return result["id"]


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--results", default=str(DEFAULT_RESULTS))
    parser.add_argument("--scenarios", default=str(DEFAULT_SCENARIOS),
                        help="optional scenarios file joined on id for context")
    parser.add_argument("--sample-size", type=int, default=20)
    parser.add_argument("--clusters", type=int, default=0,
                        help="number of clusters (default: chosen from data size)")
    parser.add_argument("--reset-samples", action="store_true",
                        help="rebuild samples.json even if it exists")
    args = parser.parse_args()

    results = read_jsonl(args.results)
    results.sort(key=result_id)  # stable order for the map and tests

    scenarios = {}
    if args.scenarios and Path(args.scenarios).exists():
        for scenario in read_jsonl(args.scenarios):
            scenarios[scenario["id"]] = scenario

    print("Loaded", len(results), "traces from", args.results)

    records = []
    raw_features = []
    all_stats = {}
    ids = []
    for result in results:
        scenario = scenarios.get(result["id"], {})
        records.append(build_record(result, scenario))
        raw_features.append(feature_vector(result, scenario))
        all_stats[result["id"]] = structural_stats(result)
        ids.append(result["id"])

    flags = outlier_flags(all_stats)
    for record in records:
        record["flags"] = flags[record["id"]]

    points = normalise_columns(raw_features)

    cluster_count = args.clusters
    if cluster_count <= 0:
        # Skill target is 6 to 10 clusters, but small sets need fewer.
        cluster_count = max(2, min(10, len(ids) // 3))
    cluster_count = min(cluster_count, len(ids))
    assignments, centroids = kmeans(points, cluster_count)
    projected = pca_2d(points)

    graph_points = []
    for index in range(len(records)):
        record = records[index]
        record["cluster"] = assignments[index]
        graph_points.append({
            "id": record["id"],
            "x": projected[index][0],
            "y": projected[index][1],
            "cluster": assignments[index],
            "group": record["group"],
            "title": record["title"],
            "badges": record["badges"],
        })

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    write_json(DATA_DIR / "records.json", {"built_at": now_iso(), "source": args.results,
                                           "records": records})
    write_json(DATA_DIR / "graph.json", {"clusters": len(centroids), "points": graph_points})
    print("Wrote records.json and graph.json (" + str(len(centroids)) + " clusters)")

    samples_path = DATA_DIR / "samples.json"
    if args.reset_samples or not samples_path.exists():
        chosen = choose_samples(ids, points, assignments, centroids, args.sample_size)
        samples = []
        for item in chosen:
            samples.append({
                "record_id": item["record_id"],
                "reason": item["reason"],
                "batch": 1,
                "added_at": now_iso(),
            })
        write_json(samples_path, {"samples": samples})
        print("Wrote samples.json with", len(samples), "samples")
    else:
        print("Kept existing samples.json (use --reset-samples to rebuild)")

    # Create the review files once; never overwrite the reviewer's work.
    empty_files = {
        "annotations.json": {"annotations": [], "viewed": {}},
        "patterns.json": {"updated_at": None, "modes": {}},
        "suggestions.json": {"suggestions": []},
        "labels.json": {"labels": {}},
    }
    for name, empty in empty_files.items():
        path = DATA_DIR / name
        if not path.exists():
            write_json(path, empty)
            print("Created empty", name)


if __name__ == "__main__":
    main()
