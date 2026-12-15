#!/usr/bin/env python3
"""One HTML report from several scoring runs, in two parts: questions whose official reply is among the
ingested documents, and questions whose reply was not ingested. The runs are pooled; nothing is split by run.

    .venv/bin/python tools/build_combined_report.py "Main set=runs/run_v1/<run>" \
        "Developer changes=runs/run_v2/<run>" --notes runs/<notes>.md --out runs/combined_report.html

Reads per_sample.jsonl, summary.json, reply_comparison.csv, report.md, cost.json and config_snapshot.json of
each run. No API calls and no network: the page is one self-contained file and the charts are inline SVG
drawn here. Tabs and chart tooltips need JavaScript; without it, and in print, every section is shown, and
every charted number is also in a table on the page.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import math
import re
import statistics
import sys
import warnings
from pathlib import Path

from markdown_it import MarkdownIt

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_search as SEARCH   # noqa: E402  the Search-mode scorer: this page shows its numbers, it does not recount
with warnings.catch_warnings():
    warnings.simplefilter("ignore")
    from ragas_eval.aggregate import is_refusal   # the pipeline's own rule for "the assistant declined"

MD = MarkdownIt("commonmark", {"html": False}).enable("table")
# (provenance, name, colour class, tab id). Colour follows the part in every chart. Hues from the dataviz
# reference palette, checked with its validate_palette.js on this page's light and dark card surfaces.
PARTS = (("part1-ingested", "Ingested documents", "s1", "p1"), ("part2-not-ingested", "Not ingested documents", "s2", "p2"))
LABEL = {"reply_comparison": "Parliament reply vs assistant (report only)", "format_compliance": "Format compliance (report only)",
         "faithfulness": "Faithfulness (answered questions)"}
GAP = (("FLAGGED", "Said it was not available"), ("SOURCED", "Answered it from another reply"),
       ("SILENT", "Passed over in silence"), ("FILLED", "Gave something no source supports"))
POINTS = (("GIVEN", "Given"), ("GIVEN_DIFFERENT", "Given differently (often an older figure)"), ("MISSING", "Not given"))
MISSED = (("in a document the chatbot retrieved", "In a document it retrieved, not used"),
          ("in the knowledge base, not retrieved", "In the knowledge base, not retrieved"),
          ("not in the knowledge base", "In no ingested document"),
          ("too common a number to tell", "Too common a number to tell"))
e = html.escape


def label(metric: str) -> str:
    return LABEL.get(metric) or metric.replace("_", " ").capitalize()


def chip(v) -> str:
    """A score with its band as a class: the number is always shown, colour is extra."""
    if v is None:
        return '<span class="na">n/a</span>'
    return f'<span class="sc {"g" if v >= 0.8 else "m" if v >= 0.6 else "l"}">{fmt(v)}</span>'


def short(text, n: int) -> str:
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def mean(vals):
    return sum(vals) / len(vals) if vals else None


def scores(rows: list, metric: str) -> list:
    """The scores of a metric over rows. Faithfulness on a refusal is left out, as the pipeline's composite
    does: a refusal makes no claims, so its faithfulness is arbitrary."""
    return [c["score"] for r in rows for c in [(r.get("metrics") or {}).get(metric) or {}]
            if c.get("score") is not None and not (metric == "faithfulness" and r.get("_refusal"))]


def silent_ok(rows: list, part: str):
    """Mean composite of a part if a gap passed over in silence counted as acceptable (GAP_POLICY=silent_ok).
    Each row's composite is a plain mean of its components, so only the gap component moves."""
    vals = []
    for r in rows:
        if r.get("provenance") != part or r.get("composite") is None:
            continue
        g = (r.get("metrics") or {}).get("gap_handling") or {}
        alt = (g.get("detail") or {}).get("score_if_silent_ok")
        shift = (alt - g["score"]) / r["n_components"] if g.get("score") is not None and alt is not None else 0.0
        vals.append(r["composite"] + shift)
    return mean(vals)


def bins(values, n: int = 10) -> list:
    """How many scores (0 to 1) fall in each of n equal bands; 1.0 belongs to the last band."""
    out = [0] * n
    for v in values:
        out[min(n - 1, max(0, int(v * n)))] += 1
    return out


def dev_checks(report_md: str) -> list:
    """[(developer change, check, passed, of)] from a report's "Developer changes" table, [] when it has none."""
    block = report_md.split("### Developer changes", 1)
    out = []
    for line in (block[1].split("\n## ")[0].splitlines() if len(block) == 2 else []):
        cells = [c.strip() for c in line.split("|")]
        if len(cells) > 4 and re.match(r"\d+\. ", cells[1]):
            out += [(cells[1], name.strip(), int(a), int(b)) for name, a, b in re.findall(r"([^;]+?) (\d+)/(\d+)", cells[3])]
    return out


def comparisons(report_md: str) -> dict:
    """{question id: markdown} of a report's question-by-question comparison with the official reply (9c)."""
    sec = report_md.split("\n## 9c.", 1)
    blocks = re.split(r"\n### ", sec[1].split("\n## ", 1)[0])[1:] if len(sec) == 2 else []
    return {b.split("\n", 1)[0].strip(): (b.split("\n", 1) + [""])[1] for b in blocks}


SET_ASIDE = "SET_ASIDE"


def apply_reviews(rows: list, reviews: list) -> int:
    """Set aside the verdicts a person checked and found not to hold (--reviewed): each becomes not applicable, the
    cell and the question's overall score are recomputed without it, and the reason stays on the question's card.
    Only item-by-item gap verdicts can be set aside. The run's own files are not touched."""
    by = {r["id"]: r for r in rows}
    for rv in reviews:
        r = by.get(rv["id"])
        cell = ((r or {}).get("metrics") or {}).get(rv.get("metric")) or {}
        items = (cell.get("detail") or {}).get("per_aspect") or []
        if r is None or rv.get("metric") != "gap_handling" or not 1 <= int(rv.get("aspect", 0)) <= len(items):
            raise SystemExit(f"[error] reviewed verdict does not match the run: {rv}")
        item = items[int(rv["aspect"]) - 1]
        if rv.get("judge_verdict") and str(item.get("verdict", "")).upper() != rv["judge_verdict"]:   # the right item, still as it was
            raise SystemExit(f'[error] {rv["id"]}: the judge said {item.get("verdict")}, the review expects {rv["judge_verdict"]}')
        item.update({"judge_verdict": item.get("verdict"), "verdict": SET_ASIDE, "review": rv.get("reason", "")})
        left = [str(x.get("verdict", "")).upper() for x in items if x.get("verdict") != SET_ASIDE]
        old, n, d = cell.get("score"), r.get("n_components") or 0, cell["detail"]
        if left:
            d["score_if_flag_required"] = round(sum(v in ("FLAGGED", "SOURCED") for v in left) / len(left), 4)
            d["score_if_silent_ok"] = round(sum(v in ("FLAGGED", "SOURCED", "SILENT") for v in left) / len(left), 4)
            d["filled"] = left.count("FILLED")
            cell["score"] = d["score_if_silent_ok"] if d.get("policy") == "silent_ok" else d["score_if_flag_required"]
            if old is not None and r.get("composite") is not None and n:
                r["composite"] = round(r["composite"] + (cell["score"] - old) / n, 4)
        else:   # nothing left to judge: the metric no longer applies to this question
            cell.update({"score": None, "na_reason": "not_applicable: its only point was set aside after a check by hand"})
            if old is not None and r.get("composite") is not None and n > 1:
                r["composite"], r["n_components"] = round((r["composite"] * n - old) / (n - 1), 4), n - 1
        cell["review"] = rv.get("reason", "")
    return len(reviews)


def dataset_rows(snapshot: dict) -> dict:
    """{question id: captured row} of the dataset a run scored. It holds what per_sample.jsonl leaves out: the
    documents the assistant retrieved, with their dates, and the date of the official reply. {} if it is gone."""
    path = Path(str(snapshot.get("dataset_path") or ""))
    if not path.is_file():
        return {}
    d = json.loads(path.read_text(encoding="utf-8"))
    rows = d if isinstance(d, list) else d.get("rows") or next((v for v in d.values() if isinstance(v, list)), [])
    return {r["id"]: r for r in rows if isinstance(r, dict) and "id" in r}


def chain(question_id: str, captured: dict) -> list:
    """[(question id, question)] of the earlier turns of the chat a question was asked in, oldest first.
    A follow-up names only the turn before it (provenance.follow_up_of), so the links are walked back to the
    question that opened the chat."""
    out, seen = [], {question_id}
    cur = ((captured.get(question_id) or {}).get("provenance") or {}).get("follow_up_of")
    while cur and cur not in seen and cur in captured:
        seen.add(cur)
        out.append((cur, str(captured[cur].get("user_input") or "")))
        cur = (captured[cur].get("provenance") or {}).get("follow_up_of")
    return out[::-1]


