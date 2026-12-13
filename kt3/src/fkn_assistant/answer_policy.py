"""Decide whether evidence permits a version-scoped answer."""

import re

from fkn_assistant.course_context import CHOICE, TRACK, decide, suitable
from fkn_assistant.forms import result
from fkn_assistant.ranking import expand, is_course, stems, title_terms


def select_evidence(query, period, linked, hits, en):
    if linked:
        decision = decide(query, period, linked, hits, en)
        return [h for h in hits if h["doc_id"] == linked[0]], decision
    if not is_course(query):
        return [h for h in hits if h["doc_kind"] != "syllabus"], None
    if TRACK.search(query) and not CHOICE.search(query):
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
        return [], result(
            "clarify",
            "rag_answer",
            "For this course, please specify your track or syllabus link."
            if en
            else "Уточни для расчёта поток или пришли ссылку на ПУД своей группы.",
        )
    return [h for h in candidates if h["doc_id"] == chosen["doc_id"]], None
