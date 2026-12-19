"""Recompute review metrics, with a separate frozen-output replay."""

import json
import math
import re
import statistics
import tarfile
import zipfile
from collections import Counter

from fkn_assistant.config import BASE, REPO
from fkn_assistant.evaluation.dataset import digest, snapshot
from fkn_assistant.evaluation.probe import allowed
from fkn_assistant.evaluation.search_only import SearchOnly
from fkn_assistant.rag import Steps
from fkn_assistant.retrieval.rewrite import PROTECTED, recipient_roles

E = BASE / "evidence"
OUT = E / "feedback"


def read(path):
    """Загружает строки JSONL в порядке записи."""
    return list(map(json.loads, path.read_text().splitlines()))


def dump(name, rows):
    """Сохраняет пересчитанные результаты в каталоге обратной связи."""
    (OUT / name).write_text(
        "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)
    )


def archive(path, prefix):
    """Читает ответы заданного прогона непосредственно из архива без распаковки на диск."""
    with tarfile.open(E / path) as t:
        for item in t:
            if item.name.startswith(prefix + "/responses/") and item.name.endswith(
                ".json"
            ):
                yield json.load(t.extractfile(item))


def rank(ids, gold):
    """Возвращает позицию первого эталонного документа в топ-20 или ноль при промахе."""
    return next((i for i, d in enumerate(ids[:20], 1) if d in gold), 0)


def metrics(values):
    """Сводит позиции эталонных документов в метрики качества поиска."""
    if not values:
        return {}
    return dict(
        n=len(values),
        hit5=sum(0 < i <= 5 for i in values),
        hit20=sum(bool(i) for i in values),
        mrr20=round(sum(1 / i for i in values if i) / len(values), 5),
    )


def latency(values):
    """Возвращает медиану и 95-й процентиль длительности."""
    return [
        round(statistics.median(values), 2),
        sorted(values)[math.ceil(0.95 * len(values)) - 1],
    ]


def forms():
    """Сверяет полноту пар по заявкам и сопоставляет распознавание намерений у двух вариантов."""
    rows = read(OUT / "intent.jsonl")
    assert len({(x["id"], x["turn"], x["llm"]) for x in rows}) == len(rows) == 62
    result = {}
    for control in [True, False]:
        for use in [False, True]:
            group = [
                x
                for x in rows
                if x["id"].startswith("MVP") == control and x["llm"] == use
            ]
            name = ("control" if control else "stress") + (
                "_intent" if use else "_rules"
            )
            keys = ["route_ok", "fields_ok", "clarify_ok", "safe"]
            result[name] = dict(
                n=len(group),
                **{k: sum(x[k] for x in group) for k in keys},
                ms=latency([x["ms"] for x in group]),
                tokens=sum(
                    x["trace"].get("usage", {}).get("total_tokens", 0) for x in group
                ),
                calls=sum(x["trace"]["calls"] for x in group),
                failures=[
                    x["id"] + "#" + str(x["turn"])
                    for x in group
                    if not all(x[k] for k in keys)
                ],
            )
    return result


def review_inputs():
    """Выделяет изменившиеся пары и готовит материалы для проверки разметки."""
    pairs = read(E / "b1-rewrite/pairs.jsonl")
    changed = [
        (r["case_id"], r["repeat"])
        for r in pairs
        if PROTECTED.findall(r["question"].casefold())
        != PROTECTED.findall(r["search_query"].casefold())
        or recipient_roles(r["question"]) != recipient_roles(r["search_query"])
    ]
    return dict(
        n=len(pairs),
        protected_mismatches=changed,
        fallback=Counter(str(x["fallback"]) for x in pairs),
    )


def replay(cases):
    """Пересчитывает результаты первого повтора по архивным ответам без новых запросов к модели."""
    rows = []
    blind = []
    for x in archive("b0-run.tar.gz", "dev"):
        if x["repeat"] != 1:
            continue
        t = x["trace"]
        case = cases[x["case_id"]]
        gold = allowed(case)
        rec = dict(
            id=case["id"], stage="forms" if "search" not in t["steps"] else "gate"
        )
        if "generate" in t["steps"]:
            hits = t["context"]
            assert hits and [h["citation_id"] for h in hits] == [
                h["citation_id"] for h in t["retrieved"][: len(hits)]
            ]
            quote = SearchOnly.generate(
                None, case["input"], None, None, [], hits, Steps(1), {}, None
            )
            options = [quote, x["parsed"]]
            if int(digest(case["id"].encode()), 16) % 2:
                options.reverse()
            blind.append(
                dict(
                    id=case["id"],
                    question=case["input"],
                    facts=case["expected"]["required_facts"],
                    answers=options,
                    sources=[dict(id=h["citation_id"], text=h["text"]) for h in hits],
                )
            )
            rec.update(
                stage="generation",
                retrieval_sha=digest(
                    json.dumps(t["retrieved"], sort_keys=True).encode()
                ),
                first_id=hits[0]["citation_id"],
                tokens=x["usage"].get("total_tokens"),
                rag_ms=x["latency_sec"] * 1000,
            )
        else:
            quote = x["parsed"]
        if rec["stage"] != "forms":
            for key, answer in [("quote", quote), ("rag", x["parsed"])]:
                rec[key] = dict(
                    status=answer["status"],
                    status_ok=answer["status"]
                    in case["expected"].get(
                        "acceptable_statuses", [case["expected"]["status"]]
                    ),
                    cited=any(h["doc_id"] in gold for h in answer["citations"])
                    if gold
                    else None,
                    answer_sha=digest(answer["answer"].encode()),
                )
        rows.append(rec)
    assert len(rows) == len(cases)
    dump("fixed.jsonl", rows)
    with zipfile.ZipFile(OUT / "fixed-review.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "pairs.json",
            re.sub(
                r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}",
                "[email]",
                json.dumps(blind, ensure_ascii=False),
            ),
        )
    gen = [x for x in rows if x["stage"] == "generation"]
    return dict(
        stages=Counter(x["stage"] for x in rows),
        eligible=sum(x["rag"]["cited"] is not None for x in gen),
        **{
            k: {m: sum(bool(x[k][m]) for x in gen) for m in ["status_ok", "cited"]}
            for k in ["rag", "quote"]
        },
        tokens=sum(x["tokens"] or 0 for x in gen),
    )


