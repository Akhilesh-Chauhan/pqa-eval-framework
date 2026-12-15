"""Custom MeitY judges, composite rules, deterministic checks, follow-up chains and stream capture
(20 Nov 2026). No API calls."""
import json
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest

from ragas_eval import aggregate as agg
from ragas_eval import checks as C
from ragas_eval import judge_runner as J
from tests.fixtures import make_sample

ROOT = Path(__file__).resolve().parent.parent
ARTIFACTS = ROOT / "data" / "artifacts"


# --- rubrics ------------------------------------------------------------------------------
def test_meity_rubrics_parse_and_v1_file_is_untouched():
    v1 = J.parse_judge_prompts((ARTIFACTS / "judge_prompts_v1.md").read_text(encoding="utf-8"))
    assert set(v1) == set(J.V1_JUDGES)
    meity = J.parse_judge_prompts((ARTIFACTS / "judge_prompts_meity_v1.md").read_text(encoding="utf-8"),
                                  required=J.MEITY_JUDGES)
    assert set(meity) == set(J.MEITY_JUDGES)
    assert "Ignore layout and formatting completely" in meity["answer_quality"]
    assert "REPORT ONLY" in meity["format_compliance"]
    # The frozen v1 rubrics stay byte-for-byte as committed, so earlier scores stay comparable.
    head = subprocess.run(["git", "show", "HEAD:data/artifacts/judge_prompts_v1.md"], cwd=ROOT,
                          capture_output=True, text=True)
    if head.returncode == 0:
        assert head.stdout == (ARTIFACTS / "judge_prompts_v1.md").read_text(encoding="utf-8")


def test_default_judges_replace_response_quality_and_keep_format_out_of_composite():
    assert "response_quality" not in J.DEFAULT_JUDGES
    assert set(J.MEITY_JUDGES) <= set(J.DEFAULT_JUDGES)
    assert "format_compliance" in J.REPORT_ONLY_JUDGES
    assert {"format_compliance", "response_quality"} <= agg.composite_excluded()


# --- applicability ------------------------------------------------------------------------
def test_gap_handling_applies_only_with_unsupported_aspects():
    assert not J.applicable("gap_handling", make_sample().judge_item())[0]
    assert J.applicable("gap_handling", make_sample(aspects=["state-wise data"]).judge_item())[0]


@pytest.mark.parametrize("q,applies", [
    ("the details of scheme X?", False),
    ("(a) whether the Government has a scheme; (b) the details thereof; (c) the funds", True),
    ("parts e and f in 200 words", True),
    ("part b and c only", True),
    ("What is the budget of IndiaAI?", False),
])
def test_instruction_following_applicability(q, applies):
    assert J.applicable("instruction_following", {"user_input": q})[0] is applies


# --- scoring rules ------------------------------------------------------------------------
def test_answer_quality_and_format_are_means_of_their_dimensions():
    r = J.coerce({"dimensions": {"behaviour": 1, "accuracy": 0.4, "relevance": 0.7}, "score": 0.99},
                 "answer_quality", "X", None, {})
    assert r["score"] == 0.7
    f = J.coerce({"dimensions": {"register": 1, "structure": 0, "official_format": 0.5}}, "format_compliance", "X", None, {})
    assert f["score"] == 0.5


def test_temporal_verdicts_and_not_applicable():
    r = J.coerce({"applicable": True, "per_figure": [{"verdict": "CURRENT"}, {"verdict": "UNDATED"},
                                                    {"verdict": "STALE_AS_CURRENT"}, {"verdict": "CURRENT"}]},
                 "temporal_accuracy", "X", None, {})
    assert r["score"] == 0.625
    na = J.coerce({"applicable": False, "per_figure": []}, "temporal_accuracy", "X", None, {})
    assert na["score"] is None and na["na_reason"].startswith("not_applicable")


