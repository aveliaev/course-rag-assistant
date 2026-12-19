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
GAP = r"\b(?:перерыв\w*|окн[оа]|свободн\w* врем\w*|между парами)\b"
LINK = r"\b(?:ссылк\w*|линк\w*|зум\w*|zoom|телемост\w*|подключиться|трансляци\w*)\b"
LESSON = r"\b(?:пар(?:а|ы|у|е|ой|ами|ах)?|заняти\w*|лекци\w*|семинар\w*|аудитори\w*)\b"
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


def _dates(q: str, today: date) -> tuple[date | None, date | None]:
    """Разбирает день или неделю в Москве. Интервал включает обе даты."""
    monday = today - timedelta(days=today.weekday())
    week = re.search(r"\b(следующ|эт|текущ)\w* недел", q)
    if week and week[1] == "следующ":
        monday += timedelta(weeks=1)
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


def _gaps(selected: list[tuple], now: datetime) -> ScheduleResult:
    """Ищет промежутки между объединёнными интервалами, не учитывая ночь."""
    until = None
    windows = []
    for start, end, _ in selected:
        if until and start.date() == until.date() and start > max(until, now):
            length = int((start - until).total_seconds() // 60)
            if length:
                windows.append(
                    f"{_day_text(start)}, {until:%H:%M}–{start:%H:%M} ({length} мин)"
                )
        until = max(until or end, end)
    text = (
        "Перерывы между занятиями\n" + "\n".join(windows[:6])
        if windows
        else "В расписании не вижу предстоящих перерывов между занятиями."
    )
    return ScheduleResult(text, [], "get_breaks")


def _subject(q: str, link: bool) -> list[str]:
    """Извлекает ограничения по предмету из «экзамен по …» или «ссылку на …»."""
    if match := re.search(r"\bпо\s+(?!расписани|времени|дат[ае]|календарю)", q):
        q = q[match.end() :]
    elif link and (match := re.search(LINK, q)):
        q = q[match.end() :]
    else:
        return []
    q = re.split(
        rf"\b(?:завтра|сегодня|послезавтра|на следующ|на эт|{'|'.join(DAYS)}|за |сейчас|\d{{1,2}}(?:[:./]| (?:{'|'.join(MONTHS)})))",
        q,
    )[0]
    q = re.sub(LESSON + "|" + EXAM + "|" + LINK, " ", q)
    return re.findall(
        r"[а-яa-z]{3,}|\d+",
        re.sub(
            r"\b(?:следующ|перв|ближайш|последн|онлайн|курс|предмет|дисциплин)\w*",
            "",
            q,
        ),
    )


def _matches(title: str, words: list[str]) -> bool:
    """Сравнивает все слова названия, допуская падежные окончания и номер курса."""
    tokens = re.findall(r"[а-яa-z]+|\d+", _normalize(title))
    return all(
        any(
            t == w or (len(w) >= 5 and t.startswith(w[: max(5, len(w) - 2)]))
            for t in tokens
        )
        for w in words
    )


def query_schedule(
    text: str, lessons: list[dict], now: datetime, *, tool: str | None = None
) -> ScheduleResult:
    """Выбирает занятия по состоянию на момент сообщения, не подменяя пропущенное событие."""
    q = _normalize(text)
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
    try:
        first_day, last_day = _dates(full_request, now.date())
    except ValueError:
        return ScheduleResult(
            "Проверь дату занятия.", [], "get_breaks" if gaps else "get_schedule"
        )
    # Сессия подразумевает экзамены, если студент не указал другой вид занятия.
    session = bool(re.search(SESSION, q))
    if session:
        q = re.sub(rf"\bэкзаменационн\w* (?={SESSION})", "", q)
    kinds = (EXAM, CONTROL, CREDIT, "лекци", "семинар", "консультаци")
    kind = next((p for p in kinds if re.search(p, q)), EXAM if session else None)
    upcoming = bool(re.search(r"\b(?:ближайш|следующ\w*\b(?! недел))", q))
    selected = []
    subject = _subject(q, link)
    current = bool(re.search(r"\b(?:сейчас|текущ\w* пар)", q))
    hour = re.search(r"\b(\d{1,2}):(\d{2})\b", q)
    for lesson in lessons:
        start = datetime.fromisoformat(lesson["start"]).astimezone(MOSCOW)
        end = datetime.fromisoformat(lesson["end"]).astimezone(MOSCOW)
        if first_day and not first_day <= start.date() <= last_day:
            continue
        if current and not start <= now < end:
            continue
        if upcoming and start < now:
            continue
        if not gaps and (link or not first_day) and end <= now:
            continue
        if hour and (start.hour, start.minute) != (int(hour[1]), int(hour[2])):
            continue
        if kind and not re.search(kind, _normalize(lesson["kind"])):
            continue
        if subject and not _matches(lesson["title"], subject):
            continue
        selected.append((start, end, lesson))
    selected.sort(key=lambda row: row[0])
    if gaps:
        return _gaps(selected, now)
    if not selected:
        return ScheduleResult("Не нашёл подходящего занятия в расписании.", [])
    last = bool(re.search(r"\bпоследн", q))
    second = bool(re.search(r"\bвтор(?:ого|ой|ая|ую|ое|ому)\b", q))
    first = upcoming or bool(re.search(r"\bперв", q))
    if session and kind == EXAM:
        first = first or bool(re.search(SESSION_START, q))
        last = last or bool(re.search(SESSION_END, q))
        if first and last and not upcoming:
            edges = {selected[0][0], selected[-1][0]}
            selected = [row for row in selected if row[0] in edges]
            first = last = False
    if relative and len(selected) > 1 and not (first or last or second):
        return ScheduleResult(
            "Нашёл несколько подходящих занятий. Уточни предмет, дату или какое по счёту занятие выбрать.",
            [],
        )
    if second and len(selected) < 2:
        return ScheduleResult("В расписании только одно подходящее занятие.", [])
    if link and not (first or last or second):
        selected = [
            row
            for row in selected
            if row[2].get("url") or "онлайн" in _normalize(row[2].get("room", ""))
        ] or selected
    single = (
        relative
        or first
        or last
        or second
        or link
        or current
        or re.search(r"\b(?:экзамен|зачет|лекция|семинар|контрольная|пара)\b", q)
    )
    if single:
        start, end, lesson = selected[-1 if last else 1 if second else 0]
        if sum(item[0] == start for item in selected) > 1:
            return ScheduleResult("В это время несколько занятий. Уточни предмет.", [])
        label = lesson["kind"]
        if re.search(EXAM, _normalize(label)):
            if last:
                label = "Последний экзамен"
            elif second:
                label = "Второй экзамен"
            elif first:
                label = "Ближайший экзамен" if upcoming else "Первый экзамен"
        text = f"{label} · {_day_text(start)}\n{start:%H:%M}–{end:%H:%M} · {lesson['title']}"
        if lesson.get("room"):
            text += "\n" + lesson["room"]
        if lesson.get("teacher"):
            text += "\n" + lesson["teacher"]
        if link:
            text += (
                "\nОткрой ссылку на занятие."
                if lesson.get("url")
                else "\nСсылка к занятию не прикреплена."
            )
        return ScheduleResult(text, [lesson])
    lines = [
        f"{_day_text(start)}, {start:%H:%M}–{end:%H:%M} · {row['title']}"
        for start, end, row in selected[:8]
    ]
    return ScheduleResult(
        "Расписание\n" + "\n".join(lines), [row[2] for row in selected[:8]]
    )
