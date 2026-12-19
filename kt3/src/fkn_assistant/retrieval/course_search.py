"""Search strategy used only by the candidate. Keep the calibrated baseline intact."""

from qdrant_client import models as qm

from fkn_assistant.retrieval.ranking import (
    expand,
    is_course,
    rerank,
    stems,
    title_terms,
)
from fkn_assistant.retrieval.search import Search, eq


class CourseSearch(Search):
    def related_regulations(self, original, hint, profile, period, deadline):
        """Перефразировка расширяет только текст поиска. Область действия задаёт исходный вопрос."""
        scope = self.filters(original, profile, period)
        condition = qm.Filter(must=[scope, eq("doc_kind", "regulation")])
        return self._rank(hint, condition, deadline)

    def retrieve(self, question, profile, period, deadline=None):
        """Расширяет запрос, ранжирует кандидатов и ищет раздел аттестации внутри подходящей
        программы.
        """
        linked = self.linked_syllabus(question)
        course = is_course(question) or bool(linked)
        filters = self.filters(
            question, profile, period, discovery=course and not period and not linked
        )
        query = (question + " " + expand(question)).strip()
        hits = rerank(query, self._rank(query, filters, deadline))
        if not hits or not course:
            return hits
        focus = stems(query)
        best = next(
            (
                h
                for h in hits[:5]
                if h["doc_kind"] == "syllabus"
                and (
                    linked
                    and h["doc_id"] == linked[0]
                    or not linked
                    and focus & title_terms(h)
                )
            ),
            None,
        )
        if best is None:
            return hits
        doc = best["doc_id"]
        # Find the assessment clause within the already admissible document.
        if deadline:
            deadline.remaining("search", 3)
        points, _ = self.client.scroll(
            self.index["collection"],
            scroll_filter=qm.Filter(
                must=[
                    filters,
                    eq("doc_id", doc),
                    eq("clause_id", "Промежуточная аттестация"),
                ]
            ),
            limit=3,
            with_payload=True,
            with_vectors=False,
        )
        if deadline:
            deadline.remaining("search", 3)
        priority = [dict(p.payload, score=best["score"]) for p in points]
        used = {h["citation_id"] for h in priority}
        return (priority + [h for h in hits if h["citation_id"] not in used])[:20]
