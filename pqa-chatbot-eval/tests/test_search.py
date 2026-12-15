"""Search mode: the capture (capture_search.py, capture.client.call_search) and the scorer (tools/score_search.py).
The portal is faked: capture.client._http_post is replaced, so no request leaves the machine."""
import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import capture_search as CS  # noqa: E402
import score_search as SS  # noqa: E402
from capture import client as client_mod  # noqa: E402


def _doc(number, day, house="rajya_sabha", kind="Unstarred", score=0.8):
    return {"id": str(number), "text": "full text " * 80, "score": score, "year": int(day[:4]), "question": "q", "answer": "a",
            "summary": "s", "metadata": {"filename": f"{house}/Session_260/AU{number}.md", "house": house, "question_number": str(number),
                                         "question_type": kind, "session_date": day, "topic": f"TOPIC {number}"}}


def _want(number, day, house="rs", kind="unstarred"):
    return {"filename": f"AU{number}.pdf", "house": house, "question_number": str(number), "parl_type": kind, "session_date": day}


@pytest.fixture
def portal(monkeypatch):
    """A fake portal: records every request, answers from `replies` (query -> documents)."""
    monkeypatch.setenv("PQA_CHATBOT_BASE_URL", "https://portal.test/slug/api/assistant")
    for k in ("PQA_CHATBOT_SESSION_FILE", "PQA_CHATBOT_COOKIE_HEADER", "PQA_CHATBOT_API_KEY", "PQA_CHATBOT_MIN_INTERVAL"):
        monkeypatch.setenv(k, "")     # never the real sign-in, never a pause
    state = {"sent": [], "replies": {}, "fail_after": None}

    def post(req, timeout):
        body = json.loads(req.data)
        if state["fail_after"] is not None and len(state["sent"]) >= state["fail_after"]:
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", {}, io.BytesIO(b"Too many assistant requests."))
        state["sent"].append({"url": req.full_url, **body})
        docs = state["replies"].get(body["query"], [])
        return json.dumps({"query": body["query"], "documents": docs, "total": len(docs), "embeddingModel": None})

    monkeypatch.setattr(client_mod, "_http_post", post)
    return state


def _cases(tmp_path, cases):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps({"name": "t", "cases": cases}), encoding="utf-8")
    return path


def test_search_is_a_json_call_and_a_follow_up_stays_in_the_same_chat(tmp_path, portal):
    portal["replies"] = {"wi-fi": [_doc(1847, "2023-08-04"), _doc(9, "2020-01-01")], "which universities": []}
    cases = _cases(tmp_path, [{"id": "A", "query": "wi-fi", "max_results": 10},
                              {"id": "A2", "query": "which universities", "follow_up_of": "A"},
                              {"id": "B", "query": "other"}])
    out = tmp_path / "out.json"
    assert CS.main(["--cases", str(cases), "--out", str(out)]) == 0
    a, a2, b = portal["sent"]
    assert a["url"] == "https://portal.test/slug/api/assistant/search" and a["max_results"] == 10
    assert set(a) == {"url", "query", "max_results", "session_id"}        # the body the portal sends, nothing else
    assert a2["session_id"] == a["session_id"] != b["session_id"]         # a follow-up reuses its chat, a new query does not
    got = {c["id"]: c["capture"] for c in json.loads(out.read_text())["cases"]}
    first = got["A"]["documents"][0]
    assert (first["rank"], first["filename"], first["question_number"], first["session_date"]) == (1, "rajya_sabha/Session_260/AU1847.md", "1847", "2023-08-04")
    assert "text" not in first and len(first["text_preview"]) <= CS.PREVIEW   # the full text is not kept
    assert got["A2"]["status"] == "ok" and got["A2"]["documents"] == []      # no result is a result, not a failure


def test_capture_resumes_and_stops_at_the_request_limit(tmp_path, portal):
    cases = _cases(tmp_path, [{"id": f"Q{i}", "query": f"q{i}"} for i in range(4)])
    out = tmp_path / "out.json"
    portal["fail_after"] = 2
    assert CS.main(["--cases", str(cases), "--out", str(out)]) == 4       # stopped, with what it had saved
    saved = json.loads(out.read_text())
    assert [bool(c.get("capture")) for c in saved["cases"]] == [True, True, False, False] and saved["capture_meta"]["stopped"] == "request limit"
    portal["fail_after"] = None
    assert CS.main(["--cases", str(cases), "--out", str(out)]) == 0
    assert [s["query"] for s in portal["sent"]] == ["q0", "q1", "q2", "q3"]   # the second run sent only what was missing


