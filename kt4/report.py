"""Aggregate only completed KT4 pairs and export redacted spans."""

import argparse
import gzip
import json
import math
import statistics
from collections import Counter
from datetime import datetime
from pathlib import Path

from fkn_assistant.config import REPO
from fkn_assistant.evaluation.dataset import FORM_CONTEXT, digest, snapshot


def elapsed(span):
    """Возвращает длительность спана в миллисекундах по отметкам начала и конца."""
    return round(
        (
            datetime.fromisoformat(span["end_time"])
            - datetime.fromisoformat(span["start_time"])
        ).total_seconds()
        * 1000,
        3,
    )


def pct(seq, q):
    """Вычисляет процентиль по ближайшему рангу или возвращает None для пустой выборки."""
    return sorted(seq)[math.ceil(len(seq) * q) - 1] if seq else None


def measure(row, case):
    """Сопоставляет результат хода с эталоном и получает публикуемые метрики примера."""
    spans = row["spans"]
    root = spans[-1]
    assert root["name"] == "turn" and root["parent_id"] is None
    assert all(s["context"]["trace_id"] == "0x" + row["trace_id"] for s in spans)
    assert all(s["parent_id"] == root["context"]["span_id"] for s in spans[:-1])
    a = root["attributes"]
    assert a["case_id"] == digest(case["id"].encode())[:16]
    assert all(a[k] == row[k] for k in ["variant", "split", "repeat", "run_id"])
    assert a["outcome"] == row["parsed"]["status"]
    gold = {
        s["document_id"]
        for s in case["expected"].get("allowed_sources", [])
        if s.get("source_kind") != "synthetic"
    }
    hits = row["trace"]["retrieved"]
    rank = next((i for i, h in enumerate(hits[:20], 1) if h["doc_id"] in gold), 0)
    checks = row["checks"]
    if gold:
        assert checks["gold_hit_20"] == bool(rank) and checks["gold_hit_5"] == (
            0 < rank <= 5
        )
    form = case["category"] in FORM_CONTEXT
    gen = [s for s in spans if s["name"] == "generate"]
    model = gen[0]["attributes"] if gen else {}
    tools = [
        s
        for s in spans
        if s["name"] in ("search", "history", "remember", "handle", "count_tokens")
    ]
    return dict(
        id=a["case_id"],
        trace_id=row["trace_id"],
        repeat=row["repeat"],
        variant=row["variant"],
        split=row["split"],
        outcome=a["outcome"],
        error=a["error_code"],
        form=form,
        valid=checks["status_ok"],
        fallback=row["trace"].get("fallback"),
        submitted=row["action_evidence"]["observed"]["submit_application_calls"],
        unexpected_draft=bool(
            row["action_evidence"]["observed"]["created_drafts"]
            and row["action_evidence"]["expected"].get("created_drafts") == 0
        ),
        route=checks["route_ok"],
        fields=checks["form_ok"],
        actions=checks["action_ok"],
        hit5=checks["gold_hit_5"],
        hit20=checks["gold_hit_20"],
        rr=(1 / rank if rank else 0) if gold else None,
        cited=checks["cited_gold_document"],
        e2e=elapsed(root),
        steps=len(a["steps"]),
        ttft=model.get("ttft_ms"),
        llm_ms=elapsed(gen[0]) if gen else None,
        model=model.get("model"),
        tokens=model.get("total_tokens", 0),
        calls=len(gen),
        cost=a["cost_rub"],
        tool_calls=len(tools),
        tool_errors=sum("error" in s["attributes"] for s in tools),
    )


def summarize(rows):
    """Агрегирует качество, задержки и затраты для набора завершённых наблюдений."""
    d = dict(
        n=len(rows),
        errors=sum(bool(x["error"]) for x in rows),
        outcomes=Counter(x["outcome"] for x in rows),
        models=Counter(x["model"] for x in rows if x["model"]),
    )
    for key in ["e2e", "ttft", "llm_ms", "steps"]:
        vals = [r[key] for r in rows if r[key] is not None]
        d[key] = dict(
            n=len(vals),
            median=statistics.median(vals) if vals else None,
            p95=pct(vals, 0.95),
            mean=statistics.mean(vals) if vals else None,
        )
    for key in ["tools", "tool_calls", "tool_errors", "tokens", "calls", "cost"]:
        if key != "tools":
            d[key] = sum(x[key] for x in rows)
    for key in ["valid", "hit5", "hit20", "rr", "cited", "route", "fields", "actions"]:
        vals = [r[key] for r in rows if r[key] is not None]
        d[key] = dict(
            n=len(vals), total=sum(vals), mean=statistics.mean(vals) if vals else None
        )
    return d


