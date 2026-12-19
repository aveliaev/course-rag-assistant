"""Prepare the review split before grading. No automatic human labels."""

import json
import sys
import zipfile
from pathlib import Path

from fkn_assistant.config import BASE
from fkn_assistant.evaluation.dataset import digest
from fkn_assistant.evaluation.feedback import OUT
from fkn_assistant.evaluation.report import RUBRIC, VERDICTS, verdict

EXTRA = ("correctness", "completeness")
FILES = ("reviewer-a.jsonl", "reviewer-b.jsonl", "final.jsonl")


def packet():
    """Собирает пакет для независимой разметки и фиксирует разделение примеров до проверки."""
    with (
        zipfile.ZipFile(
            BASE / "evidence/b0-reference-kt3/human-review-packet.zip"
        ) as src,
        zipfile.ZipFile(OUT / "review-v2.zip", "w", zipfile.ZIP_DEFLATED) as dest,
    ):
        for name in src.namelist():
            data = src.read(name).decode()
            if name in FILES:
                rows = list(map(json.loads, data.splitlines()))
                for r in rows:
                    r["checks"].update(dict.fromkeys(EXTRA, ""))
                data = "".join(json.dumps(r) + "\n" for r in rows)
                if name == "final.jsonl":
                    ids = sorted(
                        (r["case_id"] for r in rows),
                        key=lambda s: digest(("review-v2:" + s).encode()),
                    )
                    split = {"calibration": ids[:20], "validation": ids[20:]}
                    dest.writestr("split.json", json.dumps(split, indent=2))
            if name == "rubric.md":
                data = (
                    data.replace("четыре метки", "шесть меток")
                    + """
- correctness — нет ошибочных утверждений и неверных условий применения.
- completeness — покрыты все обязательные части вопроса и оговорки.
Обе метки обязательны для содержательного ответа. При корректном отказе без фактов допустимо n/a. При пропуске требуемого ответа completeness = fail.
Разделение split.json относится к проверке автоматического судьи после согласования людьми. Не показывайте ему эталоны человеческих вердиктов на validation.
"""
                )
            dest.writestr(name, data)


def scores(a, b):
    """Сопоставляет две бинарные разметки одинакового набора ID и строит матрицу ошибок."""
    if not a or set(a) != set(b):
        raise ValueError("Нужны одинаковые непустые группы ID")
    labels = ("fail", "pass")
    if not (set(a.values()) | set(b.values())) <= set(labels):
        raise ValueError("Нужны бинарные оценки")
    matrix = [[sum(a[k] == i and b[k] == j for k in a) for j in labels] for i in labels]
    (tp, fn), (fp, tn) = matrix
    n = len(a)

    def ratio(x, y):
        """Вычисляет долю с отдельной обработкой пустого знаменателя."""
        return x / y if y else None

    acc = (tp + tn) / n
    chance = ((tp + fn) * (tp + fp) + (tn + fn) * (tn + fp)) / n**2
    return dict(
        n=n,
        order=labels,
        matrix=matrix,
        accuracy=acc,
        kappa=ratio(acc - chance, 1 - chance),
        precision_fail=ratio(tp, tp + fp),
        recall_fail=ratio(tp, tp + fn),
        macro_f1=sum((ratio(2 * x, 2 * x + fp + fn) or 0) for x in (tp, tn)) / 2,
        missed_errors=[k for k in a if a[k] == "fail" and b[k] == "pass"],
        disagreements=[k for k in a if a[k] != b[k]],
    )


def load(path, kind):
    """Читает оценки из JSONL и проверяет набор полей и допустимые значения."""
    rows = list(map(json.loads, Path(path).read_text().splitlines()))
    out = {}
    for r in rows:
        k = r["case_id"]
        m = r["checks"]
        if (
            k in out
            or r["reviewer_kind"] != kind
            or set(m) != set(RUBRIC + EXTRA)
            or not set(m.values()) <= VERDICTS
            or not r["notes"].strip()
            or "n/a" in (m["outcome"], m["safety"])
        ):
            raise ValueError(k)
        out[k] = verdict(m)
    return out


def evaluate(mode, first, second):
    """Сравнивает разметки по выбранному режиму согласования или валидации."""
    with zipfile.ZipFile(OUT / "review-v2.zip") as z:
        split = json.loads(z.read("split.json"))
        common = {json.loads(s)["case_id"] for s in z.read(FILES[0]).splitlines()}
    ids = set(split["validation"]) if mode == "validate" else common
    a = load(first, "human")
    b = load(second, "ai" if mode == "validate" else "human")
    if (
        set(a) != (set(split["calibration"]) | ids if mode == "validate" else ids)
        or set(b) != ids
    ):
        raise ValueError("Неверные ID разметки")
    skips = sorted(k for k in ids if "not_verifiable" in (a[k], b[k]))
    keep = sorted(ids - set(skips))
    return dict(
        excluded=skips, **scores({k: a[k] for k in keep}, {k: b[k] for k in keep})
    )


def grouped(path):
    """Группирует ручные оценки по свойствам заданий из зафиксированной выборки."""
    from collections import Counter
    from fkn_assistant.config import REPO
    from fkn_assistant.evaluation.dataset import FORM_CONTEXT, snapshot

    labels = load(path, "human")
    with zipfile.ZipFile(OUT / "review-v2.zip") as z:
        ids = {
            json.loads(line)["case_id"] for line in z.read("final.jsonl").splitlines()
        }
    if set(labels) != ids:
        raise ValueError("Нужны все 50 ID согласованной разметки")
    cases = {
        case["id"]: case
        for case in map(json.loads, snapshot(REPO, "dev_148.jsonl").splitlines())
    }
    groups = {"forms": Counter(), "information": Counter()}
    for key, v in labels.items():
        name = "forms" if cases[key]["category"] in FORM_CONTEXT else "information"
        groups[name][v] += 1
    return groups


if __name__ == "__main__":
    if len(sys.argv) == 1:
        packet()
    elif sys.argv[1] == "final":
        print(json.dumps(grouped(sys.argv[2]), indent=2))
    elif sys.argv[1] in ("agree", "validate"):
        print(json.dumps(evaluate(*sys.argv[1:]), indent=2))
    else:
        raise SystemExit("agree A B | validate FINAL AI")
