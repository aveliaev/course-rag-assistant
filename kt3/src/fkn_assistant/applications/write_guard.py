"""Проверка полномочий после выбора инструмента моделью. Не планирует действия."""

import re

from fkn_assistant.applications.deadlines import is_deadline_write
from fkn_assistant.applications.eligibility import THIRD_PARTY
from fkn_assistant.applications.tool_plan import TRANSITION, message_fragments

# Текст команды внутри цитаты не даёт разрешения. Кавычки у названия задачи допустимы.
_QUOTED = re.compile(r"""«[^»]*»|“[^”]*”|„[^“]*“|"[^"]*"|'[^']*'|\x60[^\x60]*\x60""")
_STOP = re.compile(
    r"\b(?:не|нет|без\s+(?:создания|записи|оформления)|если|в случае|при условии|"
    r"передумал[аи]?|отбой|отмен[аи]|цитата|пример|например|допустим|представь|"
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
        r"^(?:на )?(?:для .+|по месту требования|русск\w*|английск\w*|бумажн\w*|электронн\w*|\d+ (?:копи|экземпляр)\w*|english|russian|for .+)\b"
    ),
    "prepare_temporary_pass": re.compile(
        r"^(?:(?:корпус )?demo_\w+|забыл[аи]?|потерял[аи]?|(?:на )?(?:сегодня|завтра)|\d{4}-\d\d-\d\d)\b"
    ),
}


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
    if active and _UPDATE[tool].search(phrase):
        return True
    if not _OBJECT[tool].search(phrase):
        return False
    # Краткая фраза «Справка об обучении» допустима, а выдержка из вопроса о ней — нет.
    if _OBJECT[tool].match(phrase) or phrase.startswith("временный пропуск"):
        return not _QUESTION.search(re.split(r"[.!?;]", before)[-1])
    return bool(
        re.search(
            r"\b(?:оформи|закажи|сделай|подготовь|составь|нужн\w*|требуется|хочу|забыл[аи]?|потерял[аи]?|forgot|lost|need|order)\b",
            phrase,
        )
    )


def deadline_requests(message: str) -> dict[str, str]:
    """Нумерует только дословные команды, прошедшие проверку в контексте всего сообщения.

    Метки относятся к текущей реплике. Они не запускают запись и не задают порядок действий.
    """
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
        return bool(
            re.fullmatch(
                r"(?:до |после |перед )?(?:перв\w*|втор\w*|последн\w*|ближайш\w*|следующ\w*)"
                r"(?: (?:экзамен\w*|пар[аыуеой]*|заняти\w*|лекци\w*|семинар\w*|зач[её]т\w*))?[.!]?",
                phrase,
            )
        )
    if reason == "title":
        return bool(
            re.fullmatch(
                r'(?:«[^»]+»|"[^"]+"|(?:сдать|написать|закончить|отправить|загрузить|подготовить\w*|оплатить) .+)',
                phrase,
            )
        )
    return reason == "date"
