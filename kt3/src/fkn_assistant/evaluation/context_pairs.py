"""Small controlled test with identical, explicitly resolved history in both arms."""

import json

from fkn_assistant.config import BASE, REPO, RESOURCES
from fkn_assistant.evaluation.dataset import snapshot
from fkn_assistant.evaluation.probe import allowed
from fkn_assistant.providers.gigachat import GigaChat
from fkn_assistant.rag import Rag
from fkn_assistant.retrieval.search import Search


def main():
    """Сравнивает варианты поиска на одинаковой истории с заранее разрешёнными уточнениями."""
    search = Search(REPO)
    client = GigaChat(REPO / ".env", RESOURCES / "russian_trusted_root_ca_pem.crt")
    profiles = {x["id"]: x for x in json.loads(snapshot(REPO, "students.json"))}
    with (BASE / "runs/context-pairs.jsonl").open("x") as out:
        for case in map(json.loads, snapshot(REPO, "dev_148.jsonl").splitlines()):
            if case["id"] not in ["E002", "E004", "E007", "E018", "E127"]:
                continue
            follow = "Я изучаю её в 2026/2027 учебном году."
            resolved = case["input"] + " " + follow
            for mode in [False, True]:
                app = Rag(search, client, reference_only=True, rewrite_query=mode)
                answer, t = app.turn(
                    "controlled",
                    "test",
                    profiles[case["student_profile_id"]],
                    resolved,
                    case["now"],
                )
                row = dict(
                    id=case["id"],
                    rewrite=mode,
                    history=[case["input"], "Уточни период изучения.", follow],
                    query=t.get("rewrite", {}).get("search_query", resolved),
                    answer=answer["answer"],
                    status=answer["status"],
                    cited=[h["doc_id"] for h in answer["citations"]],
                    gold=sorted(allowed(case)),
                    retrieved=[h["doc_id"] for h in t["retrieved"]],
                    calls=t["calls"],
                    usage=t["usage"],
                    ms=1000 * t["latency_sec"],
                    error=t["error"],
                )
                print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
    client.close()


if __name__ == "__main__":
    main()
