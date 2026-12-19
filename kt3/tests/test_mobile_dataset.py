"""Проверки наборов и журнала мобильного чата без модели, базы и Связки ключей."""

import json
import unittest
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from fkn_assistant.evaluation import mobile


class MobileDatasetTests(unittest.TestCase):
    def test_questions_only(self):
        """Сверяет все 60 реплик с файлами, исключая подсказки для выбора инструмента."""
        questions = set()
        for name, count in (("regression-10", 10), ("independent-50", 50)):
            with self.subTest(dataset=name):
                raw = (mobile.REPO / "dataset" / f"{name}.jsonl").read_bytes()
                cases, digest = mobile.read_cases(name)
                self.assertEqual(digest, sha256(raw).hexdigest())
                self.assertEqual(len(cases), count)
                self.assertEqual(len({case["id"] for case in cases}), count)
                for case, line in zip(cases, raw.splitlines(), strict=True):
                    source = json.loads(line)
                    self.assertTrue(source["expected"].strip())
                    self.assertEqual(
                        case,
                        {k: source[k] for k in ("id", "student", "chat", "question")},
                    )
                    question = " ".join(case["question"].casefold().split())
                    self.assertNotIn(question, questions)
                    questions.add(question)

    def test_card_redaction(self):
        """Вместо секрета подтверждения сохраняется только возможность нажать кнопку."""
        card = dict(
            route="temp_pass",
            draft_id="uuid",
            fields={"building": "DEMO_A", "student_id": "id", "email": "private"},
        )
        for token in ("secret", None):
            self.assertEqual(
                mobile.public_card(card | {"confirmation": token}),
                dict(
                    route="temp_pass",
                    confirmable=bool(token),
                    fields={"building": "DEMO_A"},
                ),
            )

    def test_fresh_output_and_isolated_dialogues(self):
        """Сравнивает сессии по пользователю и чату и запрещает повторный запуск поверх журнала."""
        rows = [
            dict(id=str(n), student=user, chat=chat, question=f"Реплика {n}")
            for n, (user, chat) in enumerate(
                [("a", "x"), ("a", "x"), ("a", "y"), ("b", "x")]
            )
        ]
        rag = Mock(threshold=0.5)
        rag.client.key = rag.client.access_token = None
        rag.search.index = {"collection": "test"}
        rag.sandbox.db.execute.return_value.fetchone.return_value = (0,)
        with (
            TemporaryDirectory() as tmp,
            patch.object(mobile, "os", environ={}),
            patch.object(mobile, "snapshot", return_value='[{"is_synthetic":true}]'),
            patch.object(mobile, "read_cases", return_value=(rows, "digest")),
            patch.object(mobile, "MobileGateway") as gateway,
            patch.object(mobile.time, "sleep"),
            patch("builtins.print"),
        ):
            gateway.return_value.agenda.tasks.list.return_value = []
            gateway.return_value.post.return_value = (200, {"status": "answer"})
            output = Path(tmp) / "run.jsonl"
            mobile.run_cases(rag, "independent-50", output)
            owners = [c.args[1]["id"] for c in gateway.call_args_list]
            self.assertEqual(len(owners), 2)
            self.assertNotEqual(*owners)
            payloads = [
                json.loads(c.args[1]) for c in gateway.return_value.post.call_args_list
            ]
            self.assertEqual(
                [p["question"] for p in payloads], [r["question"] for r in rows]
            )
            sessions = [p["session_id"] for p in payloads]
            self.assertEqual(sessions[0], sessions[1])
            self.assertEqual(len(set(sessions)), 3)
            self.assertEqual(len({p["request_id"] for p in payloads}), 4)
            original = output.read_bytes()
            with self.assertRaises(FileExistsError):
                mobile.run_cases(rag, "independent-50", output)
            self.assertEqual(output.read_bytes(), original)
            rag.client.authenticate.assert_called_once()