def test_dry_run_sends_nothing_and_a_bad_case_file_is_refused(tmp_path, portal):
    cases = _cases(tmp_path, [{"id": "A", "query": "x"}])
    assert CS.main(["--cases", str(cases), "--out", str(tmp_path / "o.json"), "--dry-run"]) == 0
    assert portal["sent"] == [] and not (tmp_path / "o.json").exists()
    bad = _cases(tmp_path, [{"id": "T2", "query": "x", "follow_up_of": "T1"}, {"id": "T1", "query": "y"}])
    assert CS.main(["--cases", str(bad), "--out", str(tmp_path / "o.json")]) == 2   # a follow-up before its first turn


def test_a_rejected_sign_in_stops_the_run_without_echoing_the_reply(tmp_path, portal, monkeypatch, caplog):
    def post(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b"secret-token-in-body"))
    monkeypatch.setattr(client_mod, "_http_post", post)
    assert CS.main(["--cases", str(_cases(tmp_path, [{"id": "A", "query": "x"}])), "--out", str(tmp_path / "o.json")]) == 3
    assert "secret-token-in-body" not in caplog.text


def test_a_document_matches_on_house_number_and_date_not_on_its_file_name():
    want = _want(1847, "2023-08-04")
    row = lambda d: CS.document_row(1, d)
    assert SS.same_document(row(_doc(1847, "2023-08-04")), want)
    assert not SS.same_document(row(_doc(1847, "2021-03-10")), want)                     # AU1847 of another session
    assert not SS.same_document(row(_doc(1847, "2023-08-04", house="lok_sabha")), want)  # the other House
    assert not SS.same_document(row(_doc(1847, "2023-08-04", kind="Starred")), want)     # starred and unstarred share numbers
    # seen live on 23 Nov: the portal writes a starred question's number as "*71"
    starred = {"rank": 1, "house": "lok_sabha", "question_number": "*71", "question_type": "Starred", "session_date": "2026-02-04"}
    assert SS.same_document(starred, _want(71, "2026-02-04", house="ls", kind="starred"))
    bare = {"rank": 1, "filename": "rajya_sabha/Session_260/AU1847_ab12Cd.md"}           # a result with no number or date
    assert SS.same_document(bare, want) and not SS.same_document({**bare, "filename": "lok_sabha/x/AU1847.md"}, want)


def _captured(case, docs):
    return {**case, "capture": {"status": "ok", "seconds": 1.0, "documents": [CS.document_row(i, d) for i, d in enumerate(docs, 1)]}}


