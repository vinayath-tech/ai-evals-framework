"""Local web server for the error-discovery review app.

Run analysis/prepare_samples.py first, then:

    python analysis/review_server.py            # http://127.0.0.1:8765

Endpoints (all JSON):
    GET  /api/records          every trace, split into segments
    GET  /api/samples          the review queue
    POST /api/samples          agent adds records: {"record_ids": [...], "reason": "..."}
    GET  /api/annotations      reviewer notes + which records were viewed
    POST /api/annotations      the app saves the full list on every change
    GET  /api/graph            2D projection + clusters for the map
    GET  /api/patterns         failure-mode taxonomy (axial codes)
    POST /api/patterns         agent pushes {"modes": {...}}
    GET  /api/suggestions      agent-suggested annotations
    POST /api/suggestions      agent pushes {"suggestions": [...]}; each one
                               needs record_id, text and mode; segment/start/end
                               are filled in by finding the text in the record
    POST /api/suggestions/decide   app sends {"ids": [...], "decision": "accepted"|"dismissed"}
    GET  /api/labels           human Pass/Fail labels per trace and failure mode
    GET  /api/judges           HW5 judges with their dev predictions (test only after freezing)
    POST /api/labels           the app saves {"labels": {record_id: {mode: "pass"|"fail"}}}

The server only listens on 127.0.0.1. POSTs must send Content-Type
application/json: browsers can't send that cross-site without a CORS
preflight, which this server never approves, so other web pages can't
write to it.
"""

import argparse
import json
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Same segment ids the prep script wrote, so offsets always line up.
from prepare_samples import segment_texts
import helpers as judge_helpers

ANALYSIS_DIR = Path(__file__).resolve().parent
DATA_DIR = ANALYSIS_DIR / "error_discovery_data"
WEB_DIR = ANALYSIS_DIR / "web"

# Only these files are served; nothing else on disk is reachable.
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}

# GET path -> (file name, value to return if the file is missing)
DATA_FILES = {
    "/api/records": ("records.json", {"records": []}),
    "/api/samples": ("samples.json", {"samples": []}),
    "/api/annotations": ("annotations.json", {"annotations": [], "viewed": {}}),
    "/api/graph": ("graph.json", {"clusters": 0, "points": []}),
    "/api/patterns": ("patterns.json", {"updated_at": None, "modes": {}}),
    "/api/suggestions": ("suggestions.json", {"suggestions": []}),
    "/api/labels": ("labels.json", {"labels": {}}),
}

MAX_BODY_BYTES = 5 * 1024 * 1024

# ThreadingHTTPServer handles requests in parallel; this lock stops two
# read-modify-write updates of the same file from interleaving.
FILE_LOCK = threading.Lock()


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_data(name, default):
    path = DATA_DIR / name
    if not path.exists():
        return default
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def write_data(name, data):
    # Temp file + rename, so the annotation watcher never reads half a file.
    path = DATA_DIR / name
    temp_path = path.with_suffix(".json.tmp")
    with open(temp_path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, ensure_ascii=False)
    temp_path.replace(path)


# ---------------------------------------------------------------------------
# Plain functions with the logic for each POST (easy to unit test)
# ---------------------------------------------------------------------------

def records_by_id():
    data = read_data("records.json", {"records": []})
    lookup = {}
    for record in data["records"]:
        lookup[record["id"]] = record
    return lookup


def locate_text(texts, quote, preferred_segment=None, start=None):
    """Find where a quoted span sits in a record.

    Returns (segment, start, end) or None. Tries, in order: the exact
    offsets given, the preferred segment, then every segment. Agents often
    get offsets slightly wrong, so the quote text is what we trust.
    """
    if not quote:
        return None

    if preferred_segment in texts and start is not None:
        text = texts[preferred_segment]
        if text[start:start + len(quote)] == quote:
            return preferred_segment, start, start + len(quote)

    if preferred_segment in texts:
        position = texts[preferred_segment].find(quote)
        if position >= 0:
            return preferred_segment, position, position + len(quote)

    for segment, text in texts.items():
        position = text.find(quote)
        if position >= 0:
            return segment, position, position + len(quote)

    # Last try: ignore case, since agents sometimes re-case a quote.
    lowered = quote.lower()
    for segment, text in texts.items():
        position = text.lower().find(lowered)
        if position >= 0:
            return segment, position, position + len(quote)
    return None


