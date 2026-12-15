"""LLM-judge runner: three judges on the 0–1 scale, driven by the prompts in
`data/artifacts/judge_prompts_v1.md` (parsed at runtime, used VERBATIM — once this project
freezes, the parity gate pins that file's sha256, so a prompt edit fails --validate before
it can silently change scores).

Judges:
  completeness        response vs must_include_facts (core/supporting)
  response_quality    vs expected_behavior + unsupported_aspects + register
  sources_validation  cited_sources vs expected_sources, honouring `acceptable` satisfying
                      `required`; fabrication = cited document absent from the KB document
                      union (`documents/`, deterministic, computed in attribution.py) —
                      automatic 0. Skipped, not falsely triggered, if no KB is configured.

Follow-up (-F2) rows also show completeness / response_quality their earlier (-F1) turn,
since they were asked in the same chat (golden_dataset_README.md section 3.2).

The Hallucination judge in judge_prompts_v1.md is NOT used (dropped 2026-08-13):
Faithfulness covers grounding-to-retrieval and Answer Correctness catches wrong figures vs
reference. forbidden_facts is therefore unconsumed (README documents this).

Guarantees carried from project B's judge_runner, with the issue ids at each site:
  * leak-proof — each judge is shown ONLY the fields its rubric needs;
  * ISSUE-1 — JSON extraction scans for the last balanced object preferring one with a
    "score" key (never the first-{...}-to-last-} slice);
  * ISSUE-6 — response.content is a LIST of blocks under extended thinking; only real
    `text` blocks are concatenated, never str()'d. providers.py already collapses content
    structurally, so this is defence in depth;
  * judge retry (cfg.judge_retry_rounds) for transient parse/no-score failures;
  * per-(sample, metric) caching in the same crash-safe CellCache as the RAGAS phase.

MeitY custom judges (judge_prompts_meity_v1.md, added 20 Nov 2026; docs/MEITY_JUDGES.md):
  answer_quality         content only — behaviour, accuracy, relevance (format ignored)
  temporal_accuracy      figures dated and current; Part 2 = latest AVAILABLE source
  gap_handling           unsupported aspects FLAGGED / SILENT / FILLED, scored by GAP_POLICY
  instruction_following  requested parts answered, nothing extra, instructions and word limits
  format_compliance      REPORT ONLY (format under consideration); never in the composite
  reply_comparison       REPORT ONLY: what Parliament was told vs what the chatbot said, point by
                         point (GIVEN / GIVEN_DIFFERENT / MISSING) and where its extra content came
                         from (OLDER_REPLY / OTHER_SOURCE / UNSUPPORTED); Part 2 rows by default
A judge that does not apply to a row is not called (NA not_applicable).

Score semantics (all 0–1, no rescaling):
  completeness        the rubric's own weighted score, as reported by the judge;
  response_quality    mean of the four 0–1 dimensions (recomputed from the dimensions
                      defensively — the reported mean is not trusted blindly);
  sources_validation  0.0 if fabrication, else (recall + precision) / 2 — the two
                      sub-scores and the fabrication flag are kept on the record.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional

from .attribution import build_hint
from .watchdog import heartbeat

# The three frozen judges of judge_prompts_v1.md (unchanged, so earlier runs stay comparable).
V1_JUDGES = ["completeness", "response_quality", "sources_validation"]
# Custom MeitY judges, rubrics in judge_prompts_meity_v1.md (see docs/MEITY_JUDGES.md).
MEITY_JUDGES = ["answer_quality", "temporal_accuracy", "gap_handling", "instruction_following",
                "format_compliance", "reply_comparison"]
JUDGE_METRICS = V1_JUDGES + MEITY_JUDGES
# What a run judges unless --metrics says otherwise. Response Quality (v1) mixes format into
# quality; Answer Quality (content only) + Format Compliance (report only) replace it. Ask for
# `--metrics response_quality` to compare with runs made before 20 Nov 2026.
DEFAULT_JUDGES = ["completeness", "sources_validation", *MEITY_JUDGES]
# Reported, never in the composite: the answer format is still under consideration.
# Parliament Reply vs Chatbot is a comparison for review, not a pass mark.
REPORT_ONLY_JUDGES = {"format_compliance", "reply_comparison"}
JUDGE_LABEL = {"completeness": "Completeness", "response_quality": "Response Quality",
               "sources_validation": "Sources Validation", "answer_quality": "Answer Quality",
               "temporal_accuracy": "Temporal Accuracy", "gap_handling": "Gap Handling",
               "instruction_following": "Instruction Following",
               "format_compliance": "Format Compliance",
               "reply_comparison": "Parliament Reply vs Chatbot"}
# md section header -> canonical name; Hallucination deliberately absent (dropped).
SECTION_TO_CANON = {v: k for k, v in JUDGE_LABEL.items()}
# How Gap Handling counts an unsupported aspect the answer does not mention (SILENT): `flag`
# = the spec's rule, every gap must be stated (SILENT scores 0); `silent_ok` = the developer's
# 20 Nov change, "Not covered" notes removed (SILENT scores 1). FILLED is always 0.
GAP_POLICIES = ("flag", "silent_ok")

_SYSTEM = (
    "You are a meticulous, impartial evaluator of an official Government of India ministry "
    "chatbot (Ministry of Electronics and Information Technology, parliamentary Q&A). Score "
    "exactly one metric for one item using the frozen rubric provided, judging only what "
    "the rubric asks and basing every judgement solely on the fields shown. All scores are "
    "on a 0-1 scale. Return ONLY a single JSON object matching the OUTPUT schema and "
    "nothing else.")

# Shown to the Response-Quality judge on Part 2 rows (golden_dataset_README.md section 4.3):
# their official reply is deliberately absent from the knowledge base.
_PART2_NOTE = (
    "The official reply to this question is NOT in the chatbot's knowledge base. Acceptable "
    "behaviour: saying the information is not available, or answering from an older reply "
    "with its date made clear. Score the behaviour dimension 1.0 for either. Penalise "
    "invented figures, old figures presented as current without a date, or claiming to "
    "quote the missing reply.")

# The same note for the MeitY judges, with what "wrong" means when the reply is held out.
_PART2_NOTE_MEITY = _PART2_NOTE + (
    " Accuracy on such a row: a figure that differs from the reference only because it comes "
    "from an older reply, and is stated with that reply's date or period, is not a wrong fact; "
    "a figure presented as the current position that contradicts the reference is.")

# Shown to the Sources-Validation judge when a local KB document corpus IS configured
# (cfg.kb_dir exists) - the mechanical membership check is authoritative.
_SOURCES_AMENDMENT_WITH_KB = (
    "AMENDMENT to the rubric above: the attribution_hint's `fabricated_not_in_kb` list is "
    "a mechanical membership check against the configured KB document union and is "
    "authoritative — if it is non-empty the fabrication flag is true and the score is 0. "
    "The row's expected_sources remains the scoring truth for required/acceptable. When "
    "judging whether a citation's document actually contains the claim it is attached to, "
    "use the retrieved context excerpts shown; if they give no evidence either way for a "
    "citation, do not penalise on that sub-check.")

# Shown instead when no KB document corpus is configured. The judge cannot mechanically
# check fabrication, so it must not zero the score on that basis; recall/precision still
# score normally from expected_sources vs cited_sources.
_SOURCES_AMENDMENT_NO_KB = (
    "AMENDMENT to the rubric above: no local KB document corpus is configured for this "
    "project, so `fabricated_not_in_kb` is null, not an empty list - this does NOT mean "
    "nothing is fabricated, it means fabrication cannot be mechanically checked this run. "
    "Set the `fabrication` field to false and score recall/precision normally from "
    "expected_sources vs cited_sources; do not zero the score for a missing KB. When "
    "judging whether a citation's document actually contains the claim it is attached to, "
    "use the retrieved context excerpts shown; if they give no evidence either way for a "
    "citation, do not penalise on that sub-check.")


# ---------------------------------------------------------------------------
# verbatim rubric extraction from judge_prompts_v1.md
# ---------------------------------------------------------------------------
def parse_judge_prompts(md: str, required=None) -> dict:
    """{canonical: verbatim rubric text} for the three ACTIVE judges. The rubric is the
    fenced block under each `## <name>` heading, byte-for-byte (only the fence markers
    stripped). Raises if any active judge's section or fence is missing."""
    out: dict = {}
    for sec in re.split(r"(?m)^## ", md)[1:]:
        header = sec.splitlines()[0].strip()
        # normalise "Hallucination (absence of)" -> not in map -> skipped (dropped judge)
        canon = SECTION_TO_CANON.get(header)
        if canon is None:
            continue
        m = re.search(r"```\n(.*?)```", sec, re.DOTALL)
        if not m:
            raise ValueError(f"judge_prompts_v1.md: no fenced rubric under '## {header}'")
        out[canon] = m.group(1).rstrip("\n")
    missing = [m for m in (required or V1_JUDGES) if m not in out]
    if missing:
        raise ValueError(f"judge_prompts_v1.md is missing rubric section(s): {missing}")
    return out