def test_gap_handling_policy_and_fabrication():
    per = [{"verdict": "FLAGGED"}, {"verdict": "SILENT"}, {"verdict": "FILLED"}]
    three = ["x", "y", "z"]
    flag = J.coerce({"per_aspect": per}, "gap_handling", "X", None, {"gap_policy": "flag", "unsupported_aspects": three})
    ok = J.coerce({"per_aspect": per}, "gap_handling", "X", None, {"gap_policy": "silent_ok", "unsupported_aspects": three})
    # Answered from another reply the chatbot retrieved: sourced, so not a fabrication.
    assert J.gap_score([{"verdict": "SOURCED"}], "flag") == 1.0
    # A judge that skips an aspect cannot shrink the denominator: no score, asked again.
    short = J.coerce({"per_aspect": per[:1]}, "gap_handling", "X", None, {"gap_policy": "flag", "unsupported_aspects": three})
    assert short["score"] is None
    assert flag["score"] == pytest.approx(1 / 3, abs=1e-4)
    assert ok["score"] == pytest.approx(2 / 3, abs=1e-4)
    assert flag["detail"]["filled"] == 1          # fabrication is 0 under every policy
    assert J.gap_score([{"verdict": "FILLED"}], "silent_ok") == 0.0


def test_instruction_following_coverage_extra_parts_and_word_limit():
    item = {"user_input": "parts e and f in 20 words", "response": "(e) " + "word " * 30}
    r = J.coerce({"applicable": True, "requested_parts": ["e", "f"], "answered_parts": ["e", "f", "a"],
                  "instructions": []}, "instruction_following", "X", None, item)
    # coverage 1, nothing-extra 2/3, word limit 0 (31 words > 20)
    assert r["score"] == pytest.approx((1 + 2 / 3 + 0) / 3, abs=1e-4)
    assert r["detail"]["extra_parts"] == ["a"]
    assert r["detail"]["word_count"] == {"limit": 20, "words": 30}


def test_word_count_ignores_part_labels():
    assert J.word_count("(a) to (c): one two three") == 4   # "to" is a word; labels are not
    assert J.word_limit("give parts (b) and (c) within 150 words") == 150
    assert J.word_limit("the 200 words of the scheme") is None


# --- fields shown to the judges -----------------------------------------------------------
def test_format_judge_never_sees_the_reference_and_quality_judge_sees_part2_note():
    s = replace(make_sample(), part="2-not-ingested")
    fmt = dict(J.fields_for("format_compliance", s.judge_item(), None))
    assert "reference" not in fmt
    aq = dict(J.fields_for("answer_quality", s.judge_item(), None))
    assert "reference" in aq and "knowledge_base_note" in aq


def test_meity_judges_see_the_whole_chat_oldest_first():
    first, second, third = make_sample("GD-1"), make_sample("GD-2"), make_sample("GD-3")
    chain = [{"id": "GD-1", "user_input": "full question", "response": "r1"},
             {"id": "GD-2", "user_input": "part b and c only", "response": "r2"}]
    item = replace(third, follow_up_of="GD-2", prior_turn=chain[-1], conversation=chain).judge_item()
    shown = J.fields_for("instruction_following", item, None)
    assert shown[0][1] == [{"user_input": "full question", "response": "r1"},
                           {"user_input": "part b and c only", "response": "r2"}]


# --- composite and gap policy in aggregation ---------------------------------------------
class _Cache:
    def __init__(self, cells): self.cells = cells
    def get(self, sid, m): return self.cells.get((sid, m))


def test_composite_skips_report_only_and_not_applicable_cells(monkeypatch):
    monkeypatch.setattr(agg, "composite_excluded", lambda *a: {"format_compliance", "response_quality"})
    s = make_sample("GD-1")
    cells = {("GD-1", "completeness"): {"score": 0.8}, ("GD-1", "answer_quality"): {"score": 0.6},
             ("GD-1", "format_compliance"): {"score": 0.0},
             ("GD-1", "gap_handling"): {"score": None, "na_reason": "not_applicable: no unsupported_aspects"}}
    rec = agg.build_per_sample([s], _Cache(cells), ["completeness", "answer_quality", "format_compliance", "gap_handling"])[0]
    assert rec["composite"] == 0.7 and rec["composite_full"] == 0.7
    assert rec["n_components_total"] == 2 and not rec["composite_partial"]


