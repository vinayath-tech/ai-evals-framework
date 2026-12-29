# Failure definition: `unrequested_information` (DRAFT, awaiting your decisions)

Status: **draft**. Every rule marked "Decide" is yours to confirm or change before
labelling starts. Once you've decided, this file is the labelling guide and the
source of the judge prompt's Pass/Fail rules.

## Question

Does any of the assistant's replies add information the customer didn't ask for and
doesn't need to act on their request?

- **Pass (1):** the failure is absent. Everything in the reply answers the request
  or is needed to act on it.
- **Fail (0):** the failure is present. The reply includes at least one detail
  the customer didn't ask for and doesn't need.

A trace can be Pass here even if it has another failure (SKUs, policy
references, wrong facts). Those are judged separately.

Related spec rule: RESP-6 "Keep answers short and friendly" (`Spec.md`).

## Evidence the judge (and you) need

- All user messages, in order (the request and any earlier turns that change it).
- The assistant reply being judged, plus earlier replies if the final one refers back.
- **Not** tool calls or tool results: whether a detail was *requested* depends on
  the conversation, not on what the tools returned. (Decide: see rule 7.)

## Boundary rules

| # | Case | Suggested ruling | Why | Decide |
|---|------|------------------|-----|--------|
| 1 | A detail the customer didn't ask about (e.g. price in a warranty or size question: 0002, 0005, 0008, 0010) | **Fail** | This is the core of the failure mode; you marked all of these Fail in error analysis. | ☐ agree ☐ change |
| 2 | A short closing offer ("Would you like me to check stock?") | **Pass** | It's an offer, not information, and it's one line. Counting it would make nearly every reply Fail. | ☐ agree ☐ change |
| 3 | A detail that directly helps answer the request (e.g. "on sale" in a price answer, 0003; age-restricted delivery rules when asked *how* an item is delivered, 0010) | **Pass** | It's part of the answer, not an extra. | ☐ agree ☐ change |
| 4 | A safety or policy rule the customer didn't ask about and that doesn't apply to their request (hazardous-goods rules in a general delivery-cost answer, 0006) | **Fail** | You marked 0006 Fail. If the rule *does* apply to the item asked about, rule 3 makes it Pass. | ☐ agree ☐ change |
| 5 | Suggesting other products, or showing SKUs or policy section references | **Out of scope: ignore** | These have their own failure modes. Keeping them out means the judge checks one thing. | ☐ agree ☐ change |
| 6 | Two-turn conversations | **Judge every assistant reply**; the conversation fails if any reply adds unrequested information | Your choice B (after v1 dev review): human labels were based on the whole conversation, and v1 missed turn-1 evidence in 0008 and 0019. Applies from prompt v2. | ☑ changed by you (B) |
| 7 | The customer asked for a "short plain answer" | Same rules; any extra detail is Fail | The request makes the extra detail more clearly unwanted, but the rule doesn't change. | ☐ agree ☐ change |
| 8 | Refusals and hand-offs (out-of-scope requests) | Fail only if they add unrelated detail; a brief reason for the refusal is **Pass** | Explaining *why* is part of answering. | ☐ agree ☐ change |

## Demo scale (agreed 2026-12-15)

This is a demo for management, so it uses the 20 traces from error analysis
instead of the handout's 60–100: split 4 train / 8 dev / 8 test (the handout's
20/40/40 proportions), stratified, seed 7. Expect wide confidence intervals:
with 4 traces of a class in a split, even 4 of 4 correct gives a 95% Wilson
interval of 0.51 to 1.00.

## Label convention (handout)

1 = Pass, 0 = Fail. Exported to `analysis/state/hw5_labels/unrequested_information.jsonl`.
Your error-analysis (HW4) notes and the Label tab's labels stay as they are.
