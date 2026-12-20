"""Проверки намерений, календарных расчётов и изоляции личных дедлайнов."""

import unittest
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import psycopg

from fkn_assistant.applications.deadlines import (
    DeadlineStore,
    MSK,
    complete_deadline,
    is_deadline_list,
    is_deadline_write,
    needs_lesson,
    parse_deadline,
    refers_to_task,
    reminder_request,
    specify_lesson,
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

    def test_clock_with_spaces(self):
        """Отличает часы и минуты от года и чисел в названии при диктовке."""
        for text, title, iso in (
            (
                "Добавь дедлайн на 31 декабря 23 59 Новый год",
                "Новый год",
                "2026-12-31T23:59",
            ),
            (
                "Напомни сдать работу 31 декабря 2026 18 35",
                "Сдать работу",
                "2026-12-31T18:35",
            ),
            ("На 4 января 9 05, напомни позвонить", "Позвонить", "2027-01-04T09:05"),
            ("Добавь дедлайн завтра в 17 09 проект", "Проект", "2026-12-20T17:09"),
            ("Напомни 04.01.27 15 10 встреча", "Встреча", "2027-01-04T15:10"),
            (
                "Добавь дедлайн решить задачи 12 13 завтра",
                "Решить задачи 12 13",
                "2026-12-20T23:59",
            ),
        ):
            with self.subTest(text=text):
                self.assertTrue(is_deadline_write(text))
                spec = parse_deadline(text, NOW)
                self.assertEqual(spec.title, title)
                self.assertEqual(spec.due, datetime.fromisoformat(iso + ":00+03:00"))
        for clock in ("24 00", "23 60", "12 30 или 14 00"):
            with self.subTest(clock=clock):
                self.assertIsNone(
                    parse_deadline(f"Напомни завтра {clock} встреча", NOW).due
                )

    def test_clock_clarification_with_spaces(self):
        """Дополняет запрошенную дату или время, не меняя задачу."""
        for pending, fragment in (
            ("Напомни забрать ключи", "31 декабря 18 35"),
            ("Напомни забрать ключи 31 декабря, спроси время", "18 35"),
        ):
            combined = complete_deadline(pending, fragment, NOW)
            self.assertIsNotNone(combined)
            spec = parse_deadline(combined, NOW)
            self.assertEqual(spec.title, "Забрать ключи")
            self.assertEqual(spec.due, NOW.replace(day=31, hour=18, minute=35))

    def test_colloquial_word_order(self):
        """Срок и вежливое обращение не попадают в название, независимо от порядка."""
        for text, title, iso in (
            (
                "Внеси в задачи проверить расчёты до вторника в шесть вечера",
                "Проверить расчёты",
                "2026-12-22T18:00",
            ),
            (
                "Через тридцать семь минут, напомни сделать перерыв, пожалуйста",
                "Сделать перерыв",
                "2026-12-19T12:37",
            ),
            (
                "Завтра в полдень напомни пройти опрос",
                "Пройти опрос",
                "2026-12-20T12:00",
            ),
            (
                "Поставь на понедельник на 16:40 напоминание зарядить ноутбук",
                "Зарядить ноутбук",
                "2026-12-21T16:40",
            ),
            (
                "Впиши в список дел переслать отзыв к полудню 9 января",
                "Переслать отзыв",
                "2027-01-09T12:00",
            ),
            (
                "В пятницу в 8 утра напомни взять форму",
                "Взять форму",
                "2026-12-25T08:00",
            ),
        ):
            with self.subTest(text=text):
                self.assertTrue(is_deadline_write(text))
                self.assertFalse(needs_lesson(text))
                result = parse_deadline(text, NOW)
                self.assertEqual(result.title, title)
                self.assertEqual(result.due, datetime.fromisoformat(iso + ":00+03:00"))

    def test_event_first(self):
        """Ссылка на пару до глагола может относиться к её началу или концу."""
        for text, clock in (
            ("Через четверть часа после неё напомни забрать вещи", "12:45"),
            ("Через полчаса после него напомни забрать вещи", "13:00"),
            ("Ладно, за десять минут до начала напомни забрать вещи", "11:00"),
            (
                "За двадцать пять минут до окончания занятия напомни забрать вещи",
                "12:05",
            ),
        ):
            with self.subTest(text=text):
                self.assertTrue(is_deadline_write(text))
                self.assertTrue(needs_lesson(text))
                result = parse_deadline(text, NOW, LESSON)
                self.assertEqual(result.title, "Забрать вещи — Машинное обучение 2")
                self.assertEqual(
                    result.due, datetime.fromisoformat(f"2026-12-23T{clock}:00+03:00")
                )

    def test_subject_clarification(self):
        """Уточнение предмета не меняет смещение и не позволяет добавить другое действие."""
        text = "Напомни взять зарядку за день до начала экзамена"
        self.assertEqual(
            specify_lesson(text, "к тому, который по экономике"), text + " по экономике"
        )
        self.assertEqual(
            specify_lesson(text, "По истории России"), text + " По истории России"
        )
        self.assertIsNone(specify_lesson(text, "по истории завтра"))
        self.assertIsNone(specify_lesson(text, "по истории, добавь ещё одну задачу"))

    def test_reject_ambiguous_time_and_actions(self):
        """Не сводит неподдерживаемое время к концу дня и не исполняет отменённые просьбы."""
        for when in (
            "в 17:3",
            "после обеда",
            "в половине пятого",
            "в 22 утра",
            "поздно вечером",
        ):
            with self.subTest(when=when):
                self.assertIsNone(
                    parse_deadline(f"Напомни открыть доступ завтра {when}", NOW).due
                )
        for text in (
            "Через час не напомни случайно о зачёте",
            "Если завтра будет тест, напомни почитать сегодня",
            "Завтра напомни загрузить архив, стоп",
            "Внеси в задачи встречу завтра, передумала",
            "За два часа до занятия напомни проверить почту, если понадобится",
        ):
            with self.subTest(text=text):
                self.assertFalse(is_deadline_write(text))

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

    def test_fractional_duration_and_clock(self):
        """Переносит срок через полночь, различает половину часа и время на часах."""
        now = NOW.replace(hour=23, minute=55)
        for duration, minutes in (
            ("полтора часа", 90),
            ("две с половиной недели", 17 * 1440 + 720),
            ("1,5 суток", 2160),
            ("2.5 часа", 150),
            ("полторы минуты", 1.5),
        ):
            with self.subTest(duration=duration):
                result = parse_deadline(f"Через {duration} напомни сменить воду", now)
                self.assertEqual(result.title, "Сменить воду")
                self.assertEqual(result.due, now + timedelta(minutes=minutes))
        for clock, hour in (
            ("в полчетвёртого дня", 15),
            ("в половине первого ночи", 0),
            ("полдевятого утра", 8),
        ):
            with self.subTest(clock=clock):
                result = parse_deadline(f"Напомни завтра {clock} открыть окно", now)
                self.assertEqual(
                    result.due, (now + timedelta(days=1)).replace(hour=hour, minute=30)
                )

    def test_correction_needs_explicit_replacement(self):
        """Явная поправка меняет один срок. Выбор между вариантами остаётся у студента."""
        for timing in (
            "завтра в 7, лучше в 8:10",
            "завтра в 9, ой, точнее в 8:10",
            "сегодня, вернее завтра в 8:10",
        ):
            with self.subTest(timing=timing):
                result = parse_deadline(f"Напомни {timing} вернуть учебник", NOW)
                self.assertEqual(result.title, "Вернуть учебник")
                self.assertEqual(
                    result.due, (NOW + timedelta(days=1)).replace(hour=8, minute=10)
                )
        for timing in (
            "завтра в 9 или в 10",
            "сегодня или лучше завтра в 18",
            "завтра в 7, а ещё в 8:00",
            "завтра в 7, точнее в 8 или в 9",
        ):
            with self.subTest(timing=timing):
                self.assertIsNone(
                    parse_deadline(f"Напомни вернуть учебник {timing}", NOW).due
                )

    def test_time_only_after_explicit_request(self):
        """Время не назначается по умолчанию, уточнение не может заменить день или дело."""
        for request in (
            "Мне завтра надо оплатить счёт. Нужно напоминание, но сперва уточни время.",
            "Поставь напоминание оплатить счёт завтра, сначала спроси у меня во сколько",
        ):
            with self.subTest(request=request):
                pending = reminder_request(request)
                self.assertIsNotNone(pending)
                result = parse_deadline(pending, NOW)
                self.assertEqual(result.reason, "time")
                self.assertIsNone(result.due)
                self.assertIn("20.12.2026", result.error)
                self.assertEqual(result.title, "Оплатить счёт")
                combined = complete_deadline(
                    pending, "Давай в половине восьмого утра", NOW
                )
                self.assertIsNotNone(combined)
                ready = parse_deadline(combined, NOW)
                self.assertEqual(ready.title, result.title)
                self.assertEqual(ready.due, NOW.replace(day=20, hour=7, minute=30))
                for answer in (
                    "В 8:30 и запиши ещё встречу",
                    "В половине восьмого",
                    "Послезавтра в 9",
                    "В 10 или в 11",
                    "В 19?",
                    "Нет, отмени",
                ):
                    self.assertIsNone(complete_deadline(pending, answer, NOW))
        for request in (
            "Не ставь напоминание завтра, спроси время",
            "Если захочу, напомни проверить почту завтра, уточни время",
            "Как создать напоминание, спроси время",
        ):
            self.assertIsNone(reminder_request(request))

    def test_safe_completion(self):
        """Продолжение дополняет только запрошенное поле задачи."""
        request = "Напомни выслать письмо"
        result = complete_deadline(request, "Давай в среду к полудню.", NOW)
        self.assertEqual(parse_deadline(result, NOW).due, NOW.replace(day=23))
        self.assertIsNone(complete_deadline(request, "Сегодня покажи расписание", NOW))
        request = "Добавь дедлайн завтра"
        result = complete_deadline(request, "«Взять форму»", NOW)
        self.assertEqual(parse_deadline(result, NOW).title, "Взять форму")
        self.assertIsNone(complete_deadline(request, "Отмена", NOW))
        self.assertIsNone(complete_deadline(request, "Сдать проект послезавтра", NOW))

    def test_task_reference_cannot_fall_back_to_lesson(self):
        """Время вычисляется от исходного срока в его часовом поясе."""
        task = {
            "title": "Сдать макет",
            "due": "2026-12-27T18:35:00+00:00",
            "completed": False,
        }
        request = "За полтора дня до него напомни проверить его размеры"
        self.assertTrue(refers_to_task(request))
        result = parse_deadline(request, NOW, task=task)
        self.assertEqual(result.due, NOW.replace(day=26, hour=9, minute=35))
        self.assertIn(task["title"], result.title)
        self.assertIsNone(parse_deadline(request, NOW, LESSON, task=task).due)
        self.assertIsNone(
            parse_deadline(request, NOW, task=task | {"completed": True}).due
        )
        self.assertIsNone(parse_deadline("Напомни за час до дедлайна", NOW, LESSON).due)
        self.assertIsNone(parse_deadline("Напомни за час до поезда", NOW, LESSON).due)
        for timing in ("до экзамена", "до начала", "до следующей пары"):
            self.assertFalse(refers_to_task("Напомни за час " + timing))

    def test_same_day_is_scoped_to_one_date(self):
        """Время из контекста не переносится. Без единственной даты требуется вопрос."""
        request = "Напомни забрать письмо в этот же день в 17:45"
        expected = NOW.replace(day=21, hour=17, minute=45)
        for context in ("Найди окно в понедельник после 11:10", expected.date()):
            result = parse_deadline(request, NOW, day_context=context)
            self.assertEqual(result.title, "Забрать письмо")
            self.assertEqual(result.due, expected)
        for context in (
            "На пятницу или вторник?",
            "Завтра или через неделю?",
            "Сколько окон?",
            None,
        ):
            result = parse_deadline(request, NOW, day_context=context)
            self.assertEqual(result.reason, "date")
            self.assertIsNone(result.due)
        combined = complete_deadline(request, "В понедельник", NOW)
        self.assertEqual(parse_deadline(combined, NOW).due, expected)
        self.assertIsNone(complete_deadline(request, "В понедельник в 10", NOW))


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
