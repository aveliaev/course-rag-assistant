"""Integration checks with real Qdrant and a synthetic PostgreSQL space."""

import json
import uuid
from pathlib import Path

from fkn_assistant.config import REPO
from fkn_assistant.evaluation.dataset import snapshot
from fkn_assistant.evaluation.dialogues import scenarios
from fkn_assistant.rag import Rag
from fkn_assistant.retrieval.course_search import CourseSearch
from fkn_assistant.retrieval.retrieval_config import calibration


def check():
    """Проверяет переходы диалога на индексе Qdrant с отдельным пространством учебных заявок."""
    profiles = {p["id"]: p for p in json.loads(snapshot(REPO, "students.json"))}
    cases = {
        x["id"]: x
        for x in map(json.loads, snapshot(REPO, "dev_148.jsonl").splitlines())
    }
    app = Rag(
        CourseSearch(REPO), None, final=True, threshold=calibration()["threshold"]
    )
    results = scenarios(app, profiles["demo-student-001"])
    out = [
        dict(
            id=r["scenario"],
            passed=r["passed"],
            events=r["journal"],
            applications=r["applications"],
        )
        for r in results
    ]
    for key in ("E002", "E127"):
        case = cases[key]
        space = uuid.uuid4().hex
        turns = []
        for i, q in enumerate([case["input"], "2026/2027"]):
            a, t = app.turn(
                space,
                "test",
                profiles[case["student_profile_id"]],
                q,
                f"2026-10-27T14:0{i}:00+03:00",
            )
            turns.append(dict(status=a["status"], answer=a["answer"], steps=t["steps"]))
        ok = (
            all(a["status"] == "clarify" and "поток" in a["answer"] for a in turns)
            and "учебный год" not in turns[1]["answer"]
        )
        out.append(dict(id=key, passed=ok, turns=turns))
    a, t = app.turn(
        uuid.uuid4().hex,
        "test",
        profiles["demo-student-001"],
        "Где офис?",
        "2026-10-27T14:00:00+03:00",
        fail="search",
    )
    out.append(
        dict(
            id="search_error",
            passed=a["status"] == "refuse"
            and t["error"]["code"] == "search_unavailable",
            steps=t["steps"],
        )
    )
    print([(r["id"], r["passed"]) for r in out])
    (Path(__file__).parent / "evidence/dialogues.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=2) + "\n"
    )
    assert all(r["passed"] for r in out)


if __name__ == "__main__":
    check()
