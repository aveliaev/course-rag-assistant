"""Проверяет, что данные «Ворона» переживают перезапуск PostgreSQL.

Запуск из корня репозитория: PYTHONPATH=kt3/src kt3/.venv/bin/python scripts/check_persistence.py
Нужен Docker. Скрипт создаёт временный контейнер и том и удаляет их в конце.
Рабочая база и тома из kt3/infra/compose.yaml не используются.
"""

import os
import re
import socket
import subprocess
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "voron-persistence-" + uuid.uuid4().hex[:8]
IMAGE = re.search(r"postgres:\S+", (ROOT / "kt3/infra/compose.yaml").read_text())[0]
NOW = datetime.fromisoformat("2026-10-27T10:00:00+03:00")
SESSION = ("persistence", "session", "fixture")
PROFILE = dict(
    id="fixture",
    is_synthetic=True,
    status="studying",
    level="Бакалавриат",
    educational_program="ПМИ",
    faculty="ФКН",
    campus="Москва",
    admission_year=2024,
    course=3,
    full_name="Тестовый Студент",
)
TABLES = (
    "kt3_drafts",
    "kt3_applications",
    "kt3_events",
    "kt3_history",
    "kt3_deadlines",
)


def free_port():
    """Выбирает свободный порт: он должен сохраниться после перезапуска контейнера."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


PORT = free_port()


def docker(*args):
    """Выполняет команду Docker и возвращает её вывод."""
    done = subprocess.run(["docker", *args], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(f"docker {args[0]}: {done.stderr.strip()}")
    return done.stdout.strip()


def start(volume):
    """Запускает временный PostgreSQL той же версии, что в compose.yaml."""
    docker(
        *("run", "-d", "--name", NAME, "-p", f"127.0.0.1:{PORT}:5432"),
        *("-e", "POSTGRES_USER=kt3", "-e", "POSTGRES_DB=kt3"),
        *("-e", "POSTGRES_HOST_AUTH_METHOD=trust"),
        *("-v", f"{volume}:/var/lib/postgresql/data", IMAGE),
    )


def connect():
    """Ждёт готовности базы и открывает её тем же кодом, что и сервер при запуске."""
    import psycopg

    from fkn_assistant.applications import forms
    from fkn_assistant.applications.deadlines import DeadlineStore

    for attempt in range(60):
        try:
            forms.DSN = f"postgresql://kt3@127.0.0.1:{PORT}/kt3"
            sandbox = forms.Sandbox()
            return sandbox, DeadlineStore(sandbox.db)
        except psycopg.OperationalError:
            if attempt == 59:
                raise
            time.sleep(0.5)


def contents(sandbox):
    """Читает все строки всех таблиц для точного сравнения."""
    return {
        table: sorted(map(repr, sandbox.db.execute(f"select * from {table}")))
        for table in TABLES
    }


def confirm(sandbox, draft):
    """Нажимает «Подтвердить» на ранее показанной карточке."""
    button = {k: draft[k] for k in ("draft_id", "revision", "confirmation")}
    return sandbox.handle(
        SESSION,
        PROFILE,
        NOW + timedelta(minutes=5),
        "",
        button=button | {"action": "confirm"},
    )


def fill(sandbox, deadlines):
    """Записывает переписку, задачу, отправленную заявку и неподтверждённый черновик."""
    for i in range(3):
        sandbox.remember(SESSION, NOW, f"Вопрос {i}", f"Ответ {i}")
    deadlines.add("fixture", "Сдать отчёт", NOW + timedelta(days=3))
    submitted = sandbox.handle(
        SESSION,
        PROFILE,
        NOW,
        "Нужна справка об обучении на русском, 1 экземпляр",
        target_route="enrollment_certificate",
    )
    assert submitted["status"] == "draft_ready", submitted
    number = confirm(sandbox, submitted)["number"]
    waiting = sandbox.handle(
        SESSION,
        PROFILE,
        NOW,
        "Нужна справка об обучении на английском, 2 экземпляра",
        target_route="enrollment_certificate",
    )
    assert waiting["status"] == "draft_ready", waiting
    return submitted, number, waiting


def outage(sandbox, before):
    """Останавливает и запускает базу, не пересоздавая объекты работающего сервера."""
    import psycopg

    docker("stop", NAME)
    try:
        sandbox.history(SESSION, NOW)
        refused = False
    except psycopg.OperationalError:
        refused = True
    docker("start", NAME)
    for _ in range(60):
        try:
            return refused, contents(sandbox) == before
        except psycopg.OperationalError:
            time.sleep(0.5)
    return refused, False


def main():
    """Проходит три вида перезапуска и контрольный запуск с пустым томом."""
    volumes = [NAME, NAME + "-empty"]
    failed = False

    def report(name, ok):
        """Печатает итог проверки и запоминает неудачу."""
        nonlocal failed
        failed |= not ok
        print(("OK  " if ok else "FAIL"), name)

    def recreate(volume):
        """Удаляет контейнер и создаёт новый на указанном томе."""
        docker("rm", "-f", NAME)
        start(volume)

    print("Образ:", IMAGE.split("@")[0])
    try:
        start(volumes[0])
        sandbox, deadlines = connect()
        submitted, number, waiting = fill(sandbox, deadlines)
        before = contents(sandbox)
        print("Строк до:", {k: len(v) for k, v in before.items()})
        report("до перезапуска заполнены все таблицы", all(before.values()))
        for name, restart in (
            ("обычный перезапуск", lambda: docker("restart", NAME)),
            (
                "аварийная остановка (SIGKILL)",
                lambda: (docker("kill", NAME), docker("start", NAME)),
            ),
            ("новый контейнер на том же томе", lambda: recreate(volumes[0])),
        ):
            sandbox.db.close()
            restart()
            sandbox, deadlines = connect()
            report(f"{name}: все строки совпали", contents(sandbox) == before)
        refused, restored = outage(sandbox, before)
        report("при остановленной базе сервер получает ошибку", refused)
        report("сервер сам подключился после запуска базы", restored)
        report(
            "история диалога читается по порядку",
            sandbox.history(SESSION, NOW)
            == [(f"Вопрос {i}", f"Ответ {i}") for i in range(3)],
        )
        report(
            "повторное подтверждение вернуло прежний номер",
            confirm(sandbox, submitted).get("number") == number,
        )
        first = confirm(sandbox, waiting)
        report(
            "черновик, созданный до перезапуска, отправился",
            first["status"] == "submitted" and first["number"] != number,
        )
        sandbox.db.close()
        recreate(volumes[1])
        sandbox, _ = connect()
        report(
            "контроль: на пустом томе данных нет", not any(contents(sandbox).values())
        )
        sandbox.db.close()
    finally:
        subprocess.run(["docker", "rm", "-f", NAME], capture_output=True)
        subprocess.run(["docker", "volume", "rm", "-f", *volumes], capture_output=True)
    return int(failed)


if __name__ == "__main__":
    os.chdir(ROOT)
    sys.exit(main())
