"""Личные задачи Ворона. Срок вычисляется по тексту и выбранному занятию, запись — отдельно."""

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg

from fkn_assistant.applications.forms import MONTHS

MSK = ZoneInfo("Europe/Moscow")
TITLE_LIMIT = 160
_TASK = (
    r"(?:в\s+(?:дедлайны|задачи|напоминания|список\s+(?:задач|дел|дедлайнов))"
    r"|дедла[ий]н|задач[ау]|напоминание)"
)
_PREFIX = r"^\s*(?:(?:и|а|затем|ещё|еще|ворон|пожалуйста|тогда|хорошо|ладно|давай|окей|ок|плиз|пж)[,\s]+)*"
_COMMAND = re.compile(
    _PREFIX
    + r"(?:(?:добавь|запиши|запланируй|создай|поставь|установи|сделай|напомни|закинь|кинь|внеси|впиши|занеси)(?:те)?\b"
    + rf"(?:\s+мне\b)?(?:\s+{_TASK}\b)?|{_TASK}\s*:)\s*(?:мне\b)?",
    re.I,
)
_TASKS = r"(?:дедла[ий]н\w*|задач\w*|напоминани\w*)"
_QUESTION = re.compile(
    r"\b(?:как|где|когда|можно|сколько|како\w*|каки\w*|ли|почему|зачем|кто|что|правил\w*)\b",
    re.I,
)
_DAYS = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
_WEEK = ("понедельник", "вторник", "сред", "четверг", "пятниц", "суббот", "воскресень")
_DATE = re.compile(
    r"\b(?:(?:на|до|к|в|во)\s+)?(?:"
    rf"(?P<relative>{'|'.join(_DAYS)})"
    r"|(?P<weekday>понедельник[ау]?|вторник[ау]?|сред[ауые]|четверг[ау]?|"
    r"пятниц[ауые]|суббот[ауые]|воскресень[еяю])"
    r"|(?P<iso>\d{4}-\d{2}-\d{2})"
    r"|(?P<day>\d{1,2})(?:[./](?P<month>\d{1,2})"
    rf"|\s+(?P<name>{'|'.join(MONTHS)}))"
    r"(?:(?:[./]|\s+)(?P<year>\d{4}|\d{2})(?!:))?)\b",
    re.I,
)
# Учитываем время до разбора необязательного двузначного года.
_SPACED_CLOCK = re.compile(
    rf"(?P<anchor>{_DATE.pattern},?|\b(?:в|до|к|на|или))\s+"
    r"(?P<hh>\d{1,2})\s+(?P<mm>\d{2})\b(?![./:-]\d)",
    re.I,
)
_NUMBERS = {
    "один": 1,
    "одну": 1,
    "одно": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "одиннадцать": 11,
    "двенадцать": 12,
    "тринадцать": 13,
    "четырнадцать": 14,
    "пятнадцать": 15,
    "шестнадцать": 16,
    "семнадцать": 17,
    "восемнадцать": 18,
    "девятнадцать": 19,
    "двадцать": 20,
    "тридцать": 30,
    "сорок": 40,
    "пятьдесят": 50,
    "шестьдесят": 60,
    "семьдесят": 70,
    "восемьдесят": 80,
    "девяносто": 90,
}
_ONES = "|".join(word for word, n in _NUMBERS.items() if n < 10)
_TENS = "|".join(word for word, n in _NUMBERS.items() if n >= 20)
_NUMBER = rf"(?:\d+|(?:{_TENS})\s+(?:{_ONES})|{'|'.join(_NUMBERS)})"
_ORDINALS = (
    "первого второго третьего четвертого пятого шестого седьмого восьмого "
    "девятого десятого одиннадцатого двенадцатого"
).split()
_NEXT_HOUR = "|".join(_ORDINALS).replace("четвертого", "четв[её]ртого")
_TIME = re.compile(
    r"\b(?:(?:(?:в|до|к|на)\s+)?(?:"
    r"(?P<symbol>полдень|полудню|полудня|полночь|полуночи)|"
    rf"(?:половин[аеуы]\s+|пол[- ]?)(?P<half>{_NEXT_HOUR})|"
    r"(?P<hour>\d{1,2}):(?P<minute>\d+))"
    rf"|(?:в|до|к|на)(?:\s+|(?=\d))(?P<whole>{_NUMBER}|час)(?:\s*час(?:а|ов)?)?"
    rf"|(?P<bare>{_NUMBER})(?=\s+(?:утра|дня|вечера|ночи)))"
    r"\b(?![./:-]\d)(?:\s+(?P<period>утра|дня|вечера|ночи)\b)?",
    re.I,
)
_UNPARSED_TIME = re.compile(
    r"\b(?:полдня|полдень|полудн\w*|полноч\w*|полуноч\w*|вечером|вечера|утром|дн[её]м|ночью|"
    r"обеду|обеда|час(?:а|ов)?|минут\w*|пол(?:овин\w*|часа|второго|третьего|четвертого|"
    r"пятого|шестого|седьмого|восьмого|девятого|десятого|одиннадцатого|двенадцатого))\b"
    r"|\d\s*:|:\s*\d|(?:^|\s)(?:в|к|до)\s*\d",
    re.I,
)
_UNIT = {
    "мин": 1,
    "минута": 1,
    "минуту": 1,
    "минуты": 1,
    "минут": 1,
    "четверть часа": 15,
    "полчаса": 30,
    "час": 60,
    "часа": 60,
    "часов": 60,
    "день": 1440,
    "дня": 1440,
    "дней": 1440,
    "сутки": 1440,
    "суток": 1440,
    "неделю": 10080,
    "недели": 10080,
    "недель": 10080,
}
_OFFSET = re.compile(
    rf"\b(?P<direction>за|через|спустя)\s+(?:(?P<count>полтор[аы]|\d+[,.]5|{_NUMBER}(?:\s+с\s+половиной)?)\s+)?"
    rf"(?P<unit>{'|'.join(_UNIT)})\b",
    re.I,
)
_EVENT = re.compile(
    r"\b(?P<relation>до|перед|после)\s+"
    r"(?:(?P<point>начала|конца|окончания)\s+)?"
    r"(?P<target>"
    r"(?:(?:сам\w*|мо\w*|перв\w*|втор\w*|следующ\w*|"
    r"ближайш\w*|последн\w*|сегодняшн\w*|завтрашн\w*)\s+)*"
    r"(?:экзамен\w*|зач[её]т\w*|пар[аыеуой]*|заняти\w*|лекци\w*|семинар\w*|"
    r"контрольн\w*|сесси\w*|дедлайна|срока|него|не[её]|них|этого|этим|нему|ней|ним)|(?:начала|конца|окончания)(?=\s*(?:$|[,.!]|напомни|поставь)))\b",
    re.I,
)
_SAME_DAY = re.compile(r"\b(?:в|на)\s+(?:тот|этот)(?:\s+же)?\s+день\b", re.I)
_ASK_TIME = re.compile(
    r"[,.\s]+(?:(?:но|только|сначала|сперва|пожалуйста)[,\s]+)*"
    r"(?:уточни|спроси)(?:те)?(?:\s+(?:у\s+)?меня)?[,\s]+"
    r"(?:во\s+сколько|(?:точное\s+)?время|на\s+какое\s+время)[.!?\s]*$",
    re.I,
)
_CORRECTION = re.compile(
    r"[,\s—-]+(?:ой[,\s]+)?(?:а\s+)?(?:лучше|точнее|вернее|поправка|исправь на)[,\s:]+",
    re.I,
)
_TRIM = ' \t\n.,:;—–-!«»"'


