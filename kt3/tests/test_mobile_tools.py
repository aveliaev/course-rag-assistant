"""Проверки составных запросов через публичные JSON-контракты мобильного приложения."""

import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg

from fkn_assistant.api.mobile import MobileGateway
from fkn_assistant.applications.forms import Sandbox
from fkn_assistant.applications.schedule import ScheduleUnavailable, load_schedule
from fkn_assistant.applications.tool_plan import build_plan
from fkn_assistant.config import REPO
from fkn_assistant.model_client import Completion
from fkn_assistant.providers.gigachat import MODEL
from fkn_assistant.rag import Rag
from fkn_assistant.snapshot import snapshot

NOW = datetime.fromisoformat("2026-12-14T09:00:00+03:00")


class PlanTests(unittest.TestCase):
    def test_routes(self):
        """Отличает вопрос о правилах от личного действия, сохраняя порядок шагов."""
        for text, expected in (
            ("Как заказать справку об обучении?", ["rag_answer"]),
            ("Оформи справку и пропуск", ["enrollment_certificate", "temp_pass"]),
            ("Как пересдать экзамен?", ["rag_answer"]),
            ("Узнай, когда первый экзамен", ["schedule"]),
            ("Напомни, когда мой первый экзамен", ["schedule"]),
            ("Покажи расписание и дедлайны", ["schedule", "list_deadlines"]),
            (
                "Когда первый экзамен и напомни за три дня",
                ["schedule", "create_deadline"],
            ),
            (
                "Напомни подготовиться за три дня до первого экзамена",
                ["schedule", "create_deadline"],
            ),
            (
                "Добавь задачу «Проверить и показать расписание» завтра",
                ["create_deadline"],
            ),
            ("Напомни за час до него", ["create_deadline"]),
            (
                "Тогда напомни за день до последнего экзамена",
                ["schedule", "create_deadline"],
            ),
        ):
            with self.subTest(text=text):
                self.assertEqual([s.name for s in build_plan(text)], expected)

    def test_no_write(self):
        """Не исполняет отменённые, условные или процитированные действия."""
        for text in (
            "Как добавить дедлайн на завтра?",
            "Не добавляй дедлайн «Сдать отчёт» завтра",
            "Если есть экзамен, добавь дедлайн подготовиться завтра",
            "Я сказал, добавь дедлайн сдать эссе завтра, но передумал",
            "Что значит «добавь дедлайн сдать эссе завтра»?",
        ):
            with self.subTest(text=text):
                self.assertNotIn("create_deadline", [s.name for s in build_plan(text)])


class MobileGatewayCase(unittest.TestCase):
    """Реальные транзакции PostgreSQL, контролируемые ответы Qdrant и GigaChat."""

    tools_only = False

    def setUp(self):
        """Изолирует владельца, время и базу. Внешние запросы не выполняются."""
        try:
            sandbox = Sandbox()
        except psycopg.OperationalError:
            self.skipTest("PostgreSQL недоступен")
        self.addCleanup(sandbox.db.close)
        sandbox.db.execute("BEGIN")
        self.addCleanup(sandbox.db.execute, "ROLLBACK")
        self.session = str(uuid4())
        self.now = NOW
        profile = json.loads(snapshot(REPO, "students.json"))[0] | {"id": str(uuid4())}
        self.search, self.client = Mock(), Mock()
        self.search.linked_syllabus.return_value = None
        self.search.retrieve.return_value = [
            dict(
                title="Правила",
                doc_kind="regulation",
                doc_id="doc",
                clause_id="п. 3",
                version="2026",
                citation_id="doc:1",
                score=1.0,
                source_url="https://www.hse.ru/rules",
                path="/private/doc",
                text="Порядок подачи апелляции.",
            )
        ]
        self.client.count_tokens.side_effect = lambda model, pieces, deadline: [
            10
        ] * len(pieces)
        output = dict(status="answer", answer="См. порядок.", citations=["S1"])
        self.client.generate.return_value = Completion(
            json.dumps(output), MODEL, {}, "stop", "fixture"
        )
        rag = Rag(self.search, self.client, sandbox=sandbox, final=True)
        with patch.dict("os.environ", {}, clear=True):
            self.calendar = Mock(return_value=load_schedule(profile["id"], NOW))
        self.gateway = MobileGateway(
            rag,
            profile,
            clock=lambda: self.now,
            schedule_provider=self.calendar,
            tools_only=self.tools_only,
        )

    def post(self, path, **body):
        """Отправляет запрос с тем же представлением UUID и дат, что и клиент Swift."""
        return self.gateway.post("/api/" + path, json.dumps(body).encode())

    def ask(self, text, **overrides):
        """Проверяет успешный HTTP-статус и возвращает ответ чата."""
        payload = {
            "session_id": self.session,
            "request_id": str(uuid4()),
            "question": text,
        } | overrides
        status, reply = self.post("chat", **payload)
        self.assertEqual(status, 200)
        return reply

    def student(self, action="overview", **data):
        """Получает единое состояние вкладок после изменения или чтения."""
        status, reply = self.post("student", action=action, **data)
        self.assertEqual(status, 200)
        return reply

    def press(self, card, action, session=None):
        """Имитирует нажатие конкретной карточки с привязкой к сессии и версии."""
        button = {k: card[k] for k in ("draft_id", "revision", "confirmation")}
        status, reply = self.post(
            "chat",
            session_id=session or self.session,
            button=button | {"action": action},
        )
        self.assertEqual(status, 200)
        return reply


