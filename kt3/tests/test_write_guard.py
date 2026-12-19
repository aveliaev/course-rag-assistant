"""Действия модели оцениваются только по исходной реплике студента."""

import unittest

from fkn_assistant.applications.write_guard import allow_write, deadline_requests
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
