"""Deterministic MeitY checks — no LLM, no cost, computed for every row at report time.

  word_limit        a turn that asks for "in N words" gets at most N words (labels not counted)
  gap_notes         phrases such as "Not covered by the available sources" — REPORT ONLY: the
                    developer removed them on 20 Nov 2026 and the owner has not yet decided
                    whether gaps must be stated (GAP_POLICY)
  withheld_cited    a Part 2 row citing a document from a session withheld from the knowledge
                    base would mean the holdout leaked (or the session was ingested) — a FAIL
  stream_final      the streamed answer equals the final one (developer change 4); None when
                    the capture predates stream recording or the stream had no tokens
  labels            rows that state expected_labels_cover (the developer-feature set): every
                    expected part is labelled and no other part is; "(a) to (c):" labels a, b
                    and c. REPORT ONLY (format under consideration); whether the parts were
                    ANSWERED is the Instruction Following judge's call
  roman             rows that state official_roman_sequence: the (i), (ii), ... points of the
                    official reply are still numbered that way, in order (developer change 4)
"""
from __future__ import annotations

import re
from typing import Optional

from . import judge_runner as J

GAP_NOTE_PHRASES = ("not covered by the available sources", "not covered in the available sources",
                    "not available in the provided sources", "the provided context does not",
                    "based on the provided context", "the available sources do not")


_LABEL = re.compile(r"(?m)^[ \t>*_#]*\(([a-h])\)((?:\s*(?:to|and|&|,|-|–)\s*\([a-h]\))*)[ \t*_]*:")
_ROMAN = ["i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii"]


def labelled_parts(text: str) -> list:
    """Parts an answer labels at the start of a line, in order of appearance (repeats kept: a
    starred reply labels its parts once in the reply and again in the statement)."""
    out = []
    for m in _LABEL.finditer(text or ""):
        prev = m.group(1)
        out.append(prev)
        for conn, letter in re.findall(r"(to|and|&|,|-|–)\s*\(([a-h])\)", m.group(2)):
            out += ([chr(c) for c in range(ord(prev) + 1, ord(letter) + 1)]
                    if conn in ("to", "-", "–") else [letter])
            prev = letter
    return out


def roman_run(text: str) -> list:
    """(i), (ii), ... as far as the answer carries them, in order of first appearance."""
    seen = []
    for m in re.finditer(r"\(([ivx]{1,4})\)", text or ""):
        if m.group(1) in _ROMAN and m.group(1) not in seen:
            seen.append(m.group(1))
    run = []
    for r in _ROMAN:
        if r not in seen:
            break
        run.append(r)
    return run


def row_checks(rec: dict, raw: Optional[dict], withheld_prefixes: tuple) -> dict:
    q, a = rec.get("question") or "", rec.get("response") or ""
    want, seq = (raw or {}).get("expected_labels_cover"), (raw or {}).get("official_roman_sequence")
    got = sorted(set(labelled_parts(a)))
    limit = J.word_limit(q)
    words = J.word_count(a)
    low = a.lower()
    out = {
        "word_limit": None if not limit else {"limit": limit, "words": words, "ok": words <= limit},
        "gap_notes": [p for p in GAP_NOTE_PHRASES if p in low],
        "withheld_cited": (rec.get("provenance") == "part2-not-ingested" and bool(withheld_prefixes)
                           and any(str(c).startswith(withheld_prefixes) for c in rec.get("cited_sources") or [])),
        "stream_final": (raw or {}).get("stream_matches_final"),
        "labels": None if not want else {"expected": list(want), "got": got, "ok": got == sorted(set(want))},
        "roman": None if not seq else {"expected": len(seq), "kept": len(roman_run(a)),
                                       "ok": len(roman_run(a)) >= len(seq)},
    }
    return out


# Developer note of 20 Nov 2026: change -> (what it is, the checks that speak to it, the judges to read).
DEV_ITEMS = {
    1: ("Pasted full question: one consolidated reply", ("labels",), ("instruction_following", "completeness")),
    2: ("Part-wise follow-ups, with word limits", ("labels", "word_limit"), ("instruction_following", "completeness")),
    3: ("Plain question: figures from the latest reply", (), ("temporal_accuracy", "sources_validation")),
    4: ("(i)…(x) numbering kept; streamed text = final", ("roman", "stream_final"), ("completeness",)),
    5: ("No \"not covered\" notes; nothing invented for gaps", ("gap_notes",), ("gap_handling",)),
}
_CHECK_NAME = {"labels": "part labels as expected", "word_limit": "word limit obeyed", "roman": "numbering kept",
               "stream_final": "streamed = final", "gap_notes": "free of gap notes"}


def _passed(check: str, c: dict):
    """True / False, or None when the check does not apply to the row."""
    v = c[check]
    if check == "gap_notes":
        return not v
    if check == "stream_final":
        return v
    return None if v is None else v["ok"]