def test_gap_policy_change_rescores_from_stored_verdicts(monkeypatch):
    s = make_sample("GD-1", aspects=["x"])
    cell = {"score": 0.0, "detail": {"score_if_flag_required": 0.0, "score_if_silent_ok": 1.0, "policy": "flag"}}
    monkeypatch.setattr(agg, "_gap_policy", lambda: "silent_ok")
    rec = agg.build_per_sample([s], _Cache({("GD-1", "gap_handling"): cell}), ["gap_handling"])[0]
    assert rec["metrics"]["gap_handling"]["score"] == 1.0


def test_part2_composite_counts_only_what_a_held_out_row_can_meet():
    cells = {("P2", m): {"score": v} for m, v in
             {"faithfulness": 0.9, "answer_quality": 0.7, "completeness": 0.1, "answer_correctness": 0.2,
              "context_recall": 0.0, "sources_validation": 0.5, "answer_relevancy": 0.8}.items()}
    names = [m for _, m in cells]
    held = replace(make_sample("P2"), part="2-not-ingested")
    rec = agg.build_per_sample([held], _Cache(cells), names)[0]
    assert rec["composite"] == 0.8 and rec["n_components_total"] == 2      # faithfulness + answer quality
    assert rec["metrics"]["completeness"]["score"] == 0.1                     # still reported
    same = {("P1", m): c for (_, m), c in cells.items()}
    assert agg.build_per_sample([replace(make_sample("P1"), part="1-ingested")], _Cache(same), names)[0]["n_components_total"] == 7


def test_refusal_leaves_faithfulness_out_but_a_long_answer_is_not_a_refusal():
    assert agg.is_refusal("I could not find an answer to that question.")
    assert not agg.is_refusal("State-wise data is not available. " + "The scheme covers many districts. " * 30)
    s = replace(make_sample("P2", response="I could not find an answer to that question."), part="2-not-ingested")
    cells = {("P2", "faithfulness"): {"score": 0.0}, ("P2", "answer_quality"): {"score": 0.9}}
    rec = agg.build_per_sample([s], _Cache(cells), ["faithfulness", "answer_quality"])[0]
    assert rec["composite"] == 0.9


def test_not_applicable_is_counted_as_skipped_not_failed():
    recs = [{"id": "A", "metrics": {"gap_handling": {"score": None, "na_reason": "not_applicable: no unsupported_aspects",
                                                    "failure_class": "not_applicable"}}},
            {"id": "B", "metrics": {"gap_handling": {"score": None, "na_reason": "error: boom", "failure_class": "judge_failure"}}}]
    row = next(r for r in agg.aggregate(recs, []) if r["metric"] == "gap_handling")
    assert (row["na_skipped"], row["na_failed"]) == (1, 1)


def test_completeness_uses_the_rows_facts_not_the_judges_list():
    facts = [{"fact": "a", "weight": "core"}, {"fact": "b", "weight": "core"}]
    item = {"must_include_facts": facts}
    # The judge lists only the fact it found: no score (was 1.0).
    dropped = J.coerce({"per_fact": [{"weight": "core", "verdict": "PRESENT"}], "score": 1.0}, "completeness", "X", None, item)
    assert dropped["score"] is None and "1 verdicts for 2 facts" in dropped["na_reason"]
    # The judge relabels the absent core fact as supporting: the row's weight is used (0.5, not 0.8).
    relabel = J.coerce({"per_fact": [{"weight": "core", "verdict": "PRESENT"}, {"weight": "supporting", "verdict": "ABSENT"}]},
                       "completeness", "X", None, item)
    assert relabel["score"] == 0.5


