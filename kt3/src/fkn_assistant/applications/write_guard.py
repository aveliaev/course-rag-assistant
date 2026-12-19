"""Проверка полномочий после выбора инструмента моделью. Не планирует действия."""

import re
from datetime import datetime

from fkn_assistant.applications.deadlines import (
    is_deadline_write,
    lesson_clarification,
    parse_deadline,
    reminder_request,
)
from fkn_assistant.applications.eligibility import THIRD_PARTY
from fkn_assistant.applications.forms import FORM_ORDER, LOST_PASS, RULES, extract
from fkn_assistant.applications.tool_plan import (
    TRANSITION,
    message_fragments,
    starts_request,
    MAX_STEPS,
)

# Текст команды внутри цитаты не даёт разрешения. Кавычки у названия задачи допустимы.
_QUOTED = re.compile(r"""«[^»]*»|“[^”]*”|„[^“]*“|"[^"]*"|'[^']*'|\x60[^\x60]*\x60""")
_STOP = re.compile(
    r"\b(?:не|нет|без\s+(?:создания|записи|оформления)|если|в случае|при условии|"
    r"передумал[аи]?|отбой|стоп|отмен(?:а|и|ить|ите|яю|яем)|цитата|пример|например|допустим|представь|"
    r"(?:написал|сказал|просил)[аи]?|пишет|говорит|not|never|if)\b"
)
_QUESTION = re.compile(
    r"\b(?:как|где|что|когда|сколько|како\w*|каки\w*|зачем|кто|ли|почему|"
    r"можно|правила|порядок|how|where|why)\b|\?"
)
_OTHER = re.compile(
    r"\b(?:другу|подруге|одногруппни(?:ку|це)|другому студенту|чуж\w*|"
    r"(?:друг|подруга|одногруппник|одногруппница) (?:забыл|потерял)а?)\b"
)
_CONNECTOR = rf"(?:{TRANSITION}|пожалуйста|первым делом|теперь|давай)"
_OBJECT = {
    "prepare_certificate": re.compile(
        r"\b(?:справк[уаи]|(?:enroll?ment|student status) certificate)\b"
    ),
    "prepare_temporary_pass": re.compile(
        r"\b(?:пропуск(?!\s+(?:пар|занят|экзамен|лекци|семинар))|(?:temporary|my) pass)\b"
    ),
}
_UPDATE = {
    "prepare_certificate": re.compile(
        r"^(?:на )?(?:для .+|по месту требования|русск\w*|английск\w*|бумажн\w*|электронн\w*|(?:\d+|один|одна|два|две|три|четыре|пять) (?:копи|экземпляр)\w*|english|russian|for .+)\b"
    ),
    "prepare_temporary_pass": re.compile(
        r"^(?:(?:в )?(?:корпус[еа]? )?demo_\w+|забыл[аи]?|(?:на )?(?:сегодня|завтра)|\d{4}-\d\d-\d\d)\b"
    ),
}


def _loss_answer(text: str) -> bool:
    """Считает причиной только прямое сообщение об утрате без отмены или нового поручения."""
    return bool(
        LOST_PASS.search(text)
        and not re.search(
            r"\b(?:он|она|они|друг|подруга|вчерашн\w*|наш[её]л[аи]?|отмен\w*|нашлась|наш[её]лся)\b",
            text,
        )
        and not _QUESTION.search(text.replace("где-то", ""))
        and not _STOP.search(text)
    )


def _multiple_orders(tool: str, parts: list[str], message: str) -> bool:
    """Для одного вида документа хранилище поддерживает один открытый черновик."""
    orders = 0
    for part in parts:
        phrase = _QUOTED.sub(" ", part.casefold())
        if (
            _OBJECT[tool].search(phrase)
            and FORM_ORDER.search(phrase)
            and allow_write(tool, part, message)
        ):
            orders += 1
            if orders > 1:
                return True
    return False


