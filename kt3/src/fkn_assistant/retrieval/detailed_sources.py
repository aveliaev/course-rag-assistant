"""Подбор выдержек для развёрнутого ответа в мобильном чате."""

import re
from collections import Counter

from fkn_assistant.retrieval.ranking import expand, stems

INSTRUCTIONS = """
Сопоставь условия вопроса с текстом всех подходящих выдержек. Начни с вывода для данной ситуации и кратко объясни, как применяется правило к указанным числам, единицам и ограничениям. Отделяй обстоятельства студента от его предположений.
При перечислении требований собери все применимые пункты, включая продолжение перечня и уточнения из других источников. Учитывай область действия каждого правила. Если подтверждена только часть требований, используй answer_partial и обозначь пробел.
Оставь только сведения, нужные для ответа. Не добавляй выводы, которых нет в выдержках. Отсутствие сведений о запрете, разрешении или пределе ничего не доказывает. Для каждого вывода включи подтверждающую выдержку в citations. Не помещай метки источников в сам текст ответа.
"""


def _numbers(text):
    """Выделяет числа из текста без порядковых номеров разделов в начале строки."""
    body = re.sub(r"^\s*\d+(?:\.\d+)*[.)]\s+", "", text)
    return set(re.findall(r"(?<![\w.])\d+(?:[.,]\d+)?(?!\w)", body))


def _verified_heading(hit):
    """Скрывает унаследованный номер DOCX, если его нет в самом окне текста."""
    clause = hit.get("clause_id", "")
    if not hit.get("path", "").lower().endswith(".docx") or not re.fullmatch(
        r"\d+(?:\.\d+)*[.)]", clause
    ):
        return hit
    text = hit["text"].lstrip()
    if not re.match(re.escape(clause) + r"\s", text) or re.search(
        r"\s\d+(?:\.\d+)+[.)](?=[^\d]|$)", text
    ):
        return hit | {"clause_id": ""}
    return hit


def detailed_evidence(query, hits):
    """Поднимает в выдаче фрагменты с условиями, числовыми значениями и перечнями.

    Переупорядочивает только уже допустимые выдержки. Первый результат, оценки
    уверенности и порядок фрагментов программы дисциплины остаются исходными.
    """
    if any(h["doc_kind"] == "syllabus" for h in hits):
        return hits
    hits = [_verified_heading(hit) for hit in hits]
    if len(hits) < 2:
        return hits
    focus = stems(query + " " + expand(query))
    numbers = _numbers(query)
    if not focus:
        return hits

    def priority(item):
        """Сочетает исходный ранг с полнотой совпадения непосредственно в тексте."""
        rank, hit = item
        text = hit["text"]
        matched = focus & stems(text)
        score = 1 / (rank + 1)
        if not matched:
            return score
        coverage = len(matched) / len(focus)
        if numbers:
            coverage += len(numbers & _numbers(text)) / len(numbers)
        if ":" in text and text.count(";") >= 2:
            coverage += 1 / len(focus)
        return score + coverage

    # При равной релевантности даём место дополняющему документу.
    remaining = [(priority(item), item[1]) for item in enumerate(hits[1:], 1)]
    ordered = hits[:1]
    counts = Counter([hits[0]["doc_id"]])
    while remaining and len(ordered) < 5:
        best = max(
            remaining,
            key=lambda row: row[0] / (1 + counts[row[1]["doc_id"]]),
        )
        remaining.remove(best)
        ordered.append(best[1])
        counts[best[1]["doc_id"]] += 1
    return ordered
