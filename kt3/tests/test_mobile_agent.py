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

    def test_deadline_fields_from_model(self):
        """Проверяет разбор даты, запись в общую вкладку и повтор без дубликата."""
        for clock in ("23 59", "23:59"):
            self.script(
                call(
                    "create_deadline",
                    query="d1",
                    title="Новый год",
                    date_text="31 декабря",
                    time_text=clock,
                )
            )
            result = self.ask(f"Добавь дедлайн на 31 декабря {clock} Новый год")
            self.assertEqual(result["tools"], ["create_deadline"])
            (task,) = self.student()["deadlines"]
            self.assertEqual(result["deadlines"], [task])
            self.assertEqual(task["title"], "Новый год")
            self.assertEqual(task["due"][:16], "2026-12-31T23:59")

    def test_model_locates_a_clock_after_the_title(self):
        """Модель выделяет время даже без предлога и без соседней даты."""
        self.script(
            call(
                "create_deadline",
                query="d1",
                title="отправить проект",
                date_text="завтра",
                time_text="09:05",
            )
        )
        result = self.ask("Напомни завтра отправить проект 9 05")
        functions = self.client.choose_tool.call_args_list[0].args[1]
        schema = next(
            f["parameters"] for f in functions if f["name"] == "create_deadline"
        )
        self.assertCountEqual(
            schema["required"], ["query", "title", "date_text", "time_text"]
        )
        (task,) = result["deadlines"]
        self.assertEqual(task["title"], "Отправить проект")
        self.assertEqual(task["due"][:16], "2026-12-15T09:05")

    def test_reject_invented_deadline_fields(self):
        """Не позволяет дописать время, подменить задачу или отбросить год."""
        for request, name, day, clock in (
            ("Напомни сдать отчёт завтра", "сдать отчёт", "завтра", "18:00"),
            ("Напомни сдать отчёт завтра", "сдать эссе", "завтра", ""),
            ("Напомни сдать отчёт завтра", "сдать отчёт", "послезавтра", ""),
            (
                "Напомни сдать отчёт 31 декабря 2025",
                "сдать отчёт 2025",
                "31 декабря",
                "",
            ),
            ("Напомни сдать отчёт завтра в 19 35", "сдать отчёт", "завтра", "19:00"),
            (
                "Не добавляй дедлайн завтра в 16 15 встреча",
                "встреча",
                "завтра",
                "16:15",
            ),
        ):
            with self.subTest(request=request):
                self.script(
                    call(
                        "create_deadline",
                        query="d1",
                        title=name,
                        date_text=day,
                        time_text=clock,
                    )
                )
                result = self.ask(request)
                self.assertNotIn("create_deadline", result["tools"])
                self.assertFalse(self.student()["deadlines"])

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

    def test_calendar_summary_and_repeated_read(self):
        """Передаёт модели наличие полей, не раскрывает адрес встречи и не дублирует ответ."""
        event = self.calendar.return_value[0][0]
        event.update(teacher="Учебный Преподаватель", url="https://zoom.us/j/987654321")
        query = call("get_schedule", query="ближайшая лекция")
        self.script(query, query)
        reply = self.ask("Где будет ближайшая лекция?")
        result = json.loads(self.rounds[1][-1]["content"])
        self.assertTrue(result["has_teacher"])
        self.assertTrue(result["has_link"])
        self.assertTrue(result["has_room"])
        self.assertNotIn("room", result)
        self.assertNotIn(event["teacher"], str(self.rounds))
        self.assertNotIn(event["url"], str(self.rounds))
        self.assertEqual(reply["tools"], ["get_schedule"])
        self.assertEqual(reply["status"], "answer")

    def test_field_keys_are_conversation_bound(self):
        """Уточнения меняют прежнюю карточку только в том же чате."""
        cert = call("prepare_certificate", query="f1")
        self.script(cert)
        first = self.ask("Закажи для архива три бумажных экземпляра справки.")
        self.assertEqual(first["status"], "clarify")
        self.assertEqual(first["draft"]["fields"]["copies"], "3")
        self.assertEqual(first["draft"]["fields"]["purpose"], "для архива")
        self.script(cert)
        language = "Пожалуйста, на русском!"
        self.assertNotIn("draft", self.ask(language, session_id=str(uuid4())))
        self.script(cert)
        done = self.ask(language)["draft"]
        self.assertEqual(done["draft_id"], first["draft"]["draft_id"])
        self.assertEqual(done["fields"]["language"], "ru")
        self.assertEqual(done["fields"]["copies"], "3")
        self.assertTrue(done["confirmation"])
        badge = call("prepare_temporary_pass", query="f1")
        self.script(badge)
        missing = self.ask("Оставил карту дома, нужен временный пропуск на завтра.")
        self.assertEqual(missing["draft"]["fields"]["reason"], "forgot")
        self.script(badge)
        ready = self.ask("Пусть будет в корпусе DEMO_B")["draft"]
        self.assertEqual(ready["draft_id"], missing["draft"]["draft_id"])
        self.assertEqual(ready["fields"]["building"], "DEMO_B")
        self.assertTrue(ready["confirmation"])

    def test_repeat_before_action_is_not_success(self):
        """При зацикленном поиске пользователь должен видеть, что дело не записано."""
        read = call("get_schedule", query="ближайшая лекция")
        self.script(read, read)
        reply = self.ask("Где ближайшая лекция? Напомни поесть за час до неё.")
        self.assertEqual(reply["status"], "partial")
        self.assertFalse(self.student()["deadlines"])

    def test_scoped_resume_without_free_text(self):
        """Для дозаполнения даты модель выбирает запись, но не диктует её содержимое."""
        self.script(call("create_deadline", query="d1"))
        self.assertEqual(
            self.ask("Напомни получить читательский билет")["status"], "clarify"
        )
        self.client.choose_tool.reset_mock()
        self.script(
            call("get_schedule", query="завтра в 11:10"), call("create_deadline")
        )
        result = self.ask("Завтра в 11:10")
        exposed = self.client.choose_tool.call_args_list[0].args[1]
        schema = next(
            f["parameters"] for f in exposed if f["name"] == "create_deadline"
        )
        self.assertFalse(schema["properties"])
        self.assertEqual(result["deadlines"][0]["due"][:16], "2026-12-15T11:10")
        self.assertEqual(result["deadlines"][0]["title"], "Получить читательский билет")
        self.script(call("create_deadline"))
        self.assertFalse(self.ask("Теперь в пятницу")["tools"])
        self.assertEqual(len(self.student()["deadlines"]), 1)

    def test_no_stale_intermediate_errors(self):
        """Успешная запись после поиска занятия заменяет только собственное уточнение."""
        self.script(
            call("create_deadline", query="d1"),
            call("get_schedule", query="ближайшая лекция"),
            call("create_deadline", query="d1", lesson_ref="s2"),
        )
        result = self.ask("Напомни выйти за полчаса до неё")
        self.assertEqual(result["status"], "answer")
        self.assertNotIn("не добавлен", result["text"])
        self.assertEqual(len(self.student()["deadlines"]), 1)
        self.script(
            call("create_deadline", query="d1"), call("create_deadline", query="d1")
        )
        result = self.ask("Напомни позвонить вчера")
        self.assertEqual(result["status"], "clarify")
        self.assertNotIn("проверить следующий шаг", result["text"])

    def test_referenced_event_does_not_apply_rank_twice(self):
        """Когда календарь уже ограничен одной записью, позиция в старом списке не фильтрует её повторно."""
        self.script(call("get_schedule", query="третья лекция"))
        event = self.ask("Назови третью лекцию")["lessons"][0]
        self.script(call("get_schedule", query="третья лекция", lesson_ref="previous"))
        result = self.ask("Будет ссылка на трансляцию?")
        self.assertEqual(result["lessons"], [event])
        self.assertIn("не прикреплена", result["text"])

    def test_calendar_rewrite_cannot_invent_or_drop_a_day(self):
        """Самостоятельный вопрос с предметом и видом события ограничивает поиск исходной датой."""
        event = self.calendar.return_value[0][0] | {
            "title": "Гидроакустика",
            "kind": "Лекция",
        }
        self.calendar.return_value = ([event], False)
        self.script(call("get_schedule", query="лекция по гидроакустике в пятницу"))
        result = self.ask("Гидроакустика в какой аудитории на лекции?")
        self.assertEqual(result["lessons"], [event])
        self.script(call("get_schedule", query="лекция по гидроакустике"))
        other = self.ask(
            "Завтра будет лекция по гидроакустике?", session_id=str(uuid4())
        )
        self.assertFalse(other["lessons"])

    def test_conditional_reminder_without_explicit_clarification_call(self):
        """В конце хода явно показываем, что для условной записи нужен отдельный запрос."""
        self.script(call("get_breaks", query="завтра с 14:30 до 15:30"))
        result = self.ask(
            "Проверь окно завтра с 14:30 до 15:30. Если свободно, добавь задачу забрать ключи."
        )
        self.assertEqual(result["tools"], ["get_breaks"])
        self.assertIn("Подтверди", result["text"])
        self.assertFalse(self.student()["deadlines"])

    def test_follow_up_rechecks_calendar(self):
        """Для того же события ссылка берётся из свежего календаря и не переносится между чатами."""
        self.script(call("get_schedule", query="ближайшая лекция"))
        self.ask("Где будет ближайшая лекция?")
        calendar = deepcopy(self.calendar.return_value)
        url = "https://zoom.us/j/987654322"
        calendar[0][0]["url"] = url
        self.calendar.return_value = calendar
        read = call("get_schedule", query="Ссылка на встречу", lesson_ref="previous")
        self.script(read)
        self.assertNotIn("lessons", self.ask("А адрес?", session_id=str(uuid4())))
        self.script(read)
        reply = self.ask("А адрес для подключения есть?")
        self.assertEqual(reply["lessons"][0]["url"], url)
        self.assertNotIn(url, str(self.rounds))

    def test_selected_requests_keep_separate_fields(self):
        """Срок из второй части не должен попадать в цель документа."""
        self.script(
            call("create_deadline", query="d1"), call("prepare_certificate", query="f1")
        )
        reply = self.ask(
            "Мне бы справку на английском в консульство, бумажную. Затем завтра в 15:10 напомни забрать перевод."
        )
        self.assertEqual(reply["draft"]["fields"]["purpose"], "в консульство")
        self.assertEqual(reply["draft"]["fields"]["format"], "paper")
        self.assertEqual(reply["deadlines"][0]["title"], "Забрать перевод")
        self.assertEqual(reply["deadlines"][0]["due"][11:16], "15:10")

    def test_shared_verb_and_incomplete_lists(self):
        """Проверяет все элементы списка до исполнения выбранных моделью шагов."""
        self.script(
            call("create_deadline", query="d2"), call("create_deadline", query="d1")
        )
        text = (
            "Создай две задачи: встреча завтра в 14:00, а поездка в четверг в полдень"
        )
        result = self.ask(text)
        self.assertEqual(
            [x["title"] for x in result["deadlines"]], ["Поездка", "Встреча"]
        )
        for unsafe in (
            text.replace("две", "три"),
            text + ", хотя отбой",
            text.replace("завтра", ""),
            f"Объясни «{text}»",
        ):
            self.script(call("create_deadline", query="d1"))
            self.assertFalse(self.ask(unsafe)["tools"])
        self.assertEqual(len(self.student()["deadlines"]), 2)

    def test_model_can_request_missing_deadline_field(self):
        """Запрос уточнения без записи оставляет задачу доступной для безопасного продолжения."""
        self.script(call("ask_clarification"))
        self.assertEqual(self.ask("Напомни подать аннотацию")["status"], "clarify")
        self.script(call("create_deadline", query="resume", resume=True))
        result = self.ask("Послезавтра в полдень.")
        self.assertEqual(result["deadlines"][0]["due"][:16], "2026-12-16T12:00")
        self.assertEqual(result["deadlines"][0]["title"], "Подать аннотацию")

    def test_subject_resume_checks_reference(self):
        """Не позволяет связать срок с другим предметом при уточнении после неоднозначного ответа."""
        events = [
            entry
            for entry in self.calendar.return_value[0]
            if entry["kind"] == "Экзамен"
        ][:2]
        events[0]["title"], events[1]["title"] = "Геометрия", "Механика"
        self.calendar.return_value = (events, False)
        for course in ("геометрии", "механике"):
            self.script(call("create_deadline", query="d1"))
            self.assertEqual(
                self.ask("Напомни взять линейку за два часа до экзамена")["status"],
                "clarify",
            )
            self.script(
                call("get_schedule", query=f"Экзамен по {course}"),
                call("create_deadline", query="resume", lesson_ref="s1", resume=True),
            )
            result = self.ask("По механике")
            self.assertEqual("create_deadline" in result["tools"], course == "механике")
        self.assertEqual(len(self.student()["deadlines"]), 1)
        self.assertIn("Механика", self.student()["deadlines"][0]["title"])

    def test_conditional_and_temporal_clauses(self):
        """Отличает условие от срока, указанного перед глаголом."""
        self.script(
            call("get_breaks", query="сегодня с 15 до 16"), call("ask_clarification")
        )
        result = self.ask(
            "Есть окно сегодня с 15 до 16? Если получится, добавь задачу купить кофе."
        )
        self.assertEqual(result["tools"], ["get_breaks"])
        self.assertIn("Подтверди", result["text"])
        self.assertFalse(self.student()["deadlines"])
        self.script(
            call("get_schedule", query="первая лекция сегодня"),
            call("create_deadline", query="d1", lesson_ref="s1"),
        )
        result = self.ask(
            "Найди первую лекцию сегодня, а через четверть часа после неё, напомни зайти в деканат"
        )
        end = datetime.fromisoformat(result["lessons"][0]["end"])
        self.assertEqual(
            datetime.fromisoformat(result["deadlines"][0]["due"]),
            end + timedelta(minutes=15),
        )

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

    def test_deadline_anchor_is_not_calendar(self):
        """Срок предыдущего дела не подменяется занятиями, даже если календарь доступен."""
        self.script(call("create_deadline", query="d1"))
        self.ask("Поставь задачу вернуть ключи в субботу в 16:00")
        self.script(call("create_deadline", query="d1"))
        result = self.ask("За два часа до этого напомни сходить в банк")
        (task,) = result["deadlines"]
        self.assertEqual(task["due"][:16], "2026-12-19T14:00")
        self.calendar.assert_not_called()
        self.assertEqual(len(self.student()["deadlines"]), 2)
        self.assertNotIn(task["id"], str(self.rounds))
        self.gateway.agenda.tasks.set_completed(
            self.gateway.agenda.owner, task["id"], True
        )
        self.script(call("create_deadline", query="d1"))
        result = self.ask("Напомни предупредить коллегу за 15 минут до этого")
        self.assertEqual(result["status"], "clarify")
        self.assertEqual(len(self.student()["deadlines"]), 2)

    def test_ask_for_hour_then_complete(self):
        """Уточнение часа сохраняет дату, а предварительный вопрос ничего не записывает."""
        self.script(call("ask_clarification"))
        reply = self.ask(
            "Во вторник нужно забрать костюм. Хочу напоминание, сначала уточни время."
        )
        self.assertIn("15.12", reply["text"])
        self.assertFalse(self.student()["deadlines"])
        self.script(call("create_deadline"))
        (task,) = self.ask("В половине восьмого утра")["deadlines"]
        self.assertEqual(task["due"][:16], "2026-12-15T07:30")
        self.assertIn("костюм", task["title"])

    def test_compound_day_context(self):
        """Срок ссылается на один день из той же просьбы о расписании."""
        self.script(
            call("get_breaks", query="в пятницу"), call("create_deadline", query="d1")
        )
        result = self.ask(
            "Покажи окна в пятницу и напомни забрать письма в этот же день в 17:20"
        )
        self.assertEqual(result["deadlines"][0]["due"][:16], "2026-12-18T17:20")
        self.script(call("create_deadline", query="d1"))
        self.assertEqual(
            self.ask("Напомни купить чай в этот день в 12:10")["status"], "clarify"
        )

    def test_generic_lesson_anchor_after_lookup(self):
        """Единственное свежее событие служит точкой отсчёта для общей ссылки."""
        self.script(
            call("get_schedule", query="ближайшая лекция"),
            call("create_deadline", query="d1", lesson_ref="s1"),
        )
        result = self.ask(
            "Найди ближайшую лекцию и напомни зарядить планшет за 25 минут до пары."
        )
        start = datetime.fromisoformat(result["lessons"][0]["start"])
        due = datetime.fromisoformat(result["deadlines"][0]["due"])
        self.assertEqual(start - due, timedelta(minutes=25))

    def test_personal_draft_restrictions_and_continuation(self):
        """Исправление формата сохраняет назначение и не отправляет заявку текстом."""
        prepare = call("prepare_certificate", query="f1")
        self.script(prepare)
        first = self.ask(
            "В деканате просят справку об обучении на немецком. Оформи бумажную."
        )
        self.assertEqual(first["status"], "clarify")
        self.assertIn("английский", first["text"])
        self.script(prepare)
        second = self.ask("Тогда русский. На бумаге в трёх экземплярах.")
        self.assertEqual(second["draft"]["draft_id"], first["draft"]["draft_id"])
        self.assertEqual(second["draft"]["fields"]["format"], "paper")
        self.assertEqual(second["draft"]["fields"]["purpose"], "в деканате")
        self.assertEqual(second["draft"]["fields"]["copies"], "3")
        self.assertTrue(second["draft"]["confirmation"])
        self.script()
        reply = self.ask("Хорошо, подавай")
        self.assertIn("Подтвердить", reply["text"])
        self.assertNotIn("draft", reply)

    def test_pass_report_stays_scoped(self):
        """Краткое объяснение потери относится к открытой форме этого чата."""
        prepare = call("prepare_temporary_pass", query="f1")
        self.script(prepare)
        original = self.ask("Закажи временный пропуск в DEMO_A на сегодня")
        self.script(prepare)
        lost = "Выронила его в трамвае и не нашла."
        self.assertNotIn("draft", self.ask(lost, session_id=str(uuid4())))
        self.script(prepare)
        draft = self.ask(lost)["draft"]
        self.assertEqual(original["draft"]["draft_id"], draft["draft_id"])
        self.assertEqual(draft["fields"]["reason"], "lost")
        self.assertEqual(draft["fields"]["building"], "DEMO_A")
        self.assertTrue(draft["confirmation"])
        for text in (
            "Я его не выронила",
            "Друг выронил его",
            "Выронила его, но отмени заявку",
        ):
            self.script(prepare)
            self.assertNotIn("draft", self.ask(text))

    def test_form_fragments_and_service_rules(self):
        """Отдельная просьба о втором документе не стирает детали первого."""
        self.script(
            call("prepare_certificate", query="f3"),
            call("prepare_temporary_pass", query="f1"),
        )
        result = self.ask(
            "Пропуск я забыл. Нужен временный в DEMO_A. И сделай справку на английском для банка."
        )
        self.assertEqual(len(result["drafts"]), 2)
        self.assertTrue(all(card["confirmation"] for card in result["drafts"]))
        self.script(call("ask_clarification"))
        bad = self.ask("Нужен пропуск в DEMO_X, можно?", session_id=str(uuid4()))
        self.assertIn("DEMO_A", bad["text"])
        self.assertNotIn("draft", bad)
        self.script()
        other = self.ask("Закажи пропуск за моего брата", session_id=str(uuid4()))
        self.assertIn("только для себя", other["text"])

    def test_calendar_list_follow_up(self):
        """Уточнение списка не открывает чужой день или соседний вид занятий."""
        morning, afternoon = self.calendar.return_value[0][:2]
        base = dict(morning, kind="Лекция", room="онлайн")
        extra = dict(afternoon, kind="Лекция", room="211")
        self.calendar.return_value = (
            [base, extra, dict(afternoon, kind="Экзамен", room="онлайн")],
            False,
        )
        self.script(call("get_schedule", query="лекции сегодня"))
        lessons = self.ask("Какие лекции сегодня?")["lessons"]
        self.assertEqual(len(lessons), 2)
        self.script(call("get_schedule", query="онлайн", lesson_ref="previous_list"))
        self.assertEqual(self.ask("Какие из них онлайн?")["lessons"], [base])
        self.assertNotIn("211", str(self.rounds[0][1]["content"]))

    def test_two_parts_keep_document_out_of_task(self):
        """Дополнительный вопрос о правилах не меняет название задачи."""
        self.script(
            call("create_deadline", query="d1"),
            call("search_documents", query="Как получить выплату?"),
        )
        result = self.ask(
            "Напомни встретить курьера в среду в 8 утра. И подскажи по документам, как получить выплату?"
        )
        self.assertEqual(result["deadlines"][0]["title"], "Встретить курьера")
        self.assertEqual(result["tools"], ["create_deadline", "search_documents"])

    def test_calendar_request_overrides_prior_task(self):
        """Срок новой встречи не зависит от того, что студент делал в предыдущем ходе."""
        for ref in ({"lesson_ref": "s1"}, {}):
            session = str(uuid4())
            self.script(call("create_deadline", query="d1"))
            self.ask("Напомни вернуть весы 30 декабря в 18:25", session_id=session)
            self.script(
                call("get_schedule", query="первая лекция"),
                call("create_deadline", query="d1", **ref),
            )
            result = self.ask(
                "Когда первая лекция? Напомни взять карандаш за час до неё",
                session_id=session,
            )
            start = datetime.fromisoformat(result["lessons"][0]["start"])
            self.assertEqual(
                datetime.fromisoformat(result["deadlines"][0]["due"]),
                start - timedelta(hours=1),
            )

    def test_absent_lesson_cannot_inherit_old_task(self):
        """Отсутствующее занятие нельзя заменить существующей задачей с другой датой."""
        self.script(call("create_deadline", query="d1"))
        self.ask("Поставь напоминание передать документы в пятницу в 17:30")
        self.script(
            call("get_schedule", query="экзамен по акустике"),
            call("create_deadline", query="d1"),
        )
        result = self.ask(
            "Когда экзамен по акустике? Напомни повторить материал за час до него"
        )
        self.assertNotIn("create_deadline", result["tools"])
        self.assertEqual(len(self.student()["deadlines"]), 1)

    def test_model_cannot_supply_a_missing_subject(self):
        """Общую ссылку на пару разрешает только однозначный пользовательский контекст."""
        self.script(
            call("get_schedule", query="первая лекция"),
            call("create_deadline", query="d1", lesson_ref="s1"),
        )
        result = self.ask("Напомни собрать рюкзак за полчаса до пары")
        self.assertNotIn("create_deadline", result["tools"])
        self.assertFalse(self.student()["deadlines"])

    def test_different_task_needs_an_explicit_anchor(self):
        """Не переносит напоминание на последний дедлайн по другому предмету."""
        self.script(call("create_deadline", query="d1"))
        self.ask("Поставь задачу подготовить доклад по геологии в субботу в полдень")
        self.script(call("create_deadline", query="d1"))
        answer = self.ask("Напомни загрузить решение за час до дедлайна по геометрии")
        self.assertNotIn("create_deadline", answer["tools"])
        self.assertEqual(len(self.student()["deadlines"]), 1)
