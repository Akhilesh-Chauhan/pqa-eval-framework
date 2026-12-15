"""Was a figure in the knowledge base? Deterministic, no LLM (report section 9c).

For every official figure the chatbot did not give, reply_compare asks where it could have come from:
  retrieved      in a document the chatbot retrieved for this question — it had it and did not use it
  in_kb          in the knowledge base, but not among the documents it retrieved — a retrieval miss
  not_in_kb      in no knowledge-base document — it could not have known
  common         a number too ordinary to tell (a year, two or three digits): left out of the split

"In a document" means the number stands there in the same context, not merely somewhere: within
WINDOW characters of it the document shares MIN_SHARED content words with the sentence the official
reply states it in. Without that, "2,575" would be "found" in any reply that happens to hold a 2575.

The text comes from data/artifacts/kb_text.jsonl.gz (tools/build_kb_text.py, from the PDFs of the
ingested documents). When that file is missing the split is simply not made.
"""
from __future__ import annotations

import gzip
import json
import re
from pathlib import Path
from typing import Optional

_FIG = re.compile(r"\d[\d,]*(?:\.\d+)?")
# 30.06.2026 / 30/06/2026 / 30-06-2026 are dates, not the figures 30.06 and 2026.
_DATE = re.compile(r"\b\d{1,2}[./-]\d{1,2}[./-]\d{2,4}\b")
_WORD = re.compile(r"[a-z][a-z-]{3,}")
_UNIT = re.compile(r"\s*\+?\s*(crores?|cr\b\.?|lakhs?|lacs?|%|per\s?cent|million|mn\b|billion|bn\b|thousand)", re.I)
_UNIT_NAME = {"cr": "crore", "lac": "lakh", "%": "percent", "per": "percent", "mn": "million", "bn": "billion"}
WINDOW = 120          # characters either side of the number in a knowledge-base document
OFFICIAL_WINDOW = 100  # characters either side of it in the official reply
MIN_SHARED = 3        # tuned on the 20 Nov capture: 2 to 4 give nearly the same split
MIN_NEIGHBOURS = 2    # in a table the context is the numbers beside it, not words
# Words every reply uses: sharing them says nothing about the subject.
_STOP = set("""government ministry minister india indian state states union country central national scheme schemes
programme programmes project projects crore crores lakh lakhs year years total number numbers under have been
with from that this which their there these those also such including include includes electronics information
technology meity details provided various during till date dated given following above said being were will
would shall other more than over about into through between across each whether thereof taken steps made
question answer reply statement house sabha rajya table laid lok unstarred starred annexure rupees percent
amount amounts financial fiscal period since last first second third""".split())


def norm_figure(m: str) -> str:
    return m.replace(",", "").rstrip(".")


def blank_dates(text: str) -> str:
    """The same text with dates blanked out (same length, so positions still line up)."""
    return _DATE.sub(lambda m: " " * len(m.group()), text or "")


def unit_after(text: str, end: int) -> str:
    """crore / lakh / percent / million / billion / thousand right after a number, else ''.
    '9.58 lakh candidates' and 'Rs. 9.58 Cr. released' are different figures."""
    m = _UNIT.match(text, end)
    if not m:
        return ""
    u = re.sub(r"[^a-z%]", "", m.group(1).lower())[:4].rstrip("s")
    return next((v for k, v in _UNIT_NAME.items() if u.startswith(k)), u)


def distinctive(fig: str) -> bool:
    """A number specific enough to look up: four digits or more, or a decimal with three; never a year."""
    digits = fig.replace(".", "")
    if "." not in fig and len(digits) == 4 and 1900 <= int(digits) <= 2099:
        return False
    return len(digits) >= 4 or ("." in fig and len(digits) >= 3)


def words(text: str) -> set:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def neighbours(window: str, fig: str) -> set:
    """The other numbers of three digits or more in a stretch of text: a table row or a series."""
    return {f for f in (norm_figure(m) for m in _FIG.findall(window)) if f != fig and len(f.replace(".", "")) >= 3}


def context_of(text: str, fig: str) -> tuple:
    """(content words, units, neighbouring numbers) around every place `text` states the figure."""
    text, out, units, near = blank_dates(text), set(), set(), set()
    for m in _FIG.finditer(text):
        if norm_figure(m.group()) == fig:
            window = text[max(0, m.start() - OFFICIAL_WINDOW): m.end() + OFFICIAL_WINDOW]
            out |= words(window)
            near |= neighbours(window, fig)
            units.add(unit_after(text, m.end()))
    return out, units, near


class KbFigures:
    def __init__(self, docs: list):
        """docs: [{id, date, subject, text}]"""
        self.docs = {d["id"]: {**d, "text": blank_dates(d.get("text"))} for d in docs}
        self.index: dict = {}
        for d in self.docs.values():
            for m in _FIG.finditer(d["text"]):
                f = norm_figure(m.group())
                if distinctive(f):
                    self.index.setdefault(f, []).append((d["id"], m.start(), m.end()))

    def where(self, fig: str, context: set, units: Optional[set] = None, near: Optional[set] = None) -> list:
        """[{document, date}] of the documents stating `fig` in this context, newest first: same unit, and
        around it either MIN_SHARED of the official sentence's content words or, as in a table or a series,
        MIN_NEIGHBOURS of the numbers that stand beside it in the official reply."""
        need = min(MIN_SHARED, len(context)) or MIN_SHARED
        hits = {}
        for doc_id, a, b in self.index.get(fig, ()):
            if doc_id in hits:
                continue
            text = self.docs[doc_id]["text"]
            if units and unit_after(text, b) not in units:
                continue
            window = text[max(0, a - WINDOW): b + WINDOW]
            if (len(context & words(window)) >= need
                    or len((near or set()) & neighbours(window, fig)) >= MIN_NEIGHBOURS):
                hits[doc_id] = {"document": doc_id, "date": self.docs[doc_id].get("date") or ""}
        return sorted(hits.values(), key=lambda h: h["date"], reverse=True)


_CACHE: dict = {}


def load(path=None) -> Optional[KbFigures]:
    """The index over data/artifacts/kb_text.jsonl.gz; None when it has not been built."""
    if path is None:
        try:
            from .dataset import _cfg
            path = _cfg().artifacts_dir / "kb_text.jsonl.gz"
        except Exception:
            return None
    p = Path(path)
    if not p.exists():
        return None
    key = (str(p), p.stat().st_mtime)
    if key not in _CACHE:
        with gzip.open(p, "rt", encoding="utf-8") as fh:
            _CACHE[key] = KbFigures([json.loads(l) for l in fh if l.strip()])
    return _CACHE[key]


def classify(fig: str, official_text: str, retrieved: set, kb: KbFigures) -> dict:
    """Where an official figure the chatbot did not give could have come from."""
    if not distinctive(fig):
        return {"figure": fig, "where": "common", "documents": []}
    hits = kb.where(fig, *context_of(official_text, fig))
    had = [h for h in hits if h["document"] in retrieved]
    return {"figure": fig, "where": "retrieved" if had else ("in_kb" if hits else "not_in_kb"),
            "documents": had or hits,
            # for a figure not found in context: does the bare number stand in any document at all?
            "anywhere": len({i for i, _, _ in kb.index.get(fig, ())})}