@dataclass(frozen=True)
class DeadlineSpec:
    """Результат разбора. Сохранять можно только запись с полным будущим сроком."""

    title: str
    due: datetime | None
    error: str | None = None
    reason: str | None = None


@dataclass(frozen=True)
class DeadlineFields:
    """Фрагменты одной команды, которые модель выделила для календарного срока."""

    title: str
    date_text: str
    time_text: str = ""


def _normalize_clock(text: str) -> str:
    """Восстанавливает двоеточие после даты или предлога, сохраняя числа в названии."""
    return _SPACED_CLOCK.sub(r"\g<anchor> \g<hh>:\g<mm>", text)


def is_deadline_list(text: str) -> bool:
    """Распознаёт чтение личного списка, в том числе вопрос без глагола."""
    q = text.lower()
    return bool(
        re.search(rf"\b{_TASKS}\b", q)
        and re.search(
            r"\b(?:мои|моих|покажи(?:те)?|каки\w*|список|ближайш\w*|перечисли|у меня|выведи|напомни(?:те)? о)\b",
            q,
        )
        and not re.search(r"\b(?:не|правил\w*|продл\w*|перен\w*|пропущ\w*)\b", q)
    ) or bool(re.fullmatch(r"\s*(?:дедлайны|задачи|напоминания)[?!. ]*", q))