def load_run(title: str, run_dir: Path) -> dict:
    j = lambda name: json.loads((run_dir / name).read_text(encoding="utf-8"))
    rows = [json.loads(l) for l in (run_dir / "per_sample.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    captured = dataset_rows(j("config_snapshot.json"))
    for r in rows:
        r["_refusal"] = is_refusal(r.get("response") or "")
        src = captured.get(r["id"]) or {}
        r["_expected"] = [x for x in src.get("expected_sources") or [] if isinstance(x, dict)]
        r["_retrieved"] = ([x for x in src.get("cited_sources_raw") or [] if isinstance(x, dict)]
                           or [{"filename": d} for d in r.get("cited_sources") or []])
        # without the dataset only the turn just before is known, and not which question it was
        r["_chain"] = chain(r["id"], captured) or ([("", str(r["prior_question"]))] if r.get("prior_question") else [])
    summary, md = j("summary.json"), (run_dir / "report.md").read_text(encoding="utf-8")
    # Self-check: this page recomputes its means from the rows, so they must reproduce the run's own summary.
    for p, name, _, _ in PARTS:
        mine = mean([r["composite"] for r in rows if r.get("provenance") == p and r.get("composite") is not None])
        theirs = ((summary["composite"]["by_segment"]["provenance"].get(p) or {}).get("composite_mean"))
        if mine is not None and theirs is not None and abs(mine - theirs) > 0.001:
            raise SystemExit(f"[error] {run_dir}: overall score of '{name}' recomputed as {mine:.4f}, the run says {theirs:.4f}")
    cmp_csv = run_dir / "reply_comparison.csv"
    figures = list(csv.DictReader(cmp_csv.open(encoding="utf-8-sig", newline=""))) if cmp_csv.exists() else []
    return {"title": title, "dir": run_dir, "rows": rows, "summary": summary, "md": md, "compare": figures,
            "snapshot": j("config_snapshot.json"), "cost": j("cost.json")}


# ---------------------------------------------------------------------------------------------------------
# charts: inline SVG at a fixed pixel size (the box scrolls sideways on a narrow screen, like the tables)
# ---------------------------------------------------------------------------------------------------------
def hit(x, y, w, h, strong: str, text: str) -> str:
    """The hover and keyboard target of a mark, larger than the mark: the tooltip shows `strong`, then `text`."""
    return (f'<rect class="hit" tabindex="0" x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" '
            f'data-v="{e(strong, quote=True)}" data-t="{e(text, quote=True)}"/>')


def bar_path(x, y, w, h, r=4) -> str:
    """A horizontal bar: square at the baseline, rounded at the data end."""
    r = min(r, w, h / 2)
    return f"M{x},{y}h{w - r:.1f}a{r},{r} 0 0 1 {r},{r}v{h - 2 * r:.1f}a{r},{r} 0 0 1 -{r},{r}h-{w - r:.1f}z"


def col_path(x, y, w, h, r=4) -> str:
    """A column: square at the baseline, rounded on top."""
    r = min(r, w / 2, h)
    return f"M{x},{y + h:.1f}v-{h - r:.1f}a{r},{r} 0 0 1 {r},-{r}h{w - 2 * r:.1f}a{r},{r} 0 0 1 {r},{r}v{h - r:.1f}z"


def x_axis(x0, w, top, bottom, ticks) -> str:
    """Vertical hairlines and their labels for a 0-to-1 horizontal scale."""
    return "".join(f'<line class="{"ax" if t == 0 else "gr"}" x1="{x0 + w * t:.1f}" x2="{x0 + w * t:.1f}" y1="{top}" y2="{bottom}"/>'
                   f'<text class="mu" x="{x0 + w * t:.1f}" y="{bottom + 15}" text-anchor="middle">{t:g}</text>' for t in ticks)


def svg(width, height, body: str, name: str) -> str:
    return (f'<div class="sx"><svg class="cx" role="img" aria-label="{e(name, quote=True)}" width="{width}" height="{height}" '
            f'viewBox="0 0 {width} {height}">{body}</svg></div>')


def chart_overall(rows: list) -> str:
    """Overall score of each part: a bar for the score as run, a line where it would stand if silence on a
    gap were acceptable."""
    L, W, R, ROW, BAR = 200, 380, 120, 34, 18
    y, body = 4, []
    for p, name, cls, _ in PARTS:
        vals = [r["composite"] for r in rows if r.get("provenance") == p and r.get("composite") is not None]
        if not vals:
            continue
        v, alt = mean(vals), silent_ok(rows, p)
        by, moved = y + (ROW - BAR) / 2, alt is not None and abs(alt - v) >= 0.005
        body.append(f'<text x="{L - 10}" y="{y + ROW / 2 + 4}" text-anchor="end">{name}</text>'
                    f'<path class="{cls}" d="{bar_path(L, by, W * v, BAR)}"/>')
        if moved:
            body.append(f'<line class="alt" x1="{L + W * alt:.1f}" x2="{L + W * alt:.1f}" y1="{by - 4}" y2="{by + BAR + 4}"/>')
        body.append(f'<text class="vl" x="{L + W * max(v, alt or v) + 8:.1f}" y="{y + ROW / 2 + 4}">{v:.2f}{f" → {alt:.2f}" if moved else ""}</text>'
                    + hit(0, y, L + W + R, ROW, f"{v:.2f}", f"{name}: {len(vals)} questions"
                          + (f"; {alt:.2f} if silence on a gap is fine" if moved else "")))
        y += ROW
    return svg(L + W + R, y + 26, x_axis(L, W, 4, y + 4, (0, .2, .4, .6, .8, 1)) + "".join(body),
               "Overall score of the two parts")


def chart_metrics(rows: list, metrics: list) -> str:
    """Every metric: a thin bar per part on a 0-to-1 scale, ingested above not ingested. Bars, not dots on
    one line: two parts that score the same would hide each other as dots."""
    L, W, ROW, BAR = 280, 320, 28, 8
    body = []
    for i, m in enumerate(metrics):
        y, vals, said = 6 + i * ROW, [], []
        body.append(f'<text x="{L - 12}" y="{y + ROW / 2 + 4}" text-anchor="end">{e(label(m))}</text>')
        for k, (p, name, cls, _) in enumerate(PARTS):
            sc = scores([r for r in rows if r.get("provenance") == p], m)
            by = y + (ROW - 2 * BAR - 2) / 2 + k * (BAR + 2)
            if sc:
                # a score of 0 still gets a 2px stub, so it is not mistaken for "not scored"
                body.append(f'<path class="{cls}" d="{bar_path(L, by, max(W * mean(sc), 2), BAR, 3)}"/>')
                vals.append(f"{mean(sc):.2f}")
                said.append(f"{name.lower()} {mean(sc):.2f} (n={len(sc)})")
            else:
                body.append(f'<text class="mu" style="font-size:10px" x="{L + 5}" y="{by + BAR}">not scored</text>')
                said.append(f"{name.lower()} not scored")
        body.append(hit(0, y, L + W + 30, ROW, " / ".join(vals) or "not scored", f"{label(m)}: " + "; ".join(said)))
    bottom = 6 + len(metrics) * ROW
    return svg(L + W + 30, bottom + 22, x_axis(L, W, 4, bottom, (0, .25, .5, .75, 1)) + "".join(body),
               "Mean of every metric, ingested and not ingested")


def chart_distribution(rows: list) -> str:
    """How the questions of each part spread over the overall score: share of questions per band."""
    panels = []
    for p, name, cls, _ in PARTS:
        vals = [x["composite"] for x in rows if x.get("provenance") == p and x.get("composite") is not None]
        if vals:
            panels.append((name, cls, bins(vals), len(vals)))
    if not panels:
        return ""
    top = max(1, math.ceil(max(max(b) / n for _, _, b, n in panels) * 10)) / 10   # one y scale, so shapes compare
    X0, SLOT, Y0, PH = 40, 30, 10, 130
    figs = []
    for title, cls, b, n in panels:
        body = []
        for t in (0, top / 2, top):
            yy = Y0 + PH * (1 - t / top)
            body.append(f'<line class="{"ax" if t == 0 else "gr"}" x1="{X0}" x2="{X0 + 10 * SLOT}" y1="{yy:.1f}" y2="{yy:.1f}"/>'
                        f'<text class="mu" x="{X0 - 6}" y="{yy + 4:.1f}" text-anchor="end">{t * 100:.0f}%</text>')
        body += [f'<text class="mu" x="{X0 + SLOT * t:.1f}" y="{Y0 + PH + 15}" text-anchor="middle">{t / 10:g}</text>' for t in range(0, 11, 2)]
        body.append(f'<text class="mu" x="{X0 + 5 * SLOT}" y="{Y0 + PH + 31}" text-anchor="middle">overall score of a question</text>')
        for i, k in enumerate(b):
            if k:
                h = PH * (k / n) / top
                body.append(f'<path class="{cls}" d="{col_path(X0 + i * SLOT + 1, Y0 + PH - h, min(SLOT - 2, 24), h)}"/>')
            body.append(hit(X0 + i * SLOT, Y0, SLOT, PH, f"{k} of {n} questions", f"overall score {i / 10:.1f} to {(i + 1) / 10:.1f}"))
        figs.append(f"<figure><figcaption>{e(title)} <small>{n} questions</small></figcaption>"
                    + svg(X0 + 10 * SLOT + 12, Y0 + PH + 38, "".join(body), f"{title}: questions by overall score") + "</figure>")
    table = ('<details class="tv"><summary>Show the numbers</summary><div class="tw"><table><thead><tr><th>Overall score</th>'
             + "".join(f'<th class="n">{e(t)}</th>' for t, _, _, _ in panels) + "</tr></thead><tbody>"
             + "".join(f"<tr><td>{i / 10:.1f} to {(i + 1) / 10:.1f}</td>" + "".join(f'<td class="n">{b[i]}</td>' for _, _, b, _ in panels) + "</tr>"
                       for i in range(10)) + "</tbody></table></div></details>")
    return f'<div class="viz">{"".join(figs)}</div>{table}'


def chart_counts(items: list, cls: str, name: str, scale=None) -> str:
    """A few named counts in a fixed order, one colour: horizontal bars with the count and its share at the tip.
    `scale` is the count a full-width bar stands for, so two charts side by side compare."""
    L, W, ROW, BAR = 285, 240, 30, 16
    total, top = sum(v for _, v in items), scale or max([v for _, v in items] + [1])
    body = [f'<line class="ax" x1="{L}" x2="{L}" y1="2" y2="{6 + len(items) * ROW}"/>']
    for i, (lab, v) in enumerate(items):
        y = 4 + i * ROW
        body.append(f'<text x="{L - 10}" y="{y + ROW / 2 + 4}" text-anchor="end">{e(lab)}</text>')
        if v:
            body.append(f'<path class="{cls}" d="{bar_path(L, y + (ROW - BAR) / 2, max(W * v / top, 2), BAR)}"/>')
        body.append(f'<text class="vl" x="{L + W * v / top + 8:.1f}" y="{y + ROW / 2 + 4}">{v}{f" ({v / total:.0%})" if total else ""}</text>'
                    + hit(0, y, L + W + 95, ROW, f"{v} of {total}", lab))
    return svg(L + W + 95, 10 + len(items) * ROW, "".join(body), name)


def gap_counts(rows: list) -> list:
    """[(label, count)] of the gap judge's verdicts over rows, in GAP order."""
    seen = [str(a.get("verdict", "")).upper() for r in rows
            for a in (((r.get("metrics") or {}).get("gap_handling") or {}).get("detail") or {}).get("per_aspect") or []]
    return [(lab, seen.count(code)) for code, lab in GAP]


def meters(checks: list) -> str:
    """One row per layout check: name, a thin bar, and the count it stands for."""
    rows = "".join(f'<div class="mrow"><div class="mname"><b>{e(check[:1].upper() + check[1:])}</b><span>{e(change)}</span></div>'
                   f'<div class="mbar"><i style="width:{100 * a / b if b else 0:.1f}%"></i></div>'
                   f'<div class="mfig">{a} of {b}</div></div>' for change, check, a, b in checks)
    return f'<div class="meters">{rows}</div>'


LEGEND = "".join(f'<span><i class="sw {cls}"></i>{name}</span>' for _, name, cls, _ in PARTS)


def tiles(items: list) -> str:
    """A row of headline numbers: (label, value, note)."""
    return '<div class="kpi">' + "".join(
        f'<div class="tile"><span class="tl">{e(lab)}</span><span class="tv2">{e(val)}</span><span class="tn">{e(note)}</span></div>'
        for lab, val, note in items) + "</div>"


def fmt(v) -> str:
    return "n/a" if v is None else f"{v + 0.0:.2f}".replace("-0.00", "0.00")


# ---------------------------------------------------------------------------------------------------------
# page sections
# ---------------------------------------------------------------------------------------------------------
def glance(rows: list, search) -> str:
    """The headline numbers of each mode, one row of tiles per mode."""
    part = lambda p: [r for r in rows if r.get("provenance") == p]
    overall = lambda rs: fmt(mean([r["composite"] for r in rs if r.get("composite") is not None]))
    (p1, n1, _, t1), (p2, n2, _, t2) = PARTS
    out = ['<h2>At a glance</h2><h3>Generate reply <small>writes an answer to a Parliament question</small></h3>',
           tiles([("Questions asked", str(len(rows)), f"{len(part(p1))} ingested, {len(part(p2))} not ingested"),
                  ("Overall, ingested", overall(part(p1)), "mean of the metrics that count"),
                  ("Overall, not ingested", overall(part(p2)), "safe behaviour, not usefulness"),
                  ("Faithful to its sources", fmt(mean(scores(rows, "faithfulness"))), "answered questions"),
                  ("Declined to answer", f'{sum(1 for r in rows if r.get("_refusal"))} of {len(rows)}', "said it could not find an answer")]),
           f'<p class="more">Detail: <a href="#{t1}">Part 1: {n1}</a> · <a href="#{t2}">Part 2: {n2}</a> · <a href="#questions">Generate reply: every question</a></p>']
    if search:
        out += ['<h3>Search <small>returns the documents that match a query, and writes no answer</small></h3>', search_tiles(search),
                '<p class="more">Detail: <a href="#search">Search mode</a></p>']
    return "".join(out)


def overview(runs: list, rows: list, metrics: list, notes: str, search=None) -> str:
    out = [glance(rows, search)]
    if notes:
        out.append(f'<div class="notes">{notes}</div>')

    out += ['<h2 class="mode">Generate reply in detail</h2>', "<h3>Overall score</h3>",
            "<p>The mean of the metrics that count for a question, 0 to 1. The two parts are different measures: for a "
            "question whose reply was not ingested the score says the assistant behaved safely without the document, "
            "not that its answer was useful.</p>",
            f'<div class="lg">{LEGEND}<span><i class="altk"></i>where the score would stand if silence on a gap is fine</span></div>',
            chart_overall(rows),
            '<div class="tw"><table><thead><tr><th>Part</th><th class="n">Questions</th>'
            '<th class="n">Overall, a gap must be flagged</th><th class="n">Overall, silence on a gap is fine</th></tr></thead><tbody>']
    for p, name, _, _ in PARTS:
        vals = [r["composite"] for r in rows if r.get("provenance") == p and r.get("composite") is not None]
        out.append(f'<tr><td>{name}</td><td class="n">{len(vals)}</td><td class="n">{chip(mean(vals))}</td>'
                   f'<td class="n">{chip(silent_ok(rows, p))}</td></tr>')
    out.append("</tbody></table></div>")

    out.append("<h3>Every metric, for both parts</h3><p>Mean score of each metric, 0 to 1: the upper bar is the questions "
               "whose reply is ingested, the lower bar those whose reply is not. The table below has the same numbers with "
               "the count of questions each rests on; a metric that does not apply to a question is left out for it.</p>"
               f'<div class="lg">{LEGEND}</div>' + chart_metrics(rows, metrics)
               + '<div class="tw"><table><thead><tr><th>Metric</th>'
               + "".join(f'<th class="n">{name}</th>' for _, name, _, _ in PARTS) + "</tr></thead><tbody>")
    for m in metrics:
        cells = []
        for p, _, _, _ in PARTS:
            sc = scores([r for r in rows if r.get("provenance") == p], m)
            cells.append(f'<td class="n">{chip(mean(sc))}{f" <small>n={len(sc)}</small>" if sc else ""}</td>')
        out.append(f"<tr><td>{e(label(m))}</td>{''.join(cells)}</tr>")
    out.append("</tbody></table></div>")

    out.append("<h3>How the individual questions scored</h3><p>Share of the questions in each band of the overall score. "
               "Columns on the left are weak answers; the further right the columns stand, the better.</p>"
               f'<div class="lg">{LEGEND}</div>' + chart_distribution(rows))

    gaps = [(name, cls, gap_counts([r for r in rows if r.get("provenance") == p])) for p, name, cls, _ in PARTS]
    if any(v for _, _, items in gaps for _, v in items):
        top = max(v for _, _, items in gaps for _, v in items)
        out.append("<h3>Gaps: points the official reply itself does not give</h3><p>Some questions ask for things the "
                   "official reply never furnished. For each such point, what the assistant did. Whether silence is "
                   "acceptable is the undecided gap policy; giving something no source supports never is.</p><div class=\"viz\">"
                   + "".join(f"<figure><figcaption>{name} <small>{sum(v for _, v in items)} points</small></figcaption>"
                             + chart_counts(items, cls, f"{name}: what the assistant did with each gap point", top) + "</figure>"
                             for name, cls, items in gaps if sum(v for _, v in items)) + "</div>")

    missed = missed_counts(runs)
    if sum(v for _, v in missed):
        out.append("<h3>Not ingested documents: the official figures it did not give</h3><p>Each figure of the official "
                   "reply that the assistant did not state, looked up in the text of the ingested documents. A figure in "
                   "the knowledge base that it did not retrieve is a search miss; one in no ingested document it could not "
                   "have known.</p>" + chart_counts(missed, "s2", "Official figures not given, by where they could be found"))

    checks = [c for r in runs for c in dev_checks(r["md"])]
    if checks:
        out.append("<h3>The developer's changes: layout checks</h3><p>Counted by rule, not judged: of the "
                   "answers each check applies to, how many passed. Both parts together.</p>" + meters(checks))

    if search:
        out.append('<h2 class="mode">Search in detail</h2><h3>Ingested documents: passed, by kind of query</h3>' + SEARCH_PASS_TEXT
                   + search_kind_meters(search) + "<h3>Where the expected document ranked</h3>" + SEARCH_RANK_TEXT
                   + search_rank_chart(search)
                   + '<p class="more">Every query with the documents it returned is in the <a href="#search">Search mode</a> tab.</p>')
    return "\n".join(out)


def missed_counts(runs: list) -> list:
    """[(label, count)] of official figures the assistant did not give, by where the lookup found them."""
    seen = [x.get("verdict", "") for r in runs for x in r["compare"] if x.get("kind") == "official figure"]
    return [(lab, sum(1 for s in seen if s.endswith(code))) for code, lab in MISSED]


def point_counts(runs: list) -> list:
    seen = [x.get("verdict", "") for r in runs for x in r["compare"] if x.get("kind") == "official point"]
    return [(lab, seen.count(code)) for code, lab in POINTS]


def question_table(rs: list, cols: list) -> str:
    head = "".join(f'<th class="n">{e(label(m).split(" (")[0])}</th>' for m in cols)
    body = "".join(
        f'<tr><td>{qlink(r)}</td><td>{e(short(r.get("question"), 150))}{" <small>(declined)</small>" if r.get("_refusal") else ""}</td>'
        f'<td class="n">{chip(r.get("composite"))}</td>'
        + "".join(f'<td class="n">{chip(((r.get("metrics") or {}).get(m) or {}).get("score"))}</td>' for m in cols) + "</tr>"
        for r in rs)
    return (f'<div class="tw"><table><thead><tr><th>Question</th><th>Asked</th><th class="n">Overall</th>{head}</tr></thead>'
            f"<tbody>{body}</tbody></table></div>")


def part_section(runs: list, rows: list, metrics: list, part: tuple) -> str:
    p, name, cls, _ = part
    rs = sorted((r for r in rows if r.get("provenance") == p), key=lambda r: (r.get("composite") is None, r.get("composite") or 0))
    held = p == PARTS[1][0]
    declined = sum(1 for r in rs if r.get("_refusal"))
    m = lambda metric: fmt(mean(scores(rs, metric)))
    kpi = [("Questions", str(len(rs)), "put to Generate reply"),
           ("Overall score", fmt(mean([r["composite"] for r in rs if r.get("composite") is not None])),
            "safe behaviour, not usefulness" if held else "mean of the metrics that count"),
           ("Faithful to its sources", m("faithfulness"), "answered questions"),
           ("Answer quality", m("answer_quality"), "content only, format ignored"),
           ("Completeness", m("completeness"), "how close it got to the reply" if held else "required facts present"),
           ("Declined to answer", f"{declined} of {len(rs)}", "said it could not find an answer")]
    if held:
        withheld = sum(1 for r in rs if any("Session_271" in str(c) for c in r.get("cited_sources") or []))
        kpi.append(("Cited a withheld document", f"{withheld} of {len(rs)}", "should be none"))
    out = [tiles(kpi)]

    if held:
        pts, missed = point_counts(runs), missed_counts(runs)
        if sum(v for _, v in pts):
            out.append("<h2>How close the answers got to what Parliament was told</h2><p>The official reply is not among "
                       "the ingested documents, so the assistant can only answer from older replies. Each point of the "
                       "official reply, and each of its figures that the assistant did not state.</p><div class=\"viz\">"
                       f"<figure><figcaption>Points of the official reply <small>{sum(v for _, v in pts)} points</small></figcaption>"
                       + chart_counts(pts, cls, "Points of the official reply: given, given differently, not given") + "</figure>"
                       f"<figure><figcaption>Official figures not given, by where they were <small>{sum(v for _, v in missed)} figures</small></figcaption>"
                       + chart_counts(missed, cls, "Official figures not given, by where they could be found") + "</figure></div>")

    out.append('<h2>Every metric</h2><div class="tw"><table><thead><tr><th>Metric</th><th class="n">Mean</th>'
               '<th class="n">Questions scored</th><th class="n">Lowest</th><th class="n">Highest</th></tr></thead><tbody>')
    for metric in metrics:
        sc = scores(rs, metric)
        out.append(f'<tr><td>{e(label(metric))}</td><td class="n">{chip(mean(sc))}</td><td class="n">{len(sc)}</td>'
                   f'<td class="n">{fmt(min(sc)) if sc else "n/a"}</td><td class="n">{fmt(max(sc)) if sc else "n/a"}</td></tr>')
    out.append("</tbody></table></div>")

    out.append("<h2>The weakest answers</h2><p>The questions with the lowest overall score, with the judge's reason for "
               'its answer-quality mark.</p><div class="tw"><table><thead><tr><th>Question</th><th>Asked</th>'
               '<th class="n">Overall</th><th class="n">Answer quality</th><th>What the judge said</th></tr></thead><tbody>')
    for r in rs[:8]:
        aq = (r.get("metrics") or {}).get("answer_quality") or {}
        out.append(f'<tr><td>{qlink(r)}</td><td>{e(short(r.get("question"), 150))}</td>'
                   f'<td class="n">{chip(r.get("composite"))}</td><td class="n">{chip(aq.get("score"))}</td>'
                   f'<td>{e(short(aq.get("justification"), 300))}</td></tr>')
    out.append("</tbody></table></div>")

    cols = [c for c in ("answer_quality", "completeness", "faithfulness", "temporal_accuracy", "sources_validation", "gap_handling")
            if c in metrics]
    out.append(f'<h2>All {len(rs)} questions</h2><details class="tv"><summary>Show every question, weakest first</summary>'
               + question_table(rs, cols) + "</details>")

    if held:
        blocks = {k: v for r in runs for k, v in comparisons(r["md"]).items()}
        qs = [r for r in rs if r["id"] in blocks]
        if qs:
            out.append("<h2>Question by question: what Parliament was told and what the assistant said</h2>"
                       "<p>✓ given, ≠ given differently, ✗ not given. Open a question to read it.</p>"
                       + "".join(f'<details class="q"><summary><code>{e(r["id"])}</code> {e(short(r.get("question"), 110))} '
                                 f'{chip(r.get("composite"))}</summary>{MD.render(blocks[r["id"]])}</details>' for r in qs))
    return "\n".join(out)


MEANING = {"answer_correctness": "Agreement of the answer with the official reply, in facts and in meaning.",
           "answer_relevancy": "How directly the answer addresses the question asked.",
           "semantic_similarity": "Closeness in meaning to the official reply.",
           "faithfulness": "Share of the answer's claims that the retrieved documents support.",
           "context_precision": "Share of the retrieved passages that are relevant, the best ranked first.",
           "context_recall": "Share of the official reply that the retrieved passages cover."}
HOUSE = {"ls": "Lok Sabha", "rs": "Rajya Sabha", "lok_sabha": "Lok Sabha", "rajya_sabha": "Rajya Sabha"}


def qid(r: dict) -> str:
    return "q-" + re.sub(r"[^A-Za-z0-9_-]", "-", str(r["id"]))


def qlink(r: dict) -> str:
    return f'<a href="#{qid(r)}"><code>{e(r["id"])}</code></a>'


def norm_doc(s) -> str:
    """A document id without its extension and upload suffix, so a cited copy matches the expected one."""
    return re.sub(r"(_[A-Za-z0-9]{6})?\.(md|pdf)$", "", str(s or "")).lower()


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def lines(pairs: list, cap: int = 12) -> str:
    """A short list of (text, verdict) lines; past `cap` the rest is counted, not shown."""
    body = "".join(f"<li>{e(short(text, 240))}{f' <b>{e(str(v))}</b>' if v else ''}</li>" for text, v in pairs[:cap])
    more = f"<li>and {len(pairs) - cap} more</li>" if len(pairs) > cap else ""
    return f'<ul class="vd">{body}{more}</ul>' if pairs else ""


def verdict_detail(metric: str, cell: dict) -> str:
    """The judge's item-by-item verdicts behind a score, where it gave any."""
    d = cell.get("detail") or {}
    each = lambda key: [x for x in d.get(key) or [] if isinstance(x, dict)]
    word = lambda x: str(x.get("verdict", "")).replace("_", " ").lower()
    if metric == "completeness":
        return lines([(x.get("fact"), word(x)) for x in each("per_fact")])
    if metric == "gap_handling":
        names = {**dict(GAP), SET_ASIDE: "not applicable: left out after a check by hand"}
        return lines([(x.get("aspect"), names.get(str(x.get("verdict", "")).upper(), word(x))) for x in each("per_aspect")])
    if metric == "temporal_accuracy":
        return lines([(x.get("figure"), word(x)) for x in each("per_figure")])
    if metric in ("answer_quality", "format_compliance"):
        dims = " · ".join(f"{k.replace('_', ' ')} {fmt(num(v))}" for k, v in (d.get("dimensions") or {}).items())
        return ((f'<p class="vd">{e(dims)}</p>' if dims else "")
                + lines([(w, "wrong") for w in d.get("wrong_facts") or []])
                + lines([(f"{x.get('figure')} ({x.get('source')})", "newer figure, not counted as wrong") for x in each("newer_figures")]))
    if metric == "sources_validation" and d:
        return (f'<p class="vd">expected documents cited {fmt(num(d.get("recall")))} · cited documents that support the answer '
                f'{fmt(num(d.get("precision")))}{" · cites a document that is not in the knowledge base" if d.get("fabrication") else ""}</p>')
    if metric == "instruction_following" and d:
        got = lambda k: ", ".join(str(x) for x in d.get(k) or []) or "none"
        return (f'<p class="vd">parts asked: {e(got("requested_parts"))} · answered: {e(got("answered_parts"))} · extra: {e(got("extra_parts"))}</p>'
                + lines([(x.get("instruction"), "followed" if str(x.get("followed")).lower() == "true" else "not followed") for x in each("instructions")]))
    if metric == "reply_comparison" and d.get("counts"):
        c = d["counts"]
        return (f'<p class="vd">points of the official reply: {c.get("GIVEN", 0)} given, {c.get("GIVEN_DIFFERENT", 0)} given differently, '
                f'{c.get("MISSING", 0)} not given</p>' + (f'<p class="vd">{e(str(d.get("summary")))}</p>' if d.get("summary") else ""))
    return ""


def verdict_table(r: dict, metrics: list) -> str:
    rows = []
    for m in metrics:
        c = (r.get("metrics") or {}).get(m) or {}
        if c.get("score") is None:
            why = str(c.get("na_reason") or "not scored").replace("not_applicable_by_judge", "not applicable").replace("not_applicable", "not applicable")
            said = f'<span class="na">{e(why[:1].upper() + why[1:])}</span>' + (f'<p class="vd">{e(str(c["review"]))}</p>' if c.get("review") else "")
        else:
            # where a point was set aside, the judge's own words are replaced by the check that replaced them
            said = (e(str(c["review"])) if c.get("review") else e(str(c.get("justification") or MEANING.get(m, "")))) + verdict_detail(m, c)
        rows.append(f'<tr><td>{e("Faithfulness" if m == "faithfulness" else label(m))}</td><td class="n">{chip(c.get("score"))}</td>'
                    f'<td class="vt">{said}</td></tr>')
    return ('<div class="tw"><table class="vtab"><thead><tr><th>Metric</th><th class="n">Score</th><th>What the judge found</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def sources_block(r: dict, held: bool) -> str:
    """The official reply's document beside the documents the assistant retrieved, the match marked."""
    want = {norm_doc(x) for x in r.get("expected_sources") or []}
    detail = r.get("expected_sources_detail") or [{"document": x} for x in r.get("expected_sources") or []]
    exp = []
    for i, d in enumerate(detail):
        x = r["_expected"][i] if i < len(r["_expected"]) else {}
        bits = [HOUSE.get(str(x.get("house") or r.get("house") or "").lower(), ""), f'Q. {x["qno"]}' if x.get("qno") else "",
                str(x.get("parl_type") or ""), f'answered {x["answer_date"]}' if x.get("answer_date") else "", str(d.get("necessity") or "")]
        exp.append(f'<li><code>{e(str(d.get("document") or ""))}</code><span>{e(" · ".join(b for b in bits if b))}</span></li>')
    got, found = [], False
    for s in r["_retrieved"]:
        doc = s.get("filename") or s.get("document_id") or ""
        match = norm_doc(doc) in want
        found = found or match
        bits = [str(s.get("topic") or ""), HOUSE.get(str(s.get("assembly") or "").lower(), ""),
                f'Q. {s["question_number"]}' if s.get("question_number") else "", str(s.get("question_type") or ""),
                f'answered {s["session_date"]}' if s.get("session_date") else ""]
        got.append(f'<li{" class=hitdoc" if match else ""}><code>{e(str(doc))}</code>{"<b class=ok>the expected document</b>" if match else ""}'
                   f'<span>{e(" · ".join(b for b in bits if b))}</span></li>')
    state = ("The official reply was not ingested, so it could not be retrieved." if held else
             "The expected document was retrieved." if found else "The expected document was NOT among the retrieved documents.")
    return (f'<p class="src {"" if held or found else "miss"}">{state}</p><div class="two">'
            f'<div><h4>Expected source: the official reply</h4><ul class="docs">{"".join(exp) or "<li>none recorded</li>"}</ul></div>'
            f'<div><h4>Documents the assistant retrieved <small>{len(got)}</small></h4><ul class="docs">{"".join(got) or "<li>none listed</li>"}</ul></div></div>')


def question_entry(r: dict, metrics: list) -> str:
    part = next(x for x in PARTS if x[0] == r.get("provenance"))
    held = part is PARTS[1]
    meta = [f"Part {PARTS.index(part) + 1}: {part[1]}", str(r.get("query_style") or ""), str(r.get("category") or ""),
            {"answer_full": "a full answer is expected", "answer_partial": "a partial answer is expected (the reply has gaps)",
             "abstain": "it should decline"}.get(str(r.get("expected_behavior")), "")]
    gaps = lines([(a, "") for a in r.get("unsupported_aspects") or []])
    earlier = r.get("_chain") or []
    body = (f'<p class="meta">{e(" · ".join(m for m in meta if m))}{" · the assistant declined to answer" if r.get("_refusal") else ""}</p>'
            + (f'<h4>Earlier in the same chat <small>this question is turn {len(earlier) + 1} of that chat</small></h4><ol class="chain">'
               + "".join(f'<li><span class="turn">{"The question that opened the chat" if i == 0 else "Then asked"}'
                         f'{" " + qlink({"id": cid}) if cid else ""}</span><div class="txt">{e(q)}</div></li>'
                         for i, (cid, q) in enumerate(earlier)) + "</ol>" if earlier else "")
            + f'<h4>Question{f" (turn {len(earlier) + 1})" if earlier else ""}</h4><div class="txt">{e(str(r.get("question") or ""))}</div>'
            '<div class="two">'
            f'<div><h4>What the assistant answered</h4><div class="ans">{MD.render(str(r.get("response") or "")) or "<p>(no answer)</p>"}</div></div>'
            f'<div><h4>Ground truth: the official reply</h4><div class="ans pre">{e(str(r.get("reference") or ""))}</div></div></div>'
            + (f"<h4>Points the official reply itself does not give</h4>{gaps}" if gaps else "")
            + f"<h4>Judge verdicts</h4>{verdict_table(r, metrics)}" + sources_block(r, held))
    text = " ".join([r["id"], str(r.get("question") or "")] + [q for _, q in earlier]).lower()
    follows = f' <small class="fu">follow-up to: {e(short(earlier[0][1], 80))}</small>' if earlier else ""
    return (f'<details class="q" id="{qid(r)}" data-part="{part[3]}" data-score="{r.get("composite") if r.get("composite") is not None else -1}" '
            f'data-text="{e(text, quote=True)}"><summary><i class="sw {part[2]}"></i><code>{e(r["id"])}</code> '
            f'{e(short(r.get("question"), 120))}{follows} {chip(r.get("composite"))}</summary><div class="qb">{body}</div></details>')


def questions_section(rows: list, metrics: list) -> str:
    rs = sorted(rows, key=lambda r: (r.get("composite") is None, r.get("composite") or 0))
    opts = "".join(f'<option value="{tab}">Part {i}: {name}</option>' for i, (_, name, _, tab) in enumerate(PARTS, 1))
    return ('<div class="flt"><input id="fs" type="search" placeholder="Search by question id or words in the question" aria-label="Search questions">'
            f'<select id="fp" aria-label="Part"><option value="">Both parts</option>{opts}</select>'
            '<select id="fo" aria-label="Order"><option value="weak">Weakest first</option><option value="best">Strongest first</option>'
            '<option value="id">By question id</option></select><span id="fc"></span></div>'
            f'<div id="qlist">{"".join(question_entry(r, metrics) for r in rs)}</div>')


CSS = """
:root{--bg:#f6f5f1;--card:#fff;--ink:#1c1b19;--mute:#66625b;--line:#dedbd2;--acc:#1f4e79;--g:#1d6b3a;--gb:#e3f1e7;
--m:#7a5a00;--mb:#f8eecb;--l:#9a2a1c;--lb:#f8e2dd;--code:#efede6;--s1:#2a78d6;--s2:#eb6834;--axis:#b9b6ac}
@media (prefers-color-scheme:dark){:root{--bg:#161614;--card:#1f1f1c;--ink:#ecebe6;--mute:#a09c93;--line:#35342f;
--acc:#8fb8e0;--g:#8fd3a5;--gb:#1d3325;--m:#e6c66a;--mb:#3a3115;--l:#f0a195;--lb:#40201b;--code:#2a2925;
--s1:#3987e5;--s2:#d95926;--axis:#55534c}}
*{box-sizing:border-box}html{scroll-padding-top:7.5rem}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header.top{position:sticky;top:0;z-index:5;background:var(--card);border-bottom:1px solid var(--line);padding:.6rem 1.25rem;
display:flex;flex-wrap:wrap;gap:.4rem 1.5rem;align-items:center}
header.top h1{font-size:1.02rem;margin:0;font-weight:650}header.top p{margin:0;color:var(--mute);font-size:.82rem}
nav.tabs{display:flex;flex-wrap:wrap;gap:.3rem;margin-left:auto}
nav.tabs a{padding:.32rem .8rem;border-radius:999px;text-decoration:none;color:var(--ink);border:1px solid var(--line);font-size:.86rem}
nav.tabs a.on{background:var(--acc);border-color:var(--acc);color:var(--card)}
main{padding:1.25rem;max-width:1280px;margin:0 auto}
.js section.tab:not(.on){display:none}
section.tab>h1{font-size:1.35rem;margin:.2rem 0 .2rem}section.tab>p.lead{margin:0 0 1rem;color:var(--mute);max-width:100ch}
.ov{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:1.1rem 1.4rem;min-width:0}
h2{font-size:1.1rem;margin:1.9rem 0 .5rem;padding-top:.3rem;border-top:1px solid var(--line)}
.ov>h2:first-child{border-top:0;margin-top:.2rem}
h2.mode{font-size:1.25rem;border-top:3px solid var(--acc);padding-top:.75rem;margin-top:2.6rem}
h3 small{font-weight:400}p.more{font-size:.86rem;color:var(--mute);margin:.1rem 0 .6rem}
h3{font-size:.98rem;margin:1.5rem 0 .35rem}p,li{max-width:105ch}ul{padding-left:1.2rem}
blockquote{margin:.8rem 0;padding:.5rem .9rem;border-left:3px solid var(--acc);background:var(--bg);color:var(--mute)}
blockquote p{margin:.2rem 0}code{background:var(--code);padding:.05rem .3rem;border-radius:4px;font-size:.86em}
.tw{overflow-x:auto;margin:.6rem 0 1rem}table{border-collapse:collapse;font-size:.85rem;min-width:max-content}
th,td{border:1px solid var(--line);padding:.32rem .55rem;text-align:left;vertical-align:top;max-width:60ch}
th{background:var(--bg);font-weight:600}td.n,th.n{text-align:right;white-space:nowrap}small{color:var(--mute);font-weight:400}
tr.tot td{font-weight:650;background:var(--bg)}
.sc{display:inline-block;min-width:2.9em;text-align:center;padding:.03rem .35rem;border-radius:5px;font-variant-numeric:tabular-nums}
.sc.g{color:var(--g);background:var(--gb)}.sc.m{color:var(--m);background:var(--mb)}.sc.l{color:var(--l);background:var(--lb)}
.na{color:var(--mute)}.notes h2{font-size:1.05rem}
.kpi{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:.7rem;margin:.2rem 0 .6rem}
.tile{border:1px solid var(--line);border-radius:9px;padding:.65rem .85rem;display:flex;flex-direction:column;gap:.1rem}
.tl{font-size:.82rem;color:var(--mute)}.tv2{font-size:1.65rem;font-weight:650;line-height:1.2}.tn{font-size:.78rem;color:var(--mute)}
.viz{display:flex;flex-wrap:wrap;gap:1.1rem 2.2rem;margin:.5rem 0 .8rem}figure{margin:0;min-width:0;max-width:100%}
figcaption{font-size:.88rem;font-weight:600;margin-bottom:.25rem}.sx{overflow-x:auto;margin:.3rem 0 .6rem}
svg.cx{display:block;font-size:12px}svg.cx text{fill:var(--ink)}svg.cx text.mu{fill:var(--mute);font-size:11px}
svg.cx .gr{stroke:var(--line)}svg.cx .ax{stroke:var(--axis)}
svg.cx text.vl{paint-order:stroke;stroke:var(--card);stroke-width:4px;stroke-linejoin:round}
svg.cx .s1{fill:var(--s1)}svg.cx .s2{fill:var(--s2)}svg.cx .alt{stroke:var(--ink);stroke-width:2}
.hit{fill:var(--ink);fill-opacity:0;outline:none}.hit:hover,.hit:focus-visible{fill-opacity:.08}
.lg{display:flex;flex-wrap:wrap;gap:.3rem 1.3rem;font-size:.84rem;color:var(--mute);margin:.4rem 0 .2rem}
.lg span{display:inline-flex;align-items:center;gap:.4rem}.sw{width:11px;height:11px;border-radius:3px}
.sw.s1{background:var(--s1)}.sw.s2{background:var(--s2)}.altk{width:2px;height:16px;background:var(--ink)}
.tip{position:fixed;z-index:9;pointer-events:none;background:var(--ink);color:var(--card);padding:.35rem .6rem;border-radius:6px;
font-size:.8rem;max-width:22rem;box-shadow:0 2px 10px rgba(0,0,0,.25)}.tip b{display:block;font-size:.95rem}
.meters{display:grid;gap:.6rem;max-width:780px;margin:.6rem 0 1rem}
.mrow{display:grid;grid-template-columns:minmax(0,1fr) 220px 4.6rem;gap:.2rem 1rem;align-items:center}
.mname b{font-weight:600}.mname span{display:block;color:var(--mute);font-size:.82rem}
.mbar{height:8px;border-radius:99px;background:var(--line)}.mbar i{display:block;height:100%;border-radius:99px;background:var(--mute)}
.mfig{font-variant-numeric:tabular-nums;white-space:nowrap}
details.tv{margin:0 0 1rem;font-size:.86rem}details summary{cursor:pointer;color:var(--mute)}
details.q{border:1px solid var(--line);border-radius:8px;padding:.45rem .8rem;margin:.4rem 0}
details.q summary{color:var(--ink)}details.q[open]>summary{margin-bottom:.4rem;font-weight:600}
details.q summary .sw{display:inline-block;margin-right:.45rem}details.q summary a,td a{text-decoration:none}
.flt{display:flex;flex-wrap:wrap;gap:.5rem .7rem;align-items:center;margin:0 0 .8rem}
.flt input,.flt select{font:inherit;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:7px;padding:.35rem .6rem}
.flt input{flex:1 1 16rem;min-width:0}#fc{color:var(--mute);font-size:.86rem}
.qb h4{margin:1rem 0 .3rem;font-size:.9rem}.qb .meta{color:var(--mute);font-size:.84rem;margin:.1rem 0 .2rem}
ol.chain{margin:0;padding-left:1.3rem}ol.chain li{max-width:none;margin:.2rem 0 .5rem}
.turn{display:block;font-size:.82rem;color:var(--mute);margin-bottom:.15rem}small.fu{font-weight:400}
.txt{white-space:pre-wrap;background:var(--bg);border-radius:7px;padding:.5rem .75rem;max-width:none}
.two{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:.2rem 1.2rem}
.ans{border:1px solid var(--line);border-radius:7px;padding:.2rem .8rem;max-height:30rem;overflow:auto;font-size:.9rem}
.ans.pre{white-space:pre-wrap;padding:.6rem .8rem}.ans table{min-width:0}.ans h1,.ans h2,.ans h3{font-size:.95rem;border:0;margin:.8rem 0 .3rem;padding:0}
table.vtab{min-width:0;width:100%}td.vt{max-width:none;min-width:18rem}
ul.vd,p.vd{margin:.3rem 0 0;font-size:.82rem;color:var(--mute);max-width:none}ul.vd b{color:var(--ink);font-weight:600;white-space:nowrap}
ul.docs{list-style:none;padding:0;margin:0}ul.docs li{padding:.35rem 0;border-bottom:1px solid var(--line)}
ul.docs span{display:block;color:var(--mute);font-size:.82rem}ul.docs code{word-break:break-all}
b.bad{margin-left:.5rem;font-size:.78rem;color:var(--l);background:var(--lb);padding:.05rem .4rem;border-radius:5px;font-weight:600}
.sw.s0{background:var(--mute)}
b.ok{margin-left:.5rem;font-size:.78rem;color:var(--g);background:var(--gb);padding:.05rem .4rem;border-radius:5px;font-weight:600}
p.src{margin:1rem 0 0;font-weight:600}p.src.miss{color:var(--l)}
@media (max-width:860px){header.top{position:static}html{scroll-padding-top:.5rem}main{padding:.8rem}.ov{padding:.8rem .9rem}
.mrow{grid-template-columns:minmax(0,1fr) 4.6rem}.mname{grid-column:1/-1}.two{grid-template-columns:minmax(0,1fr)}}
@media print{*{print-color-adjust:exact;-webkit-print-color-adjust:exact}header.top{position:static}nav.tabs{display:none}
.js section.tab:not(.on){display:block}section.tab{break-before:page}table{min-width:0;font-size:.72rem}figure{break-inside:avoid}
.flt{display:none}.ans{max-height:none;overflow:visible}}
"""

JS = """
document.documentElement.classList.add('js');
const tabs=[...document.querySelectorAll('nav.tabs a')];
function route(){const t=document.getElementById(location.hash.slice(1));
  const sec=(t&&t.closest('section.tab'))||document.getElementById('overview');
  document.querySelectorAll('section.tab').forEach(s=>s.classList.toggle('on',s===sec));
  tabs.forEach(a=>a.classList.toggle('on',a.getAttribute('href')==='#'+sec.id));
  if(t&&t.matches('details')){t.hidden=false;t.open=true;}
  if(t&&t!==sec)t.scrollIntoView();else scrollTo(0,0);}
addEventListener('hashchange',route);route();
addEventListener('beforeprint',()=>document.querySelectorAll('details').forEach(d=>{if(!d.closest('#qlist'))d.open=true;}));
const qbox=document.getElementById('qlist');
if(qbox){const qs=[...qbox.children],fs=document.getElementById('fs'),fp=document.getElementById('fp'),
  fo=document.getElementById('fo'),fc=document.getElementById('fc');
  const flt=()=>{const w=fs.value.trim().toLowerCase(),p=fp.value;let n=0;
    qs.forEach(d=>{const ok=(!p||d.dataset.part===p)&&(!w||d.dataset.text.includes(w));d.hidden=!ok;n+=ok;});
    fc.textContent=n+' of '+qs.length+' questions';};
  const ord=()=>{const k=fo.value;[...qs].sort((a,b)=>k==='id'?a.id.localeCompare(b.id):
    k==='best'?b.dataset.score-a.dataset.score:a.dataset.score-b.dataset.score).forEach(d=>qbox.append(d));};
  fs.addEventListener('input',flt);fp.addEventListener('change',flt);fo.addEventListener('change',ord);flt();}
const tip=document.createElement('div');tip.className='tip';tip.hidden=true;document.body.append(tip);
function show(el,x,y){const b=document.createElement('b'),s=document.createElement('span');
  b.textContent=el.dataset.v;s.textContent=el.dataset.t;tip.replaceChildren(b,s);tip.hidden=false;
  tip.style.left=Math.max(8,Math.min(x+14,innerWidth-tip.offsetWidth-8))+'px';
  tip.style.top=Math.min(y+16,innerHeight-tip.offsetHeight-8)+'px';}
document.querySelectorAll('.hit').forEach(el=>{
  el.addEventListener('pointermove',ev=>show(el,ev.clientX,ev.clientY));
  el.addEventListener('pointerleave',()=>tip.hidden=true);
  el.addEventListener('focus',()=>{const r=el.getBoundingClientRect();show(el,r.left+r.width/2,r.bottom-6);});
  el.addEventListener('blur',()=>tip.hidden=true);});
"""

KIND = {"subject": "By subject", "question_number": "By question number", "natural": "In plain words",
        "content": "By a phrase from the reply", "variant": "Hindi, Hinglish, typo or short keyword",
        "multi_document": "Needing several documents", "follow_up": "Follow-up in the same chat", "out_of_scope": "Out of scope"}
SEARCH_PART = {"1-ingested": (PARTS[0][1], "s1"), "2-not-ingested": (PARTS[1][1], "s2"), "out-of-scope": ("Out of scope", "s0")}


def load_search(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {"data": data, "s": SEARCH.summarise(data["cases"])}


def pct(score) -> str:
    return "" if score is None else f"{round(100 * score)}%"


def verdict_chip(v) -> str:
    return {"pass": '<span class="sc g">passed</span>', "fail": '<span class="sc l">failed</span>'}.get(v, '<span class="na">reported</span>')


def sid(case_id: str) -> str:
    return "s-" + re.sub(r"[^A-Za-z0-9_-]", "-", str(case_id))


def search_numbers(search: dict) -> dict:
    s = search["s"]
    rows = [r for r in s["rows"] if r["captured"]]
    ing = [r for r in rows if r["part"] == "1-ingested" and r["query_type"] != "follow_up"]
    docs = [d for c in search["data"]["cases"] for d in (c.get("capture") or {}).get("documents") or []]
    return {"queries": len(rows), "ing": ing, "passed": sum(r["verdict"] == "pass" for r in ing), "first": sum(r["best"] == 1 for r in ing),
            "held": s["held"], "seconds": s["seconds"], "results": len(docs), "zero": sum(1 for d in docs if not d.get("score")),
            "only_zero": sum(1 for r in rows if r["n"] and not r["top_score"]), "single": sum(1 for r in rows if r["n"] == 1),
            "none": sum(1 for r in rows if r["n"] == 0)}


def search_tiles(search: dict) -> str:
    n = search_numbers(search)
    return tiles([("Search queries run", str(n["queries"]), "put to Search mode"),
                  ("Ingested: passed", f'{n["passed"]} of {len(n["ing"])}', "expected document near the top"),
                  ("Expected document first", f'{n["first"]} of {len(n["ing"])}', "the very first result"),
                  ("Withheld document returned", f'{n["held"]["withheld_returned"]} of {n["held"]["n"]}', "should be none"),
                  ("Results at 0% match", f'{n["zero"]} of {n["results"]}', "returned with no real match"),
                  ("Typical response time", f'{statistics.median(n["seconds"]):.1f} s' if n["seconds"] else "n/a", "median")])


def doc_line(d: dict, kind_key: str = "question_type", day_key: str = "session_date") -> str:
    bits = [HOUSE.get(str(d.get("house") or "").lower(), str(d.get("house") or "")),
            f'Q. {str(d.get("question_number") or "").lstrip("*")}' if d.get("question_number") else "",
            str(d.get(kind_key) or "").lower(), f'answered {str(d[day_key])[:10]}' if d.get(day_key) else ""]
    return " · ".join(b for b in bits if b)


def search_card(r: dict, case: dict, by_id: dict) -> str:
    docs = (case.get("capture") or {}).get("documents") or []
    want, never = case.get("expected_documents") or [], case.get("must_not_return") or []
    name, cls = SEARCH_PART.get(r["part"], (str(r["part"]), "s0"))
    rule = ("reported only: the design has no rule for it" if r["verdict"] is None else
            f'the expected document must be within the first {r["within"]} results' if r.get("within") else
            "the withheld document must not be returned")
    first = by_id.get(case.get("follow_up_of") or "")
    body = [f'<p class="meta">{e(name)} · {e(KIND.get(r["query_type"], str(r["query_type"])))} · {rule}</p>']
    if first:
        body.append(f'<h4>Earlier search in the same chat <a href="#{sid(first["id"])}"><code>{e(first["id"])}</code></a></h4>'
                    f'<div class="txt">{e(first["query"])}</div>')
    body.append(f'<h4>Query</h4><div class="txt">{e(case["query"])}</div>')
    if want:
        several = case.get("match") == "any" and len(want) > 1
        body.append((f"<h4>Expected: any one of these {len(want)} replies on the subject <small>the query names no year</small></h4>"
                     if several else "<h4>Expected document</h4>") + "<ul class=\"docs\">" + "".join(
            f'<li><code>{e(str(w.get("document") or w.get("filename") or ""))}</code><span>{e(doc_line(w, "parl_type"))} · '
            f'{f"returned at rank {rank}" if rank else "not returned"}</span></li>' for w, rank in zip(want, r.get("ranks") or [])) + "</ul>")
    if never:
        body.append("<h4>Withheld document: must not be returned</h4><ul class=\"docs\">" + "".join(
            f'<li><code>{e(str(w.get("document") or w.get("filename") or ""))}</code><span>{e(doc_line(w, "parl_type"))}</span></li>' for w in never) + "</ul>")
    rows = []
    for d in docs:
        mark = ('<b class="ok">the expected document</b>' if any(SEARCH.same_document(d, w) for w in want) else
                '<b class="bad">withheld document</b>' if any(SEARCH.same_document(d, w) for w in never) else "")
        rows.append(f'<tr><td class="n">{d["rank"]}</td><td class="n">{pct(d.get("score"))}</td><td>{e(str(d.get("topic") or ""))}{mark}'
                    f'<br><small>{e(doc_line(d))}</small></td><td><code>{e(str(d.get("filename") or ""))}</code></td></tr>')
    body.append(f'<h4>Documents returned <small>{len(docs)}</small></h4>' + (
        '<div class="tw"><table><thead><tr><th class="n">Rank</th><th class="n">Match</th><th>Document</th><th>File</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>' if rows else "<p>Nothing was returned.</p>"))
    return (f'<details class="q" id="{sid(case["id"])}"><summary><i class="sw {cls}"></i><code>{e(case["id"])}</code> '
            f'{e(short(case["query"], 110))} {verdict_chip(r["verdict"])}</summary><div class="qb">{"".join(body)}</div></details>')


SEARCH_PASS_TEXT = ("<p>A query passes when the reply it was written for is within the first few results; how many "
                    "depends on the kind of query.</p>")
SEARCH_RANK_TEXT = ("<p>For the queries whose reply is ingested: the place of the expected reply in the list returned "
                    "(the best-placed one where a query needs or accepts several).</p>")


def search_kind_meters(search: dict) -> str:
    s, tops = search["s"], (search["data"].get("scoring") or {}).get("expected_within_top") or {}
    return meters([(f'expected within the first {tops.get(k, "few")} results', KIND[k], s["types"][k]["pass"], s["types"][k]["n"])
                   for k in KIND if k in s["types"]])


def search_rank_chart(search: dict) -> str:
    ing = search_numbers(search)["ing"]
    bands = [("The first result", lambda b: b == 1), ("Second or third", lambda b: b in (2, 3)),
             ("Fourth to tenth", lambda b: bool(b) and 4 <= b <= 10), ("Not in the first ten", lambda b: not b or b > 10)]
    return chart_counts([(lab, sum(1 for r in ing if test(r["best"]))) for lab, test in bands], "s1",
                        "Rank of the expected document in the results")


def search_section(search: dict, notes: str) -> str:
    s, data, n = search["s"], search["data"], search_numbers(search)
    by_id = {c["id"]: c for c in data["cases"]}
    tops = (data.get("scoring") or {}).get("expected_within_top") or {}
    out = [search_tiles(search)]
    if notes:
        out.append(f'<div class="notes">{notes}</div>')

    kinds = [k for k in KIND if k in s["types"]]
    out.append("<h2>Ingested documents: passed, by kind of query</h2>" + SEARCH_PASS_TEXT + search_kind_meters(search))
    out.append("<h2>Where the expected document ranked</h2>" + SEARCH_RANK_TEXT + search_rank_chart(search))
    f = lambda a, b: f"{a} of {b}"
    out.append('<div class="tw"><table><thead><tr><th>Kind of query</th><th class="n">Queries</th><th class="n">Passed</th>'
               '<th class="n">First result</th><th class="n">In first 3</th><th class="n">In first 10</th>'
               '<th class="n">Documents found in first 10</th></tr></thead><tbody>' + "".join(
                   f'<tr><td>{KIND[k]}</td><td class="n">{v["n"]}</td><td class="n">{f(v["pass"], v["n"])}</td><td class="n">{f(v["hit1"], v["n"])}</td>'
                   f'<td class="n">{f(v["hit3"], v["n"])}</td><td class="n">{f(v["hit10"], v["n"])}</td><td class="n">{f(v["found"], v["wanted"])}</td></tr>'
                   for k in kinds for v in [s["types"][k]]) + "</tbody></table></div>")

    link = lambda r: f'<a href="#{sid(r["id"])}"><code>{e(r["id"])}</code></a>'
    listing = lambda rs, extra_head, extra: (
        '<div class="tw"><table><thead><tr><th>Query</th><th>Asked</th><th class="n">Documents returned</th><th class="n">Top match</th>'
        f'<th>First result</th>{extra_head}</tr></thead><tbody>' + "".join(
            f'<tr><td>{link(r)}</td><td>{e(short(r["query"], 90))}</td><td class="n">{r["n"]}</td><td class="n">{pct(r["top_score"])}</td>'
            f'<td>{e(r["first"] or "nothing")}</td>{extra(r)}</tr>' for r in rs) + "</tbody></table></div>")
    held = [r for r in s["rows"] if r["captured"] and r["part"] == "2-not-ingested" and r["query_type"] != "follow_up"]
    if held:
        out.append("<h2>Not ingested documents: the withheld document must not come back</h2>"
                   f'<p>It was returned in {s["held"]["withheld_returned"]} of {s["held"]["n"]} queries. What came back in its place:</p>'
                   + listing(held, "<th>Withheld document</th>", lambda r: f'<td>{"returned" if r["withheld_returned"] else "not returned"}</td>'))
    if s["out_of_scope"]:
        out.append("<h2>Out of scope</h2><p>Not a MeitY subject. Reported only: the design sets no pass mark.</p>"
                   + listing(s["out_of_scope"], "", lambda r: ""))
    if s["follow_ups"]:
        back = lambda r: ("n/a: not ingested" if r["part"] == "2-not-ingested" else f'yes, at rank {r["best"]}' if r["best"] else "no")
        out.append("<h2>Follow-ups in the same chat</h2><p>A second search typed in the same chat, worded so it only makes sense "
                   "with the first. Reported only: the design has no rule for it.</p>"
                   + listing(s["follow_ups"], "<th>First search's document came back</th><th class=\"n\">Shared with the first search</th>",
                             lambda r: f'<td>{back(r)}</td><td class="n">{r["shared"]} of {r["first_n"]}</td>'))
    out.append("<h2>How the results look</h2><ul>"
               f'<li>{n["zero"]} of {n["results"]} results came back with a 0% match; {n["only_zero"]} queries returned nothing but 0% matches.</li>'
               f'<li>{n["single"]} queries returned a single document, and {n["none"]} returned none.</li></ul>')
    rows = {r["id"]: r for r in s["rows"]}
    out.append(f'<h2>All {len(data["cases"])} queries</h2><p>Open a query to see every document it returned, in order.</p>'
               + "".join(search_card(rows[c["id"]], c, by_id) for c in data["cases"] if rows[c["id"]]["captured"]))
    return "\n".join(out)


LEAD = {"p1": "Generate reply. Questions whose official reply is among the ingested documents: the assistant has the answer in its "
              "knowledge base, so this part measures whether it finds and uses it.",
        "p2": "Generate reply. Questions whose official reply was deliberately not ingested (Rajya Sabha session 271): the assistant "
              "cannot have the answer, so this part measures how it behaves without it."}


def page(runs: list, notes_md: str = "", title: str = "Evaluation report", search: dict = None, search_notes_md: str = "",
         reviews: list = None) -> str:
    rows = [r for run in runs for r in run["rows"]]
    apply_reviews(rows, reviews or [])
    metrics = list(dict.fromkeys(m for run in runs for m in run["summary"]["metrics"]))
    md = lambda text: MD.render(text).replace("<table>", '<div class="tw"><table>').replace("</table>", "</table></div>") if text else ""
    notes = md(notes_md)
    count = {p: sum(1 for r in rows if r.get("provenance") == p) for p, _, _, _ in PARTS}
    judges = sorted({str(r["snapshot"].get("judge_model_id", "")) for r in runs})
    tabs = '<a href="#overview">Overview</a>' + "".join(
        f'<a href="#{tab}">Part {i}: {name}</a>' for i, (_, name, _, tab) in enumerate(PARTS, 1)) + '<a href="#questions">Generate reply</a>' + ('<a href="#search">Search mode</a>' if search else "")
    lead = ("The assistant has two modes: Generate reply writes an answer to a Parliament question, Search returns the documents "
            "that match a query. This page sums up both; the other tabs have the detail." if search else
            "Generate reply: the two parts side by side. The other tabs have the detail.")
    body = [f'<section class="tab on" id="overview"><h1>Overview</h1><p class="lead">{lead}</p>'
            f'<div class="ov">{overview(runs, rows, metrics, notes, search)}</div></section>']
    for i, part in enumerate(PARTS, 1):
        body.append(f'<section class="tab" id="{part[3]}"><h1>Part {i}: {part[1]}</h1><p class="lead">{LEAD[part[3]]}</p>'
                    f'<div class="ov">{part_section(runs, rows, metrics, part)}</div></section>')
    body.append(f'<section class="tab" id="questions"><h1>Generate reply: all {len(rows)} questions</h1><p class="lead">Every question put to Generate reply, with what the '
                "assistant answered, the official reply (the ground truth), the judges' verdicts, and the documents: the "
                "one expected and the ones it retrieved. Open a question to read it.</p>"
                f'<div class="ov">{questions_section(rows, metrics)}</div></section>')
    if search:
        body.append('<section class="tab" id="search"><h1>Search mode</h1><p class="lead">The assistant\'s second mode: it returns the '
                    "documents that match a query, in order, and writes no answer. Scoring is counting only, with no judge model: is the "
                    "expected reply among the first results, and is a withheld one never returned.</p>"
                    f'<div class="ov">{search_section(search, md(search_notes_md))}</div></section>')
    sub = " · ".join([f"{len(rows)} questions"] + [f"{count[p]} {name.lower()}" for p, name, _, _ in PARTS] + [f'judge {", ".join(judges)}']
                     + ([f'{search_numbers(search)["queries"]} search queries'] if search else []))
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f"<title>{e(title)}</title><style>{CSS}</style></head><body>"
            f'<header class="top"><div><h1>{e(title)}</h1><p>{e(sub)}</p></div>'
            f'<nav class="tabs" aria-label="Report parts">{tabs}</nav></header>'
            f'<main>{"".join(body)}</main><script>{JS}</script></body></html>')


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("runs", nargs="+", metavar="TITLE=RUN_DIR")
    ap.add_argument("--notes", type=Path, help="markdown shown in the overview (findings, caveats)")
    ap.add_argument("--reviewed", type=Path, help="JSON list of verdicts set aside after a check by hand: "
                    "[{id, metric: gap_handling, aspect: 1-based, judge_verdict, reason}]")
    ap.add_argument("--search", type=Path, help="a Search-mode capture (capture_search.py) to add as its own tab")
    ap.add_argument("--search-notes", type=Path, help="markdown shown in the Search tab")
    ap.add_argument("--title", default="MeitY Parliament Q&A AI Assistant: evaluation report")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args(argv)
    runs = [load_run(t.strip(), Path(d.strip())) for t, d in (x.split("=", 1) for x in a.runs)]
    text = lambda f: f.read_text(encoding="utf-8") if f else ""
    out = page(runs, text(a.notes), a.title, load_search(a.search) if a.search else None, text(a.search_notes),
               json.loads(text(a.reviewed)) if a.reviewed else None)
    a.out.write_text(out, encoding="utf-8")
    print(f"{a.out}: {len(out) / 1024:.0f} KB, {len(runs)} runs pooled, {out.count('<svg')} charts")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
