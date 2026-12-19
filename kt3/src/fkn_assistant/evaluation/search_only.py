"""Reference variant with the same filters and forms, using a source excerpt as the answer."""

from fkn_assistant.rag import Rag
from fkn_assistant.responses import result


class SearchOnly(Rag):
    def __init__(self, search, threshold):
        """Создаёт вариант без генератора с общими правилами и заданным порогом поиска."""
        super().__init__(search, None, threshold=threshold)

    def generate(self, text, profile, now, history, hits, steps, trace, deadline):
        """Возвращает фрагмент первого источника с его реквизитами вместо вызова модели."""
        steps.take("quote")
        hit = hits[0]
        trace["context"] = [hit]
        answer = result("answer_partial", "rag_answer", hit["text"][:740])
        answer["citations"] = [
            {
                key: hit[key]
                for key in (
                    "doc_id",
                    "clause_id",
                    "version",
                    "source_url",
                    "path",
                    "citation_id",
                )
            }
        ]
        return answer
