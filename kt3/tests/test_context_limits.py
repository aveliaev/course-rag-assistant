"""Переполнение контекста: лимиты истории, источников и полного запроса к модели."""

import json
import unittest
from unittest.mock import Mock

from fkn_assistant.applications.planner import MODEL
from fkn_assistant.model_client import Completion
from fkn_assistant.rag import Exhausted, Rag

TOTAL = 2900
SOURCES = 2000
HISTORY_AND_INPUT = 400
FRAMING = 80
NOW = "2026-10-27T10:00:00+03:00"
PROFILE = dict(
    id="fixture",
    is_synthetic=True,
    status="studying",
    level="Бакалавриат",
    educational_program="ПМИ",
    faculty="ФКН",
    campus="Москва",
    admission_year=2024,
    course=3,
)


def hit(number):
    """Создаёт фрагмент с уникальной меткой, по которой его видно в запросе к модели."""
    return {
        "title": "Правила",
        "doc_id": f"doc-{number}",
        "clause_id": str(number),
        "version": "2026",
        "text": f"<source-{number}>",
        "source_url": "https://www.hse.ru/",
        "path": "fixture",
        "citation_id": f"doc-{number}:1",
        "score": 1,
    }


class SizedClient:
    """Заменяет токенизатор заданными размерами и сохраняет отправленный запрос."""

    def __init__(self, system, question, history, sources, citations=("S1",)):
        """Принимает размеры частей в порядке, в котором их считает Rag.generate."""
        self.sizes = [system, question, *history, *sources]
        self.sent = []
        self.text = json.dumps(
            {"status": "answer", "answer": "Ответ", "citations": list(citations)}
        )

    def count_tokens(self, model, pieces, deadline):
        """Возвращает размеры и ловит расхождение порядка или числа частей."""
        assert len(pieces) == len(self.sizes), (len(pieces), len(self.sizes))
        return list(self.sizes)

    def generate(self, messages, options, deadline, *, timeout):
        """Сохраняет сообщения вместо обращения к GigaChat."""
        self.sent.append(messages)
        return Completion(self.text, MODEL, {}, "stop", "fixture")


