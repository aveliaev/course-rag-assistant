"""Decide whether evidence permits a version-scoped answer."""

import re

from fkn_assistant.decisions import note
from fkn_assistant.responses import result
from fkn_assistant.retrieval.course_context import CHOICE, TRACK, decide, suitable
from fkn_assistant.retrieval.ranking import expand, is_course, stems, title_terms


def select_evidence(query, period, linked, hits, en):
    """Отбирает применимые фрагменты и возвращает готовое уточнение, если выбирать версию курса
    рано.
    """
    if linked:
        decision = decide(query, period, linked, hits, en)
        return [h for h in hits if h["doc_id"] == linked[0]], decision
    if not is_course(query):
        return [h for h in hits if h["doc_kind"] != "syllabus"], None
    if TRACK.search(query) and not CHOICE.search(query):
        note("policy", "track_course_without_choice")
        return [], decide(query, period, None, hits, en)
    focus = stems(query + " " + expand(query))
    candidates = [
        h
        for h in suitable(query, hits)
        if h["doc_kind"] == "syllabus"
        and (not period or h["academic_year"] == period)
        and title_terms(h) & focus
    ]
    if not candidates:
        if TRACK.search(query) or re.search("формул|grading|весит", query, re.I):
            note(
                "policy",
                "no_matching_syllabus",
                period=period or "",
                syllabi_in_hits=sum(h["doc_kind"] == "syllabus" for h in hits),
            )
            return [], result(
                "clarify",
                "rag_answer",
                "For this course, please specify the syllabus URL."
                if en
                else "Уточни для расчёта название дисциплины и поток или пришли ссылку на ПУД.",
            )
        return [h for h in hits if h["doc_kind"] != "syllabus"], None
    chosen = candidates[0]
    title = chosen["title"]
    ambiguous = any(
        h["doc_id"] != chosen["doc_id"]
        and (h["title"] == title or title_terms(h) == title_terms(chosen))
        for h in candidates
    )
    if ambiguous or not chosen.get("academic_year"):
        note(
            "policy",
            "ambiguous_syllabus" if ambiguous else "syllabus_without_year",
            candidates=[h["doc_id"] for h in candidates][:5],
            chosen=chosen["doc_id"],
        )
        return [], result(
            "clarify",
            "rag_answer",
            "For this course, please specify your track or syllabus link."
            if en
            else "Уточни для расчёта поток или пришли ссылку на ПУД своей группы.",
        )
    return [h for h in candidates if h["doc_id"] == chosen["doc_id"]], None
