"""tools/build_combined_report.py: one page in two parts (ingested, not ingested), pooled over the runs."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_combined_report as B  # noqa: E402

DEV_TABLE = ("### Developer changes (note)\n\n| developer change | rows | deterministic checks | judges | rows to look at |\n"
             "|---|---|---|---|---|\n| 2. Part-wise follow-ups | 14 | part labels as expected 12/14; word limit obeyed 4/7 | x | y |\n\n")
CSV = ("id,provenance,kind,item,verdict,chatbot says,chatbot source\n"
       "{q},part2-not-ingested,official figure,2575,MISSING: in a document the chatbot retrieved,,\n"
       "{q},part2-not-ingested,official figure,5437,MISSING: not in the knowledge base,,\n"
       "{q},part2-not-ingested,official point,a point,GIVEN_DIFFERENT,older,doc\n")


def _row(qid, part, composite, gap=None, silent_ok=None, response="The figure is 12 crore."):
    metrics = {"answer_quality": {"score": composite, "justification": "why <b>"}, "faithfulness": {"score": 1.0}}
    if gap is not None:
        metrics["gap_handling"] = {"score": gap, "detail": {"score_if_silent_ok": silent_ok,
                                                            "per_aspect": [{"verdict": "SILENT"}, {"verdict": "FLAGGED"}]}}
    return {"id": qid, "provenance": part, "composite": composite, "n_components": 2, "metrics": metrics,
            "question": f"question of {qid}?", "response": response, "cited_sources": []}


def _run(d: Path, run_id: str, rows: list, extra: str = "", summary_p1=None):
    d.mkdir()
    q2 = next(r["id"] for r in rows if r["provenance"] == "part2-not-ingested")
    (d / "report.md").write_text("# Title\n\n## 1. Routing\n\ntext\n\n" + extra + "## 9c. Compared\n\nintro\n\n"
                                 f"### {q2}\n\n**In short:** older <i>figure</i> given.\n\n## 10. Cost\n\ntext\n", encoding="utf-8")
    (d / "per_sample.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    by = {p: [r["composite"] for r in rows if r["provenance"] == p] for p in ("part1-ingested", "part2-not-ingested")}
    comp = {p: {"composite_mean": sum(v) / len(v), "n_total": len(v)} for p, v in by.items() if v}
    if summary_p1 is not None:
        comp["part1-ingested"]["composite_mean"] = summary_p1
    metrics = ["answer_quality", "faithfulness", "gap_handling"]
    metrics += sorted({m for r in rows for m in r["metrics"]} - set(metrics))   # a run lists every metric it scored
    (d / "summary.json").write_text(json.dumps({"run_id": run_id, "metrics": metrics,
                                                "composite": {"by_segment": {"provenance": comp}}}), encoding="utf-8")
    (d / "reply_comparison.csv").write_text(CSV.format(q=q2), encoding="utf-8-sig")
    (d / "config_snapshot.json").write_text(json.dumps({"judge_model_id": "judge-x"}), encoding="utf-8")
    (d / "cost.json").write_text(json.dumps({"actual": {"ragas": {"llm_calls": 3}, "judge": {"llm_calls": 2},
                                                        "total_usd": 1.25}}), encoding="utf-8")


def _two_runs(tmp_path):
    _run(tmp_path / "a", "run_a", [_row("A1", "part1-ingested", 0.5, gap=0.0, silent_ok=1.0),
                                   _row("A2", "part2-not-ingested", 0.9, response="I could not find an answer to that question.")])
    _run(tmp_path / "b", "run_b", [_row("B1", "part1-ingested", 0.7), _row("B2", "part2-not-ingested", 0.3)], extra=DEV_TABLE)
    out = tmp_path / "combined.html"
    assert B.main([f"Main set={tmp_path / 'a'}", f"Developer changes={tmp_path / 'b'}", "--out", str(out)]) == 0
    return out.read_text(encoding="utf-8")


def test_the_page_is_two_parts_pooled_over_the_runs(tmp_path):
    page = _two_runs(tmp_path)
    assert 'id="p1"' in page and 'id="p2"' in page and 'href="#run0"' not in page   # parts, not runs
    assert "Part 1: Ingested documents" in page and "Part 2: Not ingested documents" in page
    # ingested: (0.5 + 0.7) / 2, and 0.85 if the silent gap of A1 counted as fine (its two-component mean goes to 1.0)
    assert "0.60 → 0.85" in page
    assert "judge-x" in page and "Scoring runs" not in page and "$" not in page   # the judge is named; no cost table
    assert "why &lt;b&gt;" in page and "older &lt;i&gt;figure" in page   # judge text and report text are escaped
    assert "1 of 2" in page                                      # one of the two not-ingested answers is a refusal


def test_charts_are_drawn_from_the_same_numbers(tmp_path):
    page = _two_runs(tmp_path)
    # overview: overall, metrics, 2 distributions, 1 gap panel (only the ingested part has gap points), missed
    # figures; not-ingested tab: official points, missed figures
    assert page.count("<svg") == 1 + 1 + 2 + 1 + 1 + 2
    assert "4 of 7" in page and "12 of 14" in page               # the developer's layout checks, read from the report
    rows = [json.loads(l) for d in ("a", "b") for l in (tmp_path / d / "per_sample.jsonl").read_text().splitlines()]
    assert B.gap_counts(rows) == [("Said it was not available", 1), ("Answered it from another reply", 0),
                                  ("Passed over in silence", 1), ("Gave something no source supports", 0)]
    runs = [B.load_run(t, tmp_path / d) for t, d in (("a", "a"), ("b", "b"))]
    assert dict(B.missed_counts(runs))["In a document it retrieved, not used"] == 2      # one per run
    assert dict(B.point_counts(runs))["Given differently (often an older figure)"] == 2
    # faithfulness on a refusal is left out, as the pipeline's composite does
    assert len(B.scores([r for run in runs for r in run["rows"]], "faithfulness")) == 3
    assert B.dev_checks("no such table") == [] and B.comparisons("no such section") == {}
    assert B.bins([0.0, 0.05, 0.55, 1.0]) == [2, 0, 0, 0, 0, 1, 0, 0, 0, 1]   # 1.0 sits in the last band


def test_every_question_has_its_answer_ground_truth_verdicts_and_documents(tmp_path):
    a1 = {**_row("A1", "part1-ingested", 0.5), "reference": "The official figure is 12 crore.",
          "expected_sources": ["ls/Session_I/AU1.md"], "cited_sources": ["ls/Session_I/AU1_abc123.md", "ls/Session_I/AU9.md"]}
    a1["metrics"]["completeness"] = {"score": 0.5, "justification": "one fact missing",
                                     "detail": {"per_fact": [{"fact": "12 crore", "verdict": "PRESENT"}, {"fact": "by 2026", "verdict": "ABSENT"}]}}
    a1["metrics"]["temporal_accuracy"] = {"score": None, "na_reason": "not_applicable: no time-sensitive figure"}
    b1 = {**_row("B1", "part1-ingested", 0.7), "expected_sources": ["ls/Session_I/AU2.md"], "cited_sources": ["ls/Session_I/AU9.md"]}
    _run(tmp_path / "a", "run_a", [a1, _row("A2", "part2-not-ingested", 0.9)])
    _run(tmp_path / "b", "run_b", [b1, _row("B2", "part2-not-ingested", 0.3)])
    # the dataset the run scored adds what per_sample.jsonl leaves out: dates and topics of the retrieved documents
    captured = tmp_path / "captured.json"
    captured.write_text(json.dumps({"rows": [{"id": "A1", "expected_sources": [{"qno": 1, "house": "ls", "answer_date": "2020-03-11"}],
                                              "cited_sources_raw": [{"filename": "ls/Session_I/AU1_abc123.md", "topic": "TOPIC ONE",
                                                                     "session_date": "2020-03-11", "question_number": "1"}]}]}), encoding="utf-8")
    (tmp_path / "a" / "config_snapshot.json").write_text(json.dumps({"judge_model_id": "judge-x", "dataset_path": str(captured)}), encoding="utf-8")
    out = tmp_path / "combined.html"
    B.main([f"A={tmp_path / 'a'}", f"B={tmp_path / 'b'}", "--out", str(out)])
    page = out.read_text(encoding="utf-8")
    assert page.count('<details class="q" id="q-') == 4 and 'href="#questions"' in page
    entry = lambda q: page[page.index(f'id="q-{q}"'):].split("</details>")[0]
    assert "The figure is 12 crore." in entry("A1") and "The official figure is 12 crore." in entry("A1")   # answer, ground truth
    assert "one fact missing" in entry("A1") and "<b>absent</b>" in entry("A1")          # verdict and its item-by-item detail
    assert "Not applicable: no time-sensitive figure" in entry("A1")
    assert "The expected document was retrieved." in entry("A1") and "TOPIC ONE" in entry("A1")
    assert "answered 2020-03-11" in entry("A1")                                          # from the captured dataset
    assert "NOT among the retrieved documents" in entry("B1")                            # ids only: no dataset for run b
    assert "was not ingested, so it could not be retrieved" in entry("A2")
    assert 'href="#q-A1"' in page                                                        # the part tables link to the entry


def test_a_follow_up_of_a_follow_up_names_the_whole_chat(tmp_path):
    turns = [{"id": "C-T1", "user_input": "ALLOCATION FOR ISM 2.0 full question", "provenance": {}},
             {"id": "C-T2", "user_input": "only part (a)", "provenance": {"follow_up_of": "C-T1"}},
             {"id": "C-T3", "user_input": "give me parts c and d", "provenance": {"follow_up_of": "C-T2"}}]
    captured = {r["id"]: r for r in turns}
    assert B.chain("C-T3", captured) == [("C-T1", "ALLOCATION FOR ISM 2.0 full question"), ("C-T2", "only part (a)")]
    assert B.chain("C-T1", captured) == [] and B.chain("unknown", captured) == []
    captured["C-T1"]["provenance"]["follow_up_of"] = "C-T3"                 # a loop in the data must not hang the build
    assert len(B.chain("C-T3", captured)) == 2
    captured["C-T1"]["provenance"] = {}
    rows = [{**_row(r["id"], "part1-ingested", 0.5), "question": r["user_input"], "prior_question": "x"} for r in turns]
    _run(tmp_path / "a", "run_a", rows + [_row("A2", "part2-not-ingested", 0.9)])
    data = tmp_path / "captured.json"
    data.write_text(json.dumps({"rows": turns}), encoding="utf-8")
    (tmp_path / "a" / "config_snapshot.json").write_text(json.dumps({"judge_model_id": "j", "dataset_path": str(data)}), encoding="utf-8")
    out = tmp_path / "combined.html"
    B.main([f"A={tmp_path / 'a'}", "--out", str(out)])
    page = out.read_text(encoding="utf-8")
    t3 = page[page.index('id="q-C-T3"'):].split("</details>")[0]
    assert t3.index("ALLOCATION FOR ISM 2.0 full question</div>") < t3.index("only part (a)</div>") < t3.index("give me parts c and d</div>")
    assert 'href="#q-C-T1"' in t3 and 'href="#q-C-T2"' in t3 and "turn 3" in t3    # each earlier turn links to its own card
    assert "follow-up to: ALLOCATION FOR ISM 2.0" in t3 and "allocation for ism" in t3  # named in the list, found by search


def test_a_search_capture_becomes_its_own_tab(tmp_path):
    _run(tmp_path / "a", "run_a", [_row("A1", "part1-ingested", 0.5), _row("A2", "part2-not-ingested", 0.9)])
    want = {"document": "Rajya Sabha/AU1.pdf", "filename": "AU1.pdf", "house": "rs", "question_number": "1", "parl_type": "unstarred",
            "session_date": "2024-01-01"}
    held = {**want, "document": "Rajya Sabha 271/Q7.pdf", "question_number": "7", "session_date": "2026-07-24"}
    doc = lambda rank, number, day, score: {"rank": rank, "score": score, "filename": f"rajya_sabha/S/AU{number}.md", "house": "rajya_sabha",
                                            "question_number": str(number), "question_type": "Unstarred", "session_date": day, "topic": f"TOPIC {number}"}
    ok = lambda docs: {"status": "ok", "seconds": 2.0, "documents": docs}
    search = {"name": "t", "scoring": {"expected_within_top": {"subject": 3}}, "capture_meta": {"started": "2026-11-23T11:48:50"}, "cases": [
        {"id": "S1", "part": "1-ingested", "query_type": "subject", "query": "wi-fi <b>", "expected_within_top": 3, "match": "all",
         "expected_documents": [want], "must_not_return": [], "capture": ok([doc(1, 9, "2020-01-01", 0.9), doc(2, 1, "2024-01-01", 0.8)])},
        {"id": "S1-T2", "part": "1-ingested", "query_type": "follow_up", "query": "which ones", "follow_up_of": "S1", "expected_within_top": None,
         "match": "any", "expected_documents": [want], "must_not_return": [], "capture": ok([doc(1, 5, "2021-01-01", 0.0)])},
        {"id": "N1", "part": "2-not-ingested", "query_type": "subject", "query": "held", "expected_within_top": None, "expected_documents": [],
         "must_not_return": [held], "capture": ok([doc(1, 7, "2026-07-24", 0.7)])}]}
    captured = tmp_path / "search.json"
    captured.write_text(json.dumps(search), encoding="utf-8")
    out = tmp_path / "combined.html"
    B.main([f"A={tmp_path / 'a'}", "--search", str(captured), "--out", str(out)])
    page = out.read_text(encoding="utf-8")
    assert 'id="search"' in page and 'href="#search"' in page and "3 search queries" in page
    card = lambda q: page[page.index(f'id="s-{q}"'):].split("</details>")[0]
    assert "returned at rank 2" in card("S1") and "the expected document" in card("S1") and "passed" in card("S1")
    assert "wi-fi &lt;b&gt;" in card("S1")                                          # a query is text, never markup
    assert "Earlier search in the same chat" in card("S1-T2") and 'href="#s-S1"' in card("S1-T2") and "reported" in card("S1-T2")
    assert "withheld document" in card("N1") and "failed" in card("N1")             # the withheld reply came back
    assert "1 of 1" in page and "1 of 4" in page                                    # ingested passed; 1 of the 4 results at 0% match
    B.main([f"A={tmp_path / 'a'}", "--out", str(out)])
    assert 'id="search"' not in out.read_text(encoding="utf-8")                     # no capture, no tab


def _gap_row(verdicts, policy="flag"):
    flag = sum(v in ("FLAGGED", "SOURCED") for v in verdicts) / len(verdicts)
    row = _row("G1", "part2-not-ingested", round((0.8 + flag) / 2, 4))
    row["metrics"]["gap_handling"] = {"score": flag, "justification": "the judge says a figure was invented",
                                      "detail": {"policy": policy, "per_aspect": [{"aspect": f"point {i}", "verdict": v} for i, v in enumerate(verdicts, 1)]}}
    return row


def test_a_verdict_set_aside_after_a_check_becomes_not_applicable(tmp_path):
    row = _gap_row(["FILLED", "SILENT", "FLAGGED"])                       # 1 of 3 acceptable: 0.3333; overall (0.8 + 0.3333) / 2
    review = [{"id": "G1", "metric": "gap_handling", "aspect": 1, "judge_verdict": "FILLED", "reason": "Checked by hand: it is in a retrieved document."}]
    assert B.apply_reviews([row], review) == 1
    cell = row["metrics"]["gap_handling"]
    assert cell["score"] == 0.5 and cell["detail"]["filled"] == 0 and cell["detail"]["score_if_silent_ok"] == 1.0   # 1 of the 2 left
    assert row["composite"] == pytest.approx((0.8 + 0.5) / 2, abs=1e-3)   # the question's overall follows its gap score
    assert dict(B.gap_counts([row]))["Gave something no source supports"] == 0 and sum(v for _, v in B.gap_counts([row])) == 2
    shown = B.verdict_table(row, ["gap_handling"])
    assert "Checked by hand" in shown and "left out after a check by hand" in shown and "a figure was invented" not in shown
    # a review that no longer matches what the judge said is refused, not applied blindly
    with pytest.raises(SystemExit, match="the review expects FILLED"):
        B.apply_reviews([_gap_row(["SILENT", "SILENT"])], review)
    with pytest.raises(SystemExit, match="does not match the run"):
        B.apply_reviews([_gap_row(["FILLED"])], [{**review[0], "aspect": 5}])
    # the only point set aside: the metric no longer applies and leaves the overall score
    solo = _gap_row(["FILLED"])                                           # gap 0.0, overall (0.8 + 0.0) / 2
    B.apply_reviews([solo], review)
    assert solo["metrics"]["gap_handling"]["score"] is None and solo["composite"] == pytest.approx(0.8) and solo["n_components"] == 1


def test_a_run_whose_summary_disagrees_with_its_rows_is_refused(tmp_path):
    _run(tmp_path / "a", "run_a", [_row("A1", "part1-ingested", 0.5), _row("A2", "part2-not-ingested", 0.9)], summary_p1=0.8)
    with pytest.raises(SystemExit, match="recomputed"):
        B.load_run("a", tmp_path / "a")
