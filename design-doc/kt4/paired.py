"""Decompose changes on the very same questions and repeats."""

import gzip
import json
from collections import Counter
from pathlib import Path


def build(path):
    """Группирует наблюдения по одинаковым заданиям и повторам для разбора изменений качества."""
    with gzip.open(path, "rt") as f:
        pairs = {
            (r["split"], r["id"], r["repeat"], r["variant"]): r
            for r in map(json.loads, f)
        }
    text = """### Почему попадание документа и статус расходятся

В каждой паре один и тот же вопрос и номер повтора. В таблице ниже учтены только вопросы вне категорий двух форм. Потеря означает переход от допустимого статуса к недопустимому. В столбце «Из них уточнения» показано, сколько таких потерь пришлось на переход к уточняющему вопросу.

| Часть | Пар | Выигрыши статуса | Потери статуса | Из них уточнения | Новые попадания top‑20 | Из них без генерации в final |
|---|---:|---:|---:|---:|---:|---:|
"""
    for split in ("dev", "test"):
        c = Counter()
        for (group, id_, i, variant), b in pairs.items():
            if group != split or variant != "final" or b["form"]:
                continue
            a = pairs[group, id_, i, "reference"]
            c["n"] += 1
            if a["valid"] and not b["valid"]:
                c["lost"] += 1
                c["clarify"] += b["outcome"] == "clarify" and a["outcome"] != "clarify"
            if not a["valid"] and b["valid"]:
                c["gain"] += 1
            if a["hit20"] is False and b["hit20"]:
                c["hits"] += 1
                c["unused"] += not b["calls"]
        text += f"| {split} | {c['n']} | {c['gain']} | {c['lost']} | {c['clarify']} | {c['hits']} | {c['unused']} |\n"
    return (
        text
        + """
Hit@20 учитывает найденный документ и в случае уточнения. Для контроля сравниваем статус и допустимость цитаты отдельно. Ни один из этих индикаторов не заменяет смысловую оценку. Дельты предыдущей версии и доверительные интервалы приведены в [сравнении](kt4/comparison.md).
"""
    )


if __name__ == "__main__":
    print(build(Path(__file__).parent / "evidence/metrics.jsonl.gz"))