def _temporal_prefix(text: str) -> tuple[str, str]:
    """Отделяет начальный срок, сохраняя исходные дату, время и связь с занятием."""
    rest = text
    while True:
        match = (
            _DATE.match(rest)
            or _SAME_DAY.match(rest)
            or _OFFSET.match(rest)
            or _EVENT.match(rest)
            or _TIME.match(rest)
        )
        if not match:
            return text[: len(text) - len(rest)].strip(" ,"), rest
        rest = rest[match.end() :].lstrip(" ,")


def is_temporal_phrase(text: str) -> bool:
    """Проверяет, что перед запятой есть только срок будущей команды."""
    timing, rest = _temporal_prefix(
        re.sub(_PREFIX, "", _normalize_clock(text), flags=re.I)
    )
    return bool(timing and not rest)


def reminder_request(message: str) -> str | None:
    """Объединяет описание дела с явной просьбой сначала уточнить время."""
    text = " ".join(message.split())
    ask = _ASK_TIME.search(text)
    if not ask or re.search(
        r"\b(?:не|нет|если|отмен\w*|передумал[аи]?|цитата|пример|скажи|переведи)\b",
        text,
        re.I,
    ):
        return None
    body = text[: ask.start()].strip()
    request = re.fullmatch(
        r"(.+?)[.,!]\s*(?:хочу|нужно|поставь|создай|добавь)(?:\s+мне)?\s+напоминание",
        body,
        re.I,
    )
    if request:
        body = re.sub(
            r"\b(?:мне\s+)?(?:надо|нужно|необходимо|предстоит)\s+",
            "",
            request[1],
            count=1,
            flags=re.I,
        )
        body = "Напомни " + body
    if not is_deadline_write(body):
        return None
    return body + ask[0]


def _corrected_time(text: str) -> str:
    """Принимает только явную замену одного времени или одной даты другим."""
    for pattern in (_DATE, _TIME, _OFFSET):
        found = list(pattern.finditer(text))
        if len(found) == 2:
            first, last = found
            if _CORRECTION.fullmatch(text[first.end() : last.start()]):
                text = text[: first.start()] + text[last.start() :]
    return text


def _command_text(text: str) -> str:
    """Сводит «завтра поставь ...» и «поставь завтра напоминание ...» к одному порядку."""
    before, request = _temporal_prefix(re.sub(_PREFIX, "", text, flags=re.I))
    command = _COMMAND.match(request)
    if not command:
        return text
    middle, body = _temporal_prefix(request[command.end() :])
    verb = command[0].strip()
    if middle and not re.search(rf"\b{_TASK}\b", verb, re.I):
        if marker := re.match(rf"{_TASK}\b", body, re.I):
            verb += " " + marker[0]
            body = body[marker.end() :].lstrip()
    body = re.sub(
        r"(?:[,\s]+)(?:пожалуйста|спасибо|плиз|пж)[!. ]*$", "", body, flags=re.I
    )
    return " ".join(part for part in (verb, body, before, middle) if part)


def is_deadline_write(text: str) -> bool:
    """Требует явную команду. Упоминание сроков, отрицание и вопрос не разрешают запись."""
    text = _command_text(_normalize_clock(text))
    command = _COMMAND.match(text)
    if not command or "?" in text or _QUESTION.search(text):
        return False
    if re.search(
        r"\b(?:не|нет|отмена|отмени|отменить|передумал[аи]?|отбой|стоп|если|в случае|при условии)\b",
        text,
        re.I,
    ):
        return False
    if re.search(rf"\b{_TASK}\b", command[0], re.I):
        return True
    if re.search(r"\bнапомни(?:те)?\b", command[0], re.I):
        return not re.search(
            r"\b(?:расписани\w*|дедлайны|задачи|во сколько|время пары|о дедлайнах)\b",
            text,
            re.I,
        )
    return bool(
        re.match(
            r"\s*(?:сдать|отправить|загрузить|подготовить\w*|написать|закончить|оплатить)\b",
            text[command.end() :],
            re.I,
        )
    )


def needs_lesson(text: str) -> bool:
    """Определяет, нужен ли результат запроса к расписанию для вычисления срока."""
    offset = _OFFSET.search(text)
    event = _EVENT.search(text)
    if event:
        return event["target"].lower() not in ("дедлайна", "срока")
    return bool(offset and offset["direction"].lower() == "за")


