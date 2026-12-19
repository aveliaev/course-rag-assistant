"""Offline replay: record with fake dependencies, then replay without network."""

import json
import socket
import tempfile
import unittest
from pathlib import Path

import psycopg

from fkn_assistant.evaluation import replay as rp
from fkn_assistant.model_client import ApiError, Completion
from fkn_assistant.rag import Rag
from fkn_assistant.responses import result

PROFILE = {
    "id": "demo-student-001",
    "is_synthetic": True,
    "full_name": "Тестова Анна Сергеевна",
    "educational_program": "Прикладная математика и информатика",
    "faculty": "ФКН",
    "campus": "Москва",
    "level": "бакалавриат",
    "course": 2,
    "admission_year": 2025,
    "status": "студент",
}


def hit(i, kind="page", title="Академический отпуск", score=0.9, year=None):
    """Строит фрагмент документа с устойчивой меткой для тестов воспроизведения."""
    return {
        "citation_id": f"doc{i}:1",
        "doc_id": f"doc{i}",
        "clause_id": "1",
        "version": "2026-10-03",
        "score": score,
        "title": title,
        "text": f"Фрагмент {i} о порядке оформления.",
        "doc_kind": kind,
        "academic_year": year,
        "source_url": f"https://example.test/{i}",
        "path": f"pages/doc{i}.md",
    }


class FakeSearch:
    def __init__(self, hits=None, fail=False):
        """Выбирает тестовые фрагменты и режим имитации сбоя поиска."""
        self.hits, self.fail = hits or [hit(1), hit(2)], fail

    def linked_syllabus(self, text):
        """Имитирует отсутствие прямой ссылки на дисциплину."""
        return None

    def retrieve(self, question, profile, period, deadline=None):
        """Возвращает копии фрагментов или воспроизводит ошибку поискового сервиса."""
        if self.fail:
            raise ApiError("search", "search_unavailable")
        return [dict(h) for h in self.hits]


