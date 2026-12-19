"""Полный цикл выбора функций через мобильный API с PostgreSQL и ответами модели из теста."""

import json
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

from fkn_assistant.model_client import ApiError

from test_mobile_tools import MobileGatewayCase, NOW


def call(name, **arguments):
    """Формирует одно сообщение GigaChat v1 с аргументами и состоянием функций."""
    return {
        "role": "assistant",
        "content": "",
        "functions_state_id": str(uuid4()),
        "function_call": {"name": name, "arguments": arguments},
    }


class MobileAgentTests(MobileGatewayCase):
    """Модель видит результаты шагов, а эффект действий проверяется через API вкладок."""

    def script(self, *calls):
        """Сохраняет неизменную историю каждого обращения, включая завершающий ход."""
        self.rounds = []
        answers = iter([*calls, None])

        def choose(messages, functions, deadline, *, timeout):
            """Отдаёт следующее решение только после получения результата предыдущего."""
            self.rounds.append(deepcopy(messages))
            choice = next(answers)
            if callable(choice):
                return choice(json.loads(messages[-1]["content"]))
            return choice

        self.client.choose_tool.side_effect = choose

    def test_same_message_in_different_orders(self):
        """Порядок берётся из вызовов модели даже при неизменной фразе без ключевых слов."""
        day = call("get_schedule", query="сегодня")
        tasks = call("list_deadlines")
        for first, second in ((day, tasks), (tasks, day)):
            self.script(first, second)
            reply = self.ask(
                "Как у меня сегодня с учёбой и хвостами?", session_id=str(uuid4())
            )
            self.assertEqual(
                reply["tools"], [x["function_call"]["name"] for x in (first, second)]
            )
            self.assertEqual(len(reply["lessons"]), 2)
            self.assertEqual(len(self.rounds), 3)
            for history, step in zip(self.rounds[1:], (first, second), strict=True):
                self.assertEqual(history[-2], step)
                self.assertEqual(history[-1]["role"], "function")
                self.assertEqual(history[-1]["name"], step["function_call"]["name"])
                self.assertEqual(json.loads(history[-1]["content"])["status"], "answer")
        self.client.generate.assert_not_called()

    def test_breaks_are_requested_by_model(self):
        """Один и тот же параметр даты возвращает окна по выбору функции get_breaks."""
        self.script(call("get_breaks", query="сегодня"))
        reply = self.ask("Успею сегодня заглянуть в столовую?")
        self.assertEqual(reply["tools"], ["get_breaks"])
        self.assertIn("14:20–16:20", reply["text"])
        self.assertFalse(reply.get("lessons"))

    def test_exam_deadline_drafts_and_documents(self):
        """Проверяет пять инструментов, зависимый срок, приватность, повторы и кнопку."""
        exam = "Когда первый экзамен?"
        task = "Напомни подготовиться за три дня до него"
        certificate = "Оформи справку для визы на английском"
        badge = "Забыл пропуск в DEMO_A"
        question = "Как подать апелляцию?"
        text = f"{exam} {task}. {certificate}. {badge}. {question}"
        request_id = str(uuid4())

        def after_exam(result):
            """Запрашивает дедлайн только после получения ссылки на найденное занятие."""
            if ref := result.get("lesson_ref"):
                return call("create_deadline", query=task, lesson_ref=ref)
            return None

        self.script(
            call("get_schedule", query=exam),
            after_exam,
            call("prepare_certificate", query=certificate),
            call("prepare_temporary_pass", query=badge),
            call("search_documents", query=question),
        )
        reply = self.ask(text, request_id=request_id)
        self.assertEqual(
            reply["tools"],
            [
                "get_schedule",
                "create_deadline",
                "prepare_certificate",
                "prepare_temporary_pass",
                "search_documents",
            ],
        )
        self.assertEqual(len(self.rounds), 6)
        selection = json.loads(self.rounds[1][-1]["content"])
        self.assertEqual(selection["lesson_ref"], "s1")
        start = datetime.fromisoformat(reply["lessons"][0]["start"])
        due = datetime.fromisoformat(reply["deadlines"][0]["due"])
        self.assertEqual(start - due, timedelta(days=3))
        self.assertEqual(reply["sources"][0]["url"], "https://www.hse.ru/rules")
        self.client.generate.assert_called_once()
        certificate_card, pass_card = reply["drafts"]
        transcript = json.dumps(self.rounds)
        for card in (certificate_card, pass_card):
            self.assertTrue(card["confirmation"])
            self.assertNotIn(card["confirmation"], transcript)
            self.assertNotIn(card["draft_id"], transcript)
        for private in (
            self.session,
            request_id,
            reply["deadlines"][0]["id"],
            "/private/doc",
        ):
            self.assertNotIn(private, transcript)

        self.assertEqual(self.ask(text, request_id=request_id), reply)
        self.assertEqual(self.student()["deadlines"], reply["deadlines"])
        self.assertEqual(self.press(certificate_card, "confirm")["status"], "submitted")
        self.assertEqual(self.press(pass_card, "cancel")["status"], "cancelled")
        self.assertEqual(len(self.rounds), 6)

    def test_references_are_local_to_each_conversation(self):
        """В двух активных чатах ссылка previous указывает на своё занятие."""
        other = str(uuid4())
        for session, which in ((self.session, "первый"), (other, "последний")):
            query = f"Когда {which} экзамен?"
            self.script(call("get_schedule", query=query))
            self.ask(query, session_id=session)
        for session, expected in ((self.session, 23), (other, 27)):
            command = "Напомни за день до него"
            self.script(call("create_deadline", query=command, lesson_ref="previous"))
            answer = self.ask(command, session_id=session)
            self.assertEqual(
                datetime.fromisoformat(answer["deadlines"][0]["due"]).day, expected
            )
        self.assertEqual(len(self.student()["deadlines"]), 2)

    def test_resume_deadline(self):
        """Второй выбор модели дополняет прежнюю задачу дословным ответом о сроке."""
        command = "Добавь дедлайн сдать отчёт"
        self.script(call("create_deadline", query=command))
        self.assertEqual(self.ask(command)["status"], "clarify")
        self.assertFalse(self.student()["deadlines"])
        date = "Завтра в 16:00"
        self.script(call("create_deadline", query=date, resume=True))
        task = self.ask(date)["deadlines"][0]
        self.assertEqual(task["title"], "Сдать отчёт")
        self.assertEqual(
            datetime.fromisoformat(task["due"]),
            NOW.replace(hour=16) + timedelta(days=1),
        )

    def test_select_task_by_reference_and_show_all(self):
        """Разрешает метки до разбора дат. Порядок записей выбирает модель."""
        self.script(
            call("create_deadline", query="d2", lesson_ref=""),
            call("create_deadline", query="d1"),
            call("list_deadlines"),
        )
        answer = self.ask(
            "Напомни купить чай и кофе завтра к 10:30. "
            "Затем добавь задачу собрать макет в пятницу к 14:45. "
            "После этого выведи задачи."
        )
        context = json.loads(self.rounds[0][1]["content"])
        self.assertEqual(set(context["deadline_requests"]), {"d1", "d2"})
        self.assertEqual(
            answer["tools"], ["create_deadline", "create_deadline", "list_deadlines"]
        )
        tasks = self.student()["deadlines"]
        self.assertEqual(
            [(t["title"], t["due"][:16]) for t in tasks],
            [
                ("Купить чай и кофе", "2026-12-15T10:30"),
                ("Собрать макет", "2026-12-18T14:45"),
            ],
        )
        self.assertTrue(answer["text"].startswith("Добавил в дедлайны\nСобрать макет"))
        self.assertIn("Активные дедлайны", answer["text"])

    def test_relative_request_with_one_lesson(self):
        """При единственной подходящей паре можно не повторять ссылку в следующем сообщении."""
        self.script(call("get_schedule", query="первая лекция"))
        response = self.ask("Где первая лекция?")
        start = datetime.fromisoformat(response["lessons"][0]["start"])
        self.script(call("create_deadline", query="d1"))
        answer = self.ask("Тогда напомни взять ноутбук за 45 минут до неё.")
        self.assertEqual(answer["tools"], ["create_deadline"])
        (task,) = self.student()["deadlines"]
        self.assertEqual(
            datetime.fromisoformat(task["due"]), start - timedelta(minutes=45)
        )
        self.assertIn("Взять ноутбук", task["title"])

    def test_references_require_current_permission_and_valid_lesson(self):
        """Блокирует отрицание, цитату, замену части запроса и неопределённое занятие."""
        request = "Добавь задачу распечатать инструкцию завтра к 17:00"
        for text, key in (
            (f"Не надо. {request}", "d1"),
            (f"Объясни, {request}", "d1"),
            (f"Что означает «{request}»?", "d1"),
            (request + "?", "d1"),
            (request, "d2"),
            (request, request.replace("17:00", "12:00")),
            (request, request.split(" к ")[0]),
            ("Покажи список", "d1"),
        ):
            with self.subTest(text=text, key=key):
                self.script(call("create_deadline", query=key))
                self.assertFalse(self.ask(text)["tools"])
        self.script(
            call("get_schedule", query="первый экзамен"),
            call("get_schedule", query="последний экзамен"),
            call("create_deadline", query="d1"),
        )
        result = self.ask("Напомни взять карандаш за час до него")
        self.assertNotIn("create_deadline", result["tools"])
        self.assertFalse(self.student()["deadlines"])

    def test_alias_and_quote_cannot_write_twice(self):
        """Останавливает повтор под другим обозначением, не раскрывая текст в журнале."""
        task = "Напомни забрать билет через три часа"
        self.script(
            call("create_deadline", query="d1"), call("create_deadline", query=task)
        )
        with self.assertLogs("fkn_assistant.api.mobile_tools", level="INFO") as events:
            answer = self.ask(task)
        self.assertEqual(answer["tools"], ["create_deadline"])
        self.assertEqual(len(self.student()["deadlines"]), 1)
        self.assertIn("already_written", events.output[0])
        self.assertNotIn("билет", events.output[0])
        self.assertNotIn(self.session, events.output[0])

    def test_bad_arguments_and_unknown_calls_never_execute(self):
        """Блокирует подмену профиля, ложный срок, отправку формы и прямое подтверждение."""
        for bad in (
            call("get_schedule", query="сегодня", owner="foreign"),
            call("get_schedule", query=False),
            call("prepare_certificate", query="Нужна справка"),
            call("create_deadline", query="Добавь дедлайн экзамен завтра"),
            call("create_deadline", query="Напомни за день до него", lesson_ref="s22"),
            call("create_deadline", query="Да", resume="false"),
            call("confirm", action="confirm"),
            call("submit_application"),
        ):
            with self.subTest(bad=bad):
                self.script(bad)
                result = self.ask("Когда экзамен?")
                self.assertEqual(result["status"], "clarify")
                self.assertEqual(result["tools"], [])
                self.assertNotIn("draft", result)
        self.calendar.assert_not_called()
        self.assertFalse(self.student()["deadlines"])

    def test_repeat_and_limit(self):
        """Останавливает повтор и девятую операцию, не откатывая ранее выполненные шаги."""
        task = "Добавь дедлайн сдать эссе завтра"
        action = call("create_deadline", query=task)
        self.script(action, action)
        reply = self.ask(task)
        self.assertEqual(reply["tools"], ["create_deadline"])
        self.assertEqual(reply["status"], "partial")
        self.assertEqual(len(self.student()["deadlines"]), 1)
        self.script(
            *(call("get_schedule", query=f"{day} декабря") for day in range(14, 23))
        )
        result = self.ask("Покажи расписание с 14 по 22 декабря")
        self.assertEqual(len(result["tools"]), 8)
        self.assertEqual(result["status"], "partial")

    def test_error_after_write_replays_without_second_write(self):
        """Сохраняет выполненную задачу при последующем таймауте и повторе из приложения."""
        task = "Напомни сдать работу через час"
        request = str(uuid4())
        self.client.choose_tool.side_effect = [
            call("create_deadline", query=task),
            TimeoutError(),
        ]
        result = self.ask(task, request_id=request)
        self.assertEqual(result["status"], "partial")
        self.now += timedelta(minutes=2)
        self.assertEqual(result, self.ask(task, request_id=request))
        self.assertEqual(self.student()["deadlines"], result["deadlines"])
        self.assertEqual(self.client.choose_tool.call_count, 2)

    def test_provider_failure_never_enables_local_routing(self):
        """После сбоя или пустого выбора очевидная команда не исполняется по правилам."""

        task = "Добавь дедлайн сдать работу завтра"
        with patch(
            "fkn_assistant.api.mobile_tools.build_plan", side_effect=AssertionError
        ):
            self.client.choose_tool.side_effect = ApiError("tools", 429)
            self.assertEqual(self.ask(task)["status"], "temporary_error")
            self.script()
            self.assertEqual(self.ask(task)["status"], "clarify")
            self.script(call("list_deadlines"))
            self.assertEqual(self.ask(task)["tools"], ["list_deadlines"])
        self.assertFalse(self.student()["deadlines"])

    def test_cancel_pending_task(self):
        """Ответ об отмене нельзя принять за название или уточнение экзамена."""
        for start, response in [
            ("Добавь дедлайн завтра", "не надо"),
            ("Добавь дедлайн завтра", "отмена"),
            ("Напомни за день до экзамена", "Передумал"),
        ]:
            self.script(call("create_deadline", query=start))
            self.ask(start)
            self.script(
                call("get_schedule", query="первый экзамен"),
                call(
                    "create_deadline",
                    query=response,
                    resume=True,
                    **({"lesson_ref": "s1"} if "экзамена" in start else {}),
                ),
            )
            self.assertNotIn("create_deadline", self.ask(response)["tools"])
        self.assertFalse(self.student()["deadlines"])

    def test_schedule_must_be_unique_and_current(self):
        """Поддельная метка пустого или устаревшего занятия не позволяет записать срок."""
        command = "Напомни за час до него"
        self.script(
            call("get_schedule", query="Сегодня"),
            call("create_deadline", query=command, lesson_ref="s1"),
        )
        self.assertNotIn("create_deadline", self.ask(command)["tools"])
        self.script(call("get_schedule", query="первый экзамен"))
        self.ask("Когда первый экзамен?")
        self.calendar.return_value = ([], False)
        self.script(call("create_deadline", query=command, lesson_ref="previous"))
        self.assertNotIn("create_deadline", self.ask(command)["tools"])
        self.assertFalse(self.student()["deadlines"])

    def test_incorrect_lesson_and_ordinal_followup(self):
        """Даже существующую метку нельзя выдать за явно запрошенное другое занятие."""
        first = call("get_schedule", query="первый экзамен")
        for request in (
            "Напомни за день до последнего экзамена",
            "Напомни за день до экзамена",
        ):
            self.script(first, call("create_deadline", query=request, lesson_ref="s1"))
            self.assertNotIn("create_deadline", self.ask(request)["tools"])
        self.assertFalse(self.student()["deadlines"])
        self.script(
            call("get_schedule", query="второй экзамен"),
            call("create_deadline", query="До второго", resume=True, lesson_ref="s1"),
        )
        result = self.ask("До второго")
        self.assertEqual(result["deadlines"][0]["due"][:10], "2026-12-24")

    def test_one_request_cannot_be_applied_to_two_dates(self):
        """Второй выбор занятия не даёт разрешения на повторную запись по той же цитате."""
        command = "Напомни за день до него"
        self.script(
            call("get_schedule", query="первый экзамен"),
            call("get_schedule", query="последний экзамен"),
            call("create_deadline", query=command, lesson_ref="s1"),
            call("create_deadline", query=command, lesson_ref="s2"),
        )
        result = self.ask(command)
        self.assertEqual(result["tools"].count("create_deadline"), 1)
        self.assertEqual(len(self.student()["deadlines"]), 1)

    def test_expired_budget_prevents_write(self):
        """Отбрасывает запоздавший выбор до выполнения команды в базе данных."""
        task = "Добавь дедлайн сдать отчёт завтра"

        def late(messages, functions, deadline, *, timeout):
            """Имитирует возврат ответа провайдера после общего срока хода."""
            deadline.end = deadline.clock() - 1
            return call("create_deadline", query=task)

        self.client.choose_tool.side_effect = late
        self.assertEqual(self.ask(task)["status"], "temporary_error")
        self.assertFalse(self.student()["deadlines"])

    def test_document_search_limit(self):
        """Останавливает третий вызов RAG, сохраняя проверенные ссылки двух первых."""
        self.script(
            *(
                call("search_documents", query=q)
                for q in (
                    "Как подать апелляцию?",
                    "Каков порядок подачи апелляции?",
                    "Где форма апелляции?",
                )
            )
        )
        result = self.ask("Расскажи о подаче апелляции")
        self.assertEqual(result["tools"], ["search_documents", "search_documents"])
        self.assertEqual(result["status"], "partial")
        self.assertTrue(result["sources"])

    def test_timed_out_model_cannot_access_another_session(self):
        """История модели, выбор занятия и активные формы очищаются после паузы."""
        self.script(
            call("get_schedule", query="первый экзамен"),
            call("prepare_certificate", query="Нужна справка"),
        )
        self.ask("Когда первый экзамен? Нужна справка")
        self.now += timedelta(minutes=30)
        self.script(call("show_help"))
        self.ask("Что ты умеешь?")
        first = json.loads(self.rounds[0][1]["content"])
        self.assertFalse(first["recent"])
        self.assertNotIn("previous", first)
        self.assertFalse(first["open_forms"])
