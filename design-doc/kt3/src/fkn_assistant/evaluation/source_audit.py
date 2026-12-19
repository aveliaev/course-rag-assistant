"""Cross-check archived candidates against the local frozen passage cache."""

import json
import sqlite3
from collections import defaultdict

from fkn_assistant.config import BASE, REPO
from fkn_assistant.evaluation.dataset import snapshot
from fkn_assistant.evaluation.feedback import OUT, dump, read


def main():
    """Сверяет архивную выдачу с локальным кэшем фрагментов зафиксированного корпуса."""
    cache = BASE / ".cache"
    collection = json.loads((cache / "index.json").read_text())["collection"]
    path = cache / ("passages-" + collection.split("_")[-1] + ".sqlite")
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    docs = defaultdict(list)
    for (data,) in db.execute("select payload from chunk"):
        h = json.loads(data)
        docs[h["doc_id"]].append(h)
    cases = {
        x["id"]: x
        for x in map(json.loads, snapshot(REPO, "dev_148.jsonl").splitlines())
    }
    audit = []
    for p in read(OUT / "probe.jsonl"):
        for doc, counts in p["docs"].items():
            hits = docs[doc]
            refs = [
                s
                for s in cases[p["id"]]["expected"]["allowed_sources"]
                if s["document_id"] == doc
            ]
            labels = [s.get("clause_id", "") for s in refs]
            audit.append(
                dict(
                    id=p["id"],
                    doc=doc,
                    indexed=counts[0],
                    local=len(hits),
                    filtered_count=counts[1],
                    file_exists=bool(
                        hits and (REPO / "tmp_dataset" / hits[0]["path"]).is_file()
                    ),
                    nonempty=sum(bool(h["text"].strip()) for h in hits),
                    versions=sorted({h["version"] for h in hits}),
                    expected_versions=sorted(
                        {s.get("document_version", "") for s in refs}
                    ),
                    exact_clause_chunks=[
                        h["citation_id"] for h in hits if h["clause_id"] in labels
                    ],
                )
            )
    dump("sources.jsonl", audit)
    print(
        len(audit),
        sum(not x["file_exists"] for x in audit),
        sum(x["nonempty"] != x["indexed"] or not x["indexed"] for x in audit),
        sum(bool(x["exact_clause_chunks"]) for x in audit),
    )


if __name__ == "__main__":
    main()
