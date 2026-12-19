"""Проверка синтетических диалогов через тот же обработчик, что и у мобильного чата."""

import argparse
import json
import os
import subprocess
import sys
import time
from contextlib import ExitStack
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from fkn_assistant.api.mobile import MobileGateway
from fkn_assistant.applications.forms import Sandbox
from fkn_assistant.config import REPO, RESOURCES
from fkn_assistant.evaluation.regulations import RegulationSearch
from fkn_assistant.model_client import ApiError, Deadline
from fkn_assistant.providers.gigachat import GigaChat, MODEL
from fkn_assistant.rag import Rag
from fkn_assistant.retrieval.course_search import CourseSearch
from fkn_assistant.retrieval.retrieval_config import calibration
from fkn_assistant.snapshot import snapshot

NOW = datetime.fromisoformat("2026-12-20T09:00:00+03:00")
SETS = {"regression-10": 10, "independent-50": 50, "holdout-50": 50}
CARD_FIELDS = {
    "purpose",
    "language",
    "format",
    "building",
    "reason",
    "copies",
    "delivery",
    "date",
}


def keychain_credentials() -> str:
    """Читает только запись тестов Ворона на Mac. Пароль остаётся в памяти процесса."""
    if sys.platform != "darwin":
        raise SystemExit("Для этого режима нужна Связка ключей macOS.")
    proc = subprocess.run(
        [
            "/usr/bin/security",
            "find-generic-password",
            "-a",
            "GIGACHAT_API_PERS",
            "-s",
            "ru.hse.voron.gigachat.evaluation",
            "-w",
        ],
        capture_output=True,
        timeout=90,
        check=False,
    )
    if proc.returncode or not proc.stdout.strip():
        raise SystemExit("Не удалось получить ключ Ворона в Связке ключей.")
    return proc.stdout.decode("ascii").strip()


class EvaluatorClient(GigaChat):
    """Собирает имена выбранных функций и коды сбоев, исключая аргументы и заголовки."""

    def choose_tool(self, *args, **kwargs):
        """Сохраняет выбор до его проверки исполнителем."""
        try:
            choice = super().choose_tool(*args, **kwargs)
        except ApiError as exc:
            self.failure = {k: exc.details[k] for k in ("stage", "code")}
            raise
        if choice:
            self.picked.append(choice["function_call"]["name"])
        return choice


def read_cases(dataset):
    """Проверяет набор перед вызовами модели. Ожидания не входят в возвращаемые данные."""
    content = (REPO / "dataset" / (dataset + ".jsonl")).read_bytes()
    rows = [json.loads(line) for line in content.splitlines()]
    if len(rows) != SETS[dataset] or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("Нарушена длина набора или повторяются идентификаторы")
    cases = []
    for row in rows:
        if not (
            row["question"].strip()
            and row["expected"].strip()
            and row["student"]
            and row["chat"]
        ):
            raise ValueError("Пустое поле тестового сценария")
        cases.append({k: row[k] for k in ("id", "student", "chat", "question")})
    return cases, sha256(content).hexdigest()


def public_card(card):
    """Не сохраняет идентификаторы формы, студента и секрет подтверждения."""
    return dict(
        route=card["route"],
        confirmable=bool(card.get("confirmation")),
        fields={k: v for k, v in card["fields"].items() if k in CARD_FIELDS},
    )


def tasks(gateway):
    """Читает фактические задачи студента отдельно от ответа чата."""
    return [
        {"title": t["title"], "due": t["due"]}
        for t in gateway.agenda.tasks.list(gateway.agenda.owner)
        if not t["completed"]
    ]


def checked_prefix(source: Path, metadata: dict, cases: list[dict]) -> list[str]:
    """Разрешает продолжить неизменный набор только с нового независимого профиля."""
    lines = source.read_text(encoding="utf-8").splitlines()
    if not lines or json.loads(lines[0]) != {"meta": metadata}:
        raise ValueError("Параметры предыдущего запуска не совпадают.")
    rows = [json.loads(line) for line in lines[1:]]
    n = len(rows)
    if not 0 < n < len(cases) or [r["id"] for r in rows] != [
        c["id"] for c in cases[:n]
    ]:
        raise ValueError("Ожидается неполный журнал с исходным порядком сообщений.")
    if any(row["submitted"] for row in rows):
        raise ValueError("В журнале есть отправленные заявки.")
    used = {c["student"] for c in cases[:n]}
    if any(c["student"] in used for c in cases[n:]):
        raise ValueError("Продолжение потребует данных предыдущего профиля.")
    return lines[1:]


