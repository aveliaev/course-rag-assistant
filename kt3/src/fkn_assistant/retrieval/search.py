"""Фильтры и гибридный поиск в зафиксированной коллекции Qdrant."""

import csv
import json
import re

from qdrant_client import QdrantClient
from qdrant_client import models as qm

from fkn_assistant.index import MANIFEST, URL, Encoder, sparse

PERIOD = re.compile(r"\b(20\d\d)\s*[/–-]\s*(20\d\d|\d{2})\b")
COURSE = re.compile(
    r"пуд|формул[аеуы].{0,22}оцен|(?:оценк|балл|аттестаци).{0,45}[«\"]|из чего складывается|grading|syllabus|final grade|assessment.{0,35}course",
    re.I,
)


def period_for(text, followup=False):
    """Распознаёт последовательные учебные годы и нормализует их в формат ГГГГ/ГГГГ."""
    match = PERIOD.search(text)
    if not followup and not re.search(
        r"изучал|изучала|проходил|проходила|повторно изучаю|я учусь|я изучаю|мой период|период изучения|took|studied|studying|enrolled in",
        text,
        re.I,
    ):
        return None
    if match and int(match[2][-2:]) == (int(match[1]) + 1) % 100:
        return f"{match[1]}/{int(match[1]) + 1}"
    return None


def eq(key, value):
    """Создаёт условие точного совпадения поля полезной нагрузки Qdrant."""
    return qm.FieldCondition(key=key, match=qm.MatchValue(value=value))


class Search:
    def __init__(self, repo):
        """Сверяет размер коллекции с манифестом и загружает справочники программ и ссылок."""
        self.index = json.loads(MANIFEST.read_text())
        self.encoder = Encoder()
        self.client = QdrantClient(url=URL, timeout=3)
        if (
            self.client.count(self.index["collection"], exact=True).count
            != self.index["chunks"]
        ):
            raise ValueError("Индекс не соответствует manifest")
        with (repo / "tmp_dataset/programs/programs.csv").open() as f:
            self.programs = list(csv.DictReader(f))

        with (repo / "tmp_dataset/registry.csv").open() as f:
            self.syllabus_urls = {
                r["source_url"].rstrip("/"): (r["doc_id"], r["academic_year"])
                for r in csv.DictReader(f)
                if r["doc_kind"] == "syllabus" and r["source_url"]
            }

    def linked_syllabus(self, text):
        """Возвращает документ и учебный год при однозначном совпадении ссылки с реестром."""
        links = re.findall(r"https?://[^\s<>]+", text)
        resolved = {
            self.syllabus_urls[url.rstrip("/.,;)")]
            for url in links
            if url.rstrip("/.,;)") in self.syllabus_urls
        }
        return next(iter(resolved)) if len(resolved) == 1 else None

    def filters(self, question, profile, period, *, discovery=False):
        """Ограничивает кандидатов по профилю, периоду обучения и применимости документа.

        Режим discovery допускает поиск программ без года только для последующего уточнения.
        """
        programs = [
            r["program_id"]
            for r in self.programs
            if r["name"].casefold() == profile["educational_program"].casefold()
            and r["campus"] == profile["campus"]
            and profile["level"] in r["level"]
        ]
        scopes = [
            qm.Filter(
                must=[
                    eq("scope", "university"),
                    qm.IsEmptyCondition(is_empty=qm.PayloadField(key="program_ids")),
                ]
            )
        ]
        if len(programs) == 1:
            scopes.append(eq("program_ids", programs[0]))
        current = qm.Filter(
            must=[eq("is_current", "true")], must_not=[eq("doc_kind", "syllabus")]
        )
        versions = [current]
        linked = self.linked_syllabus(question)
        if linked:
            versions.append(
                qm.Filter(
                    must=[eq("doc_id", linked[0]), eq("academic_year", linked[1])]
                )
            )
        elif period:
            versions.append(
                qm.Filter(
                    must=[eq("doc_kind", "syllabus"), eq("academic_year", period)]
                )
            )
        elif discovery:
            # Candidates for clarification only. Never feed undated syllabi to generation.
            versions.append(eq("doc_kind", "syllabus"))
        levels = {
            "Бакалавриат": "Бакалавриат/специалитет",
            "Магистратура": "Магистратура",
        }
        allowed_levels = [eq("level", "")]
        if profile["level"] in levels:
            allowed_levels.append(eq("level", levels[profile["level"]]))
        return qm.Filter(
            must=[
                qm.Filter(should=scopes),
                qm.Filter(should=versions),
                qm.Filter(should=allowed_levels),
                qm.Filter(
                    should=[
                        eq("intake_year", ""),
                        eq("intake_year", str(profile["admission_year"])),
                    ]
                ),
            ]
        )

    def retrieve(self, question, profile, period, deadline=None):
        """Выполняет поиск по вопросу с фильтрами профиля и периода."""
        condition = self.filters(question, profile, period)
        return self._rank(question, condition, deadline)

    def discover(self, question, profile, period, diagnostics):
        """Offline experiment only. Does not authorize an answer for any year."""
        condition = self.filters(question, profile, period, discovery=True)
        return self._rank(question, condition, None, diagnostics)

    def _rank(self, question, condition, deadline, diagnostics=None):
        """Объединяет плотную и разреженную выдачу в Qdrant и возвращает фрагменты с оценками."""
        dense = self.encoder.encode(["query: " + question])[0].tolist()
        both = [
            qm.Prefetch(using="dense", query=dense, limit=20, filter=condition),
            qm.Prefetch(
                using="bm25", query=sparse(question), limit=20, filter=condition
            ),
        ]
        if diagnostics is not None:
            for part in both:
                points = self.client.query_points(
                    self.index["collection"],
                    using=part.using,
                    query=part.query,
                    query_filter=condition,
                    limit=20,
                    with_payload=["doc_id"],
                ).points
                diagnostics[part.using] = [p.payload["doc_id"] for p in points]
        client = self.client
        if deadline is not None:
            timeout = deadline.remaining("search", 3)
            if timeout < 3:
                client = QdrantClient(url=URL, timeout=timeout)
        try:
            found = client.query_points(
                self.index["collection"],
                prefetch=both,
                query=qm.FusionQuery(fusion=qm.Fusion.RRF),
                limit=20,
                with_payload=True,
                timeout=3 if client is self.client else None,
            )
        finally:
            if client is not self.client:
                client.close()
        if deadline is not None:
            deadline.remaining("search", 3)
        return [dict(item.payload, score=item.score) for item in found.points]
