"""Локальный план для явного запуска --tools-only и общие типы шагов."""

import re
from dataclasses import dataclass

from fkn_assistant.applications.deadlines import (
    DeadlineFields,
    is_deadline_list,
    is_deadline_write,
    is_temporal_phrase,
    needs_lesson,
    parse_deadline,
)
from fkn_assistant.applications.forms import route_for
from fkn_assistant.applications.schedule import is_schedule_request

CERTIFICATE = "enrollment_certificate"
PASS = "temp_pass"
DOCUMENTS = "rag_answer"
FORM_TOOLS = {CERTIFICATE: "prepare_certificate", PASS: "prepare_temporary_pass"}
MAX_STEPS = 8

# Разделяем только самостоятельные команды. «Теория вероятностей и статистика»
# и «на английском и для визы» должны остаться одной фразой.
_START = (
    r"(?:покажи|какие?|какая|какой|где|что|как|когда|сколько|зачем|кто|"
    r"есть\s+ли|можно\s+ли|нужн[аоы]|нужен|мне\s+бы|хочу|оформи|закажи|сделай|составь|"
    r"подскажи|объясни|подготовь|забыл[аи]?|потерял[аи]?|дай|скажи|расскажи|напомни|"
    r"добавь|запиши|запланируй|установи|поставь|создай|найди|проверь|закинь|кинь|внеси|впиши|занеси|"
    r"посмотри|скинь|пришли|выведи|покажите|напомните|добавьте|выясни|узнай|"
    r"временный\s+пропуск|справк[уа]\s+об\s+обучении|"
    r"(?:мои\s+)?дедлайны|расписание|перерывы|во\s+сколько)\b"
)
TRANSITION = (
    r"(?:и|а|затем|ещ[её]|потом|также|далее|после этого|в конце|"
    r"напоследок|наконец|сначала|следом|заодно|тогда)"
)
_TEMPORAL = (
    r"(?:через|за|после|перед|до|завтра|сегодня|послезавтра|на|в|во|к)\b"
    r"(?=[^.!?;\n]{0,80}\b(?:напомни|добавь|запиши|создай|поставь|закинь|внеси)(?:те)?\b)"
)
_BOUNDARY = re.compile(
    rf"\s*(?:[;\n]+|(?<=[?!])\s+|(?<=\.)\s+(?=(?:{TRANSITION}\s+)*(?:{_START}|{_TEMPORAL}))|"
    rf"(?:,\s*|\s+)(?:{TRANSITION}\s+){{1,3}}(?={_START}|{_TEMPORAL})|,\s*(?={_START}))\s*",
    re.I,
)
_INSTRUCTION = re.compile(
    r"^(?:(?:а|подскажи|скажи|расскажи|объясни|покажи|узнай|пожалуйста)[,\s]+)*"
    r"(?:как\b|где\s+(?:получ|заказ|оформ)|когда\s+(?:можно|нужно|подать)|"
    r"можно\s+ли|какие\s+документы|сколько|правил|порядок|что\s+(?:делать|нужно)|"
    r"зачем|срок\s+выдачи|не\s+|how\s+(?:do|to))",
    re.I,
)
_NEGATED = re.compile(
    r"\b(?:не\s+(?:надо\s+|нужно\s+)?(?:добав|запиш|запис|созда|постав|напом|"
    r"подготов|оформ|заказ|закаж|дела|нужн)|без\s+(?:добавления|создания|оформления))",
    re.I,
)
_REFERENCE = re.compile(
    r"\b(?:до|перед|после)\s+(?:(?:начала|конца|окончания)\s+)?"
    r"(?:него|не[её]|этого|этой|этим|ним|ней|них)\b",
    re.I,
)
_UNCERTAIN = re.compile(
    r"\b(?:если|при условии|в случае|передумал[аи]?|отбой|отмен[аи]|"
    r"я (?:сказал[аи]?|написал[аи]?|просил[аи]?)|например|допустим|представь|цитата)\b",
    re.I,
)
_FORM_FIELD = re.compile(
    r"^(?:на\s+)?(?:английск\w*|русск\w*|немецк\w*|французск\w*|"
    r"электронн\w*|бумажн\w*|для\s+.+|по\s+месту\s+требования|"
    r"\d+\s+(?:копи|экземпляр)\w*|english|russian|for\s+.+)\b",
    re.I,
)


@dataclass(frozen=True)
class Step:
    """Один шаг с дословной частью запроса и ссылкой на результат предыдущего поиска."""

    name: str
    text: str
    use_lesson: bool = False
    lesson_ref: str | None = None
    use_task: bool = False
    deadline_fields: DeadlineFields | None = None


def starts_request(text: str) -> bool:
    """Отличает самостоятельную просьбу от названия пункта списка."""
    return bool(
        re.match(rf"^(?:{TRANSITION}\s+)*(?:{_START}|{_TEMPORAL})", text.strip(), re.I)
    )