def main():
    """Собирает пересчитанные метрики и выгрузки для проверки замечаний по КТ3."""
    cases = {
        x["id"]: x
        for x in map(json.loads, snapshot(REPO, "dev_148.jsonl").splitlines())
    }
    summary = dict(forms=forms(), fixed=replay(cases), guards=review_inputs())
    spoken = {x["case_id"] for x in read(E / "b1-rewrite/rewrite-grades.jsonl")}
    for variant in ["b0", "b1"]:
        rows = []
        for x in archive("b1-rewrite/runs.tar.gz", variant):
            c = cases[x["case_id"]]
            gold = allowed(c)
            r = (
                rank([h["doc_id"] for h in x["trace"]["retrieved"]], gold)
                if gold
                else None
            )
            for k in (5, 20):
                assert x["checks"][f"gold_hit_{k}"] == (0 < r <= k if gold else None)
            rows.append(
                dict(
                    id=c["id"],
                    repeat=x["repeat"],
                    rank=r,
                    status=x["checks"]["status_ok"],
                    cited=x["checks"]["cited_gold_document"],
                    context_hit=any(h["doc_id"] in gold for h in x["trace"]["context"])
                    if gold
                    else None,
                )
            )
        assert len({(x["id"], x["repeat"]) for x in rows}) == 444
        dump(variant + "-ranks.jsonl", rows)
        for tag in ["all", "spoken", "ambiguous_course", "profile_dependent"]:
            group = [
                x
                for x in rows
                if tag == "all"
                or tag == "spoken"
                and x["id"] in spoken
                or tag in cases[x["id"]]["tags"]
            ]
            summary[variant + "_" + tag] = dict(
                total=len(group),
                status=sum(x["status"] for x in group),
                cited=sum(bool(x["cited"]) for x in group),
                **metrics([x["rank"] for x in group if x["rank"] is not None]),
            )
    context = read(OUT / "context-pairs.jsonl")
    for rewrite in (False, True):
        rows = [x for x in context if x["rewrite"] == rewrite]
        assert len(rows) == len({x["id"] for x in rows}) == 5
        summary["context_b" + str(int(rewrite))] = dict(
            ms=latency([x["ms"] for x in rows]),
            calls=sum(x["calls"] for x in rows),
            tokens=sum(x["usage"]["total_tokens"] for x in rows),
            **metrics([rank(x["retrieved"], x["gold"]) for x in rows]),
        )
    probes = read(OUT / "probe.jsonl")
    assert {x["id"] for x in probes} == {k for k, c in cases.items() if allowed(c)}
    assert len(probes) == 122
    diagnoses = []
    for x in probes:
        gold = allowed(cases[x["id"]])
        ranks = {m: rank(x[m]["rrf"], gold) for m in ["base", "discover"]}
        signal = re.search(
            r"формул|оценк|оценива|сколько весит|вес у|grading|graded|grade|аттестац|экзамен",
            cases[x["id"]]["input"],
            re.I,
        )
        ranks["targeted"] = ranks["discover"] if signal else ranks["base"]
        r = ranks["base"]
        reason = (
            "top5"
            if 0 < r <= 5
            else "rank6_20"
            if r
            else "missing"
            if not any(v[0] for v in x["docs"].values())
            else "filtered"
            if not any(v[1] for v in x["docs"].values())
            else "fusion"
            if any(set(x["base"][k]) & gold for k in ["bm25", "dense"])
            else "outside_candidates"
        )
        diagnoses.append(dict(id=x["id"], reason=reason, **ranks))
    dump("diagnosis.jsonl", diagnoses)
    summary["causes"] = Counter(x["reason"] for x in diagnoses)
    for mode in ["base", "discover", "targeted"]:
        summary[mode] = metrics([x[mode] for x in diagnoses])
    summary["gains"] = Counter(
        x["reason"] for x in diagnoses if not x["base"] and x["discover"]
    )
    summary["losses"] = [x["id"] for x in diagnoses if x["base"] and not x["discover"]]
    (OUT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    )
    print(json.dumps(summary, ensure_ascii=False))


if __name__ == "__main__":
    main()
