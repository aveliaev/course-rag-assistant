"""Offline cross-check of exported metrics and redacted OTel spans."""

import gzip
import json
import math
import statistics
from collections import defaultdict
from datetime import datetime
from pathlib import Path

root = Path(__file__).parent / "evidence"


def rows(name):
    """Последовательно читает записи сжатой JSONL-выгрузки из каталога результатов."""
    with gzip.open(root / (name + ".jsonl.gz"), "rt") as f:
        yield from map(json.loads, f)


def main():
    """Независимо сверяет число измерений, связи спанов и сводные показатели КТ4."""
    d = json.loads((root / "summary.json").read_text())
    meta = json.loads((root / "manifest.json").read_text())
    assert d["run_id"] == meta["run_id"]
    metrics = list(rows("metrics"))
    turns = {r["trace_id"]: r for r in metrics}
    assert len(metrics) == len(turns) == d["completed"] == d["expected"] == 1800
    keys = {(r["split"], r["id"], r["repeat"], r["variant"]) for r in metrics}
    assert len(keys) == 1800
    spans = defaultdict(list)
    for s in rows("spans"):
        spans[s["context"]["trace_id"][2:]].append(s)
    assert set(spans) == set(turns)
    for key, r in turns.items():
        group = spans[key]
        (parent,) = [s for s in group if not s["parent_id"]]
        assert parent["name"] == "turn"
        a = parent["attributes"]
        assert (
            a["case_id"] == r["id"]
            and a["outcome"] == r["outcome"]
            and a["run_id"] == d["run_id"]
        )
        assert all(a[k] == r[k] for k in ("variant", "split", "repeat"))
        assert len(a["steps"]) == r["steps"]
        assert all(
            s is parent or s["parent_id"] == parent["context"]["span_id"] for s in group
        )
        assert (
            round(
                (
                    datetime.fromisoformat(parent["end_time"])
                    - datetime.fromisoformat(parent["start_time"])
                ).total_seconds()
                * 1000,
                3,
            )
            == r["e2e"]
        )
        gen = [s["attributes"] for s in group if s["name"] == "generate"]
        assert (
            len(gen) == r["calls"]
            and sum(g.get("total_tokens", 0) for g in gen) == r["tokens"]
        )
        assert (gen[0].get("ttft_ms") if gen else None) == r["ttft"]
    for split in ["dev", "test", "all"]:
        for mode in ("reference", "final"):
            part = [
                r
                for r in metrics
                if r["variant"] == mode and (split == "all" or r["split"] == split)
            ]
            stats = d[split][mode]
            assert (
                len(part) == stats["n"] == {"dev": 444, "test": 456, "all": 900}[split]
            )
            assert sum(r["tokens"] for r in part) == stats["tokens"]
            for k in ("e2e", "ttft", "steps"):
                vals = sorted(r[k] for r in part if r[k] is not None)
                assert (
                    statistics.median(vals) == stats[k]["median"]
                    and vals[math.ceil(0.95 * len(vals)) - 1] == stats[k]["p95"]
                )
            for k in ("valid", "hit5", "hit20", "cited", "rr", "actions"):
                vals = [r[k] for r in part if r[k] is not None]
                assert len(vals) == stats[k]["n"] and math.isclose(
                    sum(vals), stats[k]["total"]
                )
            for r in part:
                for m in ["reference", "final"]:
                    for i in [1, 2, 3]:
                        assert (r["split"], r["id"], i, m) in keys
    for name in ["E017", "E047", "E114"]:
        packet = json.loads((root / (name + ".json")).read_text())
        assert packet["trace_id"] in turns
        assert [s["name"] for s in packet["spans"]] == [
            s["name"] for s in spans[packet["trace_id"]]
        ]
    print("OK", len(metrics), "turns", sum(len(g) for g in spans.values()), "spans")


if __name__ == "__main__":
    main()
