"""Проверки подбора контекста мобильного чата на вымышленных документах."""

import json
import unittest
from unittest.mock import Mock

from fkn_assistant.config import PROFILE_CONTEXT
from fkn_assistant.model_client import Completion
from fkn_assistant.rag import FINAL_PROMPT, Rag
from fkn_assistant.retrieval.detailed_sources import INSTRUCTIONS, detailed_evidence


def passage(document, number, text):
    """Формирует фрагмент вымышленного документа с проверяемым адресом и версией."""
    return dict(
        title="Порядок посещения",
        doc_kind="regulation",
        doc_id=document,
        clause_id=f"п. {number}",
        version="2025",
        citation_id=f"{document}:{number}",
        score=0.7,
        source_url=f"https://example.org/{document}",
        path=f"rules/{document}.docx",
        text=text,
    )


class DetailedEvidenceTests(unittest.TestCase):
    def setUp(self):
        """Собирает выдачу с общим положением и отдельным документом с условиями."""
        self.question = "Какие документы для бронирования 7 мест в читальном зале?"
        self.general = [
            passage("guide", n, f"{n}. Для бронирования мест доступен сайт.")
            for n in range(1, 7)
        ]
        self.details = passage(
            "groups",
            8,
            "При бронировании 7 мест нужны документы: заявление; список; согласие.",
        )

    def test_details_without_replacing_primary_source(self):
        """Проверяет выбор дополнительного документа без подмены первичного источника."""
        hits = self.general + [self.details]
        selected = detailed_evidence(self.question, hits)
        self.assertEqual(selected[:2], [hits[0], self.details])
        self.assertEqual(len(selected), 5)
        self.assertEqual(hits, self.general + [self.details])
        self.assertTrue(all(hit in hits for hit in selected))

    def test_syllabus_keeps_its_order(self):
        """Сохраняет приоритет версий ПУД, выбранных политикой курса."""
        course = [h | {"doc_kind": "syllabus"} for h in self.general]
        self.assertEqual(detailed_evidence(self.question, course), course)

    def test_inherited_word_list_number_is_not_a_citation(self):
        """Номер предыдущего пункта не должен попадать ни в запрос модели, ни в карточку."""
        self.details["clause_id"] = "8.9."
        answer, trace, client = self.turn(detailed=True)
        self.assertEqual(answer["citations"][0]["clause_id"], "")
        self.assertEqual(
            answer["citations"][0]["citation_id"], self.details["citation_id"]
        )
        self.assertEqual(trace["context"][1]["text"], self.details["text"])
        self.assertNotIn("8.9.", client.generate.call_args.args[0][1]["content"])
        self.assertEqual(self.details["clause_id"], "8.9.")
        anchor = self.details | {"text": "8.9. Проверяйте срок действия билета."}
        self.assertEqual(detailed_evidence(self.question, [anchor]), [anchor])
        mixed = anchor | {"text": anchor["text"] + " 8.10.При себе иметь паспорт."}
        self.assertEqual(detailed_evidence(self.question, [mixed])[0]["clause_id"], "")

    def turn(self, *, citation="S2", detailed=False, threshold=0.5):
        """Проверяет одиночный ход Final с локальными дублёрами модели и поиска."""
        search = Mock()
        search.linked_syllabus.return_value = None
        search.retrieve.return_value = self.general + [self.details]
        client = Mock()
        client.count_tokens.side_effect = lambda model, data, deadline: [10] * len(data)
        client.generate.return_value = Completion(
            json.dumps(dict(status="answer", answer="Список.", citations=[citation])),
            "test",
            {},
            "stop",
            "fixture",
        )
        profile = dict.fromkeys(PROFILE_CONTEXT, "test") | {
            "id": "test",
            "is_synthetic": True,
        }
        rag = Rag(search, client, threshold=threshold, final=True, reference_only=True)
        answer, trace = rag.turn(
            "test",
            "one",
            profile,
            self.question,
            "2027-01-03T11:00:00+03:00",
            detailed_sources=detailed,
        )
        return answer, trace, client

    def test_prompt_and_citation_mapping(self):
        """Привязывает метку к реальному месту в контексте и сверяет подсчёт токенов."""
        answer, trace, client = self.turn(detailed=True)
        self.assertEqual(answer["citations"][0]["doc_id"], "groups")
        self.assertEqual(trace["context"][1], self.details)
        messages = client.generate.call_args.args[0]
        self.assertEqual(messages[0]["content"], FINAL_PROMPT + INSTRUCTIONS)
        self.assertEqual(
            messages[0]["content"], client.count_tokens.call_args.args[1][0]
        )
        self.assertIn(self.details["text"], messages[1]["content"])

    def test_reference_run_is_unchanged(self):
        """Сохраняет базовую выдачу и запрос экспериментов без мобильного флага."""
        answer, trace, client = self.turn()
        self.assertEqual(answer["citations"][0]["doc_id"], "guide")
        self.assertEqual(trace["context"], self.general[:5])
        self.assertEqual(client.generate.call_args.args[0][0]["content"], FINAL_PROMPT)

    def test_rejects_bad_reference_and_low_confidence(self):
        """Даже хороший лексический матч не отменяет проверку порога или ссылки."""
        answer, trace, _ = self.turn(citation="S6", detailed=True)
        self.assertEqual(answer["status"], "refuse")
        self.assertFalse(trace["model_schema_and_citations_ok"])
        answer, _, client = self.turn(detailed=True, threshold=0.9)
        self.assertEqual(answer["status"], "refuse")
        client.generate.assert_not_called()