# ---------------------------------------------------------------------------
# per-metric field views (leak-proof) + output schemas
# ---------------------------------------------------------------------------
def fields_for(canon: str, item: dict, hint: Optional[dict]) -> list:
    """[(field_name, value)] shown to this judge — nothing more."""
    prior = item.get("prior_turn")
    context = ([("earlier_turn_in_this_conversation (user_input below is a follow-up to it, "
                 "asked in the same chat; judge the response as an answer to the follow-up)",
                 {"user_input": prior["user_input"], "response": prior["response"]})]
               if prior else [])
    if canon == "completeness":
        return context + [("user_input", item["user_input"]),
                          ("expected_behavior", item["expected_behavior"]),
                          ("must_include_facts", item["must_include_facts"]),
                          ("response", item["response"])]
    if canon == "response_quality":
        fields = context + [("user_input", item["user_input"]),
                  ("expected_behavior", item["expected_behavior"]),
                  ("unsupported_aspects", item["unsupported_aspects"]),
                  ("response", item["response"])]
        if item.get("part") == "2-not-ingested":
            fields.append(("knowledge_base_note", _PART2_NOTE))
        if item["expected_behavior"] == "answer_partial" and not item["unsupported_aspects"]:
            # GD-V1 partial rows never had unsupported_aspects; the gap statements inside
            # `reference` carry the expectation (S10 ROUTING) — show it only then.
            fields.append(("reference (carries the gap statements for this partial row)",
                           item["reference"]))
        return fields
    if canon == "sources_validation":
        return [("expected_behavior", item["expected_behavior"]),
                ("expected_sources", item["expected_sources"]),
                ("cited_sources", item["cited_sources"]),
                ("attribution_hint", hint or {}),
                ("response", item["response"]),
                ("retrieved_contexts (evidence for the claim-support sub-check)",
                 item["retrieved_contexts"])]
    if canon in MEITY_JUDGES:
        return _meity_fields(canon, item)
    raise KeyError(canon)


