"""Pair repeated measurements by split, case and repeat. Cluster uncertainty by question."""

import gzip
import json
import random
import statistics
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).parent


def load(folder):
    """Индексирует 1800 измерений по выборке, вопросу, повтору и варианту и проверяет
    уникальность.
    """
    with gzip.open(folder / "metrics.jsonl.gz", "rt") as f:
        rows = list(map(json.loads, f))
    index = {(x["split"], x["id"], x["repeat"], x["variant"]): x for x in rows}
    assert len(index) == len(rows) == 1800
    return index


def compare(pairs, field):
    """Считает парные изменения метрики, группируя повторы одного вопроса при оценке разброса."""
    changes = defaultdict(list)
    gains = losses = 0
    for a, b in pairs:
        assert (a[field] is None) == (b[field] is None)
        if a[field] is None:
            continue
        delta = b[field] - a[field]
        changes[a["id"]].append(delta)
        gains += delta > 0
        losses += delta < 0
    means = [statistics.mean(v) for v in changes.values()]
    assert all(len(v) == 3 for v in changes.values())
    rng = random.Random(243)
    samples = sorted(
        sum(rng.choices(means, k=len(means))) / len(means) for _ in range(3000)
    )
    return dict(
        questions=len(means),
        gains=gains,
        losses=losses,
        delta=statistics.mean(means),
        ci95=[samples[74], samples[2924]],
    )


def diagnostics(rows):
    """Сводит диагностические показатели по переданному набору наблюдений."""
    return dict(
        wrong_clarify=sum(r["outcome"] == "clarify" and not r["valid"] for r in rows),
        unused_top5=sum(
            r["hit5"] and r["outcome"] == "clarify" and not r["calls"]
            for r in rows
            if r["hit5"] is not None
        ),
        action_errors=sum(not r["actions"] for r in rows),
    )


def main():
    """Сравнивает архивную и текущую выгрузки КТ4 на совпадающих ключах измерений."""
    archive = ROOT / "archive/v1/evidence"
    current = ROOT / "evidence"
    old = load(archive)
    new = load(current)
    assert old.keys() == new.keys()
    m1, m2 = [json.loads((x / "manifest.json").read_text()) for x in (archive, current)]
    for k in [
        "index",
        "profiles",
        "data",
        "repeats",
        "options",
        "prompt",
        "calibration",
    ]:
        assert m1[k] == m2[k], k
    result = {}
    for split in ["dev", "test", "all"]:
        keys = [
            key
            for key in sorted(new)
            if key[-1] == "final" and (key[0] == split or split == "all")
        ]
        result[split] = {}
        for label, idx, variant in [
            ("v1", old, "final"),
            ("b0", new, "reference"),
            ("b0_drift", old, "reference"),
        ]:
            pairs = [
                (
                    idx[(*key[:3], variant)],
                    new[(*key[:3], "reference" if label == "b0_drift" else "final")],
                )
                for key in keys
            ]
            result[split][label] = {
                k: compare(pairs, k) for k in ["valid", "hit5", "hit20", "rr", "cited"]
            }
        result[split]["before"] = diagnostics([old[k] for k in keys])
        result[split]["after"] = diagnostics([new[k] for k in keys])
    (current / "comparison.json").write_text(json.dumps(result, indent=2) + "\n")
    print(result["all"]["before"], result["all"]["after"])


if __name__ == "__main__":
    main()