def refers_to_task(text: str) -> bool:
    """Смещение от последнего дела допустимо только без явной ссылки на занятие."""
    offset = _OFFSET.search(text)
    if not offset:
        return False
    event = _EVENT.search(text)
    if not event:
        return offset["direction"].lower() == "за" and not re.search(
            r"\b(?:до|после|перед)\b", text, re.I
        )
    return not event["point"] and event["target"].lower() in (
        "него",
        "неё",
        "нее",
        "этого",
        "этим",
        "ним",
        "ней",
        "дедлайна",
        "срока",
    )


def named_lesson(text: str) -> bool:
    """Отличает явно названное занятие от ссылки «до него» для проверки выбранного события."""
    event = _EVENT.search(text)
    return bool(
        event
        and not re.search(
            r"\b(?:него|не[её]|них|этого|этим|нему|ней|ним|начала|конца|окончания)$",
            event[0],
            re.I,
        )
    )


def lesson_clarification(text: str) -> str | None:
    """Принимает только уточнение номера занятия или предмета, без нового срока или команды."""
    answer = " ".join(text.strip(" .!").split())
    answer = re.sub(r"^(?:до|перед|после|к)\s+", "", answer, flags=re.I)
    answer = re.sub(
        r"^(?:тому|тому самому|тот|той|тому же|того),?\s+(?:котор\w+\s+)?(?=по\s)",
        "",
        answer,
        flags=re.I,
    )
    if re.fullmatch(
        r"(?:перв\w*|втор\w*|последн\w*|ближайш\w*|следующ\w*)"
        r"(?: (?:экзамен\w*|пар[аыуеой]*|заняти\w*|лекци\w*|семинар\w*|зач[её]т\w*))?",
        answer,
        re.I,
    ):
        return answer
    subject = re.fullmatch(
        r"(?:(?:экзамен\w*|заняти\w*|лекци\w*|семинар\w*|зач[её]т\w*) )?"
        r"(по [а-яёa-z][\w+-]*(?: [\w+-]+){0,10})",
        answer,
        re.I,
    )
    if (
        not subject
        or _QUESTION.search(answer)
        or _DATE.search(answer)
        or _TIME.search(answer)
    ):
        return None
    if re.search(
        r"\b(?:не|нет|отмена|если|напомни|добавь|запиши|через|за|после|до)\b",
        answer,
        re.I,
    ):
        return None
    return subject[1]


def specify_lesson(pending: str, clarification: str) -> str | None:
    """Подставляет номер или предмет в исходную просьбу без изменения величины смещения."""
    event = _EVENT.search(pending)
    selected = lesson_clarification(clarification)
    if not event or not selected:
        return None
    if selected.lower().startswith("по "):
        if not named_lesson(pending):
            return None
        selected = event["target"] + " " + selected
    elif len(selected.split()) == 1:
        if not named_lesson(pending):
            return None
        selected += " " + event["target"].split()[-1]
    return pending[: event.start("target")] + selected + pending[event.end("target") :]


def _calendar_day(match: re.Match, today: date) -> date:
    """Находит календарную дату. Для дня и месяца без года допускает переход через Новый год."""
    if match["relative"]:
        return today + timedelta(days=_DAYS[match["relative"].lower()])
    if match["weekday"]:
        target = next(
            i
            for i, root in enumerate(_WEEK)
            if match["weekday"].lower().startswith(root)
        )
        return today + timedelta(days=(target - today.weekday()) % 7)
    if match["iso"]:
        return date.fromisoformat(match["iso"])
    day = int(match["day"])
    month = (
        int(match["month"])
        if match["month"]
        else MONTHS.index(match["name"].lower()) + 1
    )
    year = match["year"]
    if not year:
        return date(today.year + ((month, day) < (today.month, today.day)), month, day)
    return date(int(year) + (2000 if len(year) == 2 else 0), month, day)


def _number(text: str) -> int:
    """Читает цифры или числительное до 99, например «двадцать пять»."""
    if text.isdecimal():
        return int(text)
    return sum(_NUMBERS[word] for word in text.lower().split())