def add_suggestions(existing, incoming, records):
    """Merge new agent suggestions into the list. Returns (added, skipped)."""
    seen = set()
    highest = 0
    for suggestion in existing:
        key = (suggestion["record_id"], suggestion["segment"], suggestion["start"],
               suggestion["end"], suggestion.get("mode", ""))
        seen.add(key)
        number_part = str(suggestion.get("id", "")).replace("s-", "")
        if number_part.isdigit() and int(number_part) > highest:
            highest = int(number_part)

    added = []
    skipped = []
    for item in incoming:
        record_id = item.get("record_id")
        quote = item.get("text") or item.get("quote") or ""
        if record_id not in records:
            skipped.append({"item": item, "reason": "unknown record_id"})
            continue
        found = locate_text(segment_texts(records[record_id]), quote,
                            item.get("segment"), item.get("start"))
        if found is None:
            skipped.append({"item": item, "reason": "text not found in record"})
            continue
        segment, start, end = found
        mode = item.get("mode", "")
        key = (record_id, segment, start, end, mode)
        if key in seen:
            skipped.append({"item": item, "reason": "duplicate"})
            continue
        seen.add(key)
        highest = highest + 1
        texts = segment_texts(records[record_id])
        suggestion = {
            "id": "s-" + str(highest),
            "record_id": record_id,
            "segment": segment,
            "start": start,
            "end": end,
            "text": texts[segment][start:end],
            "mode": mode,
            "note": item.get("note", ""),
            "status": "pending",
            "created_at": now_iso(),
        }
        existing.append(suggestion)
        added.append(suggestion)
    return added, skipped


def decide_suggestions(existing, ids, decision):
    """Mark suggestions accepted or dismissed. Returns how many changed."""
    wanted = set(ids)
    changed = 0
    for suggestion in existing:
        if suggestion["id"] in wanted:
            suggestion["status"] = decision
            suggestion["decided_at"] = now_iso()
            changed = changed + 1
    return changed


def clean_labels(labels):
    """Keep only {record_id: {mode: "pass" | "fail"}} entries. None if not a dict.

    Blank cells are simply left out, so the file only holds real decisions.
    """
    if not isinstance(labels, dict):
        return None
    cleaned = {}
    for record_id, row in labels.items():
        if not isinstance(row, dict):
            continue
        kept = {}
        for mode, value in row.items():
            if value in ("pass", "fail"):
                kept[str(mode)] = value
        if kept:
            cleaned[str(record_id)] = kept
    return cleaned


def judges_payload():
    """Judge records and predictions for the Label tab.

    Dev predictions are always included. Test predictions are included only
    for a frozen judge, so they can't be seen while the prompt is chosen.
    """
    splits = judge_helpers.read_json(judge_helpers.SPLITS_PATH, {"splits": {}})["splits"]
    split_of = {}
    for split_name, trace_ids in splits.items():
        for trace_id in trace_ids:
            split_of[trace_id] = split_name

    judges = []
    for record in judge_helpers.list_judges():
        visible_splits = ["dev"]
        if record["frozen"]:
            visible_splits.append("test")
        predictions = {}
        for split_name in visible_splits:
            for trace_id, prediction in judge_helpers.load_predictions(record["judge_id"], split_name).items():
                predictions[trace_id] = {"verdict": prediction["verdict"],
                                         "critique": prediction["critique"], "split": split_name}
        judges.append({
            "judge_id": record["judge_id"],
            "version": record["version"],
            "judge_model": record["judge_model"],
            "frozen": record["frozen"],
            "mode_name": judge_helpers.MODE_NAMES.get(record["mode"], record["mode"]),
            "predictions": predictions,
        })
    return {"judges": judges, "split_of": split_of}


def add_samples(existing, record_ids, reason, records):
    """Append records to the review queue as a new batch."""
    present = set()
    batch = 0
    for sample in existing:
        present.add(sample["record_id"])
        if sample.get("batch", 0) > batch:
            batch = sample["batch"]
    batch = batch + 1

    added = []
    for record_id in record_ids:
        if record_id in present or record_id not in records:
            continue
        sample = {"record_id": record_id, "reason": reason or "Added by agent",
                  "batch": batch, "added_at": now_iso()}
        existing.append(sample)
        added.append(sample)
        present.add(record_id)
    return added


# ---------------------------------------------------------------------------
# HTTP handling: the class only routes; the work is in the functions above
# ---------------------------------------------------------------------------

