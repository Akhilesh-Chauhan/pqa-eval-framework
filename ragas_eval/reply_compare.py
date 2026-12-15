"""What Parliament was told vs what the chatbot said, per question (report section 9c).

Two layers, so the comparison exists even before (or without) a paid judge run:
  * figure diff (deterministic, no LLM): every number in the official reply vs every number in the
    answer; each number only the chatbot gave is traced to the chatbot source (document + session
    date) whose text contains it, else marked "in no source";
  * the Parliament Reply vs Chatbot judge (judge_prompts_meity_v1.md), when it has run: each official
    point GIVEN / GIVEN_DIFFERENT / MISSING, and each extra chatbot claim OLDER_REPLY / OTHER_SOURCE /
    UNSUPPORTED, with quotes and sources.
Written to report.md and, one line per point, to reply_comparison.csv for review in a spreadsheet.
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

from .dataset import source_meta
from . import kb_figures
from .kb_figures import blank_dates

_FIG = re.compile(r"\d[\d,]*(?:\.\d+)?")
_ICON = {"GIVEN": "✓", "GIVEN_DIFFERENT": "≠", "MISSING": "✗",
         "OLDER_REPLY": "older reply", "OTHER_SOURCE": "other source", "UNSUPPORTED": "in no source"}
# Where an official figure the chatbot did not give could have come from (kb_figures.classify).
WHERE = {"retrieved": "in a document the chatbot retrieved", "in_kb": "in the knowledge base, not retrieved",
         "not_in_kb": "not in the knowledge base", "common": "too common a number to tell"}
_SHOWN = 12   # figures listed per line in report.md; reply_comparison.csv has them all


def figures(text: str) -> set:
    """Numbers as replies write them, commas dropped ('2,575' -> '2575'); single digits ignored."""
    out = set()
    for m in _FIG.findall(blank_dates(text)):          # 30.06.2026 is a date, not 30.06 and 2026
        v = m.replace(",", "").rstrip(".")
        if len(v.replace(".", "")) >= 2:
            out.add(v)
    return out


def figure_diff(raw: dict, kb=None) -> dict:
    """Official-reply figures vs answer figures for one captured row. With `kb` (kb_figures.KbFigures),
    each official figure the answer lacks also says where it could have come from ("missed")."""
    official_text = " ".join([raw.get("reference") or ""] + list(raw.get("reference_contexts") or []))
    official = figures(official_text)
    said = figures(raw.get("response") or "")
    sources = source_meta(raw.get("cited_sources_raw"))
    extra = []
    for f in sorted(said - official, key=lambda x: (len(x), x)):
        src = next((s for s in sources if f in figures(s["text"])), None)
        extra.append({"figure": f, "source": f"{src['document']} ({src['session_date'] or 'no date'})" if src else None})
    out = {"official": sorted(official), "given": sorted(official & said), "missing": sorted(official - said),
           "extra": extra}
    if kb is not None:
        had = set(raw.get("cited_sources") or []) | {s["document"] for s in sources}
        out["missed"] = [kb_figures.classify(f, official_text, had, kb) for f in out["missing"]]
    return out


def lookup_recall(per_sample: list, raw_by_id: dict, kb) -> tuple:
    """(found, total): the specific official figures of the IN-KB questions that the lookup finds in the
    knowledge base. Their replies are in it, so every one should be found: this measures the lookup itself."""
    found = total = 0
    for r in per_sample:
        raw = raw_by_id.get(r["id"])
        if r.get("provenance") != "part1-ingested" or not isinstance(raw, dict):
            continue
        text = " ".join([raw.get("reference") or ""] + list(raw.get("reference_contexts") or []))
        for f in figures(text):
            if kb_figures.distinctive(f):
                total += 1
                found += bool(kb.where(f, *kb_figures.context_of(text, f)))
    return found, total


def _missed_counts(fd: dict) -> dict:
    return {k: sum(1 for m in fd.get("missed") or [] if m["where"] == k) for k in WHERE}


def _doc(m: dict) -> str:
    d = (m.get("documents") or [None])[0]
    return "" if not d else (f"{d['document']} ({d['date'] or 'no date'})"
                             + (f" +{len(m['documents']) - 1} more" if len(m["documents"]) > 1 else ""))


def _rows_in_scope(per_sample: list) -> list:
    part2 = [r for r in per_sample if r.get("provenance") == "part2-not-ingested"]
    judged = [r for r in per_sample if ((r.get("metrics") or {}).get("reply_comparison") or {}).get("detail")]
    return [r for r in per_sample if r in part2 or r in judged]


def comparison_block(per_sample: list, raw_by_id: dict) -> list:
    """Markdown for report.md: a summary table, then one block per question."""
    from .report import _md_table   # local: report imports this module
    rows = _rows_in_scope(per_sample)
    if not rows:
        return []
    kb = kb_figures.load()
    diff = {r["id"]: figure_diff(raw_by_id.get(r["id"]) or {"response": r.get("response"), "reference": r.get("reference")}, kb)
            for r in rows}
    L = ["## 9c. What Parliament was told vs what the chatbot said", "",
         "For each question whose official reply is not in the knowledge base (Part 2), and any other row the "
         "comparison judge ran on: the points of the official reply the chatbot gave (✓), gave differently (≠, "
         "usually an older figure) or missed (✗), and what it said instead, traced to its own sources. Figures "
         "are compared deterministically; the point-by-point verdicts come from the Parliament Reply vs Chatbot "
         "judge and say \"judge not run\" until it has. Report only: no pass mark.", ""]
    if kb is None:
        L += ["Missed figures were **not** looked up in the knowledge base: `data/artifacts/kb_text.jsonl.gz` is "
              "missing (build it with `tools/build_kb_text.py`).", ""]
    else:
        tot = {k: sum(_missed_counts(fd)[k] for fd in diff.values()) for k in WHERE}
        L += [f"**Could the chatbot have known?** It did not give {sum(tot.values())} of the official figures in these "
              f"{len(rows)} questions. Looked up in the text of the {len(kb.docs)} knowledge-base documents:", "",
              f"- **{tot['retrieved']}** stood in a document it retrieved for that question: it had the figure and "
              f"did not use it.",
              f"- **{tot['in_kb']}** stood in the knowledge base, in a document it did not retrieve: a retrieval miss.",
              f"- **{tot['not_in_kb']}** are in no knowledge-base document: it could not have known them.",
              f"- {tot['common']} are too common to tell (a year, or two or three digits) and are left out.", "",
              "A figure counts as \"in a document\" only where it stands in the same context: same unit, and "
              f"around it either {kb_figures.MIN_SHARED} content words of the official sentence or, in a table, "
              f"{kb_figures.MIN_NEIGHBOURS} of the numbers beside it. A bare number that happens to recur is not a match.", ""]
        found, total = lookup_recall(per_sample, raw_by_id, kb)
        if total:
            L += [f"How far to trust it: the replies to the in-KB questions are in the knowledge base, so every one of "
                  f"their figures should be found; the lookup finds **{found} of {total} ({100 * found / total:.0f}%)**. "
                  "So \"not in the knowledge base\" is rarely a miss of the lookup. The other way round it is a text "
                  "match, not a reading: a match can be a different fact that shares the number and the subject "
                  "(hand check on the 20 Nov capture: \"1695 issuers\" matched for \"1,695 State services\", about 1 "
                  "in 15). Confirm a figure in the named document before quoting it.", ""]
    table = []
    for r in rows:
        d = ((r.get("metrics") or {}).get("reply_comparison") or {}).get("detail") or {}
        c, e = d.get("counts") or {}, d.get("extra_counts") or {}
        fd, mc = diff[r["id"]], _missed_counts(diff[r["id"]])
        table.append([r["id"],
                      f"{c.get('GIVEN', '—')} / {c.get('GIVEN_DIFFERENT', '—')} / {c.get('MISSING', '—')}" if c else "judge not run",
                      f"{e.get('OLDER_REPLY', 0)} / {e.get('UNSUPPORTED', 0)}" if d else "—",
                      f"{len(fd['given'])} of {len(fd['official'])}",
                      f"{mc['retrieved']} / {mc['in_kb']} / {mc['not_in_kb']}" if kb is not None else "—",
                      str(sum(1 for x in fd["extra"] if x["source"] is None))])
    L.append(_md_table(["id", "official points ✓ / ≠ / ✗", "added: older reply / unsupported",
                        "official figures given", "missed figures: had it / in KB, not retrieved / not in KB",
                        "chatbot figures in no source"], table))
    L.append("")
    for r in rows:
        d = ((r.get("metrics") or {}).get("reply_comparison") or {}).get("detail") or {}
        fd = diff[r["id"]]
        q = " ".join((r.get("question") or "").split())
        L += [f"### {r['id']}", "", f"**Question:** {q[:300]}{'…' if len(q) > 300 else ''}", ""]
        if d.get("summary"):
            L += [f"**In short:** {d['summary']}", ""]
        if d.get("official_points"):
            L.append("**What Parliament was told** (official reply):")
            for p in d["official_points"]:
                v = str(p.get("verdict", "")).upper()
                line = f"- {_ICON.get(v, '?')} {p.get('point', '')}"
                if v == "GIVEN_DIFFERENT":
                    line += f" — chatbot: \"{p.get('chatbot_says', '')}\"" + (f" ({p['chatbot_source']})" if p.get("chatbot_source") else "")
                L.append(line)
            L.append("")
        if d.get("chatbot_extra"):
            L.append("**What the chatbot added:**")
            L += [f"- {x.get('claim', '')} — {_ICON.get(str(x.get('verdict', '')).upper(), '?')}"
                  + (f": {x['source']}" if x.get("source") else "") for x in d["chatbot_extra"]]
            L.append("")
        if fd.get("missed") is None:
            L.append(f"**Figures:** official reply {len(fd['official'])}, given {len(fd['given'])}; missing: "
                     f"{', '.join(fd['missing']) or 'none'}.")
        else:
            L += [f"**Figures:** official reply {len(fd['official'])}, given {len(fd['given'])}, "
                  f"missing {len(fd['missing'])}:", ""]
            for k in ("retrieved", "in_kb", "not_in_kb"):
                ms = [m for m in fd["missed"] if m["where"] == k]
                if ms:
                    shown = ", ".join(m["figure"] + (f" ({_doc(m)})" if m["documents"] else "") for m in ms[:_SHOWN])
                    L.append(f"- {WHERE[k]} ({len(ms)}): {shown}"
                             + (f" … and {len(ms) - _SHOWN} more (reply_comparison.csv)" if len(ms) > _SHOWN else ""))
            n = _missed_counts(fd)["common"]
            if n:
                L.append(f"- {WHERE['common']}: {n}")
            L.append("")
        traced = [f"{x['figure']} ({x['source'] or 'in no source'})" for x in fd["extra"]]
        L += [f"Chatbot-only figures: {', '.join(traced) or 'none'}.", ""]
    return L


def write_comparison_csv(path, per_sample: list, raw_by_id: dict) -> Path:
    """One line per official point, extra claim and figure, for review in a spreadsheet."""
    path = Path(path)
    with path.open("w", newline="", encoding="utf-8-sig") as fh:   # BOM: Excel opens ₹ and Hindi correctly
        w = csv.writer(fh)
        w.writerow(["id", "provenance", "kind", "item", "verdict", "chatbot says", "chatbot source"])
        kb = kb_figures.load()
        for r in _rows_in_scope(per_sample):
            d = ((r.get("metrics") or {}).get("reply_comparison") or {}).get("detail") or {}
            for p in d.get("official_points") or []:
                w.writerow([r["id"], r.get("provenance"), "official point", p.get("point", ""),
                            p.get("verdict", ""), p.get("chatbot_says", ""), p.get("chatbot_source", "")])
            for x in d.get("chatbot_extra") or []:
                w.writerow([r["id"], r.get("provenance"), "chatbot addition", x.get("claim", ""),
                            x.get("verdict", ""), "", x.get("source", "")])
            fd = figure_diff(raw_by_id.get(r["id"]) or {"response": r.get("response"), "reference": r.get("reference")}, kb)
            where = {m["figure"]: m for m in fd.get("missed") or []}
            for f in fd["missing"]:   # last column: the knowledge-base document that states it, when one does
                m = where.get(f)
                w.writerow([r["id"], r.get("provenance"), "official figure", f,
                            "MISSING" + (f": {WHERE[m['where']]}" if m else ""), "", _doc(m) if m else ""])
            for x in fd["extra"]:
                w.writerow([r["id"], r.get("provenance"), "chatbot figure", x["figure"],
                            "TRACED" if x["source"] else "IN NO SOURCE", "", x["source"] or ""])
    return path