def form_guidance(message: str, now: datetime) -> str | None:
    """Объясняет ограничения без выдачи разрешения на создание или отправку заявки."""
    if not any(pattern.search(message.casefold()) for pattern in _OBJECT.values()):
        return None
    if THIRD_PARTY.search(message) or _OTHER.search(message.casefold()):
        return "Заявку можно оформить только для себя. Другому студенту нужно обратиться из своего аккаунта."
    parts = message_fragments(message)
    if any(_multiple_orders(tool, parts, message) for tool in _OBJECT):
        return "Пришли каждую заявку отдельным сообщением. Заверши оформление первой, прежде чем начать вторую."
    if _OBJECT["prepare_temporary_pass"].search(message.casefold()):
        rule = RULES["temp_pass"]
        building = extract("temp_pass", message, now).get("building")
        if building and building not in rule["buildings"]:
            return f"Корпус {building} недоступен. " + rule["clauses"]["building"]
    if _OBJECT["prepare_certificate"].search(message.casefold()):
        language = extract("enrollment_certificate", message, now).get("language")
        if language and language not in {"ru", "en"}:
            return RULES["enrollment_certificate"]["clauses"]["language"]
    return None


def allow_write(tool: str, query: str, message: str, *, active: bool = False) -> bool:
    """Разрешает действие только по явной просьбе в текущем сообщении.

    Для открытой формы допустимо уточнение поля. Текст модели, история и результат
    другого инструмента не могут заменить фрагмент текущего сообщения.
    """
    # Конечный знак остаётся в сообщении как граница со следующей просьбой.
    # Вопросительный знак сохраняем и в проверяемой фразе, чтобы исключить запись.
    query = " ".join(query.casefold().split()).rstrip(".!")
    message = " ".join(message.casefold().split())
    if not query or not (
        match := re.search(r"(?<!\w)" + re.escape(query) + r"(?!\w)", message)
    ):
        return False

    visible = _QUOTED.sub(lambda m: " " * len(m[0]), message)
    phrase = visible[match.start() : match.end()]
    # Последствие утраты («не нашла») не меняет разрешения. Отрицание
    # самой утраты и отмена по-прежнему блокируют любые изменения.
    if active and tool == "prepare_temporary_pass" and phrase == visible.rstrip(".!"):
        report = re.sub(
            r"\bне\s+(?:смог[л]?[аи]?\s+найти|наш[её]л[аи]?|нашл[аи])\b", "", phrase
        )
        if (
            _loss_answer(report)
            and not THIRD_PARTY.search(message)
            and not _OTHER.search(message)
        ):
            return True
    if not phrase[0].strip() or _STOP.search(visible):
        return False
    # Не даём вырвать просьбу из пересказа или отрезать уточнение срока.
    before, after = visible[: match.start()].rstrip(), visible[match.end() :].lstrip()
    if before and not re.search(rf"[,;.!?]$|\b{_CONNECTOR}$", before):
        return False
    if after and not re.match(rf"[,;.!]|{_CONNECTOR}\b", after):
        return False
    if re.search(
        r"\b(?:объясни|поясни|переведи|цитирую|прочитай|повтори)[,:]?$", before
    ):
        return False
    if tool == "create_deadline":
        return is_deadline_write(phrase)
    if tool not in _OBJECT or _QUESTION.search(phrase):
        return False
    if THIRD_PARTY.search(message) or _OTHER.search(message):
        return False
    field = re.sub(
        r"^(?:(?:давай|тогда|лучше|пожалуйста|пусть будет|мне)[,\s]+)+", "", phrase
    )
    if active and _UPDATE[tool].search(field):
        return True
    if not _OBJECT[tool].search(phrase):
        return False
    # Краткая фраза «Справка об обучении» допустима, а выдержка из вопроса о ней — нет.
    if _OBJECT[tool].match(phrase) or phrase.startswith("временный пропуск"):
        return not _QUESTION.search(re.split(r"[.!?;]", before)[-1])
    return bool(
        FORM_ORDER.search(phrase)
        or re.search(r"\b(?:забыл[аи]?|потерял[аи]?|forgot|lost)\b", phrase)
    )


