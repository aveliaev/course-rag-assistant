"""Paired metrics for the reference and rewrite variants, across every repeat."""

import json
import math
from collections import Counter, defaultdict
from statistics import median

import numpy as np


def read_run(path):
    """Читает параметры и результаты прогонов, сохраняя связь вопроса с номером повтора."""
    settings = json.loads((path / "run.json").read_text())["settings"]
    expected = {
        (cid, rep)
        for cid in settings["case_ids"]
        for rep in range(1, settings["repeats"] + 1)
    }
    rows = {}
    for file in sorted((path / "responses").glob("*.json")):
        row = json.loads(file.read_text())
        key = (row["case_id"], row["repeat"])
        if key in rows:
            raise ValueError(f"Duplicate observation: {key}")
        rows[key] = row
    if rows.keys() != expected:
        raise ValueError(f"Incomplete paired run: {path}")
    return settings, rows


def costs(rows):
    """Агрегирует расходы вариантов по данным вызовов модели."""
    latencies = sorted(row["latency_sec"] for row in rows)
    tokens = sum(row["usage"].get("total_tokens", 0) for row in rows)
    calls = sum(row["trace"]["calls"] for row in rows)
    return {
        "calls": calls,
        "tokens": tokens,
        "p50": median(latencies),
        "p95": latencies[math.ceil(0.95 * len(latencies)) - 1],
        "errors": sum(row["error"] is not None for row in rows),
    }


def compare_rewrite(left_path, right_path, case_ids=None):
    """Попарно сопоставляет исходный и переформулированный запрос для каждого повтора."""
    left, a = read_run(left_path)
    right, b = read_run(right_path)
    if {left["variant"], right["variant"]} != {"rag-b0-reference", "rag-b1-rewrite"}:
        raise ValueError("Expected reference B0 and rewrite B1")
    for field in (
        "dataset_sha256",
        "profiles_sha256",
        "case_ids",
        "repeats",
        "latency_scope",
        "index",
        "retrieval_calibration",
        "prompt",
        "schema",
        "request_options",
        "history_enabled",
        "runtime_versions",
    ):
        if left[field] != right[field]:
            raise ValueError(f"Experiment settings differ: {field}")
    observed_models = []
    for run_rows in (a, b):
        models = set()
        for row in run_rows.values():
            trace = row["trace"]
            for model in (
                trace.get("answer_model", row["model"]),
                trace.get("rewrite", {}).get("model"),
            ):
                if model:
                    models.add(model)
        observed_models.append(models)
    if observed_models[0] != observed_models[1] or len(observed_models[0]) != 1:
        raise ValueError(f"Provider model mismatch: {observed_models}")
    if case_ids is None:
        case_ids = left["case_ids"]
    elif not set(case_ids) <= set(left["case_ids"]):
        raise ValueError("Unknown case in slice")
    if not case_ids or len(set(case_ids)) != len(case_ids):
        raise ValueError("Slice requires unique case IDs and cannot be empty")
    pairs = [
        (a[cid, r], b[cid, r])
        for cid in case_ids
        for r in range(1, left["repeats"] + 1)
    ]
    metrics = {}
    for field in ("gold_hit_5", "gold_hit_20", "cited_gold_document", "status_ok"):
        totals = Counter()
        differences = defaultdict(list)
        for x, y in pairs:
            before, after = x["checks"][field], y["checks"][field]
            if (before is None) != (after is None):
                raise ValueError(f"Different eligibility: {field}, {x['case_id']}")
            if before is None:
                continue
            totals["total"] += 1
            totals["left"] += before
            totals["right"] += after
            totals["improved"] += after and not before
            totals["regressed"] += before and not after
            differences[x["case_id"]].append(int(after) - int(before))
        if differences:
            means = np.array([np.mean(d) for d in differences.values()])
            rng = np.random.default_rng(2026)
            sampled = rng.choice(means, (3000, len(means))).mean(axis=1)
            totals["delta_pp"] = round(100 * means.mean(), 2)
            totals["paired_ci95_pp"] = (
                (100 * np.quantile(sampled, [0.025, 0.975])).round(2).tolist()
            )
        metrics[field] = dict(totals)
    return {
        "left": left["variant"],
        "right": right["variant"],
        "cases": len(case_ids),
        "pairs": len(pairs),
        "metrics": metrics,
        "left_cost": costs([x for x, _ in pairs]),
        "right_cost": costs([y for _, y in pairs]),
    }