def test_pass_rules_and_the_report_numbers():
    a = _doc(1, "2024-01-01"); b = _doc(2, "2024-01-02"); other = _doc(99, "2019-01-01")
    held = _want(700, "2026-07-24")
    cases = [
        _captured({"id": "S1", "part": "1-ingested", "query_type": "subject", "query": "s1", "expected_within_top": 3, "match": "all",
                   "expected_documents": [_want(1, "2024-01-01")]}, [other, a]),                       # at 2: pass
        _captured({"id": "S2", "part": "1-ingested", "query_type": "subject", "query": "s2", "expected_within_top": 3, "match": "all",
                   "expected_documents": [_want(2, "2024-01-02")]}, [other, other, other, b]),         # at 4: fail
        _captured({"id": "M1", "part": "1-ingested", "query_type": "multi_document", "query": "m", "expected_within_top": 10, "match": "all",
                   "expected_documents": [_want(1, "2024-01-01"), _want(2, "2024-01-02")]}, [a]),      # one of two: fail
        _captured({"id": "N1", "part": "2-not-ingested", "query_type": "subject", "query": "n1", "expected_within_top": None,
                   "expected_documents": [], "must_not_return": [held]}, [other]),                     # pass
        _captured({"id": "N2", "part": "2-not-ingested", "query_type": "subject", "query": "n2", "expected_within_top": None,
                   "expected_documents": [], "must_not_return": [held]}, [_doc(700, "2026-07-24")]),   # the withheld one: fail
        _captured({"id": "O1", "part": "out-of-scope", "query_type": "out_of_scope", "query": "railways", "expected_within_top": None,
                   "expected_documents": [], "must_not_return": []}, []),
        _captured({"id": "S1b", "part": "1-ingested", "query_type": "follow_up", "query": "and then", "follow_up_of": "S1",
                   "expected_within_top": None, "match": "any", "expected_documents": [_want(1, "2024-01-01")], "must_not_return": []}, [a, b]),
        {"id": "X", "part": "1-ingested", "query_type": "subject", "query": "x", "expected_within_top": 3, "expected_documents": []},
    ]
    s = SS.summarise(cases)
    verdict = {r["id"]: r["verdict"] for r in s["rows"]}
    assert verdict == {"S1": "pass", "S2": "fail", "M1": "fail", "N1": "pass", "N2": "fail", "O1": None, "S1b": None, "X": None}
    subj = s["types"]["subject"]
    assert (subj["n"], subj["pass"], subj["hit1"], subj["hit3"], subj["hit10"]) == (2, 1, 0, 1, 2)
    assert subj["rr"] == pytest.approx(1 / 2 + 1 / 4)
    assert (s["types"]["multi_document"]["found"], s["types"]["multi_document"]["wanted"]) == (1, 2)
    assert s["held"] == {"n": 2, "withheld_returned": 1, "no_results": 0}
    fu = s["follow_ups"][0]
    assert (fu["best"], fu["first_rank"], fu["shared"], fu["first_n"]) == (1, 2, 1, 2)   # its document came back; 1 of S1's 2 shared
    assert s["captured"] == 7 and s["cases"] == 8
    text = SS.report(s, "t")
    assert "| subject | 2 | 1/2 | 0/2 | 1/2 | 2/2 | 0.38 | 2/2 |" in text
    assert "returned in **1** (should be 0)" in text and "`X`: not captured" in text and "yes, at 1" in text


def test_a_subject_several_replies_share_accepts_any_one_of_them():
    # "common service centre" names no year: twelve ingested replies carry that heading, and the newest came first.
    newest, older, oldest = _want(3101, "2025-03-19"), _want(20, "2023-02-03"), _want(1443, "2021-07-28")
    case = {"id": "S", "part": "1-ingested", "query_type": "subject", "query": "common service centre", "expected_within_top": 3,
            "match": "any", "expected_documents": [newest, older, oldest]}
    hit = SS.summarise([_captured(case, [_doc(3101, "2025-03-19"), _doc(99, "2019-01-01")])])
    assert hit["rows"][0]["verdict"] == "pass" and hit["rows"][0]["best"] == 1
    assert (hit["types"]["subject"]["found"], hit["types"]["subject"]["wanted"]) == (1, 1)   # one found is all that was wanted
    miss = SS.summarise([_captured(case, [_doc(99, "2019-01-01")] * 4)])
    assert miss["rows"][0]["verdict"] == "fail" and "none of the 3 replies on this subject" in SS.report(miss)
    # with match "all" every listed document is still required
    strict = SS.summarise([_captured({**case, "match": "all"}, [_doc(3101, "2025-03-19")])])
    assert strict["rows"][0]["verdict"] == "fail"


def test_running_again_with_corrected_cases_refreshes_expectations_and_sends_nothing(tmp_path, portal):
    portal["replies"] = {"csc": [_doc(3101, "2025-03-19")]}
    one = {"id": "S", "part": "1-ingested", "query_type": "subject", "query": "csc", "expected_within_top": 3, "match": "all",
           "expected_documents": [_want(1443, "2021-07-28")]}
    out = tmp_path / "out.json"
    assert CS.main(["--cases", str(_cases(tmp_path, [one])), "--out", str(out)]) == 0
    first = json.loads(out.read_text())
    assert SS.summarise(first["cases"])["rows"][0]["verdict"] == "fail"
    corrected = {**one, "match": "any", "expected_documents": [_want(3101, "2025-03-19"), _want(1443, "2021-07-28")]}
    assert CS.main(["--cases", str(_cases(tmp_path, [corrected])), "--out", str(out)]) == 0
    again = json.loads(out.read_text())
    assert len(portal["sent"]) == 1                                                  # the portal was not asked again
    assert again["cases"][0]["capture"] == first["cases"][0]["capture"]              # the same captured result
    assert again["capture_meta"]["started"] == first["capture_meta"]["started"] and "cases_refreshed" in again["capture_meta"]
    assert SS.summarise(again["cases"])["rows"][0]["verdict"] == "pass"
