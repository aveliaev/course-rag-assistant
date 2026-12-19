"""Действия модели оцениваются только по исходной реплике студента."""

import unittest

from fkn_assistant.applications.forms import extract
from fkn_assistant.applications.write_guard import (
    allow_write,
    deadline_requests,
    form_guidance,
    form_requests,
)
from datetime import datetime

TASK = "create_deadline"
CERT = "prepare_certificate"
PASS = "prepare_temporary_pass"


class WriteGuardTests(unittest.TestCase):
    def test_time_prefix_and_separate_read(self):
        """Срок остаётся у исходной задачи, команда чтения не становится её частью."""
        now = datetime.fromisoformat("2026-03-04T08:00:00+03:00")
        self.assertFalse(
            deadline_requests(
                "Создай задачи: концерт завтра; обед в субботу, отменяю обе", now
            )
        )
        command = "В субботу в полдень, напомни сходить в музей"
        self.assertEqual(
            deadline_requests(command + " и покажи расписание", now), {"d1": command}
        )
        self.assertFalse(
            deadline_requests(
                "Добавь задачи: посылка в среду; покажи лекции на субботу", now
            )
        )

    def test_independent_actions(self):
        """Один вопрос не мешает последующим явным просьбам в том же сообщении."""
        deadline = "Напомни подготовиться за три дня до него"
        certificate = "оформи справку для визы на английском"
        text = f"Когда первый экзамен? {deadline} и {certificate}"
        self.assertTrue(allow_write(TASK, deadline.lower(), text))
        self.assertTrue(allow_write(CERT, certificate, text))
        self.assertFalse(allow_write(PASS, certificate, text))
        reversed_text = f"Сначала {certificate}, а потом {deadline}"
        self.assertTrue(allow_write(CERT, certificate, reversed_text))
        self.assertTrue(allow_write(TASK, deadline, reversed_text))
        for tool, text in (
            (TASK, "Добавь дедлайн Сдать эссе завтра в 17:00"),
            (TASK, "Напомни сдать работу за час до первой пары"),
            (TASK, "Добавь задачу «Как подать апелляцию?» завтра"),
            (CERT, "Оформи справку и пропуск"),
            (PASS, "Оформи справку и пропуск"),
            (PASS, "Забыл пропуск"),
            (CERT, "Нужна справка"),
            (PASS, "Временный пропуск в DEMO_A"),
            (CERT, "Справка об обучении на русском"),
        ):
            with self.subTest(text=text):
                self.assertTrue(allow_write(tool, text, text.replace(" ", "   ")))

    def test_model_cannot_rewrite_request(self):
        """Требует непрерывную цитату и сохраняет контекст отрицания и времени."""
        query = "добавь дедлайн сдать эссе завтра"
        for message in (
            "Покажи расписание",
            "добавь дедлайн сдать отчёт завтра",
            f"Не {query}",
            f"Если есть семинар, {query}",
            f"{query}, но я передумал",
            f"{query} в 17:00",
            f"Что значит «{query}»?",
            f'Переведи "{query}" на английский',
            f"Пример запроса: {query}",
            f"Преподаватель сказал, {query}",
            f"Поясни, {query}",
            f"Он пишет, {query}",
            f"Задача «Сделать отчёт и {query}»",
        ):
            with self.subTest(message=message):
                self.assertFalse(allow_write(TASK, query, message))
        self.assertFalse(allow_write(TASK, "", query))
        self.assertFalse(allow_write("submit", query, query))

    def test_forms_for_owner_only(self):
        """Исключает вопрос о правилах, оформление за другого и подмену документа."""
        for tool, query, message in (
            (CERT, "справку", "Как оформить справку?"),
            (PASS, "пропуск", "Как оформить справку и пропуск?"),
            (CERT, "Нужна ли мне справка", "Нужна ли мне справка"),
            (CERT, "Справка уже готова", "Справка уже готова?"),
            (CERT, "Оформи справку", "Оформи справку для друга"),
            (CERT, "Оформи справку другу", "Оформи справку другу"),
            (PASS, "Забыл пропуск", "Мой друг забыл пропуск"),
            (PASS, "Оформи пропуск занятий", "Оформи пропуск занятий"),
            (CERT, "Забыл пропуск", "Забыл пропуск"),
        ):
            with self.subTest(message=message):
                self.assertFalse(allow_write(tool, query, message))

    def test_active_draft_still_requires_user_input(self):
        """Дополнение поля допускается только для открытой формы с цитатой ответа."""
        for tool, answer in ((CERT, "На английском для визы"), (PASS, "Корпус DEMO_A")):
            with self.subTest(answer=answer):
                self.assertTrue(allow_write(tool, answer, answer, active=True))
                self.assertFalse(allow_write(tool, answer, answer))
                self.assertFalse(allow_write(tool, answer, "Да", active=True))
                self.assertFalse(
                    allow_write(tool, "Подтверждаю", "Подтверждаю", active=True)
                )

    def test_pass_incident_is_not_the_destination(self):
        """Из предыстории берём причину, а место и дату — из просьбы о пропуске."""
        now = datetime.fromisoformat("2026-03-04T08:00:00+03:00")
        for incident, request, expected in (
            (
                "Сегодня выронил карту в DEMO_B.",
                "Оформи мне временный пропуск на завтра в DEMO_A",
                {"reason": "lost", "date": "2026-03-05", "building": "DEMO_A"},
            ),
            (
                "Пропуск я забыла 2026-03-02 в DEMO_A.",
                "Нужен временный в DEMO_B на сегодня.",
                {"reason": "forgot", "date": "2026-03-04", "building": "DEMO_B"},
            ),
            (
                "Потерял пропуск вчера в DEMO_X.",
                "Сделай временный пропуск",
                {"reason": "lost"},
            ),
        ):
            text = f"{incident} {request}"
            with self.subTest(text=text):
                self.assertEqual(form_requests(PASS, text, False), {"f1": text})
                self.assertEqual(extract("temp_pass", text, now), expected)
                self.assertIsNone(form_guidance(text, now))

    def test_active_pass_needs_a_related_reason(self):
        """Утрата другого предмета не является ответом о причине оформления пропуска."""
        now = datetime.fromisoformat("2026-03-04T08:00:00+03:00")
        for text in (
            "У меня потерялась ручка",
            "Потерял кошелёк",
            "Выронил телефон",
            "Книга потерялась",
            "I lost my keys",
        ):
            with self.subTest(text=text):
                self.assertFalse(form_requests(PASS, text, True))
                self.assertNotIn("reason", extract("temp_pass", text, now))
        for text in (
            "Потерял",
            "Выронила его в трамвае и не нашла.",
            "Карта потерялась",
            "Я потерял свой пропуск",
        ):
            with self.subTest(text=text):
                self.assertTrue(form_requests(PASS, text, True))
                self.assertEqual(extract("temp_pass", text, now)["reason"], "lost")

    def test_separate_same_kind_orders(self):
        """Две самостоятельные заявки одного вида нельзя слить или записать по очереди."""
        now = datetime.fromisoformat("2026-03-04T08:00:00+03:00")
        for tool, text in (
            (
                CERT,
                "Оформи справку для работодателя на русском в бумажном виде. Закажи справку для визы на английском в электронном виде.",
            ),
            (CERT, "Нужна справка в банк и подготовь справку в деканат"),
            (
                PASS,
                "Закажи временный пропуск на сегодня в DEMO_A. Оформи пропуск на завтра в DEMO_B",
            ),
        ):
            with self.subTest(text=text):
                self.assertFalse(form_requests(tool, text, False))
                self.assertFalse(form_requests(tool, text, True))
                self.assertIn("отдельн", form_guidance(text, now))

    def test_certificate_context_is_not_an_order(self):
        """Описание адресата и единственная просьба относятся к одной справке."""
        now = datetime.fromisoformat("2026-03-04T08:00:00+03:00")
        text = "Справку об обучении потребовали в консульстве. Закажи мне электронную"
        self.assertEqual(form_requests(CERT, text, False), {"f1": text})
        self.assertIsNone(form_guidance(text, now))
        self.assertEqual(
            extract("enrollment_certificate", text, now),
            {"purpose": "в консульстве", "format": "electronic"},
        )