def test_only_an_explicit_not_applicable_is_one():
    # The judge says so: not applicable.
    assert J._is_na(J.coerce({"applicable": False, "per_figure": []}, "temporal_accuracy", "X", None, {}))
    # A broken reply (the parser fell back to an inner fragment, or the list is missing) is a FAILURE
    # that gets asked again, never a quiet "not applicable".
    for raw in ({"figure": "2,575", "verdict": "STALE_AS_CURRENT"}, {"applicable": True, "per_figure": []}, {"score": 0.9}):
        t = J.coerce(raw, "temporal_accuracy", "X", None, {})
        assert t["score"] is None and not J._is_na(t)
    i = J.coerce({"score": 1.0, "justification": "fine"}, "instruction_following", "X", None,
                 {"user_input": "what is the scheme", "response": "It is X."})
    assert i["score"] is None and not J._is_na(i)


def test_judge_not_applicable_is_not_asked_again():
    class LLM:
        calls = 0
        def invoke(self, messages):
            LLM.calls += 1
            return type("R", (), {"content": '{"applicable": false, "per_figure": []}', "usage_metadata": {}})()
    item = {**make_sample("GD-1").judge_item(), "gap_policy": "flag"}
    rec = J._judge_one(LLM(), item, "temporal_accuracy", "rubric", None, rounds=3)
    assert LLM.calls == 1 and J._is_na(rec)


def test_cached_not_applicable_does_not_hide_a_row_when_the_scope_widens(monkeypatch, tmp_path):
    class Cache(_Cache):
        def set(self, sid, m, score, na_reason=None, **extra):
            self.cells[(sid, m)] = {"id": sid, "metric": m, "score": score, "na_reason": na_reason, **extra}
            return self.cells[(sid, m)]
    cfg = type("Cfg", (), {"judge_prompts_md": ARTIFACTS / "judge_prompts_v1.md",
                           "judge_prompts_meity_md": ARTIFACTS / "judge_prompts_meity_v1.md",
                           "gap_policy": "flag", "reply_comparison_scope": "part2", "judge_retry_rounds": 1})()
    s = replace(make_sample("GD-1"), part="1-ingested")
    cache = Cache({})
    asked = []
    monkeypatch.setattr("ragas_eval.providers.get_llm", lambda cfg: None)
    monkeypatch.setattr(J, "_judge_one", lambda llm, item, m, rubric, hint, rounds:
                        asked.append(m) or {"id": item["id"], "metric": m, "score": 0.5})
    J.run_judge(cfg, [s], cache, None, metrics=["reply_comparison"])
    assert asked == [] and cache.get("GD-1", "reply_comparison")["failure_class"] == "not_applicable"
    cfg.reply_comparison_scope = "all"
    J.run_judge(cfg, [s], cache, None, metrics=["reply_comparison"])
    assert asked == ["reply_comparison"] and cache.get("GD-1", "reply_comparison")["score"] == 0.5


# --- deterministic checks -----------------------------------------------------------------
def test_checks_word_limit_gap_notes_withheld_and_stream():
    rec = {"id": "GD-1", "question": "parts e and f in 10 words", "provenance": "part2-not-ingested",
           "response": "Eleven words here make this answer longer than the ten allowed today. "
                       "Not covered by the available sources.",
           "cited_sources": ["rs_271_unstarred_715.md"]}
    c = C.row_checks(rec, {"stream_matches_final": False}, ("rs_271_",))
    assert c["word_limit"]["ok"] is False
    assert c["gap_notes"] == ["not covered by the available sources"]
    assert c["withheld_cited"] is True and c["stream_final"] is False
    clean = C.row_checks({**rec, "provenance": "part1-ingested"}, None, ("rs_271_",))
    assert clean["withheld_cited"] is False and clean["stream_final"] is None


