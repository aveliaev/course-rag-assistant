"""Тесты выбора календарных событий и изоляции расписания студентов."""

import json
import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fkn_assistant.applications.schedule import (
    MOSCOW,
    ScheduleUnavailable,
    is_schedule_request,
    load_schedule,
    query_schedule,
)

NOW = datetime(2026, 12, 14, 8, tzinfo=MOSCOW)
LECTURE = {
    "title": "Глубинное обучение 1",
    "kind": "Лекция",
    "start": "2026-12-15T13:20:00Z",
    "end": "2026-12-15T14:40:00Z",
    "room": "R301",
    "url": "https://my.mts-link.ru/j/example/week1",
}


class StudentScheduleTests(unittest.TestCase):
    """Проверяет разбор вопросов и результаты, доступные следующему инструменту."""

    def setUp(self):
        """Изолирует тесты от локального расписания разработчика."""
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("VORON_SCHEDULE_FILE", None)
        self.lessons, self.demo = load_schedule("student", NOW)

    def test_schedule_intent(self):
        """Личные запросы о занятиях отличает от вопросов по документам и других действий."""
        for text in (
            "Когда первый экзамен?",
            "Напомни, когда у меня последний экзамен",
            "Покажи расписание на завтра",
            "Где следующая пара?",
            "Какие у меня окна между парами?",
            "Когда у меня перерыв?",
            "Скинь ссылку на глубинное обучение",
            "Кто ведёт лекцию?",
            "В какой аудитории семинар?",
            "Что у меня сегодня?",
            "Экзамен в пятницу",
            "Зачёт 23 декабря",
            "Напомни подготовиться за три дня до первого экзамена",
        ):
            with self.subTest(text=text):
                self.assertTrue(is_schedule_request(text))
        for text in (
            "Как пересдать экзамен?",
            "Когда можно пересдавать экзамен?",
            "Где найти правила допуска на экзамен?",
            "Отчислят ли меня за пропуск пары?",
            "Сколько раз разрешается пропустить лекцию?",
            "Кто принимает апелляцию на экзамен?",
            "Скинь ссылку на приказ",
            "Добавь дедлайн завтра подготовиться к экзамену",
            "Закажи справку",
        ):
            with self.subTest(text=text):
                self.assertFalse(is_schedule_request(text))

    def test_demo_period(self):
        """Проверяет неизменность дат сессии в течение учебной недели."""
        self.assertTrue(self.demo)
        exams = [row for row in self.lessons if row["kind"] == "Экзамен"]
        self.assertGreaterEqual(len(exams), 2)
        for day in range(7):
            now = NOW + timedelta(days=day)
            lessons, _ = load_schedule("student", now)
            self.assertEqual(exams, [r for r in lessons if r["kind"] == "Экзамен"])
            self.assertGreaterEqual(
                datetime.fromisoformat(exams[0]["start"]).date(),
                now.date() + timedelta(days=4),
            )
        for item in self.lessons:
            self.assertEqual(
                set(item), {"title", "kind", "start", "end", "room", "teacher", "url"}
            )
            self.assertIsNone(item["url"])
            self.assertRegex(item["start"], r"T\d\d:\d\d:\d\d\+03:00$")

    def test_exact_event(self):
        """Для относительного дедлайна выбирает ровно нужный экзамен, не контрольную."""
        for text, day, offset in (
            ("Когда первый экзамен?", 24, "Первый"),
            ("За три дня до первого экзамена", 24, "Первый"),
            (
                "Напомни подготовиться за три дня до первого экзамена в 18:00",
                24,
                "Первый",
            ),
            ("Когда первый экзамен по расписанию?", 24, "Первый"),
            (
                "Напомни повторить материал по анализу за день до первого экзамена в 18:00",
                24,
                "Первый",
            ),
            ("Когда второй экзамен?", 25, "Второй"),
            ("Когда у меня последний экзамен?", 28, "Последний"),
            ("За день до последнего экзамена", 28, "Последний"),
        ):
            with self.subTest(text=text):
                result = query_schedule(text, self.lessons, NOW)
                self.assertEqual(result.tool, "get_schedule")
                self.assertIn(f"{offset} экзамен", result.text)
                self.assertEqual(len(result.lessons), 1)
                self.assertEqual(result.lessons[0]["kind"], "Экзамен")
                self.assertIn(f"2026-12-{day}", result.lessons[0]["start"])

    def test_session_boundaries(self):
        """Выбирает границы сессии из экзаменов, даже если перед ними есть контроль."""

        def event(days, kind, title):
            """Создаёт независимое занятие относительно часов теста."""
            start = NOW + timedelta(days=days, hours=2)
            return dict(
                title=title,
                kind=kind,
                start=start.isoformat(),
                end=(start + timedelta(hours=1)).isoformat(),
            )

        control = event(1, "Текущий рубежный контроль", "История")
        first = event(2, "Экзамен", "Химия")
        middle = event(3, "Экзамен", "Алгебра")
        last = event(4, "Экзамен", "Биология")
        lecture = event(5, "Лекция", "Политология")
        lessons = [control, last, lecture, middle, first]
        for text, expected in (
            ("С какого курса начинается моя зимняя сессия?", [first]),
            ("Что откроет экзаменационную сессию?", [first]),
            ("Когда старт сессии?", [first]),
            ("Чем завершится сессия?", [last]),
            ("Какой предмет закрывает сессию?", [last]),
            ("Покажи начало и конец сессии", [first, last]),
            ("Открой расписание сессии", [first, middle, last]),
            ("Когда первый текущий контроль в сессию?", [control]),
            ("Когда последняя лекция в экзаменационную сессию?", [lecture]),
        ):
            with self.subTest(text=text):
                self.assertTrue(is_schedule_request(text))
                self.assertEqual(query_schedule(text, lessons, NOW).lessons, expected)

        self.assertFalse(is_schedule_request("Какие правила допуска к сессии?"))
        self.assertFalse(is_schedule_request("Как закрыть сессию досрочно?"))
        self.assertFalse(
            query_schedule("Начало сессии", [control, lecture], NOW).lessons
        )
        conflict = dict(first, title="Физика")
        result = query_schedule("Когда начнётся сессия?", [first, conflict], NOW)
        self.assertFalse(result.lessons)
        self.assertIn("Уточни", result.text)

    def test_relative_command_date(self):
        """Сохраняет дату занятия, даже если она стоит перед смещением напоминания."""
        for text, expected in (
            ("Напомни завтра за 15 минут до первой пары", "2026-12-15T11:10:00+03:00"),
            (
                "Напомни сегодня через час после последней пары",
                "2026-12-14T16:20:00+03:00",
            ),
            (
                "Напомни 15 декабря за 5 минут до последней пары",
                "2026-12-15T19:40:00+03:00",
            ),
            ("Напомни за 15 минут до первой пары завтра", "2026-12-15T11:10:00+03:00"),
        ):
            with self.subTest(text=text):
                result = query_schedule(text, self.lessons, NOW.replace(hour=9))
                self.assertEqual([row["start"] for row in result.lessons], [expected])

    def test_relative_command_needs_exact_event(self):
        """Не выбирает произвольное событие для записи без достаточно точного условия."""
        for text in (
            "За день до экзамена",
            "Напомни за день до экзамена в 10:00",
            "Напомни завтра за час до пары",
        ):
            with self.subTest(text=text):
                result = query_schedule(text, self.lessons, NOW)
                self.assertFalse(result.lessons)
                self.assertIn("Уточни", result.text)
        for text, expected in (
            ("Напомни за день до ближайшего экзамена", 24),
            ("Напомни за день до экзамена по глубинному обучению", 25),
            ("Напомни за день до экзамена 28 декабря", 28),
        ):
            with self.subTest(text=text):
                result = query_schedule(text, self.lessons, NOW)
                self.assertEqual(len(result.lessons), 1)
                self.assertIn(f"2026-12-{expected}", result.lessons[0]["start"])

    def test_ongoing_and_next_lesson(self):
        """Во время занятия запрос «следующая» указывает на будущее событие."""
        during = NOW.replace(hour=13, minute=15)
        current = query_schedule("Какая пара сейчас?", self.lessons, during)
        following = query_schedule("Перед следующей парой", self.lessons, during)
        self.assertEqual(current.lessons, self.lessons[:1])
        self.assertEqual(following.lessons, self.lessons[1:2])

    def test_day_and_subject(self):
        """Фильтрует расписание по московской дате, типу занятия и названию курса."""
        utc = NOW.astimezone(timezone.utc).replace(day=13, hour=22)
        result = query_schedule("Расписание на завтра", self.lessons, utc)
        self.assertEqual(result.lessons, self.lessons[2:7])
        result = query_schedule(
            "Когда лекция по глубинному обучению?", self.lessons, NOW
        )
        self.assertEqual(result.lessons, self.lessons[4:5])
        self.assertIn("16:20–17:40", result.text)
        self.assertIn("R301", result.text)
        self.assertEqual(
            query_schedule("Пары 15 декабря в 16:20", self.lessons, NOW).lessons,
            result.lessons,
        )
        exams = query_schedule("Экзамены на следующей неделе", self.lessons, NOW)
        self.assertEqual(len(exams.lessons), 2)
        ml = query_schedule(
            "Экзамен по машинному обучению 2 24 декабря", self.lessons, NOW
        )
        self.assertEqual(ml.lessons, exams.lessons[:1])

    def test_missing_and_ambiguous(self):
        """Не передаёт инструменту записи случайное событие при недостоверном выборе."""
        for text in (
            "Первый экзамен по химии",
            "Когда зачёт?",
            "Напомни за сутки",
            "Расписание на 31 февраля",
            "Второй экзамен 24 декабря",
            "Перед завтрашним экзаменом",
            "Ссылка на семинар по литературе",
        ):
            with self.subTest(text=text):
                result = query_schedule(text, self.lessons, NOW)
                self.assertFalse(result.lessons)
                self.assertTrue(result.text)
        first = self.lessons[-3]
        other = dict(first, title="Другое занятие")
        result = query_schedule("Первый экзамен", [first, other], NOW)
        self.assertFalse(result.lessons)
        self.assertIn("Уточни", result.text)

    def test_breaks(self):
        """Пересекающиеся занятия объединяет, ночи и завершённые окна исключает."""
        earlier, later = self.lessons[:2]
        overlap = dict(
            earlier, start="2026-12-14T14:00:00+03:00", end="2026-12-14T15:00:00+03:00"
        )
        lessons = [later, self.lessons[2], earlier, overlap]
        result = query_schedule("Когда перерывы между парами?", lessons, NOW)
        self.assertEqual(result.tool, "get_breaks")
        self.assertIn("15:00–16:20 (80 мин)", result.text)
        self.assertEqual(result.text.count("мин"), 1)
        self.assertFalse(result.lessons)
        done = query_schedule("Перерывы", lessons, NOW.replace(hour=17))
        self.assertNotIn("15:00", done.text)


