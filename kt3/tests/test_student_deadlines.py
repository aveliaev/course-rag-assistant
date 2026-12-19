"""Проверки намерений, календарных расчётов и изоляции личных дедлайнов."""

import unittest
from datetime import datetime, timezone
from uuid import UUID, uuid4

import psycopg

from fkn_assistant.applications.deadlines import (
    DeadlineStore,
    MSK,
    is_deadline_list,
    is_deadline_write,
    needs_lesson,
    parse_deadline,
)
from fkn_assistant.applications.forms import DSN

NOW = datetime(2026, 12, 19, 12, tzinfo=MSK)
LESSON = {
    "title": "Машинное обучение 2",
    "kind": "Экзамен",
    "start": "2026-12-23T11:10:00+03:00",
    "end": "2026-12-23T12:30:00+03:00",
}


class DeadlineParsingTests(unittest.TestCase):
    def test_explicit_intent(self):
        """Вопрос о правилах, отказ или просмотр списка не должны создавать задачу."""
        for text in (
            "Как добавить дедлайн в приложение?",
            "А можно поставить дедлайн на завтра?",
            "Не добавь случайно дедлайн",
            "Добавь дедлайн завтра, нет, отмени",
            "Напомни, когда у меня первый экзамен",
            "Напомни, что у меня завтра",
            "Хочу получить справку завтра",
            "Поставь оценку завтра",
            "Правила переноса дедлайна",
            "Мне завтра сдавать проект",
        ):
            with self.subTest(text=text):
                self.assertFalse(is_deadline_write(text))
        for text in (
            "Покажи мои дедлайны",
            "Покажите дедлайны",
            "Какие у меня задачи?",
            "Напомни о дедлайнах",
            "Дедлайны",
        ):
            with self.subTest(text=text):
                self.assertTrue(is_deadline_list(text))
                self.assertFalse(is_deadline_write(text))

    def test_explicit_date(self):
        """Распознаёт разные способы задать срок в московском часовом поясе."""
        for text, title, iso in (
            (
                "Добавь дедлайн сдать эссе завтра в 18:00",
                "Сдать эссе",
                "2026-12-20T18:00",
            ),
            ("Поставь дедлайн по матану на пятницу", "По матану", "2026-12-25T23:59"),
            (
                "Запиши в дедлайны отчёт до понедельника в 9",
                "Отчёт",
                "2026-12-21T09:00",
            ),
            ("Напомни мне сдать ДЗ 1 января", "Сдать ДЗ", "2027-01-01T23:59"),
            ("Добавьте дедлайн проект до 21 декабря в 9", "Проект", "2026-12-21T09:00"),
            ("Установи дедлайн эссе к 22 декабря", "Эссе", "2026-12-22T23:59"),
            (
                "Ворон, создай задачу: проект 04.01.27 в 10:30",
                "Проект",
                "2027-01-04T10:30",
            ),
            ("Добавь дедлайн на 2026-12-24: эссе", "Эссе", "2026-12-24T23:59"),
            (
                "Добавь дедлайн завтра подготовиться к экзамену",
                "Подготовиться к экзамену",
                "2026-12-20T23:59",
            ),
            (
                "Напомни позвонить маме через 30 минут",
                "Позвонить маме",
                "2026-12-19T12:30",
            ),
        ):
            with self.subTest(text=text):
                self.assertTrue(is_deadline_write(text))
                self.assertFalse(needs_lesson(text))
                parsed = parse_deadline(text, NOW)
                self.assertIsNone(parsed.error)
                self.assertEqual(parsed.title, title)
                self.assertEqual(parsed.due, datetime.fromisoformat(iso + ":00+03:00"))

    def test_offsets(self):
        """Связывает задачу с выбранным занятием и добавляет предмет к названию."""
        for text, expected in (
            (
                "Напомни подготовиться за три дня до первого экзамена",
                "2026-12-20T11:10",
            ),
            ("Поставь напоминание за 3 дня до экзамена в 10:00", "2026-12-20T10:00"),
            ("Напомни подготовиться к экзамену за день до него", "2026-12-22T11:10"),
            ("Напомни за 15 минут до следующей пары", "2026-12-23T10:55"),
            ("Напомните за 5 минут до окончания экзамена", "2026-12-23T12:25"),
            ("Напомни через 5 минут после начала экзамена", "2026-12-23T11:15"),
            ("Добавь напоминание за полчаса до неё", "2026-12-23T10:40"),
            ("Напомни за два дня", "2026-12-21T11:10"),
            ("Напомни позвонить через час после последней пары", "2026-12-23T13:30"),
        ):
            with self.subTest(text=text):
                self.assertTrue(is_deadline_write(text))
                self.assertTrue(needs_lesson(text))
                self.assertEqual(parse_deadline(text, NOW).reason, "lesson")
                task = parse_deadline(text, NOW, LESSON)
                self.assertIsNone(task.error)
                self.assertIn(LESSON["title"], task.title)
                self.assertEqual(
                    task.due, datetime.fromisoformat(expected + ":00+03:00")
                )

    def test_missing_and_invalid(self):
        """Не домысливает даты и не переносит неверный срок без ведома студента."""
        self.assertEqual(parse_deadline("Добавь дедлайн завтра", NOW).reason, "title")
        self.assertEqual(parse_deadline("Добавь дедлайн эссе", NOW).reason, "date")
        for text in (
            "Сдать эссе 31 февраля",
            "Эссе завтра в 25:01",
            "Эссе завтра в 15:69",
            "Эссе сегодня в 08:00",
            "Эссе 12.12.2025",
            "Эссе 23.12 или 24.12",
            "Эссе завтра в 10:00 или в 11:00",
            "До первого экзамена за 10 дней",
            "Напомни за 0 минут до первого экзамена",
            "Напомни за час после первой пары",
            "Напомни после следующей пары",
        ):
            with self.subTest(text=text):
                invalid = parse_deadline(text, NOW, LESSON)
                self.assertEqual(invalid.reason, "invalid")
                self.assertIsNone(invalid.due)


