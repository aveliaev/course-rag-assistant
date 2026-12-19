import json
import unittest
from unittest.mock import Mock
from uuid import uuid4

from fkn_assistant.api.mobile import MobileGateway, source_link
from fkn_assistant.applications.forms import with_rules
from fkn_assistant.config import PROFILE_CONTEXT
from fkn_assistant.model_client import Completion
from fkn_assistant.providers.gigachat import MODEL
from fkn_assistant.rag import Rag
from fkn_assistant.responses import result


class MobileTests(unittest.TestCase):
    def setUp(self):
        """Готовит реальный Final с тестовыми зависимостями и отдельной сессией чата."""
        self.session = str(uuid4())
        self.profile = dict.fromkeys(PROFILE_CONTEXT, "demo") | {
            "id": "demo-student-001",
            "is_synthetic": True,
        }
        self.sandbox = Mock()
        self.sandbox.handle.return_value = None
        self.sandbox.history.return_value = []
        self.search = Mock()
        self.search.linked_syllabus.return_value = None
        self.search.retrieve.return_value = [
            dict(
                title="Правила",
                doc_kind="regulation",
                doc_id="doc",
                clause_id="п. 3",
                version="2026",
                citation_id="doc:1",
                score=1.0,
                source_url="https://www.hse.ru/rules",
                path="/private/doc",
                text="Порядок подачи апелляции.",
            )
        ]
        self.client = Mock()
        self.client.count_tokens.side_effect = lambda model, pieces, deadline: [
            10
        ] * len(pieces)
        rag = Rag(self.search, self.client, sandbox=self.sandbox, final=True)
        self.gateway = MobileGateway(rag, self.profile)

    def select(self, name, query):
        """Сценарий решения GigaChat из одного шага и завершения."""
        self.client.choose_tool.side_effect = [
            {
                "role": "assistant",
                "content": "",
                "function_call": {
                    "name": name,
                    "arguments": {"query": query},
                },
            },
            None,
        ]

    def send(self, **body):
        """Передаёт JSON выбранного хода мобильному шлюзу без запуска HTTP-сервера."""
        payload = {"session_id": self.session} | body
        return self.gateway.post("/api/chat", json.dumps(payload).encode())

    def answer(self, citation):
        """Возвращает результат проверки ответа модели с заданной меткой источника."""
        self.client.generate.return_value = Completion(
            json.dumps(
                dict(status="answer", answer="См. порядок.", citations=[citation])
            ),
            MODEL,
            {},
            "stop",
            "fixture",
        )
        self.select("search_documents", "Как подать апелляцию?")
        status, reply = self.send(question="Как подать апелляцию?")
        self.assertEqual(status, 200)
        return reply

    def test_render_one_source_per_section(self):
        """Скрывает метки подтверждённых фрагментов, сохраняя номера кабинетов и разные разделы."""
        first = self.search.retrieve.return_value[0]
        self.search.retrieve.return_value = [
            first,
            first | {"citation_id": "doc:2"},
            first | {"citation_id": "doc:3", "clause_id": "п. 5"},
        ]
        self.client.generate.return_value = Completion(
            json.dumps(
                dict(
                    status="answer",
                    answer="Заявку примут в S2 [S1, S2]. Срок указан ниже (п. S3).",
                    citations=["S1", "S2", "S3"],
                )
            ),
            MODEL,
            {},
            "stop",
            "fixture",
        )
        self.select("search_documents", "Как подать заявку?")
        _, reply = self.send(question="Как подать заявку?")
        self.assertEqual(reply["text"], "Заявку примут в S2. Срок указан ниже.")
        self.assertEqual([s["clause"] for s in reply["sources"]], ["п. 3", "п. 5"])

    def test_final_pipeline_and_public_citation(self):
        """Сверяет выбор модели, изоляцию истории и публичные поля ссылки на документ."""
        self.assertEqual(
            self.answer("S1"),
            {
                "status": "answer",
                "text": "См. порядок.",
                "sources": [
                    {
                        "title": "Правила",
                        "clause": "п. 3",
                        "version": "2026",
                        "url": "https://www.hse.ru/rules",
                    }
                ],
            },
        )
        self.assertEqual(self.client.generate.call_args.args[1]["model"], MODEL)
        self.assertEqual(
            self.sandbox.history.call_args.args[0],
            ("ios-demo", self.session, self.profile["id"]),
        )

    def test_rejects_unverified_model_answer(self):
        """Проверяет отказ Final при цитате, отсутствующей в переданном контексте."""
        reply = self.answer("S5")
        self.assertEqual(reply["status"], "refuse")
        self.assertEqual(reply["sources"], [])
        self.assertNotIn("См. порядок.", reply["text"])

    def test_draft_requires_explicit_button(self):
        """Исключает отправку до нажатия кнопки с токеном нужной версии карточки."""
        draft_id = str(uuid4())
        self.sandbox.handle.return_value = with_rules(
            result(
                "draft_ready",
                "enrollment_certificate",
                "Проверь данные",
                {"copies": 1, "student_id": self.profile["id"]},
                draft_id=draft_id,
                revision=2,
                confirmation="nonce",
            ),
            ["confirmation"],
        )
        self.select("prepare_certificate", "Справка об обучении на русском")
        _, reply = self.send(question="Справка об обучении на русском")
        self.assertIsNone(self.sandbox.handle.call_args.args[4])
        self.assertEqual(reply["draft"]["fields"], {"copies": "1"})
        self.assertEqual(reply["sources"], [])
        event = dict(action="confirm", draft_id=draft_id, revision=2)
        self.assertEqual(self.send(button=event)[0], 422)
        self.sandbox.handle.assert_called_once()
        event["confirmation"] = reply["draft"]["confirmation"]
        self.sandbox.handle.return_value = result(
            "submitted", "enrollment_certificate", "Принято", number="1"
        )
        _, reply = self.send(button=event)
        self.assertEqual(reply["number"], "1")
        self.assertNotIn("draft", reply)
        self.assertEqual(self.sandbox.handle.call_args.args[4], event)
        self.client.generate.assert_not_called()

    def test_rejects_invalid_or_ambiguous_requests(self):
        """Проверяет запрет подмены профиля и неоднозначных запросов до вызова сервисов."""
        button = dict(action="cancel", draft_id=str(uuid4()), revision=1)
        for body in [
            {},
            {"question": " "},
            {"question": "x" * 2001},
            {"question": "x", "profile": {}},
            {"question": "x", "session_id": "bad"},
            {"question": "x", "button": button},
        ]:
            self.assertEqual(self.send(**body)[0], 422)
        self.sandbox.handle.assert_not_called()
        self.assertEqual(self.gateway.post("/other", b"{}")[0], 404)
        with self.assertRaises(ValueError):
            MobileGateway(Mock(), {"is_synthetic": False})

    def test_only_hse_links(self):
        """Исключает подмену домена, открытый HTTP и локальные файлы из ссылок чата."""
        for url in [
            "https://hse.ru.fake.org",
            "http://hse.ru",
            "https://hse.ru@fake.org",
            "file:///tmp/x",
            "https://[",
            None,
        ]:
            self.assertIsNone(source_link(url))
