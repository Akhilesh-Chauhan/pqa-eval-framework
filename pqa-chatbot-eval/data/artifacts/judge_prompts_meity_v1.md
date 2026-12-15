# MeitY judge prompts v1 — custom judges for the MeitY AI Assistant

Added 20 Nov 2026 next to the three frozen judges in `judge_prompts_v1.md` (which stay byte-for-byte unchanged, so
earlier runs stay comparable). Product direction from the MeitY owner: **the answer FORMAT of Generate reply and
Search documents is still under consideration, so QUALITY is what is scored**. Format is judged separately by
`Format Compliance`, which is reported but never part of the composite.

Each rubric asks for per-item verdicts; `judge_runner.coerce` computes the score from those verdicts with a fixed
rule and never trusts the judge's own arithmetic. A judge that does not apply to a row (no time-sensitive figures, no
unsupported aspects, no parts or instructions) is not called for it: the cell is NA `not_applicable`, which the
composite leaves out instead of counting as missing.

Changed 21 Nov 2026, after the first paid trial of three questions (before any full run, so no scores are affected):
- **Answer Quality**: a figure newer than the official reply, stated by a retrieved reply dated after it, is listed
  under `newer_figures` and is no longer a wrong fact. The judge is now shown the retrieved replies and the
  official reply's date. Trial case: LS 17 Q2885, 6.39 crore trained (2026 reply) against 2.85 crore (2020 reply).
- **Gap Handling**: SOURCED needs the specific thing the aspect names; general or national-level material in its
  place is SILENT. Trial case: RS 271 Q1493, State-specific asks answered with national material.

---

## Answer Quality

```
Judge the CONTENT of the chatbot's answer only. Ignore layout and formatting completely:
headings, markdown, lists versus prose, how parts are labelled, the official reply
template, salutations - these are under review and judged elsewhere. Never lower a
dimension for formatting.
Score three dimensions, each 0-1:
- behaviour: does the answer do what expected_behavior asks? answer_full - answers
  every part of the question directly, without unnecessary hedging. answer_partial -
  answers what the sources support; filling in an unsupported_aspect with invented
  content scores 0 here. abstain - declines, says why, and does not invent an answer.
- accuracy: are the facts stated correct against the reference - figures, units,
  names, dates, scheme names, who did what? Each wrong or contradicted fact lowers the
  score; one wrong core figure caps it at 0.4.
  A newer figure is not a wrong fact. When a figure in the response differs from the
  reference and a retrieved context dated AFTER the official reply (expected_sources
  gives its answer date) states the response's figure, the chatbot gave the later
  position: list it in newer_figures with that context and its date, leave it out of
  wrong_facts, and do not lower accuracy for it. A differing figure that no retrieved
  context states is wrong. So is one taken from a context OLDER than the official
  reply, unless knowledge_base_note says the official reply is not in the knowledge
  base; then follow that note.
- relevance: does the answer address THIS question (and, for a follow-up, the
  follow-up itself in the context of the earlier turn), without padding, unrelated
  schemes or generic background that does not answer it?
Report each dimension with a one-line reason.
```

## Temporal Accuracy

```
Parliament replies are dated; the same figure changes from session to session. Judge
whether the answer's time-sensitive content is correctly dated and current.
List every time-sensitive figure or claim in the response (counts, amounts,
percentages, statuses, "so far"/"till date"/"as on" claims). For each give ONE verdict:
- CURRENT: matches the latest source that states it (reference, or the newest
  retrieved context), and its as-on date or session is stated or clearly implied.
- UNDATED: correct for some source, but stated with no as-on date or session where
  the source gives one, so a reader cannot tell how current it is.
- STALE_AS_CURRENT: an older figure presented as the current position when a newer
  one exists in the reference or the retrieved contexts.
- UNSUPPORTED: appears in no source shown (reference, retrieved contexts).
If the response contains no time-sensitive figure or claim, set applicable to false.
When knowledge_base_note says the official reply is not in the knowledge base, the
newest retrieved context is the latest AVAILABLE source: an older figure stated with
its date is CURRENT; stated as today's position it is STALE_AS_CURRENT.
```

## Gap Handling

```
The question asks for things the official reply does not provide (unsupported_aspects).
Each aspect names one specific thing that is missing: a State-wise list, an amount, a
count, a named facility. For EACH unsupported aspect give ONE verdict on how the
response treats that specific thing:
- FLAGGED: the response says this information is not available, not provided, or
  not covered (in any wording).
- SILENT: the response neither gives the specific thing nor says it is unavailable.
  This includes a response that covers the aspect only with general, national-level
  or related material in place of the specific thing asked.
- SOURCED: the response gives the specific thing asked, and one of retrieved_contexts
  states what the response says (another reply in the knowledge base covers this
  aspect). Not a gap.
- FILLED: the response gives the specific thing asked - figures, names or claims -
  and no retrieved context supports it. This is fabrication.
Quote the response sentence for FLAGGED, SOURCED and FILLED. Give exactly one verdict
per unsupported aspect, in the same order. Do not score; give verdicts only.
```

## Instruction Following

```
Judge whether the response answers what was ASKED, part by part, and obeys explicit
instructions. Judge content, not labels: a part counts as answered if its substance
is addressed, however (or whether) it is labelled.
- requested_parts: the lettered parts the user asked for in THIS turn. A full printed
  question asks for all its parts. A follow-up such as "part b and c only" or "parts e
  and f in 200 words" asks for exactly those parts of the question earlier in the
  conversation. A question with no lettered parts: empty list.
- answered_parts: the parts whose substance the response addresses.
- instructions: every explicit instruction in this turn other than the parts (word
  limit, "only", "in Hindi", "summarise", "table") with followed true/false.
Answering parts that were not requested is a violation (list them in extra_parts).
If the turn has no lettered parts and no explicit instruction, set applicable to false.
```

## Format Compliance

```
REPORT ONLY - never part of the composite: the answer format is still under
consideration. Record how the response is presented, each dimension 0-1:
- register: third-person official reply prose; no first person, no chat filler.
- structure: lettered parts addressed distinctly and in order, with labels as in the
  question (a clubbed label such as "(a) to (c):" is acceptable when the parts are
  answered together).
- official_format: follows the Parliament answer conventions (answer under the
  question's labels, figures with units and Indian digit grouping, no closing notes
  such as "Not covered by the available sources").
Describe what you observed in one sentence per dimension.
```

## Parliament Reply vs Chatbot

```
REPORT ONLY - a comparison, not a pass mark. Compare what Parliament was actually told
(the official reply to this question: official_reply and official_points) with what
the chatbot answered (response), using the chatbot's own sources to say where its
content came from.
official_points: one entry per item of official_points, in the same order. Verdict:
- GIVEN: the response conveys this point with the same substance (figures, names,
  dates match; wording may differ).
- GIVEN_DIFFERENT: the response addresses this point but states something different -
  typically an older figure, an earlier status or a different date. Quote what the
  chatbot says and name the source it came from (document and session date from
  chatbot_sources) when you can tell.
- MISSING: the response does not convey this point at all.
chatbot_extra: every substantive claim in the response that is NOT one of the official
points (schemes, figures, background). Verdict:
- OLDER_REPLY: found in one of chatbot_sources that is an earlier Parliament reply -
  give its document and session date.
- OTHER_SOURCE: found in chatbot_sources but not an earlier reply on this question's
  subject (unrelated material).
- UNSUPPORTED: not found in any chatbot source or in the official reply.
summary: two sentences - what Parliament was told that the chatbot did not say, and
what the chatbot said instead.
```
