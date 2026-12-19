import json
import unittest
from unittest.mock import Mock

from fkn_assistant.model_client import ApiError, Completion, Deadline
from fkn_assistant.rag import Rag
from fkn_assistant.retrieval.rewrite import rewrite


def completion(text):
    """Собирает тестовый ответ модели для этапа переформулировки."""
    return Completion(text, "fixture", {"total_tokens": 12}, "stop", "test")


class RewriteTests(unittest.TestCase):
    def test_protected_meaning(self):
        """Проверяет сохранение адресата, отрицаний, ссылок и других деталей вопроса."""
        examples = [
            (
                "Где взять бумагу, что я здесь учусь?",
                "Как получить справку об обучении?",
                True,
            ),
            (
                "Справка не для визы, а для работодателя",
                "Справка не для работодателя, а для визы",
                False,
            ),
            (
                "Для работодателя, не для визы",
                "Справка для работодателя, не для визы",
                True,
            ),
            ("Какая у меня формула оценки?", "Формула оценки в 2025/26", False),
            ("Я изучал курс на ПИ в 2024/25", "Курс на ПМИ в 2024/25", False),
            (
                "How do I get proof of enrollment?",
                "How to obtain an enrollment certificate?",
                True,
            ),
            ("How do I get proof of enrollment?", "Как получить справку?", False),
        ]
        for question, candidate, valid in examples:
            with self.subTest(question=question, candidate=candidate):
                client = Mock()
                client.generate.return_value = completion(
                    json.dumps({"search_query": candidate})
                )
                trace = {}
                self.assertEqual(
                    rewrite(client, question, Deadline(15), trace),
                    candidate if valid else question,
                )
                self.assertEqual(trace["fallback"] is None, valid)

    def test_pipeline_and_fallback(self):
        """Проверяет отправку переформулировки в поиск и возврат к исходному вопросу при сбое."""
        question = "Я изучал предмет в 2025/26. Где взять бумагу?"
        rewritten = "Я изучал предмет в 2025/26. Как получить справку?"
        for first, expected in [
            (completion(json.dumps({"search_query": rewritten})), rewritten),
            (completion("invalid"), question),
            (completion('{"search_query":""}'), question),
            (completion(json.dumps({"search_query": "a" * 501})), question),
            (ApiError("chat", 500), question),
            (TimeoutError(), question),
        ]:
            with self.subTest(first=first):
                client = Mock()
                client.generate.side_effect = [
                    first,
                    completion(
                        '{"status":"answer","answer":"Ответ","citations":["S1"]}'
                    ),
                ]
                client.count_tokens.return_value = [10, 10, 10]
                search = Mock()
                search.linked_syllabus.return_value = None
                search.retrieve.return_value = [
                    {
                        "title": "ПУД",
                        "doc_id": "x",
                        "clause_id": "1",
                        "version": "1",
                        "text": "факт",
                        "source_url": "https://example.org",
                        "path": "x.md",
                        "citation_id": "x:1",
                        "score": 1,
                    }
                ]
                profile = {
                    "id": "x",
                    "is_synthetic": True,
                    "educational_program": "ПИ",
                    "faculty": "ФКН",
                    "campus": "Москва",
                    "level": "Бакалавриат",
                    "course": 1,
                    "admission_year": 2025,
                    "status": "student",
                }
                app = Rag(search, client, reference_only=True, rewrite_query=True)
                answer, trace = app.turn(
                    "dev", "session", profile, question, "2026-10-27T12:00:00+03:00"
                )
                self.assertEqual(
                    search.retrieve.call_args.args[:3], (expected, profile, "2025/2026")
                )
                prompt = client.generate.call_args.args[0][1]["content"].splitlines()[0]
                self.assertEqual(json.loads(prompt)["question"], question)
                self.assertEqual(answer["status"], "answer")
                self.assertEqual(trace["calls"], 2)
                self.assertEqual(
                    trace["rewrite"]["fallback"] is None, expected == rewritten
                )

    def test_short_budget(self):
        """Проверяет пропуск модельного вызова при недостатке времени."""
        client = Mock()
        trace = {}
        self.assertEqual(rewrite(client, "question", Deadline(1), trace), "question")
        self.assertEqual(trace["fallback"], "insufficient_time")
        client.generate.assert_not_called()
