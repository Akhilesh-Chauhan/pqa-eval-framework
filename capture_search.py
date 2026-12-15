#!/usr/bin/env python3
"""Capture the AI Assistant's Search mode: send each test query, keep the documents it returns, in order.

    .venv/bin/python capture_search.py --cases "../../qa/golden/assistant/meity-search-v1/search_trial_40.json" \
        --out data/artifacts/search_captured_<date>.json [--dry-run] [--ids A,B] [--force]

Search is a plain JSON call (capture/client.call_search), not the chat stream, and it generates no answer:
what is captured is the ranked list of documents. Scoring is tools/score_search.py: counting only, no judge
model, no AWS cost.

Same settings as capture_new_chatbot.py (.env): PQA_CHATBOT_BASE_URL, PQA_CHATBOT_SESSION_FILE (the sign-in
saved by `npm run login` in auth-capture/), PQA_CHATBOT_MIN_INTERVAL (seconds between requests; the portal
refuses bursts). One request at a time. A case with `follow_up_of` is sent in the same chat as that case: it
reuses its session id, as the portal does for a second search typed in the same chat.

The run stops, with what it has saved, when the sign-in is rejected (exit 3) or the portal's request limit is
reached (exit 4); run it again to continue, done cases are skipped. Exit 1: some cases failed. Exit 2: setup.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from capture_new_chatbot import _load_dotenv  # noqa: E402  (loads ROOT/.env on import, same rules)
from capture.client import (  # noqa: E402
    CaptureAuthError,
    CaptureConfigError,
    CaptureRateLimitError,
    CaptureRequestError,
    ChatbotClientConfig,
    SEARCH_PATH,
    call_search,
)

logger = logging.getLogger("capture_search")
# What is kept of each returned document: enough to identify and rank it. The full text is not kept.
KEEP = ("filename", "house", "question_number", "question_type", "session_date", "topic", "answering_minister",
        "chunk_index", "chunk_count", "chunk_type")
PREVIEW = 300


def document_row(rank: int, doc: dict) -> dict:
    meta = doc.get("metadata") if isinstance(doc.get("metadata"), dict) else {}
    row = {"rank": rank, "id": doc.get("id"), "score": doc.get("score"), "year": doc.get("year")}
    row.update({k: meta.get(k) for k in KEEP})
    row["summary"] = doc.get("summary") or ""
    row["text_preview"] = " ".join(str(doc.get("text") or "").split())[:PREVIEW]
    return row


def load_cases(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"{path}: no `cases` list")
    seen: set = set()
    for c in cases:
        if not c.get("id") or not str(c.get("query") or "").strip():
            raise ValueError(f"{path}: a case has no id or no query: {str(c)[:120]}")
        if c["id"] in seen:
            raise ValueError(f"{path}: duplicate case id {c['id']}")
        up = c.get("follow_up_of")
        if up and up not in seen:
            raise ValueError(f"{path}: {c['id']} follows {up}, which must come before it in the file")
        seen.add(c["id"])
    return data


def captured_ok(case: dict) -> bool:
    return (case.get("capture") or {}).get("status") == "ok"


def save(path: Path, data: dict, meta: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps({**data, "capture_meta": meta}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)   # a crash mid-write never leaves half a file


def main(argv: Optional[list] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--cases", type=Path, required=True, help="search cases JSON (search_golden.json format)")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--ids", help="comma-separated case ids to run (a follow-up needs its earlier turn captured)")
    ap.add_argument("--force", action="store_true", help="capture again even where a capture exists")
    ap.add_argument("--dry-run", action="store_true", help="check the cases and settings; no network call")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")
    _load_dotenv(ROOT / ".env")

    try:
        data = load_cases(args.cases)
        cfg = ChatbotClientConfig.from_env({"endpoint_path": SEARCH_PATH})
    except (ValueError, OSError, CaptureConfigError) as exc:
        logger.error("%s", exc)
        return 2
    cases, earlier_meta = data["cases"], {}
    if args.out.exists():   # resume: keep what an earlier run captured
        before = json.loads(args.out.read_text(encoding="utf-8"))
        earlier_meta = before.get("capture_meta") or {}
        earlier = {c["id"]: c.get("capture") for c in before.get("cases", [])}
        for c in cases:
            if earlier.get(c["id"]):
                c["capture"] = earlier[c["id"]]
    by_id = {c["id"]: c for c in cases}
    wanted = set(args.ids.split(",")) if args.ids else None
    todo = [c for c in cases if (wanted is None or c["id"] in wanted) and (args.force or not captured_ok(c))]
    pace = float(os.environ.get("PQA_CHATBOT_MIN_INTERVAL", "0") or 0)

    if args.dry_run:
        logger.info("[dry-run] endpoint: %s", cfg.url)
        logger.info("[dry-run] would send %d of %d case(s), %s between requests; no network call made",
                    len(todo), len(cases), f"{pace:g} s" if pace else "no pause (set PQA_CHATBOT_MIN_INTERVAL)")
        for c in todo:
            logger.info("[dry-run]   %-16s %s%r", c["id"], f"(same chat as {c['follow_up_of']}) " if c.get("follow_up_of") else "",
                        c["query"][:70])
        return 0

    started, stop, n_ok, n_failed, last = datetime.now().isoformat(timespec="seconds"), None, 0, 0, 0.0
    # Nothing sent (every case already has its result): the cases file was corrected and this run only brings the
    # expectations up to date. The record of when the capture was made must stay as it was.
    meta = lambda: ({**earlier_meta, "cases_refreshed": datetime.now().isoformat(timespec="seconds")}
                    if earlier_meta and not todo else
                    {"endpoint": cfg.url, "started": earlier_meta.get("started") or started,
                     "finished": datetime.now().isoformat(timespec="seconds"), "cases": len(cases),
                     "captured": sum(captured_ok(c) for c in cases), "stopped": stop, "pace_seconds": pace})
    if not todo:
        logger.info("nothing to send: every case already has a result; expectations refreshed from %s", args.cases.name)
    for c in todo:
        prior = by_id.get(c.get("follow_up_of") or "")
        if c.get("follow_up_of") and not captured_ok(prior or {}):
            c["capture"] = {"status": "failed", "error": f"its earlier turn {c['follow_up_of']} was not captured"}
            n_failed += 1
            continue
        session_id = (prior or {}).get("capture", {}).get("session_id") or str(uuid.uuid4())
        wait = pace - (time.monotonic() - last)
        if last and wait > 0:
            time.sleep(wait)
        t0 = last = time.monotonic()
        try:
            reply = call_search(cfg, c["query"], session_id=session_id, max_results=int(c.get("max_results") or 10))
        except (CaptureAuthError, CaptureRateLimitError) as exc:
            stop = "request limit" if isinstance(exc, CaptureRateLimitError) else "sign-in rejected"
            logger.error("%s: %s - stopping the run", c["id"], exc)
            break
        except CaptureRequestError as exc:
            c["capture"] = {"status": "failed", "error": str(exc)[:400], "session_id": session_id,
                            "seconds": round(time.monotonic() - t0, 2)}
            n_failed += 1
            logger.warning("%s FAILED: %s", c["id"], str(exc)[:160])
        else:
            docs = [document_row(i, d) for i, d in enumerate(reply["documents"], 1) if isinstance(d, dict)]
            c["capture"] = {"status": "ok", "session_id": session_id, "seconds": round(time.monotonic() - t0, 2),
                            "captured_at": datetime.now().isoformat(timespec="seconds"), "total": reply.get("total"),
                            "embedding_model": reply.get("embeddingModel"), "documents": docs}
            n_ok += 1
            logger.info("%s: %d document(s) in %.1fs%s", c["id"], len(docs), c["capture"]["seconds"],
                        f"; first {docs[0]['filename']} ({docs[0]['score']:.2f})" if docs and isinstance(docs[0]["score"], (int, float)) else "")
        save(args.out, data, meta())
    save(args.out, data, meta())
    logger.info("captured %d, failed %d, %d of %d cases now have a result -> %s", n_ok, n_failed,
                sum(captured_ok(c) for c in cases), len(cases), args.out)
    if stop:
        logger.error("stopped: %s. %s Then run the same command again; done cases are skipped.", stop,
                     "Sign in again with `npm run login` in auth-capture/." if stop == "sign-in rejected"
                     else "Wait some minutes, and set PQA_CHATBOT_MIN_INTERVAL=12.")
        return 3 if stop == "sign-in rejected" else 4
    return 1 if n_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
