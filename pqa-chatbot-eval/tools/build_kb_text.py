#!/usr/bin/env python3
"""Text of every knowledge-base document, so the report can say whether a figure the chatbot did not give
was in the knowledge base at all (ragas_eval/kb_figures.py, report section 9c).

    .venv/bin/python tools/build_kb_text.py [--documents "<folder with the PDFs>"]

Needs the PDFs and `pdftotext` (poppler-utils). The documents/ folder inside this repository holds only the
metadata.csv lists, so by default this looks for the PDFs in ../../data/knowledge-base. One line per document goes to
data/artifacts/kb_text.jsonl.gz: {id, date, subject, text}. `id` is the chatbot's citation form
(ragas_eval/kb_index.py); `text` is the reply only (from the ANSWER heading on), because the question printed
above it can quote figures that are the Member's, not the Government's. Run it again when the knowledge base
changes. No network, no API calls.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
OUT = ROOT / "data" / "artifacts" / "kb_text.jsonl.gz"
_ANSWER = re.compile(r"(?m)^\s*ANSWER\b")


def reply_part(text: str) -> str:
    """From the ANSWER heading on; the whole text when the document has none."""
    m = _ANSWER.search(text or "")
    return text[m.start():] if m else (text or "")


def pdf_text(path: Path) -> str:
    r = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def build(documents: Path, out: Path = OUT) -> dict:
    from ragas_eval.kb_index import canonical_id
    jobs = []
    for meta in sorted(documents.rglob("metadata.csv")):
        with open(meta, encoding="utf-8", newline="") as fh:
            for m in csv.DictReader(fh):
                pdf = meta.parent / m["filename"]
                if pdf.exists():
                    jobs.append((canonical_id(pdf, documents), m.get("date", ""), m.get("subject", ""), pdf))
    if not jobs:
        raise SystemExit(f"[error] no PDFs listed by a metadata.csv under {documents}")
    with ThreadPoolExecutor(max_workers=8) as ex:
        texts = list(ex.map(lambda j: pdf_text(j[3]), jobs))
    out.parent.mkdir(parents=True, exist_ok=True)
    empty = 0
    with gzip.open(out, "wt", encoding="utf-8") as fh:
        for (cid, when, subject, _), text in zip(jobs, texts):
            reply = reply_part(text)
            empty += not reply.strip()
            fh.write(json.dumps({"id": cid, "date": when, "subject": subject, "text": reply}, ensure_ascii=False) + "\n")
    return {"documents": len(jobs), "no_text": empty, "out": str(out)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--documents", type=Path, default=None)
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    docs = a.documents or next((d for d in (ROOT.parents[1] / "data" / "knowledge-base", ROOT / "documents")
                                if d.is_dir() and next(d.rglob("*.pdf"), None)), None)
    if docs is None:
        raise SystemExit("[error] no folder with the knowledge-base PDFs found; pass --documents")
    s = build(docs, a.out)
    print(f"{s['documents']} documents -> {s['out']}"
          + (f"; {s['no_text']} gave no text (scanned?): figures in them cannot be found" if s["no_text"] else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
