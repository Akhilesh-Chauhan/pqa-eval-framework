"""tools/log_mlflow.py: metrics read from a scored run and a Search capture, logged once per model label."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import log_mlflow as L  # noqa: E402

SUMMARY = {"n_samples": 2,
           "composite": {"overall": {"composite_mean": 0.8}, "by_segment": {"provenance": {"part1-ingested": {"composite_mean": 0.7}}}},
           "per_metric_overall": {"faithfulness": {"mean": 0.9}, "gap_handling": {"mean": None}},
           "per_metric_by_provenance": {"part1-ingested": {"faithfulness": {"mean": 0.95}}}}
COST = {"actual": {"total_usd": 1.5}}


def test_set_metrics_names_values_and_drops_unscored():
    m = L.set_metrics("main", SUMMARY, COST)
    assert m == {"main/composite": 0.8, "main/n_samples": 2, "main/cost_usd": 1.5, "main/part1-ingested/composite": 0.7,
                 "main/faithfulness": 0.9, "main/part1-ingested/faithfulness": 0.95}


def test_search_metrics_pool_query_types():
    t = lambda n, p, h1, rr: {"n": n, "pass": p, "hit1": h1, "hit3": p, "hit10": n, "rr": rr, "found": n, "wanted": n + 1}
    s = {"types": {"keyword": t(3, 2, 1, 2.0), "natural": t(1, 1, 1, 1.0)}, "captured": 5,
         "held": {"withheld_returned": 0, "no_results": 1}, "seconds": [1.0, 3.0, 2.0]}
    m = L.search_metrics(s)
    assert m["search/pass_rate"] == 0.75 and m["search/first_result_rate"] == 0.5 and m["search/mrr"] == 0.75
    assert m["search/found_in_top10"] == 4 / 6 and m["search/median_seconds"] == 2.0 and m["search/withheld_returned"] == 0


def test_log_once_per_label(tmp_path):
    import mlflow

    runs = {}
    for name in ("main", "dev"):
        d = runs[name] = tmp_path / name
        d.mkdir()
        (d / "summary.json").write_text(json.dumps(SUMMARY))
        (d / "cost.json").write_text(json.dumps(COST))
        (d / "config_snapshot.json").write_text(json.dumps({"dataset_sha256_16": "abc", "judge_model_id": "j", "gap_policy": "flag"}))
    search = tmp_path / "search.json"
    search.write_text(json.dumps({"cases": []}))
    store = tmp_path / "store"
    run_id = L.log("M1", "sonnet", runs["main"], runs["dev"], search, store)
    got = mlflow.get_run(run_id)
    assert got.data.metrics["main/composite"] == 0.8 and got.data.metrics["cost_usd_total"] == 3.0
    assert got.data.params["llm"] == "sonnet" and got.data.tags["label"] == "M1"
    with pytest.raises(SystemExit):
        L.log("M1", "sonnet", runs["main"], runs["dev"], search, store)
