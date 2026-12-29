"""Print a line whenever a reviewer note is added, edited or deleted.

Polls analysis/error_discovery_data/annotations.json every 2 seconds and
compares it with the last copy. Plain polling (no filesystem events) works
the same on Windows, macOS and Linux.

    python analysis/watch_annotations.py
"""

import json
import sys
import time
from pathlib import Path

ANNOTATIONS_PATH = Path(__file__).resolve().parent / "error_discovery_data" / "annotations.json"
POLL_SECONDS = 2


def load_annotations():
    """Return {annotation_id: annotation}, or None if the file can't be read yet."""
    try:
        with open(ANNOTATIONS_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    by_id = {}
    for annotation in data.get("annotations", []):
        by_id[annotation["id"]] = annotation
    return by_id


def describe(annotation):
    quote = " ".join(annotation.get("quote", "").split())
    if len(quote) > 80:
        quote = quote[:77] + "..."
    return (annotation.get("record_id", "?") + " [" + annotation.get("segment", "?") + "] "
            + "\"" + quote + "\" -> " + annotation.get("note", ""))


def compare(old, new):
    """Return printable change lines between two {id: annotation} dicts."""
    lines = []
    for annotation_id, annotation in new.items():
        if annotation_id not in old:
            lines.append("ADDED   " + annotation_id + " " + describe(annotation))
        elif old[annotation_id].get("note") != annotation.get("note"):
            lines.append("EDITED  " + annotation_id + " " + describe(annotation))
    for annotation_id, annotation in old.items():
        if annotation_id not in new:
            lines.append("DELETED " + annotation_id + " " + describe(annotation))
    return lines


def main():
    # Windows consoles default to a legacy code page, which garbles "£".
    sys.stdout.reconfigure(encoding="utf-8")
    previous = load_annotations() or {}
    print("Watching", ANNOTATIONS_PATH, "-", len(previous), "notes so far", flush=True)
    while True:
        time.sleep(POLL_SECONDS)
        current = load_annotations()
        if current is None:
            continue
        lines = compare(previous, current)
        if lines:
            records = set()
            for annotation in current.values():
                records.add(annotation.get("record_id"))
            for line in lines:
                print(line, flush=True)
            print("TOTAL   " + str(len(current)) + " notes on " + str(len(records)) + " records",
                  flush=True)
        previous = current


if __name__ == "__main__":
    main()