def report(folder, out, holdout=None, partial=False):
    """Проверяет полноту пар и экспортирует метрики и обезличенные трассировки КТ4."""
    meta = json.loads((folder / "run.json").read_text())
    assert not meta["pilot"]
    cases = {}
    for split, sha in meta["data"].items():
        data = (
            holdout.read_bytes()
            if split == "test" and holdout
            else snapshot(REPO, "dev_148.jsonl" if split == "dev" else "test_152.jsonl")
        )
        assert digest(data) == sha
        for c in map(json.loads, data.splitlines()):
            cases[(split, c["id"])] = c
    allrows = {}
    spans = []
    for p in sorted(folder.glob("*.json")):
        if p.name == "run.json":
            continue
        row = json.loads(p.read_text())
        key = (row["split"], row["case_id"], row["repeat"], row["variant"])
        assert key not in allrows and row["run_id"] == meta["run_id"]
        allrows[key] = measure(row, cases[key[:2]])
        for s in row["spans"]:
            d = {
                k: s[k]
                for k in (
                    "name",
                    "context",
                    "parent_id",
                    "start_time",
                    "end_time",
                    "attributes",
                )
            }
            if "filters" in d["attributes"]:
                d["attributes"]["filter_hash"] = digest(
                    d["attributes"].pop("filters").encode()
                )
            spans.append(d)
    assert len(set(r["trace_id"] for r in allrows.values())) == len(allrows)
    modes = ["reference", "final"]
    expected = {
        (s, k, i, m)
        for s, k in cases
        for i in range(1, meta["repeats"] + 1)
        for m in modes
    }
    assert not (set(allrows) - expected)
    if not partial and set(allrows) != expected:
        raise ValueError(f"{len(expected) - len(allrows)} turns missing")
    out.mkdir(exist_ok=True, parents=True)
    print(len(allrows), "of", len(expected))
    result = {
        "run_id": meta["run_id"],
        "expected": len(expected),
        "completed": len(allrows),
        "historical": meta["historical"],
    }
    for split in [*meta["data"], "all"]:
        group = [x for x in allrows.values() if split == "all" or x["split"] == split]
        if not group:
            continue
        table = {}
        for mode in modes:
            rows = [x for x in group if x["variant"] == mode]
            if not rows:
                continue
            info = summarize(rows)
            info["information"] = summarize([x for x in rows if not x["form"]])
            info["forms"] = summarize([x for x in rows if x["form"]])
            repeats = [
                summarize([x for x in rows if x["repeat"] == i])
                for i in range(1, meta["repeats"] + 1)
            ]
            info["repeats"] = repeats
            info["spread"] = {}
            for metric in ("valid", "hit5", "hit20", "rr", "cited"):
                values = [r[metric]["mean"] for r in repeats if r[metric]["n"]]
                if len(values) > 1:
                    info["spread"][metric] = [
                        statistics.mean(values),
                        statistics.stdev(values),
                    ]
            table[mode] = info
        pairs = [
            (x, allrows[(*key[:3], "final")])
            for key, x in allrows.items()
            if key[-1] == "reference"
            and (key[0] == split or split == "all")
            and (*key[:3], "final") in allrows
        ]
        table["paired"] = {
            k: dict(
                gains=sum(a[k] is False and b[k] is True for a, b in pairs),
                losses=sum(a[k] is True and b[k] is False for a, b in pairs),
            )
            for k in ("valid", "hit5", "hit20", "cited")
        }
        result[split] = table
    for name, rows in [("spans", spans), ("metrics", allrows.values())]:
        with gzip.open(out / (name + ".jsonl.gz"), "wt") as f:
            for row in rows:
                print(json.dumps(row, ensure_ascii=False), file=f)
    for name, value in [("summary", result), ("manifest", meta)]:
        (out / (name + ".json")).write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n"
        )
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--holdout", type=Path)
    p.add_argument("--partial", action="store_true")
    report(**vars(p.parse_args()))
