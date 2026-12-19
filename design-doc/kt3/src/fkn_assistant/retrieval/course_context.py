"""Clarify the actual period and track before answering from a syllabus."""

import re

from fkn_assistant.decisions import note
from fkn_assistant.responses import result

SIGNAL = re.compile(
    r"формул|оценк|оценива|сколько весит|вес у|grading|graded|grade|аттестац|экзамен",
    re.I,
)
TRACK = re.compile(
    r"алгоритм(ам|ы|ов|ам и структур)|аисд|машинн\w* обучени\w* 2|machine learning 2",
    re.I,
)
CHOICE = re.compile(r"углубл|базов|обычн|основн|пилот|advanced|basic|regular", re.I)


def resolve(text, history):
    """Дополняет предыдущий вопрос коротким уточнением пользователя при продолжении темы курса."""
    if not history or len(text) > 180:
        return text
    question, answer = history[-1]
    if not answer.startswith(("Уточни для расчёта", "For this course, please specify")):
        return text
    if re.match(
        r"^(?:(?:я )?(?:изучаю|изучал[аи]?|в|мой период) )?20\d\d[/–-]|^(?:https?://|углубл|базов|обычн|основн|пилот|advanced|regular|basic)",
        text.strip(),
        re.I,
    ):
        return question + " " + text
    return text


def decide(question, period, linked, hits, en):
    """Определяет, нужно ли уточнить учебный год или поток до ответа по программе дисциплины."""
    if not SIGNAL.search(question) and not linked:
        return None
    courses = [h for h in hits if h["doc_kind"] == "syllabus"]
    if linked:
        if (
            not any(h["doc_id"] == linked[0] for h in courses)
            or period
            and period != linked[1]
        ):
            note(
                "policy",
                "linked_syllabus_mismatch",
                linked_doc=linked[0],
                linked_in_hits=any(h["doc_id"] == linked[0] for h in courses),
                period=period or "",
                linked_period=linked[1] or "",
            )
            return result(
                "refuse",
                "rag_answer",
                "Check the programme and year."
                if en
                else "Не удалось подтвердить программу и год по этой ссылке.",
            )
        return None
    if not (
        TRACK.search(question)
        or re.search("формул|grading|весит|вес у", question, re.I)
        or any(h["doc_kind"] == "syllabus" for h in hits[:2])
    ):
        return None
    if not period or (TRACK.search(question) and not CHOICE.search(question)):
        extra = bool(TRACK.search(question) and not CHOICE.search(question))
        parts = []
        if not period:
            parts.append(
                "the academic year (2026/2027)"
                if en
                else "учебный год (например, 2026/2027)"
            )
        if extra:
            parts.append("the course track" if en else "реализацию курса или поток")
        note(
            "policy",
            "period_or_track_missing",
            missing=(["academic_year"] if not period else []) + (["track"] if extra else []),
            track_course=bool(TRACK.search(question)),
            track_choice=bool(CHOICE.search(question)),
            syllabi_in_hits=len(courses),
        )
        return result(
            "clarify",
            "rag_answer",
            ("For this course, please specify " if en else "Уточни для расчёта ")
            + ", ".join(parts)
            + (" or send a syllabus link." if en else " или пришли ссылку на ПУД."),
        )
    if not courses:
        note("policy", "no_syllabus_for_period", period=period, hits=len(hits))
        return result(
            "refuse",
            "rag_answer",
            "No applicable syllabus."
            if en
            else "Не нашёл ПУД для этого периода и программы.",
        )
    return None


def suitable(question, hits):
    """Отбирает кандидатов программы дисциплины с учётом указанного потока."""
    if not TRACK.search(question):
        return hits
    name = (
        "машинное обучение 2"
        if re.search("машинн|machine", question, re.I)
        else "алгоритмы и структуры данных"
    )
    advanced = bool(
        re.search("углубл|advanced", question, re.I)
        and not re.search("не углубл", question, re.I)
    )
    return [
        h
        for h in hits
        if name in h["title"].lower()
        and ("углубл" in h["title"].lower()) == advanced
        and h["doc_kind"] == "syllabus"
    ]