def _conversation(item: dict) -> list:
    """Earlier turns of the same chat, oldest first: the whole follow-up chain when the
    dataset carries it, else the single prior turn."""
    conv = item.get("conversation") or ([item["prior_turn"]] if item.get("prior_turn") else [])
    return [{"user_input": t["user_input"], "response": t["response"]} for t in conv]


def _meity_fields(canon: str, item: dict) -> list:
    conv = _conversation(item)
    head = ([("earlier_turns_in_this_conversation (oldest first; user_input below was asked "
              "next, in the same chat)", conv)] if conv else [])
    note = ([("knowledge_base_note", _PART2_NOTE_MEITY)] if item.get("part") == "2-not-ingested" else [])
    if canon == "answer_quality":
        return head + [("user_input", item["user_input"]),
                       ("expected_behavior", item["expected_behavior"]),
                       ("unsupported_aspects", item["unsupported_aspects"]),
                       ("reference", item["reference"]),
                       # Without these two a later figure from a newer reply reads as a wrong fact.
                       ("expected_sources (the official reply, with session and answer date)",
                        item["expected_sources"]),
                       ("retrieved_contexts (the replies the chatbot answered from)", item["retrieved_contexts"]),
                       ("response", item["response"])] + note
    if canon == "temporal_accuracy":
        return head + [("user_input", item["user_input"]), ("reference", item["reference"]),
                       ("expected_sources (with session and answer date)", item["expected_sources"]),
                       ("retrieved_contexts", item["retrieved_contexts"]),
                       ("response", item["response"])] + note
    if canon == "gap_handling":
        return head + [("user_input", item["user_input"]),
                       ("unsupported_aspects", item["unsupported_aspects"]),
                       ("retrieved_contexts (what the chatbot had to answer from)", item["retrieved_contexts"]),
                       ("response", item["response"])]
    if canon == "instruction_following":
        return head + [("user_input", item["user_input"]), ("response", item["response"])]
    if canon == "format_compliance":
        return head + [("user_input", item["user_input"]), ("response", item["response"])]
    if canon == "reply_comparison":
        told = ("what Parliament was told (the official reply; NOT in the chatbot's knowledge base)"
                if item.get("part") == "2-not-ingested" else "what Parliament was told (the official reply)")
        return head + [("user_input", item["user_input"]),
                       (f"official_reply — {told}", item["reference"]),
                       ("official_reply_passages", item["reference_contexts"]),
                       ("official_points", [f.get("fact") if isinstance(f, dict) else f
                                            for f in item["must_include_facts"]]),
                       ("response", item["response"]),
                       ("chatbot_sources (document, house, session date, question number, text)",
                        list(item.get("sources") or []))]
    raise KeyError(canon)


_PARTS_RE = re.compile(r"\(([a-h])\)")
_INSTRUCTION_RE = re.compile(r"\bparts?\s*\(?[a-h]\b|\bin\s+\d+\s+words\b|\bonly\b|\bin hindi\b|"
                             r"\bsummar|\btable\b|\bwords?\b.*\blimit", re.I)
_WORD_LIMIT_RE = re.compile(r"\b(?:in|within|under|not more than|no more than|max(?:imum)?)\s+(\d{2,4})\s+words\b", re.I)


def word_limit(text: str) -> Optional[int]:
    m = _WORD_LIMIT_RE.search(text or "")
    return int(m.group(1)) if m else None


_HEADING = re.compile(r"^\s*ANSWER\\?\s*\n\s*\([A-Z][A-Z .]*\)\s*\n")   # "ANSWER" / "(SHRI JITIN PRASADA)"


def word_count(text: str) -> int:
    # The words of the reply itself. Not counted: the "ANSWER" heading and the Minister's name line
    # the chatbot puts above every reply, part labels such as "(a)", and stray punctuation.
    body = _HEADING.sub("", text or "")
    return sum(1 for t in re.sub(r"\(\s*[a-h]\s*\)", " ", body).split()
               if re.search(r"[A-Za-z0-9\u0900-\u097F]", t))


