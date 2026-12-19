"""Transparent lexical reranking of the existing RRF candidates, without eval labels."""

import re

from fkn_assistant.retrieval.course_context import SIGNAL

ACADEMIC = re.compile(
    r"формул|оценива|как счита|весит|вес у|накоплен|блокир|graded|grading|homework|weight|toward the grade|модул|коллоквиум|теорвер|матан|аисд|дискре|промежуточн.*аттестац",
    re.I,
)
GENERAL = re.compile(
    r"пересда|неявк|пропуск|апелляц|отчисл|комисси|не приш|академическ.*задолж|экзамен.*(?:перен|пропуст)|когда.*экзамен|уважител|жалоб|списыв|не был|appeal|retake|missed",
    re.I,
)
ALIASES = {
    "теорвер": "теория вероятностей",
    "матан": "математический анализ",
    "матанализ": "математический анализ",
    "дискра": "дискретная математика",
    "дискре": "дискретная математика",
    "аисд": "алгоритмы структуры данных",
    "хвосты": "академическая задолженность",
    "хвостов": "академическая задолженность",
    "академ": "академический отпуск",
    "домашке": "домашнее задание",
    "calculus": "математический анализ",
    "discrete": "дискретная",
    "math": "математика",
}


def expand(text):
    """Возвращает поисковые синонимы для терминов и сокращений из вопроса."""
    words = re.findall(r"\w+", text.lower())
    return " ".join(dict.fromkeys(ALIASES[w] for w in words if w in ALIASES))


def stems(text):
    """Выделяет нормализованные основы значимых слов для сопоставления с документами."""
    return {
        w[:5]
        for w in re.findall(r"[а-яa-z0-9+#]+", text.lower().replace("ё", "е"))
        if len(w) >= 4
        and w[:5]
        not in {
            "оценк",
            "форму",
            "какой",
            "какая",
            "сколь",
            "итого",
            "модул",
            "экзам",
            "счита",
            "такое",
            "можно",
            "нужно",
            "студе",
            "дисци",
            "курса",
            "будет",
        }
    }


def is_course(text):
    """Выявляет вопросы о содержании дисциплины и расчёте её оценки."""
    return bool(
        (SIGNAL.search(text) or ACADEMIC.search(text)) and not GENERAL.search(text)
    )


def title_terms(hit):
    """Извлекает признаки названия дисциплины для сравнения с запросом."""
    return stems(hit["title"].split("«")[-1].split("»")[0])


def rerank(query, hits):
    """Уточняет порядок фрагментов по лексическим признакам запроса и документа."""
    focus = stems(query + " " + expand(query))
    course = is_course(query)

    def score(hit):
        """Вычисляет приоритет кандидата с учётом совпадений заголовка и названия раздела."""
        title = title_terms(hit)
        overlap = len(title & focus)
        clause = len(stems(hit["clause_id"]) & focus)
        bonus = 0.16 * min(3, overlap) + 0.085 * min(2, clause)
        if course and hit["doc_kind"] == "syllabus" and overlap:
            bonus += 0.18 * overlap / max(1, len(title))
            if "промежуточная аттестация" in hit["clause_id"].lower():
                bonus += 0.16
        return hit["score"] + bonus

    return sorted(hits, key=score, reverse=True)