def devfeature_block(per_sample: list, raw_by_id: dict, rows: dict) -> list:
    """One line per developer change, for a run on the developer-feature set (rows carrying dev_item)."""
    from .report import _md_table
    from . import aggregate as agg
    item_of = {r["id"]: (raw_by_id.get(r["id"]) or {}).get("dev_item") for r in per_sample}
    if not any(item_of.values()):
        return []
    table = []
    for item, (title, checks, judges) in DEV_ITEMS.items():
        recs = [r for r in per_sample if item_of[r["id"]] == item]
        if not recs:
            continue
        det, look = [], []
        for ch in checks:
            res = {r["id"]: _passed(ch, rows[r["id"]]) for r in recs}
            res = {i: v for i, v in res.items() if v is not None}
            det.append(f"{_CHECK_NAME[ch]} {sum(res.values())}/{len(res)}" if res else f"{_CHECK_NAME[ch]}: not measured")
            look += [i for i, v in res.items() if not v]
        jd = []
        for j in judges:
            for name, part in (("in KB", "part1-ingested"), ("held out", agg.PART2)):
                vals = [((r.get("metrics") or {}).get(j) or {}).get("score") for r in recs if r.get("provenance") == part]
                vals = [v for v in vals if v is not None]
                if vals:
                    jd.append(f"{agg.LABEL[j]} {name} {sum(vals) / len(vals):.2f} (n={len(vals)})")
        table.append([f"{item}. {title}", len(recs), "; ".join(det) or "—", "; ".join(jd) or "judges not run",
                      ", ".join(dict.fromkeys(look)) or "—"])
    return ["### Developer changes (note of 20 Nov 2026)", "",
            "One line per change the developer reported. The counts are deterministic and about how the answer is "
            "laid out (report only while the format is under consideration); the judge means say whether the "
            "content was right. Held-out rows cannot contain the official figures, so read their Completeness as "
            "\"how close\".", "",
            _md_table(["developer change", "rows", "deterministic checks", "judges", "rows to look at"], table), ""]


def checks_block(per_sample: list, raw_by_id: dict) -> list:
    """Markdown section for report.md."""
    from .report import _md_table, citation_prefix  # local: report imports this module
    p2 = [r for r in per_sample if r.get("provenance") == "part2-not-ingested"]
    sessions = {e.get("session") for r in p2 for e in r.get("expected_sources_detail") or [] if e.get("session")}
    prefixes = tuple(p for p in (citation_prefix(s) for s in sessions) if p)
    rows = {r["id"]: row_checks(r, raw_by_id.get(r["id"]), prefixes) for r in per_sample}
    lim = [(i, c["word_limit"]) for i, c in rows.items() if c["word_limit"]]
    gap = [i for i, c in rows.items() if c["gap_notes"]]
    leak = [i for i, c in rows.items() if c["withheld_cited"]]
    st = [c["stream_final"] for c in rows.values() if c["stream_final"] is not None]
    count = lambda xs, n: f"{xs}/{n}" if n else "not measured"
    lost = raw_by_id.get(NOT_SCORED) or []
    preview = [i for i in rows if "preview_only" in str((raw_by_id.get(i) or {}).get("capture_status") or "")]
    secs = sorted(float(v) for v in ((raw_by_id.get(i) or {}).get("capture_seconds") for i in rows) if v is not None)
    slow = [(i, (raw_by_id.get(i) or {}).get("capture_seconds")) for i in rows
            if ((raw_by_id.get(i) or {}).get("capture_seconds") or 0) > 60]
    L = ["## 9b. Deterministic checks (no LLM)", "",
         _md_table(["check", "result", "rows"], [
             ["no usable answer captured (NOT scored: error, timeout, or follow-up sent without its earlier turn)",
              f"{len(lost)} of {len(rows) + len(lost)} questions",
              ", ".join(f"{x.get('id')} ({x.get('capture_error') or x.get('capture_status')})" for x in lost) or "—"],
             ["response time, request to full answer (seconds)",
              f"median {secs[len(secs) // 2]:.0f}, max {secs[-1]:.0f} (n={len(secs)})" if secs else "not measured",
              ", ".join(f"{i} ({t:.0f}s)" for i, t in slow) or "—"],
             ["retrieved text is a preview only (context metrics under-score these)",
              f"{len(preview)} of {len(rows)} rows", ", ".join(preview[:12]) or "—"],
             ["word limit obeyed", count(sum(1 for _, c in lim if c["ok"]), len(lim)),
              ", ".join(f"{i} ({c['words']}/{c['limit']})" for i, c in lim if not c["ok"]) or "—"],
             ["Part 2 cites a withheld-session document (FAIL)", f"{len(leak)} of {len(p2)} Part 2 rows",
              ", ".join(leak) or "—"],
             ["streamed text = final answer", count(sum(st), len(st)),
              ", ".join(i for i, c in rows.items() if c["stream_final"] is False) or "—"],
             ["gap notes present (report only, GAP_POLICY pending)", f"{len(gap)} of {len(rows)} rows",
              ", ".join(gap[:12]) + (" …" if len(gap) > 12 else "") or "—"],
         ] + [[f"{_CHECK_NAME[ch]} (report only)", count(sum(1 for c in rows.values() if c[ch] and c[ch]["ok"]),
                                                       sum(1 for c in rows.values() if c[ch])),
               ", ".join(f"{i} ({c[ch]['got'] if ch == 'labels' else c[ch]['kept']} for {c[ch]['expected']})"
                         for i, c in rows.items() if c[ch] and not c[ch]["ok"])[:600] or "—"]
              for ch in ("labels", "roman") if any(c[ch] for c in rows.values())]), ""]
    return L + devfeature_block(per_sample, raw_by_id, rows)


NOT_SCORED = "__not_scored__"   # reserved key in raw_rows(): questions the capture got no usable answer for


def raw_rows(payload: Optional[dict]) -> dict:
    out = {r.get("id"): r for r in (payload or {}).get("rows", []) if isinstance(r, dict)}
    out[NOT_SCORED] = list((payload or {}).get("not_scored") or [])
    return out