class ContextLimitTests(unittest.TestCase):
    def generate(self, *, system=500, question=50, history=(), sources=(100,), **kw):
        """Запускает генерацию с заданными размерами и возвращает ответ, след и запрос."""
        client = SizedClient(system, question, history, sources, **kw)
        app = Rag(None, client, threshold=0.5, reference_only=True, final=True)
        trace = {}
        steps = Mock(log=[])
        answer = None
        try:
            answer = app.generate(
                "Как оформить справку?",
                PROFILE,
                NOW,
                [(f"<question-{i}>", f"<answer-{i}>") for i in range(len(history))],
                [hit(i) for i in range(1, len(sources) + 1)],
                steps,
                trace,
                Mock(remaining=Mock(return_value=10)),
            )
        finally:
            self.client, self.trace = client, trace
        return answer

    def total(self):
        """Складывает весь учтённый вход вместе с резервом на разметку."""
        budget = self.trace["input_budget"]
        return sum(
            budget[k]
            for k in ("system", "input", "history", "sources", "framing_reserve")
        )

    def user_text(self):
        """Возвращает текст сообщения студента, который ушёл в модель."""
        (messages,) = self.client.sent
        return messages[1]["content"]

    def test_oldest_history_is_dropped_first(self):
        """Длинная история сокращается с начала, последняя реплика и источник остаются."""
        self.generate(history=(150, 150, 150, 150, 150))
        text = self.user_text()
        self.assertEqual(self.trace["input_budget"]["history"], 300)
        for i in range(3):
            self.assertNotIn(f"<question-{i}>", text)
        for i in (3, 4):
            self.assertIn(f"<question-{i}>", text)
        self.assertIn("<source-1>", text)

    def test_huge_turn_in_history_does_not_block_answer(self):
        """Одна огромная прошлая реплика отбрасывается, новый вопрос получает ответ."""
        answer = self.generate(history=(50_000,))
        self.assertEqual(answer["status"], "answer")
        self.assertNotIn("<question-0>", self.user_text())
        self.assertLessEqual(self.total(), TOTAL)

    def test_least_relevant_sources_are_dropped(self):
        """Пять больших фрагментов сокращаются с конца до лимита источников."""
        self.generate(sources=(600,) * 5)
        text = self.user_text()
        self.assertEqual(self.trace["input_budget"]["sources"], 1800)
        self.assertEqual(self.trace["input_budget"]["dropped_sources"], 2)
        for i in (1, 2, 3):
            self.assertIn(f"<source-{i}>", text)
        for i in (4, 5):
            self.assertNotIn(f"<source-{i}>", text)

    def test_citation_of_dropped_source_is_rejected(self):
        """Ссылка на фрагмент, который не вошёл в контекст, не доходит до студента."""
        answer = self.generate(sources=(600,) * 5, citations=("S4",))
        self.assertEqual(answer["status"], "refuse")
        self.assertEqual(answer["citations"], [])
        self.assertEqual(
            self.trace["validation_error"]["reason"], "citation_out_of_context"
        )

    def test_exact_limits_are_allowed(self):
        """Ровно 2 000 токенов источников и 2 900 всего проходят без сокращения."""
        system = TOTAL - SOURCES - FRAMING - 50
        self.generate(system=system, sources=(1000, 1000))
        self.assertEqual(self.total(), TOTAL)
        self.assertEqual(self.trace["input_budget"]["dropped_sources"], 0)

    def test_one_token_over_each_limit_is_trimmed(self):
        """Один лишний токен сокращает контекст по каждому из трёх лимитов."""
        self.generate(sources=(1000, 1001))
        self.assertEqual(self.trace["input_budget"]["dropped_sources"], 1)
        self.generate(system=TOTAL - SOURCES - FRAMING - 49, sources=(1000, 1000))
        self.assertEqual(self.trace["input_budget"]["dropped_sources"], 1)
        self.generate(question=50, history=(HISTORY_AND_INPUT - 49,))
        self.assertEqual(self.trace["input_budget"]["history"], 0)

    def test_no_model_call_when_nothing_fits(self):
        """Если не входит ни один источник или сам вопрос, модель не вызывается."""
        for sizes in (
            dict(sources=(2001,)),
            dict(system=2800, question=100),
            dict(question=3000, history=(100,)),
        ):
            with self.subTest(sizes), self.assertRaises(Exhausted) as error:
                self.generate(**sizes)
            self.assertEqual(str(error.exception), "context_limit")
            self.assertEqual(self.client.sent, [])

    def test_limits_hold_for_mixed_sizes(self):
        """Любой отправленный запрос укладывается во все лимиты."""
        sent = 0
        for system in (300, 900, 1500):
            for question in (20, 390, 800):
                for old in (0, 200, 5000):
                    for source in (50, 450, 1100, 2500):
                        sizes = dict(
                            system=system,
                            question=question,
                            history=(old,) * 5,
                            sources=(source,) * 5,
                        )
                        with self.subTest(sizes):
                            try:
                                self.generate(**sizes)
                            except Exhausted:
                                self.assertEqual(self.client.sent, [])
                                continue
                            sent += 1
                            budget = self.trace["input_budget"]
                            self.assertLessEqual(self.total(), TOTAL)
                            self.assertLessEqual(budget["sources"], SOURCES)
                            if budget["history"]:
                                self.assertLessEqual(
                                    budget["history"] + budget["input"],
                                    HISTORY_AND_INPUT,
                                )
        self.assertGreater(sent, 0)


class TurnOverflowTests(unittest.TestCase):
    def turn(self, question, sources):
        """Выполняет полный ход без базы данных с поиском, который вернул фрагменты."""
        self.search = Mock()
        self.search.linked_syllabus.return_value = None
        self.search.retrieve.return_value = [
            hit(i) for i in range(1, len(sources) + 1)
        ]
        self.client = SizedClient(500, 50, (), sources)
        app = Rag(self.search, self.client, threshold=0.5, reference_only=True)
        return app.turn("test", "test", PROFILE, question, NOW)

    def test_overflow_returns_refusal(self):
        """Студент получает понятный отказ, а в след записывается причина."""
        answer, trace = self.turn("Где опубликованы правила?", (2500,))
        self.assertEqual(answer["status"], "refuse")
        self.assertEqual(answer["answer"], "Не удалось уместить источники в контекст.")
        self.assertEqual(trace["error"], {"stage": "budget", "code": "context_limit"})
        self.assertEqual(self.client.sent, [])

    def test_question_over_2000_characters_stops_before_search(self):
        """Вопрос длиннее 2 000 символов отклоняется до поиска и модели."""
        answer, _ = self.turn("а" * 2001, (100,))
        self.assertEqual(answer["status"], "refuse")
        self.search.retrieve.assert_not_called()
        self.assertEqual(self.client.sent, [])
        answer, _ = self.turn("а" * 2000, (100,))
        self.assertEqual(answer["status"], "answer")


if __name__ == "__main__":
    unittest.main()