class CalendarQueries(unittest.TestCase):
    """Проверяет время, предметы и доступные поля на отдельном календаре."""

    def setUp(self):
        """Перемешивает события, чтобы порядок зависел только от времени."""
        self.now = datetime(2027, 3, 5, 6, tzinfo=MOSCOW)
        self.rows = []
        for hour, title, kind, room in (
            (8, "Цифровая экономика 1", "Консультация", "A112"),
            (10, "Цифровая экономика 2", "Консультация", "B415"),
            (11, "Экономика города", "Семинар", "А202"),
            (15, "Экономика города", "Лекция", "Б224"),
            (18, "Аудит", "Рубежный контроль", "Онлайн"),
            (20, "Социология", "Семинар", "Онлайн"),
        ):
            self.rows.append(
                dict(
                    title=title,
                    kind=kind,
                    room=room,
                    start=self.now.replace(hour=hour).isoformat(),
                    end=self.now.replace(hour=hour + 1).isoformat(),
                )
            )

    def query(self, text):
        """Возвращает события из неотсортированного расписания."""
        return query_schedule(text, self.rows[::-1], self.now)

    def test_title_and_type(self):
        """Не путает номера курсов, падежи и мероприятия одного предмета."""
        for text, expected in (
            ("Цифровая экономика 2, консультация где?", [1]),
            ("Где консультация по цифровой экономике 1 сегодня?", [0]),
            ("Лекция и семинар по экономике города", [2, 3]),
            ("Консультация по цифровой экономике 3", []),
            ("Семинар социология", [5]),
            ("Что сегодня по физике?", []),
            ("Лекция по экономике промышленности", []),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    self.query(text).lessons, [self.rows[i] for i in expected]
                )
        self.assertIn(
            "A112", self.query("Где консультация по цифровой экономике 1?").text
        )

    def test_period_and_order(self):
        """Сравнивает интервалы с реальным временем занятий и распознаёт порядок."""
        for text, expected in (
            ("Что у меня вечером?", [4, 5]),
            ("Занятия после семи вечера", [5]),
            ("Расписание с 10:30 до 11:30", [1, 2]),
            ("Пары 2027-03-05", [0, 1, 2, 3, 4, 5]),
            ("Пятый урок", [4]),
            ("3-я пара", [2]),
            ("Какой семинар будет вторым?", [5]),
            ("Урок № 4", [3]),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    self.query(text).lessons, [self.rows[i] for i in expected]
                )

    def test_fields(self):
        """Не выдумывает отсутствующих сведений и показывает их после обновления."""
        q = "Кто ведёт социологию?"
        self.assertIn("не указан", self.query(q).text)
        self.rows[-1]["teacher"] = "Петрова М. И."
        self.assertIn("Петрова М. И.", self.query(q).text)
        result = self.query("Есть линк на вечерний рубежный контроль?")
        self.assertEqual(result.lessons, [self.rows[4]])
        self.assertIn("не прикреплена", result.text)

    def test_interval_conflicts(self):
        """Частичное совпадение с занятием не считается свободным временем."""
        result = self.query("Свободен ли я сегодня с 12 до 15?")
        self.assertEqual(result.tool, "get_breaks")
        self.assertIn("занятий нет", result.text)
        self.assertIn("12:00–15:00", result.text)
        self.assertIn("есть занятия", self.query("Окно с 14:30 до 15:10?").text)