def _clock_time(match: re.Match) -> time:
    """Проверяет часы и минуты с учётом времени суток и двенадцатичасовой записи."""
    if match["symbol"]:
        if match["period"]:
            raise ValueError("ambiguous time")
        return time(
            0 if match["symbol"].lower().startswith(("полноч", "полуноч")) else 12
        )
    if match["half"]:
        # У «полпятого» два возможных чтения, пока не названа часть суток.
        if not match["period"]:
            raise ValueError("ambiguous time")
        hour = _ORDINALS.index(match["half"].lower().replace("ё", "е")) or 12
        minute = "30"
    else:
        token = match["hour"] or match["whole"] or match["bare"]
        hour = 1 if token.lower() == "час" else _number(token)
        minute = match["minute"] or "00"
    if len(minute) != 2:
        raise ValueError("invalid minute")
    if match["period"]:
        if not 1 <= hour <= 12:
            raise ValueError("invalid 12-hour clock")
        hour %= 12
        if match["period"].lower() in ("дня", "вечера"):
            hour += 12
    return time(hour, int(minute))


def _duration(match: re.Match) -> timedelta:
    """Преобразует относительный срок в минуты с проверкой положительного значения."""
    amount = " ".join((match["count"] or "один").lower().split())
    if amount in ("полтора", "полторы"):
        count = 1.5
    elif amount.endswith((" с половиной", ".5", ",5")):
        count = _number(re.split(r"\s+с\s+|[.,]", amount)[0]) + 0.5
    else:
        count = _number(amount)
    if count <= 0:
        raise ValueError("invalid duration")
    return timedelta(minutes=count * _UNIT[match["unit"].lower()])


