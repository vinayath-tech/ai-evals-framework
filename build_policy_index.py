"""Split policies/*.md into one chunk per "## " section and save them
to data/policies_index.json, so the agent can search and quote a single
section instead of a whole document.

Re-run after editing any policy file.

Run:  python build_policy_index.py
"""
import json
from pathlib import Path

PROJECT_DIR = Path(__file__).parent
DEFAULT_POLICY_DIR = PROJECT_DIR / "policies"
DEFAULT_INDEX_PATH = PROJECT_DIR / "data" / "policies_index.json"


def parse_front_matter(text):
    """Split a policy file into (metadata dict, body text).

    The file starts with a block like:
        ---
        id: POL-SHIP
        title: Delivery and shipping
        ---
    """
    lines = text.splitlines()
    if len(lines) == 0 or lines[0].strip() != "---":
        raise ValueError("policy file must start with a --- front matter line")

    metadata = {}
    body_start = None
    # Start at line 1 because line 0 is the opening "---".
    for line_number in range(1, len(lines)):
        line = lines[line_number]
        if line.strip() == "---":
            body_start = line_number + 1
            break
        # Split on the first ": " only, so titles may contain colons.
        key, separator, value = line.partition(": ")
        if separator == "":
            continue
        metadata[key.strip()] = value.strip()

    if body_start is None:
        raise ValueError("front matter has no closing --- line")

    body = "\n".join(lines[body_start:])
    return metadata, body


def split_sections(body):
    """Return a list of {"heading", "text"} dicts, one per "## " heading.

    Text before the first "## " (the "# Title" line) is skipped because
    the title is already in the metadata.
    """
    sections = []
    current_heading = None
    current_lines = []

    for line in body.splitlines():
        if line.startswith("## "):
            # A new heading closes the section we were collecting.
            if current_heading is not None:
                sections.append({"heading": current_heading,
                                 "text": "\n".join(current_lines).strip()})
            current_heading = line[3:].strip()
            current_lines = []
        elif current_heading is not None:
            current_lines.append(line)

    # The last section has no following heading to close it.
    if current_heading is not None:
        sections.append({"heading": current_heading,
                         "text": "\n".join(current_lines).strip()})

    return sections


def make_anchor(heading):
    """Turn "Delivery options and costs" into "delivery-options-and-costs",
    the same anchor style Markdown viewers use for headings."""
    anchor = ""
    previous_was_dash = False
    for character in heading.lower():
        if character.isalnum():
            anchor = anchor + character
            previous_was_dash = False
        elif not previous_was_dash:
            # Collapse runs of spaces/punctuation into a single dash.
            anchor = anchor + "-"
            previous_was_dash = True
    return anchor.strip("-")


def build_chunks(policy_dir):
    """Read every policy file and return a list of section chunks."""
    chunks = []
    # sorted() so the chunk order is the same on every machine.
    for path in sorted(Path(policy_dir).glob("*.md")):
        text = path.read_text(encoding="utf-8")
        metadata, body = parse_front_matter(text)
        sections = split_sections(body)

        section_number = 0
        for section in sections:
            section_number = section_number + 1
            chunk = {
                # e.g. POL-SHIP-02: stable ID the agent can ask for later.
                "chunk_id": metadata["id"] + "-" + str(section_number).zfill(2),
                "doc_id": metadata["id"],
                "doc_title": metadata["title"],
                "section": section["heading"],
                "text": section["text"],
                "version": metadata["version"],
                "effective_date": metadata["effective_date"],
                "applies_to": metadata["applies_to"],
                "source": "policies/" + path.name + "#" + make_anchor(section["heading"]),
            }
            chunks.append(chunk)
    return chunks


def build_index(policy_dir, index_path):
    """Build the chunks and write them to index_path. Returns the chunks."""
    chunks = build_chunks(policy_dir)
    index_path = Path(index_path)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    with open(index_path, "w", encoding="utf-8") as index_file:
        json.dump({"chunks": chunks}, index_file, indent=2, ensure_ascii=False)
    return chunks


def main():
    chunks = build_index(DEFAULT_POLICY_DIR, DEFAULT_INDEX_PATH)

    doc_ids = set()
    for chunk in chunks:
        doc_ids.add(chunk["doc_id"])

    print("Wrote", DEFAULT_INDEX_PATH)
    print(len(chunks), "chunks from", len(doc_ids), "docs")


if __name__ == "__main__":
    main()