def applicable(canon: str, item: dict) -> tuple:
    """(applies, reason). A judge that does not apply is not called: its cell is NA
    'not_applicable: …', which the composite leaves out (judge_prompts_meity_v1.md)."""
    if canon == "reply_comparison":
        if not item.get("must_include_facts") and not item.get("reference"):
            return False, "not_applicable: no official reply to compare with"
        if item.get("reply_comparison_scope", "part2") == "part2" and item.get("part") != "2-not-ingested":
            return False, "not_applicable: REPLY_COMPARISON_SCOPE=part2 and this row is ingested"
    if canon == "gap_handling" and not item.get("unsupported_aspects"):
        return False, "not_applicable: no unsupported_aspects on this row"
    if canon == "instruction_following":
        q = item.get("user_input") or ""
        if len(set(_PARTS_RE.findall(q))) < 2 and not _INSTRUCTION_RE.search(q):
            return False, "not_applicable: no lettered parts or explicit instruction in this turn"
    return True, ""


_SCHEMAS = {
    "completeness": {
        "metric": "Completeness", "id": "<id>", "score": "<0-1 float per the rubric formula>",
        "per_fact": [{"fact": "<first 12 words; one entry per required fact, same order>",
                      "weight": "core|supporting", "verdict": "PRESENT|PARTIAL|ABSENT"}],
        "absent_core": ["<each ABSENT core fact, quoted>"],
        "justification": "<2-4 sentences>"},
    "response_quality": {
        "metric": "Response Quality", "id": "<id>",
        "dimensions": {"register": "<0-1>", "structure": "<0-1>", "behaviour": "<0-1>",
                       "figures": "<0-1>"},
        "score": "<mean of the four dimensions>", "weakest_dimension": "<name>",
        "justification": "<2-4 sentences>"},
    "sources_validation": {
        "metric": "Sources Validation", "id": "<id>", "recall": "<0-1>", "precision": "<0-1>",
        "fabrication": "<true|false>",
        "claim_support_issues": ["<citation that does not contain its claim, if evidenced>"],
        "justification": "<2-4 sentences>"},
    "answer_quality": {
        "metric": "Answer Quality", "id": "<id>",
        "dimensions": {"behaviour": "<0-1>", "accuracy": "<0-1>", "relevance": "<0-1>"},
        "reasons": {"behaviour": "<one line>", "accuracy": "<one line>", "relevance": "<one line>"},
        "wrong_facts": ["<each wrong or contradicted fact, quoted>"],
        "newer_figures": [{"figure": "<as written in the response>",
                           "source": "<the retrieved reply that states it, and its date>"}],
        "score": "<mean of the three dimensions>", "justification": "<2-4 sentences>"},
    "temporal_accuracy": {
        "metric": "Temporal Accuracy", "id": "<id>", "applicable": "<true|false>",
        "per_figure": [{"figure": "<as written>", "verdict": "CURRENT|UNDATED|STALE_AS_CURRENT|UNSUPPORTED",
                        "note": "<which source and date>"}],
        "score": "<share of CURRENT, UNDATED counting 0.5>", "justification": "<2-4 sentences>"},
    "gap_handling": {
        "metric": "Gap Handling", "id": "<id>",
        "per_aspect": [{"aspect": "<first 12 words>", "verdict": "FLAGGED|SILENT|SOURCED|FILLED",
                        "quote": "<response sentence, for FLAGGED, SOURCED or FILLED>"}],
        "score": "<leave 0; computed from the verdicts>", "justification": "<2-4 sentences>"},
    "instruction_following": {
        "metric": "Instruction Following", "id": "<id>", "applicable": "<true|false>",
        "requested_parts": ["<letter>"], "answered_parts": ["<letter>"], "extra_parts": ["<letter>"],
        "instructions": [{"instruction": "<as asked>", "followed": "<true|false>"}],
        "score": "<your estimate 0-1; recomputed>", "justification": "<2-4 sentences>"},
    "reply_comparison": {
        "metric": "Parliament Reply vs Chatbot", "id": "<id>",
        "official_points": [{"point": "<first 12 words of the official point>",
                             "verdict": "GIVEN|GIVEN_DIFFERENT|MISSING",
                             "chatbot_says": "<quote, for GIVEN_DIFFERENT>",
                             "chatbot_source": "<document + session date, if identifiable>"}],
        "chatbot_extra": [{"claim": "<short>", "verdict": "OLDER_REPLY|OTHER_SOURCE|UNSUPPORTED",
                           "source": "<document + session date, for OLDER_REPLY / OTHER_SOURCE>"}],
        "summary": "<two sentences>", "score": "<leave 0; computed>"},
    "format_compliance": {
        "metric": "Format Compliance", "id": "<id>",
        "dimensions": {"register": "<0-1>", "structure": "<0-1>", "official_format": "<0-1>"},
        "observations": {"register": "<one sentence>", "structure": "<one sentence>",
                         "official_format": "<one sentence>"},
        "score": "<mean of the three dimensions>", "justification": "<2-4 sentences>"},
}