def _continues_form(tool: str, left: str, right: str) -> bool:
    """Связывает описание документа с дополнением, исключая вопросы и смену вида заявки."""
    left, right = left.casefold(), right.casefold()
    if _QUESTION.search(left) or any(
        p.search(right) for name, p in _OBJECT.items() if name != tool
    ):
        return False
    if tool == "prepare_temporary_pass":
        return bool(
            re.search(r"\b(?:пропуск|карт\w*)\b", left)
            and re.search(r"\b(?:забыл|потерял|оставил|утерял|выронил)[аи]?\b", left)
            and re.search(r"\b(?:пропуск|временн\w*)\b", right)
        )
    return bool(
        _OBJECT[tool].search(left)
        and re.search(r"\b(?:закажи|оформи|подготовь|сделай|нужна)\b", right)
        and re.search(
            r"\b(?:е[её]|справк\w*|бумажн\w*|электронн\w*|экземпляр\w*|копи\w*)\b",
            right,
        )
    )


def form_requests(tool: str, message: str, active: bool) -> dict[str, str]:
    """Привязывает выбор модели к исходным полям одной заявки, включая причину до просьбы."""
    parts = message_fragments(message)
    if _multiple_orders(tool, parts, message):
        return {}
    # Название документа и просьба о нём могут быть в соседних предложениях.
    # Склеиваем только дословный фрагмент, сохраняя ограничения и другие поручения.
    grouped = []
    pos = 0
    for part in parts:
        start = message.index(part, pos)
        end = start + len(part)
        if grouped and _continues_form(tool, grouped[-1], part):
            start = message.rindex(grouped.pop(), 0, start)
            part = message[start:end]
        grouped.append(part)
        pos = end
    parts = grouped
    return {
        f"f{i}": part
        for i, part in enumerate(parts, 1)
        if allow_write(tool, part, message, active=active)
    }


_LIST = re.compile(
    r"^\s*(?:пожалуйста[,\s]+)?(?:запиши|добавь|создай|поставь|запланируй)(?:те)?\s+"
    r"(?:мне\s+)?(?:(два|две|три|четыре|пять|[2-8])\s+)?"
    r"(?:дедлайна|дедлайнов|дедлайны|задачи|задач|напоминания|напоминаний)\s*[:.\n]\s*(.+)$",
    re.I | re.S,
)


def _listed_tasks(message: str, now: datetime) -> list[str] | None:
    """Применяет общий глагол только к однозначному списку со сроком у каждого пункта."""
    header = _LIST.match(message)
    if not header:
        return None
    if (
        _STOP.search(message.casefold())
        or _QUESTION.search(message.casefold())
        or _QUOTED.search(message)
    ):
        return []
    items = re.split(r"\s*(?:[;\n]+|,\s*(?:а|и)\s+)\s*", header[2], flags=re.I)
    counts = {"два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5}
    count = (header[1] or "").lower()
    if (
        not 2 <= len(items) <= MAX_STEPS
        or any(
            starts_request(item) or len(message_fragments(item)) != 1 for item in items
        )
        or count
        and str(counts.get(count, count)) != str(len(items))
    ):
        return []
    tasks = ["Добавь задачу " + item for item in items]
    if any(parse_deadline(task, now).error for task in tasks):
        return []
    return tasks


def deadline_requests(message: str, now: datetime | None = None) -> dict[str, str]:
    """Нумерует проверенные команды и пункты однозначного списка с общим глаголом.

    Метки относятся к текущей реплике. Они не запускают запись и не задают порядок действий.
    """
    if now and not _STOP.search(message.casefold()) and not _QUOTED.search(message):
        request = reminder_request(message)
        if request and parse_deadline(request, now).reason == "time":
            return {"d1": request}
    if now and (tasks := _listed_tasks(message, now)) is not None:
        return {f"d{i}": part for i, part in enumerate(tasks, 1)}
    fragments = (
        part
        for part in message_fragments(message)
        if allow_write("create_deadline", part, message)
    )
    return {f"d{i}": part for i, part in enumerate(fragments, 1)}


def explicit_update(text: str, reason: str) -> bool:
    """Отсекает отмену, смену темы и произвольный текст при уточнении срока, занятия или названия."""
    phrase = " ".join(text.casefold().split())
    if _STOP.search(phrase) or _QUESTION.search(phrase):
        return False
    if reason == "lesson":
        return lesson_clarification(text) is not None
    if reason == "title":
        return bool(
            re.fullmatch(
                r'(?:«[^»]+»|"[^"]+"|(?:сдать|написать|закончить|отправить|загрузить|подготовить\w*|оплатить) .+)',
                phrase,
            )
        )
    return reason in ("date", "time")
