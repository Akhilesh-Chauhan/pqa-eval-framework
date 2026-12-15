#!/usr/bin/env python3
"""Log one tenant LLM's scored evaluation to MLflow, so the models (M1, M2, ...) compare side by side.

    .venv/bin/python tools/log_mlflow.py --label M1 --llm "Claude Sonnet" \\
        --main runs/run4_2026-12-02/run_v7/run_20261202_142917 \\
        --dev runs/run4_2026-12-02/run_v8/run_20261202_150759 \\
        --search data/artifacts/search_trial_captured_2026-12-02.json

One MLflow run per label in the experiment `meity-llm-comparison`, kept in runs/mlflow/. Metrics come from each
scored run's summary.json and cost.json (judge scores, unchanged) and from score_search.py's counting. View with:

    .venv/bin/mlflow ui --backend-store-uri "sqlite:///runs/mlflow/mlflow.db"
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import score_search  # noqa: E402

STORE = ROOT / "runs" / "mlflow"
EXPERIMENT = "meity-llm-comparison"
SEARCH_RATES = {"pass": "pass_rate", "hit1": "first_result_rate", "hit3": "top3_rate", "hit10": "top10_rate"}


def set_metrics(prefix: str, summary: dict, cost: dict) -> dict:
    """Composite and every metric's mean, overall and by provenance, from one scored run. Unscored (None) left out."""
    m = {f"{prefix}/composite": summary["composite"]["overall"]["composite_mean"],
         f"{prefix}/n_samples": summary["n_samples"], f"{prefix}/cost_usd": cost["actual"]["total_usd"]}
    for seg, v in summary["composite"]["by_segment"]["provenance"].items():
        m[f"{prefix}/{seg}/composite"] = v["composite_mean"]
    for name, v in summary["per_metric_overall"].items():
        m[f"{prefix}/{name}"] = v["mean"]
    for seg, metrics in summary["per_metric_by_provenance"].items():
        for name, v in metrics.items():
            m[f"{prefix}/{seg}/{name}"] = v["mean"]
    return {k: v for k, v in m.items() if v is not None}


def search_metrics(s: dict) -> dict:
    """The totals row of score_search.py's report (ingested single-turn queries) plus the withheld-reply counts."""
    t = {k: sum(v[k] for v in s["types"].values()) for k in ("n", "pass", "hit1", "hit3", "hit10", "rr", "found", "wanted")}
    m = {"search/captured": s["captured"], "search/withheld_returned": s["held"]["withheld_returned"],
         "search/held_no_results": s["held"]["no_results"]}
    if t["n"]:
        m.update({f"search/{name}": t[k] / t["n"] for k, name in SEARCH_RATES.items()})
        m["search/mrr"] = t["rr"] / t["n"]
    if t["wanted"]:
        m["search/found_in_top10"] = t["found"] / t["wanted"]
    if s["seconds"]:
        m["search/median_seconds"] = statistics.median(s["seconds"])
    return m


def log(label: str, llm: str, main: Path, dev: Path, search: Path, store: Path = STORE) -> str:
    import mlflow

    store.mkdir(parents=True, exist_ok=True)
    mlflow.set_tracking_uri(f"sqlite:///{store / 'mlflow.db'}")
    exp = mlflow.get_experiment_by_name(EXPERIMENT)
    exp_id = exp.experiment_id if exp else mlflow.create_experiment(EXPERIMENT, artifact_location=(store / "artifacts").as_uri())
    if not mlflow.search_runs([exp_id], filter_string=f"tags.label = '{label}'").empty:
        sys.exit(f"{label} is already logged in {EXPERIMENT}; delete that run in the MLflow UI to log it again")
    read = lambda p: json.loads(p.read_text(encoding="utf-8"))
    rel = lambda p: os.path.relpath(p.resolve(), ROOT)
    with mlflow.start_run(experiment_id=exp_id, run_name=f"{label}: {llm}", tags={"label": label, "llm": llm}) as run:
        params, total = {"label": label, "llm": llm, "search_capture": rel(search)}, 0.0
        for prefix, d in (("main", main), ("dev", dev)):
            summary, cost, snap = read(d / "summary.json"), read(d / "cost.json"), read(d / "config_snapshot.json")
            mlflow.log_metrics(set_metrics(prefix, summary, cost))
            total += cost["actual"]["total_usd"]
            params.update({f"{prefix}_run": rel(d), f"{prefix}_dataset_sha16": snap["dataset_sha256_16"],
                           f"{prefix}_judge": snap["judge_model_id"], f"{prefix}_gap_policy": snap["gap_policy"]})
            mlflow.log_artifacts(str(d), prefix)
        s = score_search.summarise(read(search)["cases"])
        mlflow.log_metrics({**search_metrics(s), "cost_usd_total": total})
        mlflow.log_params(params)
        mlflow.log_artifact(str(search), "search")
        mlflow.log_text(score_search.report(s, search.stem), "search/report.md")
        return run.info.run_id


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--label", required=True, help="M1, M2, ...")
    ap.add_argument("--llm", required=True, help="the tenant's LLM for this run, e.g. india-ai-gemma-4-26b")
    ap.add_argument("--main", required=True, type=Path, help="scored main-set run folder (has summary.json)")
    ap.add_argument("--dev", required=True, type=Path, help="scored developer-change run folder")
    ap.add_argument("--search", required=True, type=Path, help="Search capture JSON (capture_search.py)")
    a = ap.parse_args(argv)
    run_id = log(a.label, a.llm, a.main, a.dev, a.search)
    print(f"logged {a.label} ({a.llm}) as MLflow run {run_id} in {EXPERIMENT}, store {STORE}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