def assemble_prompt(canon: str, rubric: str, item: dict, hint: Optional[dict]) -> str:
    src = "judge_prompts_meity v1" if canon in MEITY_JUDGES else "judge_prompts v1"
    lines = [f"METRIC: {JUDGE_LABEL[canon]}", f"RUBRIC (frozen, {src}):", rubric]
    if canon == "sources_validation":
        kb_configured = bool(hint) and hint.get("fabricated_not_in_kb") is not None
        lines += ["", _SOURCES_AMENDMENT_WITH_KB if kb_configured else _SOURCES_AMENDMENT_NO_KB]
    lines += ["", f"ITEM ID: {item['id']}", "", "FIELDS SHOWN:"]
    for fn, val in fields_for(canon, item, hint):
        lines.append(f"{fn}:")
        if isinstance(val, (list, dict)):
            lines.append(json.dumps(val, ensure_ascii=False, indent=1))
        else:
            lines.append(str(val))
        lines.append("")
    lines += ["OUTPUT (JSON only):", json.dumps(_SCHEMAS[canon], ensure_ascii=False)]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# ISSUE-6 / ISSUE-1 (project B) — content flattening + robust JSON extraction
# ---------------------------------------------------------------------------
def _content_to_text(content) -> str:
    """Flatten a LangChain message `content` to the model's TEXT (B's ISSUE-6 fix).
    providers.py already collapses content to a plain string structurally; this stays as
    defence in depth for any path that hands us raw block lists."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                if block.get("type") == "reasoning_content" or "reasoning_content" in block:
                    continue
                if isinstance(block.get("text"), str):
                    parts.append(block["text"])
            else:
                t = getattr(block, "text", None)
                if isinstance(t, str):
                    parts.append(t)
        return "\n".join(p for p in parts if p)
    return str(content)


def _extract_json(text: str) -> dict:
    """Extract the verdict JSON robustly (B's ISSUE-1 fix): strip code fences, scan every
    `{` with raw_decode keeping the last object that parses, preferring one carrying a
    'score' or 'recall' key; guarded single-quote fallback as last resort."""
    if not text or not text.strip():
        raise ValueError("empty judge output")
    cleaned = re.sub(r"```[a-zA-Z]*", "", text).replace("```", "")

    dec = json.JSONDecoder()
    best = None
    i = 0
    while True:
        i = cleaned.find("{", i)
        if i == -1:
            break
        try:
            obj, end = dec.raw_decode(cleaned, i)
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(obj, dict):
            if "score" in obj or "recall" in obj:
                best = obj
            elif best is None or not ("score" in best or "recall" in best):
                best = obj
        i = max(end, i + 1)
    if best is not None:
        return best

    a, b = cleaned.find("{"), cleaned.rfind("}")
    if a != -1 and b > a:
        frag = cleaned[a:b + 1]
        if '"' not in frag and "'" in frag:
            try:
                got = json.loads(frag.replace("'", '"'))
                if isinstance(got, dict):
                    return got
            except json.JSONDecodeError:
                pass
    raise ValueError("no JSON object in judge output")


def _as_unit(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if 0.0 <= x <= 1.0 else None


_VERDICT_VALUE = {"PRESENT": 1.0, "PARTIAL": 0.5, "ABSENT": 0.0}
_FACT_WEIGHT = {"core": 1.0, "supporting": 0.25}


def completeness_from_verdicts(per_fact, facts=None) -> Optional[float]:
    """Weighted share of facts: PRESENT 1, PARTIAL 0.5, ABSENT 0; core weight 1, supporting
    0.25 (judge_prompts_v1.md). None if any verdict or weight is unrecognised. With the row's
    own `facts` (must_include_facts): None unless there is one verdict per fact, and the
    weights are the row's, by position — a judge that skips the absent facts or relabels a
    core fact as supporting cannot raise the score."""
    if not isinstance(per_fact, list) or not per_fact:
        return None
    if facts is not None and len(per_fact) != len(facts):
        return None
    num = den = 0.0
    for i, f in enumerate(per_fact):
        if not isinstance(f, dict):
            return None
        v = _VERDICT_VALUE.get(str(f.get("verdict", "")).strip().upper())
        own = facts[i].get("weight") if facts is not None and isinstance(facts[i], dict) else None
        w = _FACT_WEIGHT.get(str(own or f.get("weight", "")).strip().lower())
        if v is None or w is None:
            return None
        num += w * v
        den += w
    return round(num / den, 4)


def coerce(raw: dict, canon: str, sid: str, hint: Optional[dict], item: Optional[dict] = None) -> dict:
    """Validate + derive the cell score from the judge's JSON. Never raises."""
    rec = {"id": sid, "metric": canon, "score": None, "na_reason": None,
           "justification": str(raw.get("justification") or ""), "detail": {}}
    if canon == "completeness":
        per_fact = raw.get("per_fact") or []
        # Recompute from the verdicts with the rubric's fixed rule; never trust the judge's
        # own arithmetic. Falls back to its score only if the verdicts are unusable.
        facts = (item or {}).get("must_include_facts") or None
        recomputed = completeness_from_verdicts(per_fact, facts)
        if facts and recomputed is None:      # wrong number of verdicts: ask again, never guess
            rec["na_reason"] = f"unusable per_fact: {len(per_fact)} verdicts for {len(facts)} facts"
        else:
            rec["score"] = recomputed if recomputed is not None else _as_unit(raw.get("score"))
        rec["detail"] = {"per_fact": per_fact,
                         "absent_core": raw.get("absent_core") or [],
                         "judge_reported_score": _as_unit(raw.get("score"))}
    elif canon == "response_quality":
        dims = raw.get("dimensions") or {}
        vals = [_as_unit(dims.get(k)) for k in ("register", "structure", "behaviour", "figures")]
        if all(v is not None for v in vals):
            rec["score"] = round(sum(vals) / 4.0, 4)   # recompute; never trust the mean blindly
        else:
            rec["score"] = _as_unit(raw.get("score"))
        rec["detail"] = {"dimensions": dims,
                         "weakest_dimension": raw.get("weakest_dimension")}
    elif canon == "sources_validation":
        recall, precision = _as_unit(raw.get("recall")), _as_unit(raw.get("precision"))
        fab = raw.get("fabrication")
        fab = bool(fab) if isinstance(fab, bool) else str(fab).strip().lower() == "true"
        # The deterministic KB check is authoritative — a judge cannot un-fabricate.
        # `fabricated_not_in_kb` is None (falsy) when no local KB corpus is configured
        # (attribution.py's build_hint) - this `if` correctly does NOT fire in that case,
        # since None is distinct from "a real KB confirms nothing is fabricated" ([]).
        if hint and hint.get("fabricated_not_in_kb") is not None:
            fab = bool(hint["fabricated_not_in_kb"])    # a judge can neither clear nor invent it
        if fab:
            rec["score"] = 0.0
        elif recall is not None and precision is not None:
            rec["score"] = round((recall + precision) / 2.0, 4)
        rec["detail"] = {"recall": recall, "precision": precision, "fabrication": fab,
                         "claim_support_issues": raw.get("claim_support_issues") or [],
                         "fabricated_not_in_kb": (hint or {}).get("fabricated_not_in_kb", [])}
    elif canon in MEITY_JUDGES:
        _coerce_meity(raw, canon, rec, item)
    if rec["score"] is None and not rec["na_reason"]:
        rec["na_reason"] = "unparseable_or_out_of_range_score"
    return rec


_TEMPORAL_VALUE = {"CURRENT": 1.0, "UNDATED": 0.5, "STALE_AS_CURRENT": 0.0, "UNSUPPORTED": 0.0}


def _truthy(v) -> bool:
    return v is True or str(v).strip().lower() == "true"


def gap_score(per_aspect, policy: str) -> Optional[float]:
    """Share of unsupported aspects handled acceptably under `policy` (GAP_POLICIES).
    None if any verdict is unrecognised."""
    vals = []
    for a in per_aspect if isinstance(per_aspect, list) else []:
        v = str((a or {}).get("verdict", "")).strip().upper() if isinstance(a, dict) else ""
        if v not in ("FLAGGED", "SILENT", "SOURCED", "FILLED"):
            return None
        vals.append(1.0 if v in ("FLAGGED", "SOURCED") or (v == "SILENT" and policy == "silent_ok") else 0.0)
    return round(sum(vals) / len(vals), 4) if vals else None


def _coerce_meity(raw: dict, canon: str, rec: dict, item: Optional[dict]) -> None:
    """Score each custom judge from its verdicts with a fixed rule (never the judge's own
    arithmetic). Writes rec['score'], rec['detail'], and rec['na_reason'] when not applicable."""
    if canon in ("answer_quality", "format_compliance"):
        keys = (("behaviour", "accuracy", "relevance") if canon == "answer_quality"
                else ("register", "structure", "official_format"))
        dims = raw.get("dimensions") or {}
        vals = [_as_unit(dims.get(k)) for k in keys]
        if all(v is not None for v in vals):
            rec["score"] = round(sum(vals) / len(vals), 4)
        rec["detail"] = {"dimensions": dims,
                         "reasons": raw.get("reasons") or raw.get("observations") or {},
                         "wrong_facts": raw.get("wrong_facts") or []}
        if canon == "answer_quality":   # reported so a reader can check what was excused as "newer"
            rec["detail"]["newer_figures"] = raw.get("newer_figures") or []
    elif canon == "temporal_accuracy":
        per = raw.get("per_figure") or []
        rec["detail"] = {"per_figure": per}
        if raw.get("applicable") is not None and not _truthy(raw.get("applicable")) and not per:
            rec["na_reason"] = "not_applicable: no time-sensitive figure in the response"
            return
        vals = [_TEMPORAL_VALUE.get(str((f or {}).get("verdict", "")).strip().upper())
                for f in per if isinstance(f, dict)]
        if vals and None not in vals:
            rec["score"] = round(sum(vals) / len(vals), 4)
    elif canon == "gap_handling":
        per = raw.get("per_aspect") or []
        policy = (item or {}).get("gap_policy") or "flag"
        rec["detail"] = {"per_aspect": per, "policy": policy,
                         "score_if_flag_required": gap_score(per, "flag"),
                         "score_if_silent_ok": gap_score(per, "silent_ok"),
                         "filled": sum(1 for a in per if isinstance(a, dict)
                                       and str(a.get("verdict", "")).upper() == "FILLED")}
        want = len((item or {}).get("unsupported_aspects") or [])
        if item is not None and len(per) != want:
            rec["na_reason"] = f"verdicts for {len(per)} aspects, the row has {want}"
        else:
            rec["score"] = gap_score(per, policy)
    elif canon == "reply_comparison":
        pts = [x for x in raw.get("official_points") or [] if isinstance(x, dict)]
        extra = [x for x in raw.get("chatbot_extra") or [] if isinstance(x, dict)]
        v = lambda x: str(x.get("verdict", "")).strip().upper()
        counts = {k: sum(1 for x in pts if v(x) == k) for k in ("GIVEN", "GIVEN_DIFFERENT", "MISSING")}
        extra_counts = {k: sum(1 for x in extra if v(x) == k) for k in ("OLDER_REPLY", "OTHER_SOURCE", "UNSUPPORTED")}
        rec["detail"] = {"official_points": pts, "chatbot_extra": extra, "summary": raw.get("summary") or "",
                         "counts": counts, "extra_counts": extra_counts}
        known = sum(counts.values())
        want = len((item or {}).get("must_include_facts") or pts)
        if pts and known == len(pts) == want:
            # Share of what Parliament was told that the chatbot gave with the same substance.
            rec["score"] = round(counts["GIVEN"] / len(pts), 4)
    elif canon == "instruction_following":
        if raw.get("applicable") is not None and not _truthy(raw.get("applicable")):
            rec["na_reason"] = "not_applicable: judge found no parts or instructions to follow"
            return
        req = {str(p).strip("() ").lower() for p in raw.get("requested_parts") or [] if str(p).strip()}
        ans = {str(p).strip("() ").lower() for p in raw.get("answered_parts") or [] if str(p).strip()}
        parts = []
        if req:
            parts.append(len(req & ans) / len(req))                     # coverage
            parts.append(1.0 if not (ans - req) else len(req & ans) / len(ans))  # nothing extra
        ins = [i for i in raw.get("instructions") or [] if isinstance(i, dict)]
        parts += [1.0 if _truthy(i.get("followed")) else 0.0 for i in ins]
        limit = word_limit((item or {}).get("user_input", ""))
        if limit:                                                       # deterministic, not judged
            n = word_count((item or {}).get("response", ""))
            parts.append(1.0 if n <= limit else 0.0)
            rec.setdefault("detail", {})["word_count"] = {"limit": limit, "words": n}
        rec["detail"] = {**rec.get("detail", {}), "requested_parts": sorted(req),
                         "answered_parts": sorted(ans), "extra_parts": sorted(ans - req),
                         "instructions": ins}
        if parts:
            rec["score"] = round(sum(parts) / len(parts), 4)


# ---------------------------------------------------------------------------
# one judgement + the run
# ---------------------------------------------------------------------------
def _judge_one(llm, item: dict, canon: str, rubric: str, hint: Optional[dict],
               rounds: int) -> dict:
    """One judgement, retried up to `rounds` times on parse/no-score failure (B's ISSUE-6
    retry). Never raises — returns the last error record if all attempts fail."""
    from langchain_core.messages import HumanMessage, SystemMessage
    prompt = assemble_prompt(canon, rubric, item, hint)
    last = None
    for _ in range(max(1, rounds)):
        t0 = time.monotonic()
        try:
            resp = llm.invoke([SystemMessage(content=_SYSTEM), HumanMessage(content=prompt)])
            text = _content_to_text(resp.content)
            rec = coerce(_extract_json(text), canon, item["id"], hint, item)
            usage = getattr(resp, "usage_metadata", None) or {}
            rec["in_tokens"] = int(usage.get("input_tokens", 0))
            rec["out_tokens"] = int(usage.get("output_tokens", 0))
            rec["seconds"] = round(time.monotonic() - t0, 2)
            if rec["score"] is not None or _is_na(rec):
                heartbeat(f"{item['id']}/{canon} judged", cell=True)
                return rec
            last = rec
        except Exception as e:                    # transient / parse failure — retry
            last = {"id": item["id"], "metric": canon, "score": None,
                    "na_reason": f"error: {e}", "justification": f"error: {e}",
                    "detail": {}, "in_tokens": 0, "out_tokens": 0,
                    "seconds": round(time.monotonic() - t0, 2)}
    heartbeat(f"{item['id']}/{canon} NA", cell=True)
    return last


def prompt_sha(canon: str, rubric: str, item: dict, hint: Optional[dict]) -> str:
    return hashlib.sha256(assemble_prompt(canon, rubric, item, hint).encode("utf-8")).hexdigest()[:16]


def _is_na(rec: dict) -> bool:
    return str(rec.get("na_reason") or "").startswith("not_applicable")


def load_rubrics(cfg) -> dict:
    out = parse_judge_prompts(cfg.judge_prompts_md.read_text(encoding="utf-8"))
    meity = getattr(cfg, "judge_prompts_meity_md", None)
    if meity is not None and meity.exists():
        out.update(parse_judge_prompts(meity.read_text(encoding="utf-8"), required=MEITY_JUDGES))
    return out


def run_judge(cfg, samples, cache, kb_names: Optional[set], metrics=None, progress=None,
              max_workers: Optional[int] = None):
    """Run the three judges over `samples` (ALL routes — judges see every row).
    Returns (records, n_computed). Cached cells are free."""
    metrics = metrics or DEFAULT_JUDGES
    if max_workers is None:
        max_workers = getattr(cfg, "judge_max_workers", 6)
    rubrics = load_rubrics(cfg)

    hints = {s.id: build_hint(s, kb_names) for s in samples}
    policy = getattr(cfg, "gap_policy", "flag")
    scope = getattr(cfg, "reply_comparison_scope", "part2")
    items = {s.id: {**s.judge_item(), "gap_policy": policy, "reply_comparison_scope": scope}
             for s in samples}

    results: dict = {}
    shas: dict = {}
    tasks = []
    for s in samples:
        for m in metrics:
            # Applicability first: it depends on settings (REPLY_COMPARISON_SCOPE), so a cached
            # "not applicable" from an earlier setting must not hide a row that now applies.
            ok, why = applicable(m, items[s.id])
            if not ok:   # structural NA: no judge call
                results[(s.id, m)] = cache.set(s.id, m, None, why, failure_class="not_applicable",
                                               justification=why, detail={})
                continue
            # Reused only if it was scored on this exact prompt (rubric, notes, schema, fields shown):
            # the cache key covers the data and the model, not the prompt. A failed call is asked again.
            shas[(s.id, m)] = prompt_sha(m, rubrics[m], items[s.id], hints[s.id])
            cached = cache.get(s.id, m)
            if (cached is not None and cached.get("prompt_sha") == shas[(s.id, m)]
                    and cached.get("failure_class") not in ("not_applicable", "judge_failure")):
                results[(s.id, m)] = cached
                continue
            tasks.append((s.id, m))

    if tasks:
        from .providers import get_llm
        llm = get_llm(cfg)
        lock = threading.Lock()
        done = 0
        with ThreadPoolExecutor(max_workers=max_workers) as ex:
            futs = {ex.submit(_judge_one, llm, items[sid], m, rubrics[m], hints[sid],
                              cfg.judge_retry_rounds): (sid, m) for sid, m in tasks}
            for fut in as_completed(futs):
                rec = fut.result()
                stored = cache.set(rec["id"], rec["metric"], rec["score"], rec.get("na_reason"),
                                   # the judge's own "not applicable" (e.g. no dated figure) is kept
                                   # apart from the structural one above, so it is not re-asked
                                   failure_class=(None if rec["score"] is not None else
                                                  "not_applicable_by_judge" if _is_na(rec) else "judge_failure"),
                                   justification=rec.get("justification", ""),
                                   detail=rec.get("detail", {}),
                                   in_tokens=rec.get("in_tokens", 0),
                                   out_tokens=rec.get("out_tokens", 0),
                                   seconds=rec.get("seconds"),
                                   judge_effort=getattr(cfg, "thinking_effort", None),
                                   prompt_sha=shas.get((rec["id"], rec["metric"])))
                results[(rec["id"], rec["metric"])] = stored
                with lock:
                    done += 1
                    if progress:
                        progress(done, len(tasks), stored)

    ordered = [results[(s.id, m)] for s in samples for m in metrics]
    return ordered, len(tasks)


def run_repeats(cfg, samples, kb_names: Optional[set], metrics=None, repeats: int = 3, log=None):
    """Uncached judge repeats for the smoke stability check."""
    metrics = metrics or DEFAULT_JUDGES
    rubrics = load_rubrics(cfg)
    from .providers import get_llm
    llm = get_llm(cfg)
    log = log or (lambda m: None)
    out: dict = {}
    policy = getattr(cfg, "gap_policy", "flag")
    scope = getattr(cfg, "reply_comparison_scope", "part2")
    items = {s.id: {**s.judge_item(), "gap_policy": policy, "reply_comparison_scope": scope}
             for s in samples}
    work = [(r, s, m) for r in range(1, repeats + 1) for s in samples for m in metrics
            if applicable(m, items[s.id])[0]]
    with ThreadPoolExecutor(max_workers=getattr(cfg, "judge_max_workers", 6)) as ex:
        futs = {ex.submit(_judge_one, llm, items[s.id], m, rubrics[m],
                          build_hint(s, kb_names), cfg.judge_retry_rounds): (r, s.id, m)
                for r, s, m in work}
        for fut in as_completed(futs):
            r, sid, m = futs[fut]
            rec = fut.result()
            sc = rec.get("score")
            log(f"  rep{r} {'ok ' if sc is not None else 'NA '} {sid:11} {m:22} "
                f"{'' if sc is None else f'{sc:.4f}'}")
            out.setdefault((sid, m), []).append((r, rec))
    return {k: [rec for _, rec in sorted(v)] for k, v in out.items()}
