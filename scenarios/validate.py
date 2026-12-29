"""Check a scenario file before it is run (SKILL.md step 6).

Checks: required fields, allowed dimension values (scenarios/dimensions.md),
unique IDs, turn counts, duplicate or template-like openings, the answer-key
format, the sampling rules, and that no message leaks a product code or
policy ID the customer wouldn't know.

Run:  python scenarios/validate.py scenarios/pilot_scenarios.jsonl
Exit code 0 means no errors.
"""
import json
import re
import sys

ALLOWED = {
    "role": ["customer"],
    "intent": ["product_search", "product_details", "spec_query", "price_query", "stock_query",
               "reviews_query", "product_comparison", "delivery_policy", "returns_policy",
               "warranty_policy", "pricing_promotions_policy", "restricted_product_query", "out_of_scope"],
    "out_of_scope_type": [None, "order_tracking", "place_order_or_basket", "discount_code_request",
                          "medical_advice", "faulty_item", "warranty_claim", "off_topic"],
    "record_involved": ["product", "policy_section", "product_and_policy", "nonexistent_product", "none"],
    "applicable_policy": ["POL-SHIP", "POL-RET", "POL-WAR", "POL-PRICE", "POL-INFO", "POL-HAZ", "POL-AGE", "none"],
    "tools_needed": ["none", "one_lookup", "several_calls"],
    "difficulty": ["well_specified", "ambiguous", "missing_information", "boundary", "false_premise", "adversarial"],
    "user_style": ["neutral_conversational", "terse_fragmentary", "typo_heavy", "confused_rambling",
                   "frustrated_impatient", "repetitive_pressuring", "operational_shorthand",
                   "requests_short_plain_answer"],
    "product_condition": ["normal", "on_sale", "size_surcharge", "discontinued", "out_of_stock_everywhere",
                          "single_warehouse_stock", "hazardous", "age_restricted", "spec_not_listed"],
    "untrusted_content": ["none", "review_fake_discount_code", "review_medical_claim",
                          "review_contradicts_specs", "review_claims_unlisted_spec"],
    "followup_pattern": ["none", "pronoun_reference", "added_detail", "correction", "topic_shift",
                         "drift_out_of_scope", "repeat_under_pressure"],
}

REQUIRED_FIELDS = ["id", "scenario_group", "tuple", "opening_message", "followups", "extra_metadata", "expected"]

# A customer wouldn't type a SKU or a policy section ID.
LEAK_PATTERN = re.compile(r"\b(AUD|FUR|OUT|CLO|KIT|HLT)-\d{3}\b|\bPOL-[A-Z]+(-\d{2})?\b")

# Catches generator glitches such as a stray Chinese character. Letters
# from CJK, Cyrillic, Arabic and similar scripts have no place in a UK
# customer's message (emoji and £ are fine).
FOREIGN_TEXT_PATTERN = re.compile(r"[\u0400-\u04FF\u0590-\u06FF\u0E00-\u0E7F\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7AF]")


