import unittest
from datetime import datetime

from fkn_assistant.applications.eligibility import can_apply
from fkn_assistant.applications.forms import extract
from fkn_assistant.rag_answer import RagAnswer, normalize_reply
from fkn_assistant.retrieval.answer_policy import select_evidence
from fkn_assistant.retrieval.ranking import rerank


class CandidateTests(unittest.TestCase):
    def test_personal(self):
        """Проверяет право действующего студента запрашивать документ для себя."""
        profile = {"status": "studying"}
        for text in [
            "за мою подругу",
            "для моего друга",
            "на другого студента",
            "for my sister",
            "от имени одногруппника",
            "for another student",
        ]:
            self.assertFalse(can_apply(profile, text), text)
        self.assertTrue(can_apply(profile, "для работодателя"))
        self.assertFalse(can_apply({"status": "leave"}, "для визы"))

    def test_language(self):
        """Проверяет извлечение указанного языка справки до валидации полей."""
        self.assertEqual(
            extract("enrollment_certificate", "на немецком", datetime.now())[
                "language"
            ],
            "de",
        )

    def test_normalize(self):
        """Проверяет нормализацию частичного ответа и отсутствующих ссылок при отказе или
        уточнении.
        """
        for key in ("refuse", "clarify"):
            obj = RagAnswer.from_response(
                normalize_reply('{"status":"' + key + '","answer":"OK"}')
            )
            self.assertEqual(obj.citations, [])
        self.assertEqual(
            RagAnswer.from_response(
                normalize_reply('{"status":"partial","answer":"OK","citations":["S1"]}')
            ).status,
            "answer_partial",
        )

    def test_syllabus(self):
        """Проверяет выбор программы по названию, отклонение чужого года и уточнение
        неоднозначности.
        """
        h = dict(
            doc_id="a",
            doc_kind="syllabus",
            title="«Экономика»",
            academic_year="2026/2027",
            clause_id="Промежуточная аттестация",
            score=0.5,
        )
        query = "Формула по экономике?"
        self.assertEqual(select_evidence(query, None, None, [h], False), ([h], None))
        for period, hits in [("2024/2025", [h]), (None, [h, dict(h, doc_id="b")])]:
            context, answer = select_evidence(query, period, None, hits, False)
            self.assertFalse(context)
            self.assertIn(answer["status"], ["clarify", "refuse"])
        self.assertEqual(rerank(query, [dict(h, title="«География»"), h])[0], h)