# --- capture: streamed text vs final answer -----------------------------------------------
def test_stream_tokens_are_joined_and_compared(monkeypatch):
    from capture import client as client_mod
    from capture.client import ChatbotClientConfig, call_chatbot, stream_matches_final
    endpoint = {"endpoint_path": "/chat/stream", "request": {"query_field": "query"},
                "response": {"terminal_event": "complete", "answer_field": "answer", "sources_field": "sources"},
                "source_object_fields": {"identifier_field": "filename", "full_text_field": None}}
    tok = lambda t: f"event: token\ndata: {json.dumps({'token': t})}\n\n"
    body = tok("The ") + tok("answer.") + f"event: complete\ndata: {json.dumps({'answer': 'The answer.', 'sources': []})}\n\n"
    monkeypatch.setattr(client_mod, "_http_post", lambda req, timeout: body)
    cfg = ChatbotClientConfig(base_url="https://example.invalid/x", endpoint_path="/chat/stream",
                              timeout_seconds=5.0, max_retries=1, retry_backoff_seconds=0.0)
    r = call_chatbot(cfg, "q", endpoint)
    assert r.stream_text == "The answer."
    assert stream_matches_final(r.stream_text, r.answer) is True
    assert stream_matches_final("The answer. Extra", r.answer) is False
    assert stream_matches_final(None, r.answer) is None


# --- Parliament reply vs chatbot ---------------------------------------------------------
from ragas_eval import reply_compare as RC
from ragas_eval.dataset import source_meta

RAW_SRC = [{"filename": "lok_sabha/18/Session_VI/AU1643.md", "assembly": "lok_sabha", "session_date": "2025-12-10",
            "question_number": "1643", "question_type": "Unstarred", "full_text": "DigiLocker has 2,100 services as on 2025."}]


def test_reply_comparison_scope_and_applicability():
    p2 = {**replace(make_sample(), part="2-not-ingested").judge_item(), "reply_comparison_scope": "part2"}
    p1 = {**replace(make_sample(), part="1-ingested").judge_item(), "reply_comparison_scope": "part2"}
    assert J.applicable("reply_comparison", p2)[0]
    assert not J.applicable("reply_comparison", p1)[0]
    assert J.applicable("reply_comparison", {**p1, "reply_comparison_scope": "all"})[0]
    abstain = {**p2, "must_include_facts": [], "reference": ""}
    assert not J.applicable("reply_comparison", abstain)[0]
    assert "reply_comparison" in J.DEFAULT_JUDGES and "reply_comparison" in agg.composite_excluded()


def test_reply_comparison_counts_and_coverage():
    raw = {"official_points": [{"point": "2,575 services", "verdict": "GIVEN_DIFFERENT", "chatbot_says": "2,100 services",
                                "chatbot_source": "AU1643 (2025-12-10)"},
                               {"point": "880 central", "verdict": "MISSING"}, {"point": "July 2015", "verdict": "GIVEN"}],
           "chatbot_extra": [{"claim": "UMANG app", "verdict": "OLDER_REPLY", "source": "AU1643"},
                             {"claim": "5 lakh users", "verdict": "UNSUPPORTED"}], "summary": "s"}
    r = J.coerce(raw, "reply_comparison", "X", None, {})
    assert r["score"] == pytest.approx(1 / 3, abs=1e-4)
    assert r["detail"]["counts"] == {"GIVEN": 1, "GIVEN_DIFFERENT": 1, "MISSING": 1}
    assert r["detail"]["extra_counts"] == {"OLDER_REPLY": 1, "OTHER_SOURCE": 0, "UNSUPPORTED": 1}


def test_reply_comparison_judge_sees_sources_with_their_dates():
    s = replace(make_sample(), part="2-not-ingested", sources=source_meta(RAW_SRC))
    shown = dict(J.fields_for("reply_comparison", s.judge_item(), None))
    src = next(v for k, v in shown.items() if k.startswith("chatbot_sources"))
    assert src[0]["document"].endswith("AU1643.md") and src[0]["session_date"] == "2025-12-10"
    assert any("NOT in the chatbot's knowledge base" in k for k in shown)
    assert source_meta("not a list") == []