def _moscow(value: datetime) -> datetime:
    """Нормализует абсолютное время в часовой пояс кампуса с точностью до секунды."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timezone required")
    return value.astimezone(MSK).replace(microsecond=0)


def _take(pattern: re.Pattern, text: str) -> tuple[re.Match | None, str]:
    """Извлекает одну часть срока, не выбирая молча одну из нескольких дат или времён."""
    found = list(pattern.finditer(text))
    if len(found) > 1:
        raise ValueError("multiple dates")
    if not found:
        return None, text
    match = found[0]
    return match, text[: match.start()] + " " + text[match.end() :]


def _calendar_fields(
    body: str, fields: DeadlineFields
) -> tuple[re.Match, re.Match | None, str]:
    """Сверяет разбор модели с одной разрешённой командой, включая все числа и название."""
    body = " ".join(body.split())
    date_text = " ".join(fields.date_text.split())
    time_text = " ".join(fields.time_text.split())
    source_day, body = _take(_DATE, body)
    day = _DATE.fullmatch(date_text.casefold())
    if not source_day or not day:
        raise ValueError("missing date")
    # Не даём модели перенести явно указанный год в заголовок.
    if tuple(s.casefold() if s else s for s in source_day.groups()) != day.groups():
        raise ValueError("unverified date")
    clock, body = _take(_TIME, body)
    if time_text:
        time_text = re.sub(r"(\d{1,2})\s+(\d{2})\b", r"\1:\2", time_text)
        proposed_time = _TIME.fullmatch(time_text)
        if not proposed_time:
            raise ValueError("invalid time field")
        if not clock and proposed_time["hour"]:
            # Модель может выделить часы даже после названия без предлога.
            raw, body = _take(re.compile(r"\b(\d{1,2}) (\d{2})\b"), body)
            if raw:
                clock = _TIME.fullmatch(f"{raw[1]}:{raw[2]}")
        if not clock or _clock_time(clock) != _clock_time(proposed_time):
            raise ValueError("unverified time")
        clock = proposed_time
    title = " ".join(body.strip(_TRIM).split())
    expected = " ".join(fields.title.strip(_TRIM).split())
    if not title or title.casefold() != expected.casefold():
        raise ValueError("unverified title")
    return day, clock, title


def _relative_time(
    source: dict, event: re.Match | None, offset: re.Match | None, *, task: bool
) -> datetime:
    """Считает от срока задачи или от нужной границы занятия."""
    after = event is not None and event["relation"].lower() == "после"
    field = "end" if after else "start"
    if task:
        if source.get("completed"):
            raise ValueError("completed task")
        field = "due"
    elif event:
        point = (event["point"] or event["target"]).lower()
        if point in ("начала", "конца", "окончания"):
            field = "start" if point == "начала" else "end"
    if not offset or after == (offset["direction"].lower() == "за"):
        raise ValueError("missing or ambiguous offset")
    due = _moscow(datetime.fromisoformat(source[field]))
    delta = _duration(offset)
    return due + delta if after else due - delta


def parse_deadline(
    text: str,
    now: datetime,
    lesson: dict | None = None,
    *,
    task: dict | None = None,
    day_context: date | str | None = None,
    fields: DeadlineFields | None = None,
) -> DeadlineSpec:
    """Разбирает команду без побочных эффектов. Пропущенная дата требует уточнения."""
    invalid = DeadlineSpec(
        "", None, "Уточни один будущий срок, например «завтра в 18:00».", "invalid"
    )
    ask = _ASK_TIME.search(text)
    request = text[: ask.start()] if ask else text
    request = _corrected_time(_normalize_clock(request))
    title = _COMMAND.sub("", _command_text(request), count=1)
    try:
        now = _moscow(now)
        # Дробная запись количества может выглядеть как день и месяц.
        offset, title = _take(_OFFSET, title)
        if fields and not (offset or lesson or task or ask or _SAME_DAY.search(title)):
            day, clock, title = _calendar_fields(title, fields)
        else:
            day, title = _take(_DATE, title)
            clock, title = _take(_TIME, title)
        event, title = _take(_EVENT, title)
        same_day, title = _take(_SAME_DAY, title)
        if _UNPARSED_TIME.search(title):
            return invalid
        if offset and not event and re.search(r"\b(?:до|после|перед)\b", title, re.I):
            # Неизвестную точку отсчёта нельзя подменять ближайшим занятием.
            return invalid
        if event and lesson and title[: event.start()].strip(_TRIM):
            # Выбранное расписанием название подставляется в исходном именительном падеже.
            at = event.start()
            if re.match(r"\s+по\s+", title[at:], re.I) and not re.search(
                r"[,.!?;]", title[at:].strip(" .!")
            ):
                title = title[:at]
        title = " ".join(title.strip(_TRIM).split())
        title = title[:1].upper() + title[1:]
        due = None
        if same_day:
            if day or offset or event:
                return invalid
            if isinstance(day_context, str):
                dates = list(_DATE.finditer(_normalize_clock(day_context)))
                day_context = (
                    _calendar_day(dates[0], now.date())
                    if len(dates) == 1 and not _OFFSET.search(day_context)
                    else None
                )
            if day_context:
                due = datetime.combine(day_context, time(23, 59), MSK)
        elif task is not None and refers_to_task(text):
            # Названная вручную задача не обязательно та, которую только что показали.
            # Без явного выбора из списка нельзя использовать срок другой задачи.
            if (
                event
                and event["target"].lower() in ("дедлайна", "срока")
                and re.search(
                    r"\b(?:дедлайна|срока)\s+(?!напомни|поставь|создай|добавь)\w",
                    text,
                    re.I,
                )
            ):
                return DeadlineSpec(
                    title, None, "Уточни, какой дедлайн имеешь в виду.", "task"
                )
            if lesson or day:
                return invalid
            due = _relative_time(task, event, offset, task=True)
            if not title:
                title = task["title"]
            elif re.search(r"\b(?:его|е[её]|их|это)\b", title, re.I):
                title += " — " + task["title"]
        elif event or (offset and offset["direction"].lower() == "за"):
            if event and event["target"].lower() in ("дедлайна", "срока"):
                return DeadlineSpec(
                    "", None, "Уточни, какой дедлайн имеешь в виду.", "task"
                )
            if not lesson:
                return DeadlineSpec(
                    title, None, "Уточни, о каком занятии речь.", "lesson"
                )
            due = _relative_time(lesson, event, offset, task=False)
            subject = lesson["title"]
            if not title or title.lower().startswith("по "):
                title = lesson["kind"]
            if subject.casefold() not in title.casefold():
                title += " — " + subject
        elif offset:
            if day:
                return invalid
            due = now + _duration(offset)
        elif day:
            due = datetime.combine(_calendar_day(day, now.date()), time(23, 59), MSK)
        if clock:
            at = _clock_time(clock)
            if due is not None:
                if offset and _duration(offset) < timedelta(days=1):
                    return invalid
                due = datetime.combine(due.date(), at, MSK)
        if not title:
            return DeadlineSpec("", None, "Как назвать задачу?", "title")
        if len(title) > TITLE_LIMIT or "\x00" in title:
            return DeadlineSpec(
                "", None, "Сократи название задачи до 160 символов.", "invalid"
            )
        if due is None:
            question = (
                "На какую дату и время поставить напоминание?"
                if not clock
                else "На какую дату поставить дедлайн?"
            )
            return DeadlineSpec(title, None, question, "date")
        if due <= now:
            return invalid
        if ask:
            if not day or clock:
                return invalid
            return DeadlineSpec(
                title,
                None,
                f"Во сколько напомнить {due:%d.%m.%Y} по Москве?",
                "time",
            )
        return DeadlineSpec(title, due)
    except (ValueError, KeyError, OverflowError):
        return invalid


def complete_deadline(pending: str, message: str, now: datetime) -> str | None:
    """Разрешает дополнить единственное запрошенное поле без смены названия или срока."""
    original = parse_deadline(pending, now)
    fragment = re.sub(_PREFIX, "", message.strip(" .!"), flags=re.I)
    if not fragment or _QUESTION.search(fragment) or "?" in fragment:
        return None
    if re.search(r"\b(?:не|нет|отмен\w*|если|стоп|передумал[аи]?)\b", fragment, re.I):
        return None
    if original.reason == "time":
        fragment = _normalize_clock(fragment)
        fragment = re.sub(r"^(\d{1,2})\s+(\d{2})$", r"\1:\2", fragment)
        if not _TIME.fullmatch(fragment):
            return None
        pending = _ASK_TIME.sub("", pending)
    elif original.reason == "date":
        if not is_temporal_phrase(fragment):
            return None
        pending = _SAME_DAY.sub("", pending)
    elif original.reason == "title":
        if not re.fullmatch(
            r'(?:«[^»]+»|"[^"]+"|(?:сдать|написать|закончить|отправить|загрузить|подготовить\w*|оплатить) .+)',
            fragment,
            re.I,
        ):
            return None
    else:
        return None
    combined = f"{pending.strip(' .!')} {fragment}"
    filled = parse_deadline(combined, now)
    expected = fragment.strip('«»"') if original.reason == "title" else original.title
    if not filled.error and filled.title.casefold() == expected.casefold():
        return combined
    return None


def _task(row: tuple) -> dict:
    """Выдаёт приложению только публичные поля задачи и дату в Москве."""
    key, title, due, completed = row
    return dict(
        id=str(key), title=title, due=_moscow(due).isoformat(), completed=completed
    )


class DeadlineStore:
    """Личные дедлайны с общей для чата и экрана задач транзакционной базой."""

    def __init__(self, db: psycopg.Connection):
        """Создаёт хранилище и уникальный индекс только для активных задач."""
        self.db = db
        db.execute("""CREATE TABLE IF NOT EXISTS kt3_deadlines (
            id uuid PRIMARY KEY, owner text NOT NULL, title text NOT NULL,
            title_key text NOT NULL, due timestamptz NOT NULL,
            completed boolean NOT NULL DEFAULT false)""")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS kt3_deadlines_active
            ON kt3_deadlines(owner, title_key, due) WHERE NOT completed""")

    def list(self, owner: str) -> list[dict]:
        """Читает все задачи одного владельца, показывая невыполненные в начале."""
        rows = self.db.execute(
            """SELECT id, title, due, completed FROM kt3_deadlines
            WHERE owner = %s ORDER BY completed, due, id""",
            (owner,),
        )
        return [_task(row) for row in rows]

    def add(self, owner: str, title: str, due: datetime) -> tuple[dict, bool]:
        """Добавляет задачу или атомарно возвращает существующую активную копию."""
        title = " ".join(title.split())
        if not owner or not title or "\x00" in title or len(title) > TITLE_LIMIT:
            raise ValueError("invalid task")
        key = uuid4()
        row = self.db.execute(
            """INSERT INTO kt3_deadlines AS d (id, owner, title, title_key, due)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (owner, title_key, due) WHERE NOT completed
            DO UPDATE SET title = d.title RETURNING id, title, due, completed""",
            (key, owner, title, title.casefold(), _moscow(due)),
        ).fetchone()
        return _task(row), row[0] == key

    def set_completed(self, owner: str, task_id: UUID, completed: bool) -> bool:
        """Меняет отметку только у владельца, не создавая двух активных копий."""
        try:
            with self.db.transaction():
                return (
                    self.db.execute(
                        """UPDATE kt3_deadlines SET completed = %s
                    WHERE id = %s AND owner = %s""",
                        (completed, task_id, owner),
                    ).rowcount
                    == 1
                )
        except psycopg.errors.UniqueViolation:
            return False
