"""Was a missed figure in the knowledge base? (ragas_eval/kb_figures.py, report section 9c). No API calls."""
import csv

from ragas_eval import kb_figures as K
from ragas_eval import reply_compare as RC
from tools.build_kb_text import reply_part

KB = K.KbFigures([
    {"id": "ls/AU4138.md", "date": "2026-08-12", "subject": "UMANG",
     "text": "ANSWER UMANG provides citizens with a single mobile platform to access government services. "
             "The platform offers 2,575 services for individuals as on 30.06.2026."},
    {"id": "ls/AU2895.md", "date": "2026-08-05", "subject": "CSC",
     "text": "As on date a total of 5,16,787 CSCs are functional across the country, of which 4,07,122 CSCs are "
             "functional at the Gram Panchayat level."},
    {"id": "ls/AU584.md", "date": "2026-07-22", "subject": "IndiaAI",
     "text": "Candidates have been certified under these labs. An amount of Rs.9.58 Cr. has been released for the "
             "establishment of IndiaAI Data and AI Labs for candidates."},
])
OFFICIAL = ("Approximately 2,575 services are available on the UMANG mobile platform for citizens. Of the functional "
            "CSCs across the country, 4,07,122 CSCs are functional at the Gram Panchayat level. More than 9.58 lakh "
            "candidates were trained in AI and Data Analytics under these labs. The share rose to 72.43% in 2026, "
            "covering 880 centres as on 30.06.2026.")


def test_only_specific_numbers_are_looked_up_and_dates_are_not_figures():
    assert [K.distinctive(f) for f in ("2575", "72.43", "1.64", "2026", "880", "9.5")] == [True, True, True, False, False, False]
    assert RC.figures("As on 30.06.2026, EDF has invested Rs. 257.77 crore.") == {"257.77"}
    assert "30.06" not in KB.index and "2026" not in KB.index
    assert (K.unit_after("9.58 lakh in AI", 4), K.unit_after("Rs.9.58 Cr. has", 7), K.unit_after("94.2% of", 4),
            K.unit_after("14.07+ lakh", 5), K.unit_after("2,575 services", 5)) == ("lakh", "crore", "percent", "lakh", "")
    assert reply_part("Will the Minister state whether 135 startups...\n      ANSWER\n(a): Yes.").lstrip().startswith("ANSWER")


def test_a_missed_figure_is_placed_by_where_it_stood():
    where = lambda f, had=(): K.classify(f, OFFICIAL, set(had), KB)["where"]
    assert where("2575", had=["ls/AU4138.md"]) == "retrieved"       # in a document the chatbot retrieved
    assert where("2575") == "in_kb"                                  # in the knowledge base, not retrieved
    assert where("407122") == "in_kb"
    assert where("72.43") == "not_in_kb"                             # in no document
    assert where("880") == "common"                                  # three digits: not looked up
    # Same number, same subject words, different unit: "9.58 lakh candidates" is not "Rs. 9.58 Cr. released".
    assert where("9.58") == "not_in_kb"
    assert K.classify("9.58", OFFICIAL, set(), KB)["anywhere"] == 1  # ... though the bare number does occur once
    # A table row has no words to share: the numbers beside it are its context.
    table = K.KbFigures([{"id": "t.md", "date": "2024-11-27", "text": "9. Kanniyakumari 30,580 23,710 17,379 10. Karur 41,929 36,101"}])
    row = "District-wise: 9 Kanniyakumari 30,580 23,710 10 Karur 41,929"
    assert K.classify("23710", row, set(), table)["where"] == "in_kb"
    assert K.classify("23710", "Some 23,710 persons and 99,999 others and 88,888 more", set(), table)["where"] == "not_in_kb"
    # The same number in an unrelated context is not a match.
    other = K.KbFigures([{"id": "x.md", "date": "2020-01-01", "text": "Rs 2,575 was paid as rent for the godown in Pune."}])
    assert K.classify("2575", OFFICIAL, set(), other)["where"] == "not_in_kb"


def test_report_and_csv_say_where_each_missed_figure_stood(monkeypatch, tmp_path):
    monkeypatch.setattr(K, "load", lambda path=None: KB)
    raw = {"X": {"id": "X", "reference": OFFICIAL, "reference_contexts": [], "cited_sources": ["ls/AU4138.md"],
                 "response": "UMANG has onboarded 2,446 services.", "cited_sources_raw": []}}
    ps = [{"id": "X", "provenance": "part2-not-ingested", "question": "q", "response": raw["X"]["response"],
           "reference": OFFICIAL, "metrics": {}}]
    md = "\n".join(RC.comparison_block(ps, raw))
    assert "**1** stood in a document it retrieved" in md and "**1** stood in the knowledge base" in md
    assert "**2** are in no knowledge-base document" in md and "2 are too common to tell" in md   # 880 and the year 2026
    assert "in a document the chatbot retrieved (1): 2575 (ls/AU4138.md (2026-08-12))" in md
    assert "| X | judge not run | — | 0 of 6 | 1 / 1 / 2 | 1 |" in md
    out = RC.write_comparison_csv(tmp_path / "rc.csv", ps, raw)
    rows = {r[3]: r for r in csv.reader(open(out, encoding="utf-8-sig")) if r[2] == "official figure"}
    assert rows["2575"][4] == "MISSING: in a document the chatbot retrieved" and rows["2575"][6].startswith("ls/AU4138.md")
    assert rows["72.43"][4] == "MISSING: not in the knowledge base" and rows["880"][4] == "MISSING: too common a number to tell"
    # The lookup is measured on the in-KB questions, whose figures must all be found.
    ps_kb = ps + [{"id": "K", "provenance": "part1-ingested", "question": "q", "response": "x", "reference": "", "metrics": {}}]
    raw_kb = {**raw, "K": {"id": "K", "reference": "The platform offers 2,575 services for individuals on the UMANG mobile "
                                                 "platform; 6,543 more are planned.", "reference_contexts": []}}
    assert RC.lookup_recall(ps_kb, raw_kb, KB) == (1, 2)
    assert "finds **1 of 2 (50%)**" in "\n".join(RC.comparison_block(ps_kb, raw_kb))
    # Without the extracted text the split is not made, and the report says so.
    monkeypatch.setattr(K, "load", lambda path=None: None)
    md = "\n".join(RC.comparison_block(ps, raw))
    assert "were **not** looked up in the knowledge base" in md and "missing: 2026, 2575, 407122, 72.43, 880, 9.58" in md