class ScheduleFileTests(unittest.TestCase):
    """Проверяет импорт файла преподавателя или календарного адаптера."""

    def setUp(self):
        """Открывает временный источник без доступа к данным настоящих пользователей."""
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "lessons.json"
        env = patch.dict(os.environ, {"VORON_SCHEDULE_FILE": str(self.path)})
        env.start()
        self.addCleanup(env.stop)

    def write(self, data):
        """Заменяет календарный срез целиком."""
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def test_owner_isolation_and_timezone(self):
        """Пустые, отсутствующие и чужие профили не заменяет демонстрационными данными."""
        self.write({"first": [LECTURE], "second": []})
        for owner in ("second", "unknown"):
            self.assertEqual(load_schedule(owner, NOW), ([], False))
        lessons, demo = load_schedule("first", NOW)
        self.assertFalse(demo)
        self.assertEqual(lessons[0]["start"], "2026-12-15T16:20:00+03:00")
        self.write({"first": []})
        self.assertEqual(load_schedule("first", NOW), ([], False))

    def test_bad_file(self):
        """Повреждённый или отсутствующий источник явно сообщает об ошибке."""
        with self.assertRaises(ScheduleUnavailable):
            load_schedule("student", NOW)
        self.path.write_text("invalid", encoding="utf-8")
        with self.assertRaises(ScheduleUnavailable):
            load_schedule("student", NOW)
        for data in ([], {"student": None}, {"student": [{}]}):
            with self.subTest(data=data), self.assertRaises(ScheduleUnavailable):
                self.write(data)
                load_schedule("student", NOW)

    def test_bad_lesson(self):
        """Отклоняет невалидные даты, URL с логином, подменой хоста и обрезанные ссылки."""
        for change in (
            {"end": LECTURE["start"]},
            {"start": "2026-12-15T13:20:00"},
            {"start": 1},
            {"url": "http://zoom.us/j/example"},
            {"url": "https://zoom.us.example.org/j/example"},
            {"url": "https://zoom.us"},
            {"url": "https://zoom.us/j/example..."},
            {"url": "https://a:b@zoom.us/j/example"},
            {"url": "javascript:alert(1)"},
            {"url": "https://example.org\\@zoom.us/j/2"},
        ):
            with self.subTest(change=change), self.assertRaises(ScheduleUnavailable):
                self.write({"student": [dict(LECTURE, **change)]})
                load_schedule("student", NOW)

    def test_link_updates(self):
        """Не переиспользует ссылку старого занятия для следующей недели."""
        future = dict(
            LECTURE,
            start="2026-12-22T13:20:00Z",
            end="2026-12-22T14:40:00Z",
            url="https://my.mts-link.ru/j/example/week2",
        )
        self.write({"student": [future, LECTURE]})
        question = "Скинь ссылку на глубинное обучение"
        for hour, minute, link in ((17, 39, LECTURE["url"]), (17, 40, future["url"])):
            now = NOW.replace(day=15, hour=hour, minute=minute)
            lessons, _ = load_schedule("student", now)
            result = query_schedule(question, lessons, now)
            self.assertEqual([row["url"] for row in result.lessons], [link])
        self.write({"student": [dict(future, url=None)]})
        lessons, _ = load_schedule("student", now)
        result = query_schedule(question, lessons, now)
        self.assertIsNone(result.lessons[0]["url"])
        self.assertIn("не прикреплена", result.text)