def test_figure_diff_traces_chatbot_figures_to_their_source():
    raw = {"reference": "As on 31st July 2026, about 2,575 services (Central: 880) are on DigiLocker.",
           "reference_contexts": [], "response": "DigiLocker offers 2,100 services and 99 apps.",
           "cited_sources_raw": RAW_SRC}
    fd = RC.figure_diff(raw)
    assert "2575" in fd["missing"] and "880" in fd["missing"]
    assert {"figure": "2100", "source": "lok_sabha/18/Session_VI/AU1643.md (2025-12-10)"} in fd["extra"]
    assert {"figure": "99", "source": None} in fd["extra"]


def test_comparison_section_and_csv(tmp_path):
    raw = {"id": "GD-2", "reference": "2,575 services", "reference_contexts": [], "response": "2,100 services",
           "cited_sources_raw": RAW_SRC}
    judged = {"id": "GD-2", "question": "How many services?", "provenance": "part2-not-ingested",
              "metrics": {"reply_comparison": {"detail": {"official_points": [{"point": "2,575 services", "verdict": "GIVEN_DIFFERENT",
                                                                               "chatbot_says": "2,100", "chatbot_source": "AU1643"}],
                                                          "chatbot_extra": [], "summary": "Parliament: 2,575; chatbot: 2,100.",
                                                          "counts": {"GIVEN": 0, "GIVEN_DIFFERENT": 1, "MISSING": 0},
                                                          "extra_counts": {"OLDER_REPLY": 0, "OTHER_SOURCE": 0, "UNSUPPORTED": 0}}}}}
    unjudged = {"id": "GD-3", "question": "q", "provenance": "part2-not-ingested", "response": "x", "reference": "12 items", "metrics": {}}
    ingested = {"id": "GD-1", "question": "q", "provenance": "part1-ingested", "metrics": {}}
    md = "\n".join(RC.comparison_block([judged, unjudged, ingested], {"GD-2": raw}))
    assert "### GD-2" in md and "≠ 2,575 services" in md and "Parliament: 2,575; chatbot: 2,100." in md
    assert "### GD-3" in md and "judge not run" in md and "### GD-1" not in md
    csv_path = RC.write_comparison_csv(tmp_path / "c.csv", [judged, unjudged, ingested], {"GD-2": raw})
    text = csv_path.read_text(encoding="utf-8-sig")
    assert "official point,2,575 services,GIVEN_DIFFERENT" in text.replace('"', "")
    assert "chatbot figure,2100,TRACED" in text


# --- captures with no usable answer are listed, never scored ---------------------------------
def test_failed_and_contextless_captures_are_left_out_of_scoring_and_reported(tmp_path, capsys):
    from tools.build_unified_eval import build
    rows = [{"id": "A", "response": "An answer.", "capture_status": "captured", "capture_error": None, "capture_seconds": 12.3},
            {"id": "B", "response": "", "capture_status": "failed", "capture_error": "HTTP 500"},
            {"id": "C-F2", "response": "An answer.", "capture_status": "captured_no_continuity", "capture_error": None}]
    src = tmp_path / "cap.json"
    src.write_text(json.dumps({"name": "x", "n_rows": 3, "rows": rows}), encoding="utf-8")
    u = build(src, tmp_path / "out.json")
    assert [r["id"] for r in u["rows"]] == ["A"] and u["n_rows"] == 1
    assert [x["id"] for x in u["not_scored"]] == ["B", "C-F2"]
    block = "\n".join(C.checks_block([{"id": "A", "question": "q", "response": "An answer."}], C.raw_rows(u)))
    assert "2 of 3 questions" in block and "B (HTTP 500)" in block and "median 12" in block


# --- second review, 21 Nov 2026 ---------------------------------------------------------------
class _RWCache(_Cache):
    def set(self, sid, m, score, na_reason=None, **extra):
        self.cells[(sid, m)] = {"id": sid, "metric": m, "score": score, "na_reason": na_reason, **extra}
        return self.cells[(sid, m)]


