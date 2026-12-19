"""Подбор выдержек для развёрнутого ответа в мобильном чате."""

import math
import re
from collections import Counter

from fkn_assistant.retrieval.ranking import expand, stems

INSTRUCTIONS = """
Начни с ответа на вопрос студента. Проверь, к кому и к какой процедуре относится каждая выдержка. Отделяй обстоятельства студента от его предположений. Укажи все применимые условия, исключения и запрошенные части перечня.
Для срока укажи, что нужно сделать, от какого события и в каких единицах его отсчитывают, если это известно. Для предела проверь единицы и входит ли граница. Отсутствие запрета или предела в выдержках ничего не доказывает.
Если нужен расчёт и есть правило и данные, подставь величины студента в формулу, покажи короткое вычисление и численный итог с единицами. Проверь арифметику. Не придумывай веса, округление или недостающие данные.
Если подтверждена только часть ответа, используй answer_partial и назови пробел. Подкрепи каждый вывод в citations. Не вставляй метки источников в answer.
"""


def _features(text):
    """Выделяет основы, пары соседних терминов и числа вместе с единицей."""
    body = re.sub(r"^\s*\d+(?:\.\d+)*[.)]\s+", "", text)
    words = re.findall(r"[^\W\d_]+|\d+(?:[.,]\d+)?|%", body.replace("ё", "е"))
    terms = {term for term in stems(body) if term.isalpha()}
    # Короткие аббревиатуры не попадают в обычные основы поиска по ПУД.
    terms.update(
        w.lower()
        for w in words
        if 2 <= len(w) <= 3 and (w.isupper() or w.isascii() and w.isalpha())
    )
    tokens = [w.lower()[:5] if w.isalpha() else w.replace(",", ".") for w in words]
    pairs = {
        (left, right)
        for left, right in zip(tokens, tokens[1:])
        if (left in terms and right in terms)
        or (left[0].isdigit() and (right == "%" or right.isalpha() and len(right) >= 3))
    }
    return terms | pairs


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


def combine_regulations(hits, related):
    """Объединяет результаты двух поисков с приоритетом исходного вопроса и без повторов."""
    accepted = {h["citation_id"] for h in hits}
    extra = []
    for hit in related:
        if hit["doc_kind"] == "regulation" and hit["citation_id"] not in accepted:
            extra.append(hit)
            accepted.add(hit["citation_id"])
    return hits + extra


def detailed_evidence(query, hits, *, hint=""):
    """Поднимает в выдаче фрагменты с условиями, числовыми значениями и перечнями.

    Переупорядочивает только уже допустимые выдержки. Первый результат, оценки
    уверенности и порядок фрагментов программы дисциплины остаются исходными.
    """
    if any(h["doc_kind"] == "syllabus" for h in hits):
        return hits
    hits = [_verified_heading(hit) for hit in hits]
    if len(hits) < 2:
        return hits
    focus = _features(query) | _features(expand(query))
    additional = _features(hint) - focus
    focus |= additional
    matches = [focus & _features(hit["text"]) for hit in hits]
    frequencies = Counter(feature for match in matches for feature in match)
    # Частые слова темы хуже различают пункты, чем редкие уточнения и пары слов.
    weights = {
        feature: math.log((len(hits) + 1) / (count + 0.5))
        * (0.65 if feature in additional else 1)
        for feature, count in frequencies.items()
    }
    covered = Counter(matches[0])

    def priority(rank):
        """Снижает вес уже представленных признаков, сохраняя исходный ранг при равенстве."""
        coverage = math.fsum(
            weights[feature] / (1 + covered[feature]) for feature in matches[rank]
        )
        return coverage + 1 / (rank + 1)

    # Дополняющие условия могут быть в соседних пунктах того же документа.
    remaining = list(range(1, len(hits)))
    ordered = hits[:1]
    while remaining and len(ordered) < 5:
        best = max(remaining, key=priority)
        remaining.remove(best)
        ordered.append(hits[best])
        covered.update(matches[best])
    return ordered