def message_fragments(text: str) -> list[str]:
    """Выделяет непрерывные фрагменты сообщения без назначения инструментов."""
    masked = re.sub(r'«[^»]*»|"[^"]*"|“[^”]*”', lambda m: "x" * len(m[0]), text)
    start = 0
    parts = []
    for boundary in _BOUNDARY.finditer(masked):
        # Не отрываем срок от глагола в конструкции «завтра в полдень, напомни …».
        if boundary[0].strip() == "," and is_temporal_phrase(
            masked[start : boundary.start()].strip()
        ):
            continue
        parts.append(text[start : boundary.start()].strip())
        start = boundary.end()
    parts.append(text[start:].strip())
    commands = []
    for part in parts:
        if not part:
            continue
        part = re.sub(
            rf"^(?:{TRANSITION}\s+)+(?={_START}|{_TEMPORAL})",
            "",
            part,
            flags=re.I,
        )
        # «Подскажи, когда ...» не превращаем в дополнительный поиск.
        if commands and re.fullmatch(
            r"(?i)(привет|подскажи|скажи|расскажи|пожалуйста|ворон|можешь|напомни(?:те)?|узнай|проверь|посмотри)",
            commands[-1],
        ):
            commands.pop()
        commands.append(part)
    return commands or [text]


def split_commands(text):
    """Для локального режима дополняет однородные просьбы общим глаголом."""
    expanded = []
    for command in message_fragments(text):
        pair = re.match(
            r"(?i)^((?:оформи|закажи|составь|подготовь|сделай|нужн[аы]|хочу)\s+)"
            r"(.*?\b(?:справк[уа]|пропуск)\b.*?)\s+и\s+((?:временный\s+)?(?:пропуск|справку)\b.*)$",
            command,
        )
        if pair:
            expanded.extend([pair[1] + pair[2], pair[1] + pair[3]])
        else:
            expanded.append(command)
    return expanded or [text]


def form_route(text, active):
    """Отделяет инструкции из документов от заказа и дополнения показанной формы."""
    if _INSTRUCTION.search(text) or _NEGATED.search(text):
        return None
    route = route_for(text)
    if route:
        return route
    if re.search(
        r"\b(?:сделай|составь|подготовь|оформить|хочу|нужн\w*)\b.*\bсправк[ауи]\b",
        text,
        re.I,
    ):
        return CERTIFICATE
    if CERTIFICATE in active and _FORM_FIELD.search(text):
        return CERTIFICATE
    if PASS in active and re.search(
        r"^(?:корпус\s+)?demo_\w+|^(?:забыл|потерял|сегодня|завтра|на завтра)\b",
        text,
        re.I,
    ):
        return PASS
    return None


def build_plan(text, active=()):
    """Составляет упорядоченный план. Дату связанной задачи вычисляет отдельный инструмент."""
    steps = []
    uncertain = _UNCERTAIN.search(text)
    for clause in split_commands(text):
        if _NEGATED.search(clause):
            steps.append(Step("no_action", clause))
            continue
        if is_deadline_write(clause) and not _INSTRUCTION.search(clause):
            if uncertain:
                steps.append(Step("uncertain", clause))
                continue
            linked = needs_lesson(clause)
            explicit_event = re.search(r"\b(?:до|перед|после)\s+(?!\d)", clause, re.I)
            if linked and explicit_event and not _REFERENCE.search(clause):
                steps.append(Step("schedule", clause))
            steps.append(Step("create_deadline", clause, use_lesson=linked))
            continue
        route = form_route(clause, active)
        if route:
            steps.append(Step("uncertain" if uncertain else route, clause))
        elif is_deadline_list(clause) or re.fullmatch(
            r"(?:мои\s+)?дедлайны[?!.]*", clause, re.I
        ):
            steps.append(Step("list_deadlines", clause))
        elif is_schedule_request(clause):
            steps.append(Step("schedule", clause))
        elif re.fullmatch(
            r"(?i)(?:привет[,! ]*)?(?:что (?:ты )?умеешь|помощь|что можешь|привет)[?!. ]*",
            clause,
        ):
            steps.append(Step("help", clause))
        else:
            steps.append(Step(DOCUMENTS, clause))
    return steps


def clarify_deadline(pending, step, now):
    """Дополняет только запрошенное поле. Смена темы прерывает незавершённое создание."""
    text = step.text
    original = parse_deadline(pending, now)
    if original.reason == "lesson" and step.name in ("schedule", DOCUMENTS):
        # Порядковое числительное относится к ранее запрошенному виду занятия.
        match = re.fullmatch(
            r"(?i)(?:до\s+)?(перв\w*|втор\w*|последн\w*|ближайш\w*)"
            r"(?:\s+(экзамен\w*|пар[аыуеой]*|заняти\w*|лекци\w*|семинар\w*))?[.!]?",
            text,
        )
        if match:
            kind = re.search(
                r"(?i)\b(экзамен\w*|пар[аыуеой]*|заняти\w*|лекци\w*|семинар\w*)\b",
                pending,
            )
            if match[2] or kind:
                subject = match[2] or kind[0]
                return [
                    Step("schedule", f"{match[1]} {subject}"),
                    Step("create_deadline", pending, True),
                ]
        return [step]
    if step.name != DOCUMENTS or _UNCERTAIN.search(text) or _NEGATED.search(text):
        return [step]
    candidate = f"{pending} {text}"
    spec = parse_deadline(candidate, now)
    if spec.error:
        return [step]
    if original.reason == "date" and spec.title == original.title:
        return [Step("create_deadline", candidate)]
    title = re.fullmatch(
        r'(?i)(?:«[^»]+»|"[^"]+"|(?:сдать|написать|закончить|отправить|'
        r"загрузить|подготовить\w*|оплатить)\s+[^?!]+)",
        text,
    )
    if (
        original.reason == "title"
        and title
        and spec.title.casefold() == text.strip('«»"').casefold()
    ):
        return [Step("create_deadline", candidate)]
    return [step]
