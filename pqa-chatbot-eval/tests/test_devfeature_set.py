"""The developer-feature capture set (golden_dataset_devfeatures.json, built by
qa/golden/assistant/short-eval/build_devfeature_rows.py): captured with a fake chatbot, loaded,
routed and reported. No network, no API calls."""
import json
import random
from pathlib import Path

import pytest

import capture_new_chatbot as cnc
from capture import client as client_mod
from capture import dataset_io
from ragas_eval import aggregate as agg
from ragas_eval import checks as C
from ragas_eval import dataset as ds
from ragas_eval import judge_runner as J
from ragas_eval import report as rp
from tools.build_unified_eval import build

GOLDEN = Path(__file__).resolve().parent.parent / "golden_dataset_devfeatures.json"
pytestmark = pytest.mark.skipif(not GOLDEN.exists(), reason="developer-feature set not built")


@pytest.fixture(scope="module")
def captured(tmp_path_factory):
    """The whole set through capture_new_chatbot.main() with the HTTP layer replaced."""
    tmp = tmp_path_factory.mktemp("dev")
    mp = pytest.MonkeyPatch()
    mp.setenv("PQA_CHATBOT_BASE_URL", "https://example.invalid/api")
    mp.delenv("PQA_CHATBOT_SESSION_FILE", raising=False)
    mp.delenv("PQA_CHATBOT_COOKIE_HEADER", raising=False)
    # what GOLDEN_EXPECTED_TOTAL_ROWS=49 GOLDEN_EXPECTED_RAGAS_ELIGIBLE=49 set on the command line
    mp.setattr(dataset_io, "EXPECTED_TOTAL_ROWS", 49)
    mp.setattr(dataset_io, "EXPECTED_RAGAS_ELIGIBLE", 49)
    bodies = []

    def fake_post(req, timeout):
        body = json.loads(req.data.decode("utf-8"))
        bodies.append(body)
        answer = f"(a) to (c): Reply number {len(bodies)} gives 1,234 units as on 31.03.2026. (i) one (ii) two (iii) three (iv) four (v) five (vi) six (vii) seven (viii) eight (ix) nine (x) ten"
        return ("event: token\ndata: " + json.dumps({"token": answer}) + "\n\nevent: complete\ndata: "
                + json.dumps({"answer": answer, "sources": [{"filename": "lok_sabha/lok_sabha_18/Session_VIII/AU1.md",
                                                             "full_text": "1,234 units as on 31.03.2026",
                                                             "session_date": "2026-07-22"}]}) + "\n\n")

    mp.setattr(client_mod, "_http_post", fake_post)
    out = tmp / "captured.json"
    assert cnc.main(["--golden", str(GOLDEN), "--out", str(out), "--no-capture-log"]) == 0
    unified = tmp / "unified.json"
    build(out, unified)
    mp.undo()
    return {"bodies": bodies, "captured": json.loads(out.read_text(encoding="utf-8")),
            "unified_path": unified, "unified": json.loads(unified.read_text(encoding="utf-8"))}


def test_every_row_is_asked_and_follow_ups_replay_the_whole_chat(captured):
    rows = {r["id"]: r for r in captured["captured"]["rows"]}
    assert len(captured["bodies"]) == 49 and len(rows) == 49
    assert all(r["response"] and r["capture_status"].startswith("captured") and not r["capture_status"].endswith("_no_continuity")
               for r in rows.values())
    sent = {b["query"]: b for b in captured["bodies"]}
    t1, t2, t3 = (rows[f"DF-PART-02-T{i}"] for i in (1, 2, 3))
    # Turn 3 is sent with the pasted question, its answer, turn 2 and its answer, then itself.
    # (other cases ask the same follow-up words: pick this chat by its first message)
    msgs = next(b for b in captured["bodies"] if b["query"] == t3["user_input"]
                and b["messages"][0]["content"] == t1["user_input"])["messages"]
    assert [m["role"] for m in msgs] == ["user", "assistant", "user", "assistant", "user"]
    assert (msgs[0]["content"], msgs[1]["content"], msgs[2]["content"], msgs[3]["content"]) == \
        (t1["user_input"], t1["response"], t2["user_input"], t2["response"])
    assert len(sent[rows["DF-CON-01"]["user_input"]]["messages"]) == 1          # a new chat for a new question
    # one session id for the whole chat, as the portal sends it; another for another question
    chat = [b["session_id"] for b in captured["bodies"] if b["messages"][0]["content"] == t1["user_input"]]
    assert len(chat) == 3 and len(set(chat)) == 1 and sent[rows["DF-CON-01"]["user_input"]]["session_id"] != chat[0]
    assert all(r["capture_seconds"] is not None and r["stream_matches_final"] is True for r in rows.values())