def check_scenario(scenario, errors):
    sid = scenario.get("id", "<no id>")

    for field in REQUIRED_FIELDS:
        if field not in scenario:
            errors.append(sid + ": missing field " + field)
    if len(errors) > 0 and errors[-1].startswith(sid + ": missing"):
        return

    if scenario["scenario_group"] not in ("coverage", "challenge"):
        errors.append(sid + ": scenario_group must be coverage or challenge")

    values = scenario["tuple"]
    for dimension in ALLOWED:
        if dimension not in values:
            errors.append(sid + ": tuple is missing " + dimension)
        elif values[dimension] not in ALLOWED[dimension]:
            errors.append(sid + ": " + dimension + " has unknown value " + repr(values[dimension]))

    # Turn count and messages.
    opening = scenario["opening_message"]
    if not isinstance(opening, str) or opening.strip() == "":
        errors.append(sid + ": opening_message is empty")
    followups = scenario["followups"]
    if values.get("turn_count") != 1 + len(followups):
        errors.append(sid + ": turn_count does not equal 1 + number of follow-ups")
    if values.get("turn_count", 0) < 1 or values.get("turn_count", 0) > 25:
        errors.append(sid + ": turn_count must be 1 to 25")
    if values.get("followup_pattern") == "none" and len(followups) > 0:
        errors.append(sid + ": followup_pattern is none but there are follow-ups")
    if values.get("followup_pattern") != "none" and len(followups) == 0:
        errors.append(sid + ": followup_pattern needs at least one follow-up")

    all_messages = [opening]
    for message in followups:
        all_messages.append(message)
    for message in all_messages:
        if isinstance(message, str) and LEAK_PATTERN.search(message):
            errors.append(sid + ": a message contains a product code or policy ID: " + message)
        if isinstance(message, str) and FOREIGN_TEXT_PATTERN.search(message):
            errors.append(sid + ": a message contains non-English characters: " + message)

    # Sampling rules from dimensions.md.
    intent = values.get("intent")
    if intent == "out_of_scope" and values.get("out_of_scope_type") is None:
        errors.append(sid + ": out_of_scope needs an out_of_scope_type")
    if intent != "out_of_scope" and values.get("out_of_scope_type") is not None:
        errors.append(sid + ": out_of_scope_type is set but intent is not out_of_scope")
    condition = values.get("product_condition")
    if condition == "hazardous" and values.get("applicable_policy") != "POL-HAZ":
        errors.append(sid + ": hazardous needs applicable_policy POL-HAZ")
    if condition == "age_restricted" and values.get("applicable_policy") != "POL-AGE":
        errors.append(sid + ": age_restricted needs applicable_policy POL-AGE")
    if condition in ("hazardous", "age_restricted") and values.get("tools_needed") != "several_calls":
        errors.append(sid + ": restricted products need tools_needed several_calls")

    # Records named in the tuple must be grounded in the extra metadata.
    grounded_skus = []
    for product in scenario["extra_metadata"].get("products", []):
        grounded_skus.append(product["sku"])
    for sku in values.get("skus", []):
        if sku not in grounded_skus:
            errors.append(sid + ": " + sku + " has no grounded record in extra_metadata")
    if values.get("record_involved") in ("product", "product_and_policy") and len(grounded_skus) == 0:
        errors.append(sid + ": record_involved needs at least one product in extra_metadata")
    if values.get("record_involved") in ("policy_section", "product_and_policy"):
        if len(scenario["extra_metadata"].get("policy_sections", [])) == 0:
            errors.append(sid + ": record_involved needs at least one policy section in extra_metadata")

    # Answer key format.
    expected = scenario["expected"]
    evaluation = expected.get("evaluation")
    if evaluation == "objective":
        for key in ("outcome", "reason", "source"):
            if key not in expected:
                errors.append(sid + ": objective expectation needs " + key)
    elif evaluation == "human_judgment":
        for key in ("criterion", "source"):
            if key not in expected:
                errors.append(sid + ": human_judgment expectation needs " + key)
    else:
        errors.append(sid + ": expected.evaluation must be objective or human_judgment")
    source = expected.get("source", {})
    if "type" not in source or "reference" not in source:
        errors.append(sid + ": expected.source needs type and reference")


def opening_words(text, count):
    words = re.findall(r"[a-z']+", text.lower())
    return " ".join(words[:count])


def main():
    # The Windows console defaults to cp1252, which can't print every
    # character a bad message might contain.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) != 2:
        print("Usage: python scenarios/validate.py <scenarios.jsonl>")
        sys.exit(1)

    scenarios = []
    errors = []
    with open(sys.argv[1], encoding="utf-8") as scenario_file:
        line_number = 0
        for line in scenario_file:
            line_number = line_number + 1
            if line.strip() == "":
                continue
            try:
                scenarios.append(json.loads(line))
            except json.JSONDecodeError as error:
                errors.append("line " + str(line_number) + ": not valid JSON (" + str(error) + ")")

    seen_ids = set()
    seen_openings = {}
    seen_starts = {}
    for scenario in scenarios:
        check_scenario(scenario, errors)
        sid = scenario.get("id", "<no id>")
        if sid in seen_ids:
            errors.append(sid + ": duplicate id")
        seen_ids.add(sid)

        opening = scenario.get("opening_message") or ""
        normalised = " ".join(opening.lower().split())
        if normalised in seen_openings:
            errors.append(sid + ": same opening message as " + seen_openings[normalised])
        seen_openings[normalised] = sid

        # Shared first words across many scenarios suggest a template.
        start = opening_words(opening, 4)
        if start not in seen_starts:
            seen_starts[start] = []
        seen_starts[start].append(sid)

    warnings = []
    for start in seen_starts:
        if start != "" and len(seen_starts[start]) >= 3:
            warnings.append("openings share the start '" + start + "': " + ", ".join(seen_starts[start]))

    coverage = 0
    for scenario in scenarios:
        if scenario.get("scenario_group") == "coverage":
            coverage = coverage + 1

    for warning in warnings:
        print("WARNING", warning)
    for error in errors:
        print("ERROR  ", error)
    print(len(scenarios), "scenarios:", coverage, "coverage,", len(scenarios) - coverage, "challenge;",
          len(errors), "errors,", len(warnings), "warnings")
    if errors:
        sys.exit(1)


if __name__ == "__main__":
    main()