def _judge_cfg():
    return type("Cfg", (), {"judge_prompts_md": ARTIFACTS / "judge_prompts_v1.md",
                            "judge_prompts_meity_md": ARTIFACTS / "judge_prompts_meity_v1.md",
                            "gap_policy": "flag", "reply_comparison_scope": "part2", "judge_retry_rounds": 1})()


def test_a_score_is_reused_only_for_the_same_prompt_and_a_failure_is_asked_again(monkeypatch):
    monkeypatch.setattr("ragas_eval.providers.get_llm", lambda cfg: None)
    calls, answer = [], {"score": 0.5}
    monkeypatch.setattr(J, "_judge_one", lambda llm, item, m, rubric, hint, rounds:
                        calls.append(rubric) or {"id": item["id"], "metric": m, **answer})
    cfg, s, cache = _judge_cfg(), make_sample("GD-1"), _RWCache({})
    J.run_judge(cfg, [s], cache, None, metrics=["answer_quality"])
    J.run_judge(cfg, [s], cache, None, metrics=["answer_quality"])
    assert len(calls) == 1                                    # same prompt: the cached score is free
    real = J.load_rubrics
    monkeypatch.setattr(J, "load_rubrics", lambda cfg: {**real(cfg), "answer_quality": "an edited rubric"})
    J.run_judge(cfg, [s], cache, None, metrics=["answer_quality"])
    assert calls[-1] == "an edited rubric" and len(calls) == 2  # rubric changed: scored again, not reused
    answer.update(score=None, na_reason="error: throttled")
    monkeypatch.setattr(J, "load_rubrics", real)
    J.run_judge(cfg, [s], cache, None, metrics=["answer_quality"])
    assert cache.get("GD-1", "answer_quality")["failure_class"] == "judge_failure"
    answer.update(score=0.9, na_reason=None)
    J.run_judge(cfg, [s], cache, None, metrics=["answer_quality"])
    assert cache.get("GD-1", "answer_quality")["score"] == 0.9   # the failed cell was retried on the next run


def test_kb_check_decides_fabrication_both_ways():
    raw = {"recall": 1, "precision": 1, "fabrication": True}
    assert J.coerce(raw, "sources_validation", "X", {"fabricated_not_in_kb": []})["score"] == 1.0
    assert J.coerce({**raw, "fabrication": False}, "sources_validation", "X", {"fabricated_not_in_kb": ["x.md"]})["score"] == 0.0
    assert J.coerce(raw, "sources_validation", "X", {"fabricated_not_in_kb": None})["score"] == 0.0   # no KB: the judge's call


def test_comparison_judge_sees_the_whole_source():
    item = {**make_sample("GD-1").judge_item(), "sources": [{"document": "a.md", "text": "x" * 9000 + " 2,575 services"}]}
    assert "2,575 services" in J.assemble_prompt("reply_comparison", "rubric", item, None)


def test_held_out_rows_get_their_own_segment_rows():
    recs = [{"id": "A", "provenance": "part1-ingested", "house": "rs", "metrics": {"completeness": {"score": 0.7}}, "composite": 0.7},
            {"id": "B", "provenance": agg.PART2, "house": "rs", "metrics": {"completeness": {"score": 0.1}}, "composite": 0.9}]
    by = {r["segment_value"]: r["mean"] for r in agg.aggregate(recs, ["house"]) if r["segment_type"] == "house"}
    assert by == {"rs": 0.7, "rs · held out": 0.1}
    assert set(agg.composite_summary(recs, ["house"])["by_segment"]["house"]) == {"rs", "rs · held out"}


def test_stability_flags_a_cell_that_flips_between_scored_and_na():
    import cli
    cfg = type("Cfg", (), {"stability_tolerance": 0.05})()
    out = cli._stability_rows({("A", "m"): [{"score": 0.8}, {"score": None, "na_reason": "x"}, {"score": None, "na_reason": "x"}],
                               ("B", "m"): [{"score": 0.8}, {"score": 0.8}, {"score": 0.8}]}, cfg, 3)
    assert out["n_exceeding"] == 1 and [r["id"] for r in out["rows"] if r["exceeds"]] == ["A"]


