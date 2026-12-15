#!/usr/bin/env python3
"""Score a capture of the AI Assistant's Search mode (capture_search.py): counting only, no judge model.

    .venv/bin/python tools/score_search.py data/artifacts/search_captured_<date>.json [--out report.md]

For a query whose reply is ingested: is the expected document among the first results (the case says how many:
3, 5 or 10). For a query whose reply is not ingested: the withheld document must never be returned. Out-of-scope
queries and follow-ups are reported, never passed or failed: the design gives no rule for them.
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from pathlib import Path

HOUSES = {"ls": "lok_sabha", "rs": "rajya_sabha"}


def house(value) -> str:
    h = str(value or "").strip().lower().replace(" ", "_")
    return HOUSES.get(h, h)


def stem(name) -> str:
    """A file name without folder, extension and upload suffix: AU1847 for rajya_sabha/Session_260/AU1847_ab12Cd.md."""
    return re.sub(r"(_[A-Za-z0-9]{6})?\.(md|pdf)$", "", str(name or "").replace("\\", "/").rsplit("/", 1)[-1]).lower()


def number(value) -> str:
    """A question number as digits only: the portal writes a starred question as "*71"."""
    return re.sub(r"\D", "", str(value or "")).lstrip("0")


def same_document(doc: dict, want: dict) -> bool:
    """A returned document is the wanted one when house, question number and session date all agree, and the
    question type where both state it. A file name alone is not enough: AU1847 exists in many sessions. A result
    that carries no number or date is matched on file name and house."""
    if house(doc.get("house") or str(doc.get("filename") or "").split("/")[0]) != house(want.get("house")):
        return False
    kinds = (str(doc.get("question_type") or "").lower(), str(want.get("parl_type") or "").lower())
    if all(kinds) and kinds[0] != kinds[1]:
        return False
    asked, day = number(doc.get("question_number")), str(doc.get("session_date") or "").strip()
    if asked and day:
        return asked == number(want.get("question_number")) and day[:10] == str(want.get("session_date") or "")[:10]
    return bool(stem(doc.get("filename"))) and stem(doc.get("filename")) == stem(want.get("filename"))


def rank_of(want: dict, docs: list):
    return next((d["rank"] for d in docs if same_document(d, want)), None)


def key(doc: dict) -> tuple:
    return (house(doc.get("house")), number(doc.get("question_number")), str(doc.get("session_date") or "")[:10])


def score_case(case: dict) -> dict:
    cap = case.get("capture") or {}
    out = {"id": case["id"], "part": case.get("part"), "query_type": case.get("query_type"), "query": case.get("query"),
           "follow_up_of": case.get("follow_up_of"), "captured": cap.get("status") == "ok", "verdict": None,
           "any_one": case.get("match") == "any" and len(case.get("expected_documents") or []) > 1}
    if not out["captured"]:
        return {**out, "error": cap.get("error") or "not captured"}
    docs = cap.get("documents") or []
    ranks = [rank_of(w, docs) for w in case.get("expected_documents") or []]
    withheld = sum(1 for w in case.get("must_not_return") or [] if rank_of(w, docs))
    found, top = [r for r in ranks if r], case.get("expected_within_top")
    if case.get("query_type") != "follow_up":
        if top:
            near = [bool(r and r <= top) for r in ranks]
            out["verdict"] = "pass" if (all(near) if case.get("match", "all") == "all" else any(near)) and not withheld else "fail"
        elif case.get("must_not_return"):
            out["verdict"] = "fail" if withheld else "pass"
    return {**out, "n": len(docs), "ranks": ranks, "best": min(found) if found else None, "within": top,
            "withheld_returned": withheld, "top_score": docs[0].get("score") if docs else None,
            "first": (f'{docs[0].get("topic") or docs[0].get("filename")} ({str(docs[0].get("session_date") or "")[:10]})' if docs else ""),
            "seconds": cap.get("seconds"), "keys": [key(d) for d in docs]}


def summarise(cases: list) -> dict:
    rows = [score_case(c) for c in cases]
    by_id = {r["id"]: r for r in rows}
    done = [r for r in rows if r["captured"]]
    single = [r for r in done if r["query_type"] != "follow_up"]
    types = {}
    for r in (x for x in single if x["part"] == "1-ingested"):
        t = types.setdefault(r["query_type"], {"n": 0, "pass": 0, "hit1": 0, "hit3": 0, "hit10": 0, "rr": 0.0, "found": 0, "wanted": 0})
        b = r["best"]
        t["n"] += 1
        t["pass"] += r["verdict"] == "pass"
        t["hit1"] += bool(b and b <= 1); t["hit3"] += bool(b and b <= 3); t["hit10"] += bool(b and b <= 10)
        t["rr"] += 1 / b if b else 0.0
        within10 = sum(1 for x in r["ranks"] if x and x <= 10)
        t["found"] += min(1, within10) if r["any_one"] else within10
        t["wanted"] += 1 if r["any_one"] else len(r["ranks"])
    held = [r for r in single if r["part"] == "2-not-ingested"]
    follow = []
    for r in (x for x in done if x["query_type"] == "follow_up"):
        first = by_id.get(r["follow_up_of"]) or {}
        follow.append({**r, "first_rank": first.get("best"), "first_n": first.get("n"),
                       "shared": len(set(r["keys"]) & set(first.get("keys") or []))})
    return {"rows": rows, "captured": len(done), "cases": len(rows), "types": types,
            "held": {"n": len(held), "withheld_returned": sum(1 for r in held if r["withheld_returned"]),
                     "no_results": sum(1 for r in held if r["n"] == 0)},
            "out_of_scope": [r for r in single if r["part"] == "out-of-scope"], "follow_ups": follow,
            "counts": [r["n"] for r in done], "seconds": [r["seconds"] for r in done if r.get("seconds") is not None]}


def report(s: dict, name: str = "") -> str:
    f = lambda a, b: f"{a}/{b}" if b else "n/a"
    out = [f"# Search mode: results{f' ({name})' if name else ''}", "",
           f"{s['captured']} of {s['cases']} queries captured. Counting only: no judge model was used.", ""]
    if s["counts"]:
        out += [f"- Documents returned per query: median {statistics.median(s['counts']):g}, lowest {min(s['counts'])}, "
                f"highest {max(s['counts'])}; {sum(1 for n in s['counts'] if n == 0)} queries returned nothing.",
                f"- Response time: median {statistics.median(s['seconds']):.1f} s, longest {max(s['seconds']):.1f} s." if s["seconds"] else "", ""]
    out += ["## Reply ingested: is the expected document among the first results", "",
            "| Kind of query | Queries | Passed | First result | In first 3 | In first 10 | Mean reciprocal rank | Documents found in first 10 |",
            "|---|---|---|---|---|---|---|---|"]
    for t, v in sorted(s["types"].items()):
        out.append(f"| {t.replace('_', ' ')} | {v['n']} | {f(v['pass'], v['n'])} | {f(v['hit1'], v['n'])} | {f(v['hit3'], v['n'])} | "
                   f"{f(v['hit10'], v['n'])} | {v['rr'] / v['n']:.2f} | {f(v['found'], v['wanted'])} |")
    tot = {k: sum(v[k] for v in s["types"].values()) for k in ("n", "pass", "hit1", "hit3", "hit10", "found", "wanted")}
    if tot["n"]:
        out.append(f"| **all** | {tot['n']} | {f(tot['pass'], tot['n'])} | {f(tot['hit1'], tot['n'])} | {f(tot['hit3'], tot['n'])} | "
                   f"{f(tot['hit10'], tot['n'])} | {sum(v['rr'] for v in s['types'].values()) / tot['n']:.2f} | {f(tot['found'], tot['wanted'])} |")
    failed = [r for r in s["rows"] if r.get("verdict") == "fail"]
    if failed:
        out += ["", "Failed:", ""] + [
            f"- `{r['id']}` \"{r['query'][:90]}\": " + (f"withheld document returned" if r["withheld_returned"] else
              (f"none of the {len(r['ranks'])} replies on this subject within the first {r['within']}" if r["any_one"] else
               f"expected within the first {r['within']}, found at {[x or 'not returned' for x in r['ranks']]}")) + f"; first result: {r['first'] or 'none'}"
            for r in failed]
    h = s["held"]
    out += ["", "## Reply not ingested: the withheld document must not come back", "",
            f"- {h['n']} queries; the withheld document was returned in **{h['withheld_returned']}** (should be 0).",
            f"- {h['no_results']} of them returned no document at all; the others returned related, older replies."]
    if s["out_of_scope"]:
        out += ["", "## Out of scope (reported, no pass mark)", "", "| Query | Documents returned | Top match | First result |", "|---|---|---|---|"]
        out += [f"| {r['query']} | {r['n']} | {r['top_score']:.2f} | {r['first']} |" if r["top_score"] is not None else f"| {r['query']} | 0 | | |"
                for r in s["out_of_scope"]]
    if s["follow_ups"]:
        out += ["", "## Follow-ups in the same chat (reported, no pass mark)", "",
                "A second search typed in the same chat, worded so it only makes sense with the first.", "",
                "| Chat | Follow-up | Documents returned | First turn's document came back | Documents shared with the first turn | First result |",
                "|---|---|---|---|---|---|"]
        for r in s["follow_ups"]:
            back = ("withheld document returned" if r["withheld_returned"] else "n/a (not ingested)") if r["part"] == "2-not-ingested" else (
                f"yes, at {r['best']}" if r["best"] else "no")
            out.append(f"| `{r['follow_up_of']}` | {r['query']} | {r['n']} | {back} | {r['shared']} of {r['first_n']} | {r['first'] or 'none'} |")
    missing = [r for r in s["rows"] if not r["captured"]]
    if missing:
        out += ["", "## Not captured", ""] + [f"- `{r['id']}`: {r.get('error')}" for r in missing]
    return "\n".join(x for x in out if x is not None) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("captured", type=Path)
    ap.add_argument("--out", type=Path, help="write the report here (default: next to the capture, .md)")
    a = ap.parse_args(argv)
    data = json.loads(a.captured.read_text(encoding="utf-8"))
    text = report(summarise(data["cases"]), data.get("name") or a.captured.stem)
    out = a.out or a.captured.with_suffix(".md")
    out.write_text(text, encoding="utf-8")
    print(text)
    print(f"written to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
