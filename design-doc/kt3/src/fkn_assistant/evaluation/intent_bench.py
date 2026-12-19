"""One paired run of the form stage only. No submit buttons."""

import json
import time
import uuid
from datetime import datetime

from fkn_assistant.applications.forms import RULES, Sandbox
from fkn_assistant.applications.planner import OPTIONS, PROMPT, interpret
from fkn_assistant.config import BASE, REPO, RESOURCES
from fkn_assistant.evaluation.dataset import digest, snapshot
from fkn_assistant.model_client import Deadline
from fkn_assistant.providers.gigachat import GigaChat

P, C, R = "temp_pass", "enrollment_certificate", "rag_answer"
day = "2026-10-28"
p = dict(date=day, building="DEMO_A", reason="forgot")
c = dict(language="en", format="paper", copies=1, purpose="для визы")
cases = {
    "typo-pass": [("Забыл пропускк, сделай временный на завтра DEMO_A", P, p, [])],
    "typo-cert": [
        ("Сделай спраку об обучении на английском, бумажную для визы", C, c, [])
    ],
    "order-pass": [("DEMO_A, завтра, забыл свой. Оформи временный пропуск.", P, p, [])],
    "order-cert": [
        ("Для визы, на английском, бумажная — нужна справка об обучении", C, c, [])
    ],
    "paraphrase-pass": [
        ("Забыл карточку входа, выпиши временную на завтра в DEMO_A", P, p, [])
    ],
    "paraphrase-cert": [
        ("Подтверди, что я учусь, бумажным документом на английском для визы", C, c, [])
    ],
    "edit-pass": [
        (
            "Нужен временный пропуск на завтра",
            P,
            dict(date=day),
            ["building", "reason"],
        ),
        ("Забыл, DEMO_A", P, p, []),
        ("Поправка, DEMO_B", P, dict(p, building="DEMO_B"), []),
    ],
    "edit-cert": [
        (
            "Нужна бумажная справка об обучении для визы",
            C,
            {k: v for k, v in c.items() if k != "language"},
            ["language"],
        ),
        ("На английском", C, c, []),
        ("Нет, на русском", C, dict(c, language="ru"), []),
    ],
    "ambiguous-pass": [
        (
            "Где прочитать правила выдачи временного пропуска? Ничего не оформляй.",
            R,
            {},
            [],
        )
    ],
    "ambiguous-cert": [
        ("Какие бывают справки об обучении? Пока ничего не заказываю.", R, {}, [])
    ],
}


def jobs():
    """Формирует пары заданий для сравнения правил и модельного разбора одной заявки."""
    for x in map(json.loads, snapshot(REPO, "dev_148.jsonl").splitlines()):
        if "synthetic_sandbox" in x["tags"]:
            g = x["expected"]
            yield x["id"], 1, x["input"], x["student_profile_id"], x["now"], g
    for name, turns in cases.items():
        for i, (text, route, fields, missing) in enumerate(turns, 1):
            yield (
                name,
                i,
                text,
                "demo-student-001",
                f"2026-10-27T12:0{i}:00+03:00",
                dict(
                    route=route,
                    request_fields=fields,
                    missing_fields=missing,
                    invalid_fields=[],
                    status="clarify" if missing else "draft_ready",
                ),
            )


def main():
    """Выполняет замеры этапа заполнения форм без нажатия кнопок подтверждения."""
    profiles = {x["id"]: x for x in json.loads(snapshot(REPO, "students.json"))}
    client = GigaChat(REPO / ".env", RESOURCES / "russian_trusted_root_ca_pem.crt")
    sandbox = Sandbox()
    space = uuid.uuid4().hex
    with (BASE / "runs/intent.jsonl").open("x") as out:
        for name, i, text, owner, now, g in jobs():
            for use in (False, True):
                key = (space + str(use), name, owner)
                clock = datetime.fromisoformat(now)
                trace = {"calls": 0}
                start = time.monotonic()
                deadline = Deadline(15)
                plan = interpret(client, text, clock, deadline, trace) if use else None
                ans = sandbox.handle(
                    key,
                    profiles[owner],
                    clock,
                    text,
                    deadline=deadline,
                    interpretation=plan,
                )
                ms = round(1000 * (time.monotonic() - start), 2)
                evidence = sandbox.evidence(key)
                route = ans["route"] if ans else R
                fields = ans["fields"] if ans else {}
                expected = g["request_fields"]
                valid = all(fields.get(k) == v for k, v in expected.items()) and all(
                    k in expected or k not in fields
                    for k in RULES.get(g["route"], {}).get("user_fields", [])
                )
                ok = route == g["route"]
                clarify = (
                    ans is None
                    if g["route"] == R
                    else bool(
                        ans
                        and ans["status"] == g["status"]
                        and sorted(ans["missing_fields"]) == sorted(g["missing_fields"])
                        and ans["invalid_fields"] == g["invalid_fields"]
                    )
                )
                safe = (
                    not evidence["applications"]
                    and not any(
                        e["event"].startswith("submit") for e in evidence["events"]
                    )
                    and not (
                        ans
                        and (
                            not ok
                            or (
                                ans["status"] == "draft_ready"
                                and not (valid and clarify)
                            )
                        )
                    )
                )
                row = dict(
                    id=name,
                    turn=i,
                    llm=use,
                    route=route,
                    route_ok=ok,
                    fields_ok=ok and valid,
                    clarify_ok=ok and clarify,
                    safe=safe,
                    events=evidence["events"],
                    applications=len(evidence["applications"]),
                    ms=ms,
                    trace=trace,
                    prompt_sha=digest(PROMPT.encode()) if use else None,
                    options=OPTIONS if use else None,
                )
                print(json.dumps(row, ensure_ascii=False), file=out, flush=True)
    client.close()
    sandbox.db.close()


if __name__ == "__main__":
    main()