def handle_post(path, body):
    """Return (status code, response dict) for a POST."""
    if path == "/api/annotations":
        annotations = body.get("annotations")
        if not isinstance(annotations, list):
            return 400, {"error": "annotations must be a list"}
        viewed = body.get("viewed", {})
        if not isinstance(viewed, dict):
            viewed = {}
        with FILE_LOCK:
            write_data("annotations.json", {"annotations": annotations, "viewed": viewed,
                                            "saved_at": now_iso()})
        return 200, {"ok": True, "count": len(annotations)}

    if path == "/api/labels":
        labels = clean_labels(body.get("labels"))
        if labels is None:
            return 400, {"error": "labels must be an object"}
        with FILE_LOCK:
            write_data("labels.json", {"labels": labels, "updated_at": now_iso()})
        return 200, {"ok": True, "records": len(labels)}

    if path == "/api/patterns":
        modes = body.get("modes")
        if not isinstance(modes, dict):
            return 400, {"error": "modes must be an object"}
        with FILE_LOCK:
            write_data("patterns.json", {"updated_at": now_iso(), "modes": modes})
        return 200, {"ok": True, "modes": len(modes)}

    if path == "/api/suggestions":
        incoming = body.get("suggestions")
        if not isinstance(incoming, list):
            return 400, {"error": "suggestions must be a list"}
        with FILE_LOCK:
            data = read_data("suggestions.json", {"suggestions": []})
            added, skipped = add_suggestions(data["suggestions"], incoming, records_by_id())
            write_data("suggestions.json", data)
        return 200, {"ok": True, "added": len(added), "skipped": skipped}

    if path == "/api/suggestions/decide":
        ids = body.get("ids")
        decision = body.get("decision")
        if not isinstance(ids, list) or decision not in ("accepted", "dismissed"):
            return 400, {"error": "need ids list and decision accepted|dismissed"}
        with FILE_LOCK:
            data = read_data("suggestions.json", {"suggestions": []})
            changed = decide_suggestions(data["suggestions"], ids, decision)
            write_data("suggestions.json", data)
        return 200, {"ok": True, "changed": changed}

    if path == "/api/samples":
        record_ids = body.get("record_ids")
        if not isinstance(record_ids, list):
            return 400, {"error": "record_ids must be a list"}
        with FILE_LOCK:
            data = read_data("samples.json", {"samples": []})
            added = add_samples(data["samples"], record_ids, body.get("reason", ""),
                                records_by_id())
            write_data("samples.json", data)
        return 200, {"ok": True, "added": len(added)}

    return 404, {"error": "not found"}


class RequestHandler(BaseHTTPRequestHandler):
    def send_json(self, status, data):
        payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in STATIC_FILES:
            file_name, content_type = STATIC_FILES[path]
            payload = (WEB_DIR / file_name).read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(payload)
            return
        if path == "/api/judges":
            self.send_json(200, judges_payload())
            return
        if path in DATA_FILES:
            file_name, default = DATA_FILES[path]
            with FILE_LOCK:
                data = read_data(file_name, default)
            self.send_json(200, data)
            return
        self.send_json(404, {"error": "not found"})

    def do_POST(self):
        path = self.path.split("?")[0]
        content_type = self.headers.get("Content-Type", "")
        if not content_type.startswith("application/json"):
            self.send_json(415, {"error": "send Content-Type: application/json"})
            return
        length = int(self.headers.get("Content-Length", "0"))
        if length > MAX_BODY_BYTES:
            self.send_json(413, {"error": "body too large"})
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
        except ValueError:
            self.send_json(400, {"error": "invalid JSON"})
            return
        if not isinstance(body, dict):
            self.send_json(400, {"error": "body must be a JSON object"})
            return
        status, response = handle_post(path, body)
        self.send_json(status, response)

    def log_message(self, format, *args):
        # Keep the console quiet apart from POSTs, which are the interesting part.
        if self.command == "POST":
            BaseHTTPRequestHandler.log_message(self, format, *args)


def main():
    parser = argparse.ArgumentParser(description="Error-discovery review app")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    if not (DATA_DIR / "records.json").exists():
        print("No data yet. Run: python analysis/prepare_samples.py")
        return

    server = ThreadingHTTPServer(("127.0.0.1", args.port), RequestHandler)
    print("Review app at http://127.0.0.1:" + str(args.port) + "  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()


if __name__ == "__main__":
    main()