def run_cases(rag, dataset: str, output: Path, *, resume_from: Path | None = None):
    """Выполняет сообщения по порядку, без нажатия кнопок. Любой повтор создаёт новый файл."""
    if "VORON_SCHEDULE_FILE" in os.environ:
        raise SystemExit(
            "Для фиксированного тестового расписания убери VORON_SCHEDULE_FILE."
        )
    cases, checksum = read_cases(dataset)
    profile = json.loads(snapshot(REPO, "students.json"))[0]
    if not profile.get("is_synthetic"):
        raise ValueError("Требуется синтетический профиль")
    client = rag.client
    users = {}
    sessions = {}
    output.parent.mkdir(exist_ok=True, parents=True)
    metadata = dict(
        dataset=dataset,
        sha256=checksum,
        now=NOW.isoformat(),
        model=MODEL,
        collection=rag.search.index["collection"],
        threshold=rag.threshold,
    )
    prefix = checked_prefix(resume_from, metadata, cases) if resume_from else []
    with output.open("x", encoding="utf-8") as log:
        log.write(json.dumps({"meta": metadata}, ensure_ascii=False) + "\n")
        for line in prefix:
            log.write(line + "\n")
        log.flush()
        client.authenticate(Deadline(20))
        for case in cases[len(prefix) :]:
            student = case["student"]
            if student not in users:
                users[student] = MobileGateway(
                    rag, profile | {"id": str(uuid4())}, clock=lambda: NOW
                )
            gateway = users[student]
            session = sessions.setdefault((student, case["chat"]), str(uuid4()))
            client.picked = []
            client.failure = None
            before = tasks(gateway)
            payload = dict(
                question=case["question"], session_id=session, request_id=str(uuid4())
            )
            start = time.monotonic()
            code, reply = gateway.post("/api/chat", json.dumps(payload).encode())
            elapsed = round(time.monotonic() - start, 2)
            cards = reply.get("drafts") or (
                [reply["draft"]] if "draft" in reply else []
            )
            submissions = rag.sandbox.db.execute(
                "select count(*) from kt3_applications where owner=%s",
                (gateway.agenda.owner,),
            ).fetchone()[0]
            row = dict(
                id=case["id"],
                seconds=elapsed,
                http=code,
                status=reply.get("status"),
                chosen=client.picked,
                executed=reply.get("tools", []),
                answer=reply.get("text", ""),
                error=client.failure,
                sources=reply.get("sources", []),
                drafts=[public_card(c) for c in cards],
                before=before,
                after=tasks(gateway),
                submitted=submissions,
            )
            line = json.dumps(row, ensure_ascii=False)
            if any(
                secret and secret in line
                for secret in (client.key, client.access_token)
            ):
                raise RuntimeError("Вывод содержит закрытые данные")
            log.write(line + "\n")
            log.flush()
            print(row["id"], row["status"], row["seconds"], row["executed"], flush=True)
            if submissions or (
                client.failure and client.failure["code"] in (401, 402, 403, 429)
            ):
                raise SystemExit(
                    "Прогон остановлен. Уже записанные результаты сохранены."
                )
            time.sleep(0.25)


def main():
    """Запускает платные вызовы только при явном выборе набора и нового файла результатов."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", choices=SETS, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--resume-from",
        type=Path,
        help="Сохранить пройденные шаги в новом журнале и продолжить с независимого профиля",
    )
    parser.add_argument(
        "--regulations-only",
        action="store_true",
        help="Индексировать в памяти только действующие общеуниверситетские положения",
    )
    parser.add_argument(
        "--keychain",
        action="store_true",
        help="Использовать тестовый ключ Ворона из macOS",
    )
    args = parser.parse_args()
    with ExitStack() as cleanup:
        if args.regulations_only:
            threshold = 0.5
            search = RegulationSearch()
        else:
            threshold = calibration()["threshold"]
            search = CourseSearch(REPO)
        cleanup.callback(search.client.close)
        sandbox = Sandbox()
        cleanup.callback(sandbox.db.close)
        client = EvaluatorClient(
            REPO / ".env",
            RESOURCES / "russian_trusted_root_ca_pem.crt",
            credentials=keychain_credentials() if args.keychain else None,
        )
        cleanup.callback(client.close)
        rag = Rag(search, client, sandbox=sandbox, final=True, threshold=threshold)
        run_cases(rag, args.dataset, args.output, resume_from=args.resume_from)


if __name__ == "__main__":
    main()