class MobileToolsTests(MobileGatewayCase):
    """Регрессия локального режима с выбором действий без внешней модели."""

    tools_only = True

    def test_one_turn_all_nodes(self):
        """Соединяет проверенный источник, дату экзамена, дедлайн и две карточки."""
        reply = self.ask(
            "Как подать апелляцию? Когда первый экзамен и напомни подготовиться за три дня до него. "
            "Оформи справку для визы на английском и временный пропуск. Покажи дедлайны"
        )
        self.assertEqual(
            reply["tools"],
            [
                "search_documents",
                "get_schedule",
                "create_deadline",
                "prepare_certificate",
                "prepare_temporary_pass",
                "list_deadlines",
            ],
        )
        self.assertEqual(reply["status"], "partial")
        self.assertEqual(reply["sources"][0]["url"], "https://www.hse.ru/rules")
        self.assertEqual(len(reply["drafts"]), 2)
        self.assertEqual(len(reply["deadlines"]), 1)
        task = reply["deadlines"][0]
        self.assertEqual(task["due"], "2026-12-21T11:10:00+03:00")
        self.assertIn(reply["lessons"][0]["title"], task["title"])
        self.assertNotIn("student_id", str(reply))
        self.assertEqual(self.student()["deadlines"], [task])
        self.client.generate.assert_called_once()

    def test_forms_and_rag_do_not_steal_each_other(self):
        """Дополняет две заявки в произвольном порядке и подтверждает только выбранную."""
        cert, badge = self.ask("Нужна справка и временный пропуск")["drafts"]
        self.assertEqual(self.ask("Как подать апелляцию?")["text"], "См. порядок.")
        filled = self.ask("На английском для визы")["draft"]
        self.assertEqual(cert["draft_id"], filled["draft_id"])
        self.assertEqual(filled["fields"]["language"], "en")
        second = self.ask("Забыл пропуск в DEMO_A")["draft"]
        self.assertEqual(badge["draft_id"], second["draft_id"])
        self.assertNotIn("number", self.ask("Подтверждаю"))
        self.assertEqual(
            self.press(filled, "confirm", str(uuid4()))["status"], "refuse"
        )
        self.assertEqual(self.press(second, "cancel")["status"], "cancelled")
        receipt = self.press(filled, "confirm")
        self.assertEqual(receipt["status"], "submitted")
        self.assertEqual(receipt["number"], self.press(filled, "confirm")["number"])
        self.client.generate.assert_called_once()

    def test_replay_and_conflicting_reuse(self):
        """Сетевой повтор сохраняет исходный срок и ревизию, подмена текста отклоняется."""
        request_id = str(uuid4())
        text = "Напомни сдать эссе через час и оформи справку на русском для визы"
        reply = self.ask(text, request_id=request_id)
        self.now += timedelta(minutes=5)
        self.assertEqual(reply, self.ask(text, request_id=request_id))
        self.assertEqual(
            self.post(
                "chat",
                session_id=self.session,
                request_id=request_id,
                question="Забыл пропуск",
            )[0],
            422,
        )
        self.assertEqual(len(self.student()["deadlines"]), 1)
        self.client.generate.assert_not_called()

    def test_session_and_expiry(self):
        """Использует только результат своего чата и забывает его через 30 минут."""
        self.ask("Когда первый экзамен?")
        text = "Напомни за час до него"
        self.assertNotIn("deadlines", self.ask(text, session_id=str(uuid4())))
        self.assertIn("deadlines", self.ask(text))
        self.assertEqual(
            self.ask("Тогда напомни за день до последнего экзамена")["deadlines"][0][
                "due"
            ][:10],
            "2026-12-27",
        )
        self.now += timedelta(minutes=30)
        self.assertNotIn("deadlines", self.ask(text))
        self.assertEqual(len(self.student()["deadlines"]), 2)

    def test_partial_and_empty_schedule(self):
        """При сбое или неоднозначности не привязывает задачу к старому результату."""
        self.ask("Первый экзамен")
        for text in ["Покажи расписание", "Когда первый экзамен по физике?"]:
            result = self.ask(text + " и напомни за день до него")
            self.assertNotIn("create_deadline", result["tools"])
        self.calendar.side_effect = ScheduleUnavailable()
        reply = self.ask(
            "Напомни за день до первого экзамена и оформи справку для визы на русском"
        )
        self.assertEqual(reply["status"], "partial")
        self.assertEqual(reply["draft"]["fields"]["language"], "ru")
        state = self.student()
        self.assertTrue(state["schedule_error"])
        self.assertFalse(state["deadlines"])
        self.assertFalse(state["demo"])

    def test_clarify_and_complete(self):
        """Уточняет дату и название. Изменения из вкладки видны в чате."""
        self.assertEqual(self.ask("Добавь дедлайн сдать отчёт")["status"], "clarify")
        task = self.ask("Завтра в 16:00")["deadlines"][0]
        self.assertEqual(task["due"], "2026-12-15T16:00:00+03:00")
        self.student("set_completed", id=task["id"], completed=True)
        self.assertEqual(self.ask("Покажи дедлайны")["deadlines"], [])
        self.ask("Добавь дедлайн завтра")
        self.assertEqual(self.ask("Сдать эссе")["deadlines"][0]["title"], "Сдать эссе")
        self.student("add_deadline", title="Реферат", due="2026-12-19T13:00:00Z")
        self.assertIn("Реферат", self.ask("Покажи мои дедлайны")["text"])
        self.client.generate.assert_not_called()

    def test_rejected_before_writes(self):
        """Не допускает выбора владельца, чрезмерного плана и неоднозначных дат."""
        for data in [
            dict(action="overview", owner="other"),
            dict(action="set_completed", id=str(uuid4()), completed=True),
            dict(action="add_deadline", title="Дело", due="2026-12-15T18:00"),
            dict(action="add_deadline", title="Дело", due="2026-12-12T18:00:00Z"),
        ]:
            self.assertEqual(self.post("student", **data)[0], 422)
        self.assertFalse(
            self.ask("Добавь дедлайн сдать эссе завтра;" + "Покажи дедлайны;" * 8)[
                "tools"
            ]
        )
        self.assertFalse(self.student()["deadlines"])

    def test_calendar_changes_and_ambiguity(self):
        """Не использует старое занятие после изменения календаря, ждёт выбора экзамена."""
        reply = self.ask("Напомни за день до экзамена")
        self.assertNotIn("create_deadline", reply["tools"])
        chosen = self.ask("До второго")
        self.assertEqual(chosen["deadlines"][0]["due"][:10], "2026-12-24")
        self.calendar.return_value = ([], False)
        changed = self.ask("Напомни за час до него")
        self.assertNotIn("create_deadline", changed["tools"])
        self.assertIn("изменилось", changed["text"])

    def test_explicit_tools_only_mode(self):
        """При отключённом RAG продолжает остальные шаги без обращения к модели."""
        self.gateway.rag.search = self.gateway.rag.client = None
        reply = self.ask(
            "Как подать апелляцию? Напомни за день до первого экзамена и оформи справку для визы на русском"
        )
        self.assertIn("отключён", reply["text"])
        self.assertEqual(reply["status"], "partial")
        self.assertEqual(len(reply["deadlines"]), 1)
        self.assertEqual(reply["draft"]["fields"]["language"], "ru")
        self.search.retrieve.assert_not_called()
        self.client.generate.assert_not_called()
