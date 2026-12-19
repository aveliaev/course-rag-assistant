"""Личное расписание, выбор события для напоминания и окна между занятиями."""

import json
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

MOSCOW = ZoneInfo("Europe/Moscow")
MONTHS = "января февраля марта апреля мая июня июля августа сентября октября ноября декабря".split()
DAYS = (
    "понедельник",
    "вторник",
    "сред[ау]",
    "четверг",
    "пятниц[ау]",
    "суббот[ау]",
    "воскресенье",
)
DAY_NAMES = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
MEETING_HOSTS = (
    "hse.ru",
    "zoom.us",
    "zoom.com",
    "telemost.yandex.ru",
    "telemost.360.yandex.ru",
    "mts-link.ru",
    "webinar.ru",
    "meet.google.com",
    "teams.microsoft.com",
    "teams.live.com",
    "meet.jit.si",
    "webex.com",
    "talk.kontur.ru",
)


class ScheduleUnavailable(Exception):
    """Настроенное расписание недоступно. Его нельзя подменять демонстрационным."""


@dataclass(frozen=True)
class ScheduleResult:
    """Текст для чата и выбранные занятия для следующего инструмента."""

    text: str
    lessons: list[dict]
    tool: str = "get_schedule"


class _Lesson(BaseModel):
    """Контракт импорта. Клиент получает только разрешённые поля и московское время."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=300)
    kind: str = Field(min_length=1, max_length=100)
    start: AwareDatetime
    end: AwareDatetime
    room: str = Field(default="", max_length=250)
    teacher: str = Field(default="", max_length=250)
    url: str | None = Field(default=None, max_length=2048)

    @field_validator("start", "end", mode="before")
    @classmethod
    def parse_datetime(cls, value) -> datetime:
        """Не принимает секунды Unix без явного указания часового пояса."""
        if isinstance(value, datetime):
            return value
        if not isinstance(value, str):
            raise ValueError("Expected an ISO timestamp")
        return datetime.fromisoformat(value)

    @field_validator("start", "end")
    @classmethod
    def in_moscow(cls, value: datetime) -> datetime:
        """Нормализует часовой пояс до сравнения и сериализации."""
        return value.astimezone(MOSCOW).replace(microsecond=0)

    @field_validator("url")
    @classmethod
    def conference(cls, value: str | None) -> str | None:
        """Допускает только полные HTTPS-ссылки на известные платформы занятий."""
        if value is None:
            return None
        parsed = urlsplit(value)
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or parsed.username is not None
            or not parsed.path.strip("/")
            or parsed.port not in (None, 443)
            or re.search(r"[\s\\\x00-\x1f]|…|\.{3}", value)
            or not any(host == h or host.endswith("." + h) for h in MEETING_HOSTS)
        ):
            raise ValueError("Invalid meeting URL")
        return value

    @model_validator(mode="after")
    def check_time(self):
        """Отбрасывает интервалы с неверными границами."""
        if self.end <= self.start:
            raise ValueError("Invalid lesson duration")
        return self


def _demo(today: date) -> list[dict]:
    """Привязывает учебную неделю к понедельнику, чтобы повторный вопрос давал те же даты."""
    monday = today - timedelta(days=today.weekday())
    slots = [(9, 30), (11, 10), (13, 0), (14, 40), (16, 20), (18, 10), (19, 40)]
    ml = "Машинное обучение 2"
    deep = "Глубинное обучение 1"
    markets = "Анализ рынков и конкурентоспособности"
    rows = [
        (0, 3, "Лекция", "Правовая грамотность", "Онлайн"),
        (0, 5, "Семинар", "Алгоритмы и структуры данных", "R502"),
        (1, 2, "Семинар", "Машинное обучение и приложения", "G405"),
        (1, 3, "Семинар", deep, "G408"),
        (1, 5, "Лекция", deep, "R301"),
        (1, 6, "Лекция", "Введение в платформы данных", "Онлайн"),
        (1, 7, "Семинар", ml, "Онлайн"),
        (2, 1, "Лекция", "Алгоритмы и структуры данных", "R502"),
        (2, 4, "Семинар", "Математический анализ", "Онлайн"),
        (3, 2, "Лекция", markets, "R308"),
        (3, 3, "Семинар", markets, "R308"),
        (4, 2, "Лекция", ml, "R306"),
        (7, 3, "Текущий рубежный контроль", "Правовая грамотность", "Онлайн"),
        (
            7,
            6,
            "Текущий рубежный контроль",
            "Инженерия систем на основе больших языковых моделей",
            "Онлайн",
        ),
        (8, 2, "Консультация", ml, "R306"),
        (8, 3, "Семинар", deep, "G408"),
        (8, 5, "Лекция", deep, "R301"),
        (8, 7, "Семинар", ml, "Онлайн"),
        (9, 1, "Лекция", "Алгоритмы и структуры данных", "R502"),
        (9, 4, "Семинар", "Математический анализ", "Онлайн"),
        (10, 2, "Экзамен", ml, "R306"),
        (11, 3, "Экзамен", deep, "Онлайн"),
        (14, 1, "Экзамен", "Алгоритмы и структуры данных", "R502"),
    ]
    lessons = []
    for day, slot, kind, title, room in rows:
        day = monday + timedelta(days=day)
        if day < today:
            continue
        start = datetime.combine(day, time(*slots[slot - 1]), MOSCOW)
        lessons.append(
            _Lesson(
                title=title,
                kind=kind,
                start=start,
                end=start + timedelta(minutes=80),
                room=room if room == "Онлайн" else room + ", Покровский б-р, д. 11",
            ).model_dump(mode="json")
        )
    return lessons


def load_schedule(owner: str, now: datetime) -> tuple[list[dict], bool]:
    """Читает свежий срез для серверного профиля. Демо доступно только без источника."""
    path = os.environ.get("VORON_SCHEDULE_FILE")
    if path is None:
        return _demo(now.astimezone(MOSCOW).date()), True
    try:
        by_owner = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(by_owner, dict) or not isinstance(
            by_owner.get(owner, []), list
        ):
            raise ValueError("Invalid timetable")
        lessons = [_Lesson.model_validate(row) for row in by_owner.get(owner, [])]
    except (OSError, ValueError, OverflowError, RecursionError):
        raise ScheduleUnavailable("Не удалось прочитать расписание.") from None
    return [
        x.model_dump(mode="json") for x in sorted(lessons, key=lambda x: x.start)
    ], False


EXAM = r"\b(?:экзамен\w*|экз|экзмен|экан|экзам|экзик|exam)\b"
SESSION = r"\bсесси(?:я|и|ю|ей|ею|й|ям|ях|ями)\b"
SESSION_START = r"\b(?:начал|начин|начн|старт|откры(?:ва|л|ти)|откро(?:ет|ют))\w*"
SESSION_END = r"\b(?:конец|конца|конце|концу|оконч|заканч|законч|заверш|закры(?:ва|л|ти)|закро(?:ет|ют))\w*"
CREDIT = r"\bзачет(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b"
CONTROL = (
    r"\b(?:(?:текущ|рубежн)\w* контрол\w*|трк|контрольн(?:ая|ые|ый|ую|ой|ых|ого|ым))\b"
)
GAP = r"\b(?:перерыв\w*|окн[оа]|окон|свободен|свободн[аыо]|свободн\w* врем\w*|между парами)\b"
LINK = r"\b(?:ссылк\w*|линк\w*|зум\w*|zoom|телемост\w*|подключ\w*|трансляци\w*)\b"
LESSON = r"\b(?:пар(?:а|ы|у|е|ой|ами|ах)?|заняти\w*|лекци\w*|консультаци\w*|семинар\w*|аудитори\w*)\b"
POLICY = (
    r"\b(?:правил|положени|регламент|приказ|документ|справк|пересда|перенос|перенест|"
    r"пропус|опозд|отчисл|допуск|апелляц|стипенд|разрешен|порядок|как сда|как проход|как перес|как закры|"
    r"сколько раз|можно ли|что делать|обязан|требован|оценк|формул|не сдал)"
)


def _normalize(text: str) -> str:
    """Приводит пользовательский ввод и названия к общей форме."""
    return " ".join(text.casefold().replace("ё", "е").split())


def is_schedule_request(text: str) -> bool:
    """Выделяет личное расписание, оставляя вопросы о правилах и сроках пересдачи поиску."""
    q = _normalize(text)
    if re.search(POLICY, q):
        return False
    if re.search(r"\b(?:дедлайн|добавь|запиши)", q) and not re.search(
        r"\b(?:до|перед|после|к началу|накануне)\b", q
    ):
        return False
    if re.search(r"\bрасписани|" + GAP, q):
        return True
    if re.search(LINK, q):
        return not re.search(
            r"сайт|материал|бланк|заявлен|общежити|кабинет|презентаци|программ", q
        )
    if re.search(r"\bчто (?:у меня|будет).*(?:сегодня|завтра|послезавтра)\b", q):
        return True
    if re.search(SESSION, q) and re.search(f"{SESSION_START}|{SESSION_END}", q):
        return True
    if not any(re.search(p, q) for p in (EXAM, CONTROL, CREDIT, LESSON, SESSION)):
        return False
    return bool(
        re.search(
            r"\b(?:когда|где|во сколько|сколько|како|каки|кака|покаж|найди|ближайш|следующ|"
            r"перв|последн|втор|есть ли|что у меня|что будет|мои|список|сегодня|завтра|"
            r"послезавтра|сейчас|перед|до\b|после|накануне|кто вед|кто буд|аудитори)|"
            r"^(?:экзамены|пары|занятия|зачеты|контрольные|сессия)\b|"
            rf"\b(?:{'|'.join(DAYS)}|\d{{1,2}}[ ./](?:{'|'.join(MONTHS)}|\d{{1,2}}))\b",
            q,
        )
    )


_DATE_RANGE = re.compile(
    rf"\b(?:с )?(\d{{1,2}}) *(?:по|до|[-–—]) *(\d{{1,2}}) ({'|'.join(MONTHS)})(?: (20\d\d))?\b"
)


_WEEKDAY_FORMS = (
    "понедельник[а]?",
    "вторник[а]?",
    "сред[ауы]",
    "четверг[а]?",
    "пятниц[ауы]",
    "суббот[ауы]",
    "воскресень[ея]",
)
_WEEKDAY = "|".join(_WEEKDAY_FORMS)
_WEEKDAY_RANGE = re.compile(rf"\b(?:с|со) ({_WEEKDAY}) (?:до|по) ({_WEEKDAY})\b")


def _weekday(word: str) -> int:
    """Находит день недели независимо от падежа."""
    return next(
        i for i, pattern in enumerate(_WEEKDAY_FORMS) if re.fullmatch(pattern, word)
    )


def _dates(q: str, today: date) -> tuple[date | None, date | None]:
    """Разбирает день или неделю в Москве. Интервал включает обе даты."""
    monday = today - timedelta(days=today.weekday())
    week = re.search(r"\b(следующ|эт|текущ)\w* недел", q)
    if week and week[1] == "следующ":
        monday += timedelta(weeks=1)
    if match := _WEEKDAY_RANGE.search(q):
        first = monday + timedelta(days=_weekday(match[1]))
        last = first + timedelta(days=(_weekday(match[2]) - first.weekday()) % 7)
        if not week and last < today:
            first, last = first + timedelta(days=7), last + timedelta(days=7)
        return first, last
    if match := _DATE_RANGE.search(q):
        month = MONTHS.index(match[3]) + 1
        last = date(int(match[4] or today.year), month, int(match[2]))
        if not match[4] and last < today:
            last = last.replace(year=today.year + 1)
        first = last.replace(day=int(match[1]))
        if first > last:
            raise ValueError("Invalid date range")
        return first, last
    if match := re.search(r"\b(20\d{2}-\d\d-\d\d)\b", q):
        day = date.fromisoformat(match[1])
    elif match := re.search(
        rf"\b(\d{{1,2}})(?: (?=[а-я])|[./])({'|'.join(MONTHS)}|\d{{1,2}})(?:[ ./](20\d{{2}}))?\b",
        q,
    ):
        month = int(match[2]) if match[2].isdigit() else MONTHS.index(match[2]) + 1
        day = date(int(match[3] or today.year), month, int(match[1]))
        if not match[3] and day < today:
            day = day.replace(year=today.year + 1)
    else:
        for i, word in enumerate((r"сегодня\w*", r"завтра\w*", r"послезавтра\w*")):
            if re.search(rf"\b{word}\b", q):
                day = today + timedelta(days=i)
                return day, day
        for i, word in enumerate(DAYS):
            if re.search(rf"\b{word}\b", q):
                day = monday + timedelta(days=i)
                if not week and day < today:
                    day += timedelta(weeks=1)
                return day, day
        return (monday, monday + timedelta(days=6)) if week else (None, None)
    return day, day


def _day_text(day: date) -> str:
    """Форматирует дату независимо от локали операционной системы."""
    return f"{DAY_NAMES[day.weekday()]}, {day.day} {MONTHS[day.month - 1]}"


_HOURS = (
    "ноль",
    "час|одного|один",
    "двух|два",
    "трех|три",
    "четырех|четыре",
    "пяти|пять",
    "шести|шесть",
    "семи|семь",
    "восьми|восемь",
    "девяти|девять",
    "десяти|десять",
    "одиннадцати|одиннадцать",
    "двенадцати|двенадцать",
)
_HOUR_WORDS = {word: n for n, forms in enumerate(_HOURS) for word in forms.split("|")}
_CLOCK = rf"(?:\d{{1,2}}(?::\d{{2}})?|{'|'.join(_HOUR_WORDS)})"
_DAY_PART = r"(?:утра|вечера|дня|ночи)"
_NOT_DATE = rf"(?! (?:{'|'.join(MONTHS)})\b|[./]\d|-\w)"
_INTERVAL = re.compile(
    rf"(?<![\d:./-])\b(?:с |между )?({_CLOCK}) *(?:до|и|по|[-–—]) *({_CLOCK})\b{_NOT_DATE}(?: ({_DAY_PART}))?"
)
_BOUND = re.compile(rf"\b(после|до|с) ({_CLOCK})\b{_NOT_DATE}(?: ({_DAY_PART}))?")
_POINT = re.compile(
    rf"\b(?:[вк] ({_CLOCK})|(\d{{1,2}}:\d{{2}}))\b{_NOT_DATE}(?: ({_DAY_PART}))?"
)
_ARRIVAL = re.compile(
    r"\b(?:приед|приех|приезд|приду|прийти|подой|подъед|успе|опозд|добер|окажусь|прибы|прибуд|задерж|если (?:я )?буду)\w*"
)
_ORDINALS = (
    "перв",
    "втор",
    "трет",
    "четверт",
    "пят",
    "шест",
    "седьм",
    "восьм",
    "девят",
    "десят",
)
_ORDINAL = re.compile(
    rf"\b({'|'.join(_ORDINALS)})(?:ый|ий|ой|ая|яя|ое|ее|ую|юю|ого|его|ому|ему|ым|им|ом|ем|ье\w*|ью|ья)\b"
    r"|\b(\d{1,2})-?(?:й|я|е|ю|го|му|м)\b|(?:\bномер|№) *(\d{1,2})\b|\b(\d{1,2}) по (?:счету|порядку)\b"
)
_TEACHER = (
    r"\b(?:преподавател\w*|препод\w*|лектор\w*|кто\b.*(?:вед|провод|чит|принима|будет))"
)


def _minutes(token: str, part: str | None) -> int:
    """Переводит время цифрами или словами в минуты от начала суток."""
    hour, _, minute = token.partition(":")
    hour = _HOUR_WORDS[hour] if hour in _HOUR_WORDS else int(hour)
    minute = int(minute or 0)
    if hour > 23 or minute > 59:
        raise ValueError("Invalid clock time")
    if part in ("вечера", "дня") and hour < 12:
        hour += 12
    if part == "ночи" and hour == 12:
        hour = 0
    return hour * 60 + minute


def _period(q: str) -> tuple[int, int] | None:
    """Равные границы обозначают момент, разные — полуоткрытый интервал."""
    q = _DATE_RANGE.sub(" ", q)
    if match := _INTERVAL.search(q):
        start, end = (_minutes(match[i], match[3]) for i in (1, 2))
        if end <= start:
            raise ValueError("Invalid interval")
        return start, end
    if match := _BOUND.search(q):
        value = _minutes(match[2], match[3])
        return (0, value) if match[1] == "до" else (value, 1440)
    if match := _POINT.search(q):
        value = _minutes(match[1] or match[2], match[3])
        return value, value
    if re.search(r"\b(?:утром|утренн\w*)\b", q):
        return 0, 720
    if re.search(r"\b(?:днем|дневн\w*)\b", q):
        return 720, 1080
    if re.search(r"\bвечер\w*\b", q):
        return 1080, 1440
    return None


def _overlaps(start: datetime, end: datetime, period: tuple[int, int]) -> bool:
    """Проверяет занятость в точке либо строгое пересечение двух интервалов."""
    midnight = datetime.combine(start.date(), time.min, MOSCOW)
    left = midnight + timedelta(minutes=period[0])
    if period[0] == period[1]:
        return start <= left < end
    return start < midnight + timedelta(minutes=period[1]) and end > left


def _gaps(
    selected: list[tuple], now: datetime, period: tuple[int, int] | None, question: str
) -> ScheduleResult:
    """Ищет промежутки между объединёнными интервалами, не учитывая ночь."""
    if not period and (duration := _between_events(question, selected)):
        return ScheduleResult(duration, [], "get_breaks")
    until = None
    windows = []
    conflicts = []
    for start, end, lesson in selected:
        if period and _overlaps(start, end, period):
            conflicts.append(
                f"{_day_text(start)}, {start:%H:%M}–{end:%H:%M} · {lesson['title']}"
            )
        if until and start.date() == until.date() and start > max(until, now):
            length = int((start - until).total_seconds() // 60)
            if length and (not period or _overlaps(until, start, period)):
                windows.append(
                    (
                        length,
                        f"{_day_text(start)}, {until:%H:%M}–{start:%H:%M} ({length} мин)",
                    )
                )
        until = max(until or end, end)
    lines = []
    if period:
        lines.append(
            "В это время есть занятия." if conflicts else "В это время занятий нет."
        )
        lines.extend(conflicts[:6])
    if windows:
        if re.search(
            r"\b(?:сам\w* (?:длинн|больш|долг)|максимальн|длиннейш)", question
        ):
            windows = [max(windows, key=lambda window: window[0])]
        lines.append("Перерывы между занятиями")
        lines.extend(window for _, window in windows[:6])
    elif not lines:
        lines.append("В расписании не вижу предстоящих перерывов между занятиями.")
    return ScheduleResult("\n".join(lines), [], "get_breaks")


def _course_word(word: str, title: list[str]) -> bool:
    """Сопоставляет падежные формы и сокращения, образованные из названия в календаре."""
    if any(
        w == word or len(word) >= 5 and w.startswith(word[: max(5, len(word) - 2)])
        for w in title
    ):
        return True
    if len(title) < 2 or not word.isalpha():
        return False
    if len(word) >= 2 and word == "".join(w[0] for w in title):
        return True
    return any(
        len(word) >= 5 and word.startswith(a[:3] + b[:2])
        for a, b in zip(title, title[1:])
    )


def _subject(q: str, link: bool, lessons: list[dict]) -> set[str] | None:
    """Извлекает название курса из самого расписания независимо от позиции в вопросе."""
    q = _WEEKDAY_RANGE.sub(" ", _DATE_RANGE.sub(" ", q))
    q = re.sub(r"\bпо каки\w* (?:предмет|дисциплин|курс)\w*", " ", q)
    clean = _POINT.sub(" ", _BOUND.sub(" ", _INTERVAL.sub(" ", _ORDINAL.sub(" ", q))))
    clean = re.sub(
        rf"\b(?:\d{{1,2}} (?:{'|'.join(MONTHS)})(?: 20\d\d)?|20\d\d-\d\d-\d\d|\d{{1,2}}[.:/]\d{{1,2}}(?:[./]20\d\d)?)\b",
        " ",
        clean,
    )
    clean = re.sub("|".join((LESSON, EXAM, CREDIT, CONTROL, LINK, SESSION)), " ", clean)
    clean = re.sub(
        rf"\b(?:{'|'.join(DAYS)}|времени|расписани\w*|порядку|счету|дат[ае]|календарю|"
        r"завтра\w*|сегодня\w*|послезавтра\w*|утр\w*|вечер\w*|ближайш\w*|следующ\w*|"
        r"перв\w*|последн\w*|онлайн|консультаци\w*|предмет\w*|курсу|дисциплин\w*|"
        r"встреч\w*|трансляци\w*|подключени\w*|него|не[её]|нему|ней|эт[ауои]\w*)\b",
        " ",
        clean,
    )
    titles = {}
    for lesson in lessons:
        name = lesson["title"]
        if name not in titles:
            titles[name] = re.findall(r"[а-яa-z]{3,}|\d+", _normalize(name))
    words = set(re.findall(r"[а-яa-z]{2,}|\d+", clean)) - {
        "по",
        "во",
        "на",
        "за",
        "до",
        "от",
        "об",
        "из",
        "ли",
        "со",
        "то",
        "не",
    }
    if not titles or not words:
        return None
    known = {
        w
        for w in words
        if not w.isdigit() and any(_course_word(w, t) for t in titles.values())
    }
    if not known:
        # Не заменяем явно указанный неизвестный курс ближайшей произвольной парой.
        if re.search(r"\bпо +[а-яa-z]{3,}", clean) or (
            link
            and not any(re.search(p, q) for p in (LESSON, EXAM, CREDIT, CONTROL))
            and re.search(r"\bна +[а-яa-z]{3,}", clean)
        ):
            return set()
        return None
    # При явном названии проверяем и уточняющие слова. Сходства одного
    # существительного недостаточно для выбора между смежными дисциплинами.
    explicit = re.search(r"\bпо +([а-яa-z]{3,}(?: +[а-яa-z]{3,})*)", clean)
    if explicit and explicit[1].split()[0] in known:
        for term in explicit[1].split()[1:]:
            if re.match(
                r"^(?:где|когда|како|как|время|кто|будет|есть|сейчас|проход|ведет|провод|после|перед|через|мне|меня|пожалуйста|или|для|этой|недел|преподават|покаж|нуж|подскаж|числа|это)",
                term,
            ):
                break
            known.add(term)
    known.update(w for w in words if w.isdigit())
    return {
        name
        for name, tokens in titles.items()
        if all(_course_word(w, tokens) for w in known)
    }


def standalone_event(text: str, lessons: list[dict]) -> bool:
    """Проверяет, есть ли в одной реплике однозначные предмет и вид события."""
    q = _normalize(text)
    if re.search(
        r"\b(?:его|ее|этот|тот|тогда|там|тоже|ранее|также|сравни|или когда)\b", q
    ):
        return False
    if sum(bool(re.search(kind, q)) for kind in _KINDS) != 1:
        return False
    return len(_subject(q, False, lessons) or ()) == 1


def matches_calendar_request(
    requests: list[str], lesson: dict, lessons: list[dict], now: datetime
) -> bool:
    """Сверяет выбор модели с отдельно названным студентом событием в том же сообщении."""
    if len(requests) != 1:
        return False
    question = requests[0]
    # Сокращённая дата без месяца допустима только при одном таком дне в расписании.
    short = re.search(
        r"\b(\d{1,2})-го\b(?!\s+(?:занятия|семинара|экзамена|урока))", question, re.I
    )
    if short:
        days = {
            datetime.fromisoformat(item["start"]).astimezone(MOSCOW).date()
            for item in lessons
        }
        matching = [d for d in days if d.day == int(short[1]) and d >= now.date()]
        if len(matching) != 1:
            return False
        question = (
            question[: short.start()]
            + matching[0].isoformat()
            + question[short.end() :]
        )
    return query_schedule(question, lessons, now, tool="get_schedule").lessons == [
        lesson
    ]


def generic_lesson_reference(text: str, lessons: list[dict]) -> bool:
    """Разрешает ссылку на выбранную пару только без новых условий поиска."""
    q = _normalize(text)
    if not re.search(
        r"\b(?:до|после|перед) (?:(?:начала|окончания|конца) )?"
        r"(?:(?:этой|этого|этим) )?(?:пары|парой|занятия|занятием)[.!?, ]*$",
        q,
    ):
        return False
    try:
        return (
            not _ORDINAL.search(q)
            and _dates(q, date.min)[0] is None
            and _subject(q, False, lessons) is None
        )
    except ValueError:
        return False


_ONLINE = re.compile(r"\b(?:онлайн\w*|дистанционн\w*|удаленн\w*|online)\b")
_ONSITE = re.compile(
    r"\b(?:очно|очн(?:ая|ые|ый|ое|ую|ых|ом|ой)|офф?лайн\w*|в кампусе|offline)\b"
)
_COUNT = re.compile(
    r"\b(?:(?<!во )сколько\b(?! (?:времени|минут|час|дней))|количеств\w*|посчитай|подсчитай|всего)\b"
)
_KINDS = (EXAM, CONTROL, CREDIT, r"\bлекци", r"\bсеминар", r"\bконсультаци")


def _between_events(question: str, selected: list[tuple]) -> str | None:
    """Считает время от конца одного занятия до следующего указанного в тот же день."""
    pair = re.search(r"\b(?:между|с|от|после) (.+?) (?:и|до|перед) (.+)", question)
    if not pair:
        return None
    left, right = (
        next((kind for kind in _KINDS if re.search(kind, fragment)), None)
        for fragment in pair.groups()
    )
    if not left or not right:
        return None
    lessons = [row[2] for row in selected]
    source = _subject(pair[1], False, lessons)
    target = _subject(pair[2], False, lessons)
    lines = []
    previous = None
    for i, (start, end, lesson) in enumerate(selected):
        kind = _normalize(lesson["kind"])
        if (
            previous is not None
            and re.search(right, kind)
            and (target is None or lesson["title"] in target)
        ):
            until = selected[previous][1]
            if start.date() == until.date():
                minutes = int((start - until).total_seconds() // 60)
                if minutes < 0:
                    lines.append(f"{_day_text(start)}, занятия пересекаются.")
                else:
                    line = f"{_day_text(start)}, {until:%H:%M}–{start:%H:%M} ({minutes} мин)"
                    if minutes and any(s < start and e > until for s, e, _ in selected):
                        line += " В этом промежутке есть другие занятия."
                    lines.append(line)
            previous = None
        if re.search(left, kind) and (source is None or lesson["title"] in source):
            previous = i
    if not lines:
        return "Не нашёл в расписании такую последовательность занятий за один день."
    return "От окончания одного занятия до начала другого\n" + "\n".join(lines[:6])


def _modality(lesson: dict) -> str:
    """Опирается на место занятия. Ссылка сама по себе не отменяет аудиторию."""
    room = _normalize(lesson.get("room", ""))
    if _ONLINE.search(room):
        return "онлайн"
    if room and not re.search(r"\b(?:уточняется|не указан\w*)\b", room):
        return "очно"
    return "онлайн" if lesson.get("url") else "формат не указан"


def summarize_lessons(text: str, lessons: list[dict]) -> str | None:
    """Считает весь результат до ограничения числа карточек."""
    q = _normalize(text)
    mixed = (_ONLINE.search(q) and _ONSITE.search(q)) or re.search(
        r"\bсмешанн\w* (?:формат|дн|ден)", q
    )
    if not (_COUNT.search(q) or mixed):
        return None
    modes = [_modality(lesson) for lesson in lessons]
    parts = [f"Всего занятий — {len(lessons)}"]
    for mode in ("очно", "онлайн", "формат не указан"):
        if mode in modes or (mode != "формат не указан" and (mixed or mode in q)):
            parts.append(f"{mode} — {modes.count(mode)}")
    summary = ", ".join(parts) + "."
    if mixed:
        days = {}
        for lesson, mode in zip(lessons, modes):
            day = datetime.fromisoformat(lesson["start"]).astimezone(MOSCOW).date()
            days.setdefault(day, set()).add(mode)
        dates = [_day_text(d) for d in sorted(days) if {"очно", "онлайн"} <= days[d]]
        summary += "\n" + (
            "Оба формата в один день — " + " / ".join(dates) + "."
            if dates
            else "Дней, где указаны оба формата, не нашёл."
        )
    return summary


_NEXT = "первого второго третьего четвертого пятого шестого седьмого восьмого девятого десятого одиннадцатого двенадцатого".split()
_HALF_HOUR = re.compile(
    rf"\b(?:половин[аеуы] |пол[ -]?)({'|'.join(_NEXT)})\b(?: ({_DAY_PART}))?"
)


def _arrival_minutes(question: str, lessons: list[dict]) -> int | None:
    """Разговорный час без части суток соотносим с единственным выбранным занятием."""
    if match := _HALF_HOUR.search(question):
        hour = _NEXT.index(match[1]) or 12
        if match[2]:
            return _minutes(str(hour), match[2]) + 30
        if len(lessons) != 1:
            return None
        start = datetime.fromisoformat(lessons[0]["start"]).astimezone(MOSCOW)
        times = [hour % 12 * 60 + 30, (hour % 12 + 12) * 60 + 30]
        return min(times, key=lambda value: abs(value - start.hour * 60 - start.minute))
    if point := _POINT.search(question):
        return _minutes(point[1] or point[2], point[3])
    return None


def _arrival_text(start: datetime, end: datetime, minute: int) -> str:
    """Сравнивает прибытие с расписанием без предположений о времени на дорогу."""
    arrival = datetime.combine(start.date(), time.min, MOSCOW) + timedelta(
        minutes=minute
    )
    delta = int((arrival - start).total_seconds() // 60)
    if arrival >= end:
        return f"К {arrival:%H:%M} занятие уже закончится."
    if delta > 0:
        return f"В {arrival:%H:%M} опоздание составит {delta} мин."
    if delta == 0:
        return f"В {arrival:%H:%M} будешь ровно к началу."
    return f"В {arrival:%H:%M} до начала останется {-delta} мин."


def query_schedule(
    text: str,
    lessons: list[dict],
    now: datetime,
    *,
    tool: str | None = None,
    requested_fields: str = "",
    referenced: bool = False,
) -> ScheduleResult:
    """Выбирает занятия по состоянию на момент сообщения, не подменяя пропущенное событие."""
    q = _normalize(text)
    # После выбора конкретной записи её номер относится к исходному списку.
    if referenced and len(lessons) == 1:
        q = _ORDINAL.sub(" ", q)
    fields = _normalize(requested_fields)
    if (
        re.search(r"\b(?:напомн|дедлайн|задач|запиши|добавь)", q)
        and re.search(r"\bза ", q)
        and not any(
            re.search(p, q) for p in (EXAM, CREDIT, CONTROL, LESSON, SESSION, GAP, LINK)
        )
    ):
        return ScheduleResult("Уточни, к какому занятию привязать напоминание.", [])
    # Дата может стоять до «за 15 минут до пары». Предмет и время задачи
    # не должны участвовать в поиске, а дата относится ко всей команде.
    full_request = q
    relative = re.search(r"\b(?:до|перед|после)\s+(?!\d)", q)
    if relative and re.search(
        r"\b(?:за |дедлайн|напомн|добавь|запиши|запланируй|создай|поставь)", q
    ):
        q = re.sub(r"\b(?:в |к )?\d{1,2}:\d{2}\b", "", q[relative.end() :])
    now = now.astimezone(MOSCOW)
    gaps = tool == "get_breaks" if tool else bool(re.search(GAP, q))
    link = bool(re.search(LINK, q))
    arrival = None
    try:
        first_day, last_day = _dates(full_request, now.date())
        period = _period(q)
        # Уточнение может содержать только время прибытия. Это не время
        # начала пары и не основание выбрать соседнюю запись вместо неё.
        if not gaps and _ARRIVAL.search(fields or q):
            arrival = _arrival_minutes(fields or q, lessons)
            if arrival is not None:
                period = None
        if gaps and fields:
            if _INTERVAL.search(fields) or (not period and _POINT.search(fields)):
                period = _period(fields)
            if not first_day:
                first_day, last_day = _dates(fields, now.date())
        if period or arrival is not None:
            relative = None
    except ValueError:
        return ScheduleResult(
            "Проверь дату и время занятия.",
            [],
            "get_breaks" if gaps else "get_schedule",
        )
    # Сессия подразумевает экзамены, если студент не указал другой вид занятия.
    session = bool(re.search(SESSION, q))
    if session:
        q = re.sub(rf"\bэкзаменационн\w* (?={SESSION})", "", q)
    kinds = [p for p in _KINDS if re.search(p, q)]
    if not kinds and session:
        kinds = [EXAM]
    upcoming = bool(re.search(r"\b(?:ближайш|следующ\w*\b(?! недел))", q))
    selected = []
    subjects = _subject(q, link, lessons) if not gaps else None
    current = bool(re.search(r"\b(?:сейчас|текущ\w* пар)", q))
    formats = fields if referenced and fields else q
    online = bool(_ONLINE.search(formats) or (referenced and "из дома" in formats))
    onsite = bool(_ONSITE.search(formats))
    include_all = bool(
        re.search(
            r"\b(?:всего|все|сколько .+ и (?:сколько|какие))\b.+\b(?:из них|в том числе)\b",
            formats,
        )
    )
    mode = None
    if online != onsite and not (referenced and len(lessons) == 1) and not include_all:
        mode = "онлайн" if online else "очно"
    for lesson in lessons:
        start = datetime.fromisoformat(lesson["start"]).astimezone(MOSCOW)
        end = datetime.fromisoformat(lesson["end"]).astimezone(MOSCOW)
        if first_day and not first_day <= start.date() <= last_day:
            continue
        if gaps:
            # При поиске окон учитываем все занятия дня, даже за пределами запроса.
            selected.append((start, end, lesson))
            continue
        if current and not start <= now < end:
            continue
        if upcoming and start < now:
            continue
        if (link or not first_day) and end <= now:
            continue
        if period:
            if period[0] == period[1] and re.search(
                r"\b(?:начина|начнет|начало|старт)", q
            ):
                if start.hour * 60 + start.minute != period[0]:
                    continue
            elif period[0] == period[1] and re.search(
                r"\b(?:заканч|законч|окончание|конец)", q
            ):
                if end.hour * 60 + end.minute != period[0]:
                    continue
            elif not _overlaps(start, end, period):
                continue
        if mode and mode != _modality(lesson):
            continue
        if kinds and not any(re.search(p, _normalize(lesson["kind"])) for p in kinds):
            continue
        if subjects is not None and lesson["title"] not in subjects:
            continue
        selected.append((start, end, lesson))
    selected.sort(key=lambda row: row[0])
    if gaps:
        return _gaps(selected, now, period, fields or q)
    if not selected:
        when = (
            f" на {_day_text(first_day)}" if first_day and first_day == last_day else ""
        )
        summary = summarize_lessons(fields or q, [])
        return ScheduleResult(
            summary or f"Не нашёл подходящего занятия{when} в расписании.", []
        )
    last = bool(re.search(r"\bпоследн", q))
    position = None
    if match := _ORDINAL.search(q):
        position = (
            _ORDINALS.index(match[1]) + 1
            if match[1]
            else int(match[2] or match[3] or match[4])
        )
    first = upcoming or position == 1
    if session and kinds == [EXAM]:
        first = first or bool(re.search(SESSION_START, q))
        last = last or bool(re.search(SESSION_END, q))
        if first and last and not upcoming:
            edges = {selected[0][0], selected[-1][0]}
            selected = [row for row in selected if row[0] in edges]
            first = last = False
            position = None
    if relative and len(selected) > 1 and not (first or last or position):
        return ScheduleResult(
            "Нашёл несколько подходящих занятий. Уточни предмет, дату или какое по счёту занятие выбрать.",
            [],
        )
    if position is not None and not 1 <= position <= len(selected):
        return ScheduleResult(
            "В расписании нет подходящего занятия с таким номером.", []
        )
    single_link = (
        link
        and not (
            referenced
            and len(lessons) > 1
            and re.search(r"\b(?:из них|среди них|из этих)\b", fields or q)
        )
        and not re.search(
            r"\b(?:ссылки|ссылок|линки|линков|все|какие|кажд\w*|сколько)\b", fields or q
        )
    )
    if single_link and not (first or last or position):
        selected = [
            row
            for row in selected
            if row[2].get("url") or "онлайн" in _normalize(row[2].get("room", ""))
        ] or selected
    single = (
        relative
        or first
        or last
        or position
        or single_link
        or current
        or len(selected) == 1
        or (
            len(kinds) <= 1
            and not _COUNT.search(fields or q)
            and not (online and onsite)
            and re.search(
                r"\b(?:экзамен|зачет|лекция|семинар|консультация|контрольная|пара)\b", q
            )
        )
    )
    if single:
        start, end, lesson = selected[-1 if last else (position or 1) - 1]
        if sum(item[0] == start for item in selected) > 1:
            return ScheduleResult("В это время несколько занятий. Уточни предмет.", [])
        selected = [(start, end, lesson)]
    lines = []
    for start, end, lesson in selected[:8]:
        label = lesson["kind"]
        if re.search(EXAM, _normalize(label)):
            if last:
                label = "Последний экзамен"
            elif position == 2:
                label = "Второй экзамен"
            elif first:
                label = "Ближайший экзамен" if upcoming else "Первый экзамен"
        text = f"{label} · {_day_text(start)}\n{start:%H:%M}–{end:%H:%M} · {lesson['title']}"
        if lesson.get("room"):
            text += "\n" + lesson["room"]
        if arrival is not None:
            text += "\n" + _arrival_text(start, end, arrival)
        if lesson.get("teacher"):
            text += "\n" + lesson["teacher"]
        elif re.search(_TEACHER, q) or re.search(_TEACHER, fields):
            text += "\nПреподаватель в расписании не указан."
        if link or re.search(LINK, fields):
            text += (
                "\nОткрой ссылку на занятие."
                if lesson.get("url")
                else "\nСсылка к занятию не прикреплена."
            )
        lines.append(text)
    summary = summarize_lessons(fields or q, [row[2] for row in selected])
    header = "" if single else "Расписание\n"
    if summary:
        header = summary + "\n"
    return ScheduleResult(header + "\n\n".join(lines), [row[2] for row in selected[:8]])