def test_the_set_loads_routes_and_splits_like_the_main_one(captured):
    assert captured["unified"]["not_scored"] == [] and captured["unified"]["n_rows"] == 49
    samples = ds.load_samples(captured["unified_path"], captured["unified_path"])
    assert len(samples) == 49
    by = {}
    for s in samples:
        by[s.provenance] = by.get(s.provenance, 0) + 1
    assert by == {"part1-ingested": 36, "part2-not-ingested": 13}
    ds.routing(samples)                                                          # raises on a contradiction
    raw = {r["id"]: r for r in captured["unified"]["rows"]}
    for s in samples:
        item = {**s.judge_item(), "gap_policy": "flag", "reply_comparison_scope": "part2"}
        if raw[s.id]["dev_item"] == 2:                                            # part-wise follow-ups
            assert J.applicable("instruction_following", item)[0], s.id
            assert J.word_limit(s.user_input) == raw[s.id]["word_limit"], s.id
            assert len(s.conversation) == raw[s.id]["provenance"]["turn"] - 1
        assert J.applicable("gap_handling", item)[0] == bool(raw[s.id]["unsupported_aspects"])
    # in-KB rows name a document that is in the knowledge base; held-out rows cannot
    for s in samples:
        resolved = [e.get("document_as_authored") is not None and e.get("document") is not None for e in s.expected_sources]
        assert all(resolved) if s.provenance == "part1-ingested" else not any(resolved), s.id


def test_labels_and_numbering_are_read_as_an_official_reply_writes_them():
    assert C.labelled_parts("ANSWER\n(SHRI X)\n\n(a) to (c): one\n(d) and (e): two\n**(f), (g) & (h):** three") == list("abcdefgh")
    assert C.labelled_parts("(a) to (d): A Statement is laid.\n\nSTATEMENT\n(a) to (d): text") == list("abcd") * 2
    assert C.labelled_parts("The scheme (a) covers and (b): mid-line is not a label") == []
    assert C.roman_run("(i) x (ii) y (iii) z (v) skipped four") == ["i", "ii", "iii"]
    rec = {"id": "X", "question": "part b and c only", "response": "(b) and (c): text (i) a (ii) b"}
    ok = C.row_checks(rec, {"expected_labels_cover": ["b", "c"], "official_roman_sequence": ["(i)", "(ii)"]}, ())
    assert ok["labels"]["ok"] and ok["roman"]["ok"]
    extra = C.row_checks({**rec, "response": "(a) to (c): text"}, {"expected_labels_cover": ["b", "c"]}, ())
    assert not extra["labels"]["ok"] and extra["labels"]["got"] == ["a", "b", "c"] and extra["roman"] is None


def test_report_has_one_line_per_developer_change(captured):
    samples = ds.load_samples(captured["unified_path"], captured["unified_path"])
    random.seed(3)
    cells = {}
    for s in samples:
        item = {**s.judge_item(), "gap_policy": "flag", "reply_comparison_scope": "part2"}
        for m in agg.RAGAS_METRICS:
            cells[(s.id, m)] = {"score": 0.8}
        for m in J.DEFAULT_JUDGES:
            ok, why = J.applicable(m, item)
            cells[(s.id, m)] = {"score": 0.7} if ok else {"score": None, "na_reason": why, "failure_class": "not_applicable"}
    cache = type("Cache", (), {"get": lambda self, sid, m: cells.get((sid, m))})()
    names = agg.RAGAS_METRICS + J.DEFAULT_JUDGES
    ps = agg.build_per_sample(samples, cache, names)
    seg = ("provenance", "expected_behavior", "difficulty", "stratum", "category", "house")
    md = rp.build_report_md(ps, agg.aggregate(ps, seg), agg.composite_summary(ps, seg), agg.coverage(ps),
                            {"run_id": "dry"}, routing=ds.routing(samples), raw_by_id=C.raw_rows(captured["unified"]))
    block = md[md.index("### Developer changes"):]
    for n in "12345":
        assert f"| {n}. " in block
    assert "word limit obeyed" in block and "numbering kept 6/6" in block and "Instruction Following in KB 0.70" in block
    # the fake reply labels (a) to (c) everywhere, so a follow-up asking for other parts is listed to look at
    assert "DF-PART-01-T3" in block.split("| 2. ")[1].split("\n")[0]


def test_live_findings_of_21_nov_are_handled():
    """What the real chatbot returned for the three-turn chat on 21 Nov 2026."""
    from capture.client import stream_matches_final
    stream = "ANSWER\n(SHRI JITIN PRASADA)\n\n(e) and (f): Text.\n1. one\n2. two"
    final = "ANSWER\\\n(SHRI JITIN PRASADA)\n\n(e) and (f): Text.\n\n1. one\n\n2. two\n\n\\*\\*\\*\\*\\*\\*"
    assert stream_matches_final(stream, final) is True               # end mark, escapes and spacing are not content
    assert stream_matches_final(stream, final.replace("two", "three")) is False
    assert stream_matches_final("STATEMENT\n*****\n(a): x", "STATEMENT\n\\*\\*\\*\\*\\*\\*\n(a): x") is True   # 5 vs 6 asterisks
    # a refusal streams the heading and then drops it: small, but a real difference on screen
    assert stream_matches_final("ANSWER\n(SHRI X)\nI could not find an answer.", "I could not find an answer.") is False
    # the heading and the Minister's line are not words of a "200 words" reply; the closing mark never was
    assert J.word_count("ANSWER\\\n(SHRI JITIN PRASADA)\n\n(e) and (f): one two three\n\n\\*\\*\\*\\*\\*\\*") == 4
    assert J.word_count("ANSWER to the question is yes") == 6           # only the heading form is dropped