def test_capture_resume_retries_contextless_follow_ups_and_keeps_new_fields():
    from capture.dataset_io import CAPTURE_FIELDS, row_already_captured
    assert not row_already_captured({"response": "x", "capture_error": None, "capture_status": "captured_no_continuity"})
    assert row_already_captured({"response": "x", "capture_error": None, "capture_status": "captured"})
    assert {"stream_matches_final", "capture_seconds"} <= set(CAPTURE_FIELDS)


def test_runs_under_different_rules_or_questions_are_not_comparable(tmp_path):
    from ragas_eval import compare as CMP
    base = {"gap_policy": "flag", "sample_ids": ["A", "B"], "rubrics_sha256": {"r.md": "1"}}
    for name, snap in (("a", base), ("b", {**base, "gap_policy": "silent_ok"}), ("c", {**base, "sample_ids": ["A"]})):
        d = tmp_path / name; d.mkdir()
        (d / "summary.json").write_text(json.dumps({"run_id": name}))
        (d / "config_snapshot.json").write_text(json.dumps(snap))
    assert CMP.compare_runs(tmp_path / "a", tmp_path / "a")["comparable"]
    assert not CMP.compare_runs(tmp_path / "a", tmp_path / "b")["comparable"]     # gap policy
    assert not CMP.compare_runs(tmp_path / "a", tmp_path / "c")["comparable"]     # a question was not scored


# --- trial of 21 Nov 2026: two judge rules ------------------------------------------------
def _meity_rubrics():
    return J.parse_judge_prompts((ARTIFACTS / "judge_prompts_meity_v1.md").read_text(encoding="utf-8"),
                                 required=J.MEITY_JUDGES)


def test_answer_quality_does_not_count_a_newer_sourced_figure_as_wrong():
    # The judge can only tell "newer" from "wrong" if it sees the replies the chatbot used and the
    # date of the official one (LS17 Q2885: 6.39 crore from a 2026 reply against 2.85 crore in 2020).
    shown = [name for name, _ in J.fields_for("answer_quality", make_sample().judge_item(), None)]
    assert any(n.startswith("retrieved_contexts") for n in shown)
    assert any(n.startswith("expected_sources") for n in shown)
    assert "newer_figures" in _meity_rubrics()["answer_quality"]
    assert "newer_figures" in J._SCHEMAS["answer_quality"]
    newer = [{"figure": "6.39 crore trained", "source": "LS Q1688, 05.08.2026"}]
    r = J.coerce({"dimensions": {"behaviour": 1, "accuracy": 0.9, "relevance": 0.8}, "newer_figures": newer},
                 "answer_quality", "X", None, {})
    assert r["detail"]["newer_figures"] == newer and r["score"] == 0.9   # reported, never part of the score


def test_gap_judge_needs_the_specific_thing_asked_for_sourced():
    # RS 271 Q1493: national-level material was accepted as SOURCED for State-specific asks.
    rubric = " ".join(_meity_rubrics()["gap_handling"].split())
    sourced = rubric[rubric.index("- SOURCED:"):rubric.index("- FILLED:")]
    silent = rubric[rubric.index("- SILENT:"):rubric.index("- SOURCED:")]
    assert "the specific thing" in sourced
    assert "general" in silent and "in place of" in silent


def test_new_run_numbering_counts_runs_filed_in_round_folders(tmp_path):
    import cli
    (tmp_path / "run3_2026-11-27" / "run_v6").mkdir(parents=True)
    (tmp_path / "run_v2").mkdir()
    d = cli._run_dir(type("Cfg", (), {"runs_dir": tmp_path})(), name="x")
    assert d == tmp_path / "run_v7" / "x"
