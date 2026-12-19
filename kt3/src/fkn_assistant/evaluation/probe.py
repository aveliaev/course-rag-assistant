"""Read-only retrieval diagnostics on the frozen local index."""

import json
import time

from fkn_assistant.config import BASE, REPO
from fkn_assistant.evaluation.dataset import snapshot
from fkn_assistant.retrieval.search import Search, eq, period_for, qm


def allowed(x):
    """Выделяет идентификаторы разрешённых документов без синтетических правил форм."""
    return {
        s["document_id"]
        for s in x["expected"]["allowed_sources"]
        if s.get("source_kind") != "synthetic"
    }


def main():
    """Измеряет потери на фильтрации и ранжировании без изменения коллекции Qdrant."""
    search = Search(REPO)
    profiles = {x["id"]: x for x in json.loads(snapshot(REPO, "students.json"))}

    def count(doc, condition):
        """Считает фрагменты документа, проходящие дополнительный фильтр при его наличии."""
        filters = [eq("doc_id", doc)]
        if condition is not None:
            filters.append(condition)
        return search.client.count(
            search.index["collection"], count_filter=qm.Filter(must=filters), exact=True
        ).count

    with (BASE / "runs/probe.jsonl").open("x") as out:
        for case in map(json.loads, snapshot(REPO, "dev_148.jsonl").splitlines()):
            gold = allowed(case)
            if not gold:
                continue
            text = case["input"]
            args = (text, profiles[case["student_profile_id"]], period_for(text))
            row = {"id": case["id"], "docs": {}}
            for doc in sorted(gold):
                row["docs"][doc] = [
                    count(doc, f)
                    for f in (
                        None,
                        search.filters(*args),
                        search.filters(*args, discovery=True),
                    )
                ]
            for mode in ("base", "discover"):
                d = {}
                start = time.monotonic()
                hits = (
                    search._rank(text, search.filters(*args), None, d)
                    if mode == "base"
                    else search.discover(*args, d)
                )
                d["ms_with_probes"] = round(1000 * (time.monotonic() - start), 1)
                d["rrf"] = [h["doc_id"] for h in hits]
                d["chunks"] = [h["citation_id"] for h in hits]
                row[mode] = d
            print(json.dumps(row, ensure_ascii=False), file=out, flush=True)


if __name__ == "__main__":
    main()