class DeadlineStoreTests(unittest.TestCase):
    def setUp(self):
        """Использует уникальных владельцев и откат всех данных после проверки."""
        try:
            self.db = psycopg.connect(DSN, autocommit=True, connect_timeout=3)
        except psycopg.OperationalError:
            self.skipTest("PostgreSQL недоступен")
        self.addCleanup(self.db.close)
        self.store = DeadlineStore(self.db)
        self.db.execute("BEGIN")
        self.addCleanup(self.db.execute, "ROLLBACK")
        self.first = str(uuid4())
        self.second = str(uuid4())

    def test_isolation_and_duplicates(self):
        """Одна активная задача на срок, название и владельца, без доступа к чужим задачам."""
        task, created = self.store.add(self.first, "Сдать   эссе", NOW)
        self.assertTrue(created)
        self.assertEqual(task["due"], NOW.isoformat())
        same, created = self.store.add(
            self.first, "сдать ЭССЕ", NOW.astimezone(timezone.utc)
        )
        self.assertFalse(created)
        self.assertEqual(same, task)
        self.assertEqual(DeadlineStore(self.db).list(self.first), [task])
        self.assertFalse(self.store.set_completed(self.second, UUID(task["id"]), True))
        self.assertEqual(self.store.list(self.second), [])
        other, created = self.store.add(self.second, "Сдать эссе", NOW)
        self.assertTrue(created)
        self.assertNotEqual(task["id"], other["id"])

    def test_complete_reopen(self):
        """Завершение и восстановление задачи не меняют её ID и не дублируют активную копию."""
        task, _ = self.store.add(self.first, "Тема", NOW)
        key = UUID(task["id"])
        self.assertTrue(self.store.set_completed(self.first, key, True))
        self.assertTrue(self.store.set_completed(self.first, key, False))
        self.assertEqual(self.store.list(self.first), [task])
        self.assertTrue(self.store.set_completed(self.first, key, True))
        newer, created = self.store.add(self.first, "Тема", NOW)
        self.assertTrue(created)
        self.assertFalse(self.store.set_completed(self.first, key, False))
        self.assertEqual(
            self.store.list(self.first), [newer, task | {"completed": True}]
        )

    def test_owner_and_title_are_parameters(self):
        """Кавычки в идентификаторах и названиях не меняют условие доступа."""
        self.store.add(self.first, "Проект", NOW)
        owner = self.second + "' OR TRUE --"
        self.assertEqual(self.store.list(owner), [])
        title = "Сдать 'эссе' об SQL"
        task, _ = self.store.add(owner, title, NOW)
        self.assertEqual(self.store.list(owner), [task])
        self.assertEqual(task["title"], title)