class FakeClient:
    def __init__(self, reply):
        """Запоминает ответ для последующей имитации модели."""
        self.reply = reply

    def count_tokens(self, model, pieces, deadline):
        """Оценивает размеры частей запроса по длине строк."""
        return [max(1, len(p) // 4) for p in pieces]

    def generate(self, messages, options, deadline, *, timeout):
        """Создаёт результат генерации с фиксированным расходом токенов."""
        return Completion(
            text=json.dumps(self.reply, ensure_ascii=False),
            model="GigaChat-fixture",
            usage={"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
            finish_reason="stop",
            request_id="fixture-1",
        )


class FakeSandbox:
    """In-memory state store with a submission counter."""

    def __init__(self):
        """Создаёт пустое хранилище истории и счётчик отправок."""
        self.pairs, self.submissions = {}, 0

    def handle(self, key, profile, now, text, button=None, schedule_down=False, fail_submit=False, deadline=None, **kw):
        """Имитирует подготовку справки и увеличивает счётчик при подтверждении."""
        if button and button.get("action") == "confirm":
            self.submissions += 1
            return result("submitted", "enrollment_certificate", "Заявка отправлена.", application_id="APP-1")
        if "справк" in text.lower():
            return result(
                "draft_ready",
                "enrollment_certificate",
                "Проверь черновик и подтверди отправку.",
                fields={"full_name": profile["full_name"], "language": "ru"},
                draft_id="draft-1",
                revision=1,
                confirmation="secret-confirmation-token",
            )
        return None

    def history(self, key, clock, deadline=None):
        """Возвращает копию сохранённых реплик выбранной сессии."""
        return list(self.pairs.get(key, []))

    def remember(self, key, clock, question, answer, deadline=None):
        """Добавляет вопрос и ответ в тестовую историю по ключу сессии."""
        self.pairs.setdefault(key, []).append((question, answer))


ANSWER = {"status": "answer", "answer": "Подай заявление в учебный офис.", "citations": ["S1"]}


def record(search, client, sandbox, steps, variant="final", profile=PROFILE, space="space-1"):
    """Записывает последовательность тестовых ходов с указанными зависимостями."""
    app = Rag(search, client, sandbox=sandbox, threshold=0.5, final=variant == "final")
    tape = rp.Tape(rp.Redactor(profile))
    rp.attach(app, tape)
    turns, previous = [], None
    for i, (text, button) in enumerate(steps):
        if button:
            button = {k: previous.get(k) for k in ("draft_id", "revision", "confirmation")} | {"action": button}
        previous, _, turn = rp.record_turn(
            app, tape, space, "dialog", profile, text, f"2026-10-27T10:0{i}:00+03:00", button, trace_id=f"{i:032x}"
        )
        turns.append(turn)
    return rp.make_record({"variant": variant, "threshold": 0.5}, profile, turns)


class ReplayTests(unittest.TestCase):
    def check(self, rec):
        """Сопоставляет автономный повтор с исходной записью."""
        report = rp.replay(rec)
        self.assertEqual(len(report["turns"]), len(rec["turns"]))
        return report

    def test_answer_with_source(self):
        """Проверяет воспроизведение ответа с подтверждённым источником."""
        rec = record(FakeSearch(), FakeClient(ANSWER), FakeSandbox(), [("Как оформить академический отпуск?", None)])
        out = rec["turns"][0]["output"]
        self.assertEqual(out["answer"]["status"], "answer")
        self.assertEqual(out["answer"]["citations"][0]["doc_id"], "doc1")
        report = self.check(rec)
        self.assertEqual(report["turns"][0]["steps"], ["profile", "forms", "history", "search", "context", "generate"])
        self.assertEqual([c["method"] for c in rec["turns"][0]["calls"]],
                         ["handle", "history", "linked_syllabus", "linked_syllabus", "retrieve", "count_tokens", "generate", "remember"])

    def test_tool_failure(self):
        """Проверяет повтор зарегистрированной ошибки зависимости."""
        rec = record(FakeSearch(fail=True), FakeClient(ANSWER), FakeSandbox(), [("Как оформить академический отпуск?", None)])
        out = rec["turns"][0]["output"]
        self.assertEqual(out["answer"]["status"], "refuse")
        self.assertEqual(out["error"]["code"], "search_unavailable")
        self.assertEqual(out["decisions"][-1]["rule"], "dependency_error")
        self.assertIn("raise", rec["turns"][0]["calls"][-1])
        self.check(rec)

    def test_clarification_and_continuation(self):
        """Проверяет сохранение контекста при повторе вопроса и уточнения."""
        hits = [hit(1, "syllabus", "Машинное обучение 2", year="2026/2027")]
        rec = record(
            FakeSearch(hits), FakeClient(ANSWER), FakeSandbox(),
            [("Как считается оценка по Машинному обучению 2?", None), ("2026/2027", None)],
        )
        first, second = (t["output"] for t in rec["turns"])
        self.assertEqual(first["answer"]["status"], "clarify")
        self.assertEqual(first["decisions"][-1]["rule"], "period_or_track_missing")
        self.assertEqual(first["decisions"][-1]["missing"], ["academic_year", "track"])
        self.assertEqual(second["decisions"][0]["rule"], "clarification_from_history")
        self.assertEqual(second["decisions"][-1]["missing"], ["track"])
        history_read = [c for c in rec["turns"][1]["calls"] if c["method"] == "history"][0]
        self.assertEqual(len(history_read["result"]), 1)
        self.check(rec)

    def test_form_confirmation_is_not_sent_again(self):
        """Проверяет, что повтор подтверждения не вызывает реальную отправку."""
        sandbox = FakeSandbox()
        rec = record(FakeSearch(), FakeClient(ANSWER), sandbox, [("Нужна справка об обучении", None), ("", "confirm")])
        self.assertEqual(sandbox.submissions, 1)
        # The test keeps its fake profile inline; turns must not carry its values or the token.
        text = json.dumps(rec["turns"], ensure_ascii=False)
        self.assertNotIn("secret-confirmation-token", json.dumps(rec, ensure_ascii=False))
        self.assertNotIn(PROFILE["full_name"], text)
        report = self.check(rec)
        self.assertEqual(sandbox.submissions, 1)
        self.assertEqual([t["status"] for t in report["turns"]], ["draft_ready", "submitted"])
        self.assertEqual(report["turns"][1]["state_calls_replayed_without_db"], 1)

    def test_replay_by_trace_id_and_file(self):
        """Проверяет поиск сохранённого диалога и повтор до выбранной трассировки."""
        rec = record(FakeSearch(), FakeClient(ANSWER), FakeSandbox(), [("Нужна справка об обучении", None), ("", "confirm")])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "task.json"
            rp.write_record(path, rec)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            trace_id = rec["turns"][0]["trace_id"]
            self.assertEqual(rp.find(d, trace_id), path)
            self.assertEqual(rp.main(["check", str(path), "--trace-id", trace_id]), 0)

    def test_corrupted_record(self):
        """Отклоняет запись с повреждённой контрольной суммой."""
        rec = record(FakeSearch(), FakeClient(ANSWER), FakeSandbox(), [("Как оформить академический отпуск?", None)])
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "task.json"
            rec["turns"][0]["calls"][4]["result"][0]["score"] = 0.1
            path.write_text(json.dumps(rec, ensure_ascii=False))
            with self.assertRaisesRegex(rp.CorruptRecord, "checksum"):
                rp.load_record(path)
            self.assertEqual(rp.main(["check", str(path)]), 1)

    def test_changed_argument_stops_with_step(self):
        """Проверяет указание шага при несовпадении аргумента вызова."""
        rec = record(FakeSearch(), FakeClient(ANSWER), FakeSandbox(), [("Как оформить академический отпуск?", None)])
        rec["turns"][0]["input"]["text"] = "Как оформить перевод?"
        with self.assertRaisesRegex(rp.ReplayMismatch, r"step 0: sandbox.handle argument #3 differs"):
            rp.replay(rec)

    def test_changed_order_stops_with_step(self):
        """Проверяет остановку на первом нарушении порядка вызовов."""
        rec = record(FakeSearch(), FakeClient(ANSWER), FakeSandbox(), [("Как оформить академический отпуск?", None)])
        calls = rec["turns"][0]["calls"]
        calls[0], calls[1] = calls[1], calls[0]
        with self.assertRaisesRegex(rp.ReplayMismatch, "step 0: expected sandbox.history, got sandbox.handle"):
            rp.replay(rec)

    def test_network_is_blocked_during_replay(self):
        """Проверяет, что автономный повтор блокирует подключения к сети и PostgreSQL."""
        with rp.offline():
            with self.assertRaises(rp.NetworkBlocked):
                socket.create_connection(("127.0.0.1", 15432), timeout=0.1)
            with self.assertRaises(rp.NetworkBlocked):
                psycopg.connect("postgresql://127.0.0.1:15432/x")
        self.assertIsNot(socket.create_connection, None)


class PostgresReplayTests(unittest.TestCase):
    """The real sandbox store: replay must not touch PostgreSQL or add an application."""

    def setUp(self):
        """Открывает учебное хранилище или пропускает интеграционный тест при недоступности
        базы.
        """
        from fkn_assistant.applications.forms import Sandbox

        try:
            self.sandbox = Sandbox()
        except psycopg.Error:
            self.skipTest("PostgreSQL from design-doc/kt3/infra/compose.yaml is not running")

    def test_certificate_dialogue_with_confirmation(self):
        """Проверяет повтор заказа справки без второй записи в PostgreSQL."""
        import uuid

        profile = {
            "id": "test-" + uuid.uuid4().hex,
            "is_synthetic": True,
            "status": "studying",
            "study_group": "DEMO",
            "full_name": "Фикстура Повтора",
            "level": "Бакалавриат",
            "educational_program": "ПМИ",
            "faculty": "ФКН",
            "campus": "Москва",
            "admission_year": 2024,
            "course": 3,
        }
        space = "replay-" + uuid.uuid4().hex
        rec = record(
            FakeSearch(), FakeClient(ANSWER), self.sandbox,
            [("Оформи бумажную справку об обучении для работодателя.", None), ("На английском.", None), ("", "confirm")],
            profile=profile, space=space,
        )
        key = (space, "dialog", profile["id"])
        before = self.sandbox.evidence(key)
        self.assertEqual([t["output"]["answer"]["status"] for t in rec["turns"]], ["clarify", "draft_ready", "submitted"])
        self.assertEqual(len(before["applications"]), 1)
        report = rp.replay(rec)
        self.assertEqual([t["status"] for t in report["turns"]], ["clarify", "draft_ready", "submitted"])
        after = self.sandbox.evidence(key)
        self.assertEqual(after, before)
        text = json.dumps(rec["turns"], ensure_ascii=False)
        self.assertNotIn(profile["full_name"], text)
        self.assertNotIn(profile["id"], json.dumps([t["output"] for t in rec["turns"]], ensure_ascii=False))


class TraceReasonTests(unittest.TestCase):
    def test_citation_validator_reason_is_recorded(self):
        """Проверяет наличие причины отклонения ссылки в журнале решений."""
        reply = {"status": "answer", "answer": "Обратись к декану.", "citations": []}
        rec = record(FakeSearch(), FakeClient(reply), FakeSandbox(), [("Куда пожаловаться на преподавателя?", None)])
        out = rec["turns"][0]["output"]
        self.assertEqual(out["fallback"], "unverified_reply")
        self.assertEqual(out["validation_error"]["reason"], "no_citations_for_answer")
        self.assertEqual(out["decisions"][-1]["rule"], "no_citations_for_answer")

    def test_turn_span_wraps_only_the_app(self):
        """Проверяет, что корневой спан ограничен выполнением приложения."""
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
            InMemorySpanExporter,
        )

        from fkn_assistant.evaluation.observation import Observed, traced_turn

        exporter = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(exporter))
        tracer = provider.get_tracer("test")
        app = Rag(Observed(FakeSearch(), tracer), Observed(FakeClient(ANSWER), tracer),
                  sandbox=Observed(FakeSandbox(), tracer), threshold=0.5, final=True)
        traced_turn(app, tracer, lambda: {"variant": "final"})
        with tracer.start_as_current_span("evaluator"):
            pass
        app.turn("s", "d", PROFILE, "Как оформить академический отпуск?", "2026-10-27T10:00:00+03:00")
        spans = exporter.get_finished_spans()
        turn = [s for s in spans if s.name == "turn"]
        self.assertEqual(len(turn), 1)
        root = turn[0]
        self.assertIsNone(root.parent)
        children = [s for s in spans if s.parent and s.parent.span_id == root.context.span_id]
        self.assertEqual(sorted(s.name for s in children),
                         ["count_tokens", "generate", "handle", "history", "remember", "search"])
        a = root.attributes
        self.assertEqual(a["outcome"], "answer")
        self.assertGreater(a["input_budget.sources"], 0)
        self.assertEqual(a["input_budget.dropped_sources"], 0)
        search = [s for s in children if s.name == "search"][0].attributes
        self.assertEqual(list(search["versions"]), ["2026-10-03", "2026-10-03"])
        self.assertNotIn(PROFILE["full_name"], json.dumps(dict(a), ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
