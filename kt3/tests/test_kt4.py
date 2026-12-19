import unittest

from fkn_assistant.retrieval.course_context import decide, resolve, suitable
from fkn_assistant.retrieval.search import period_for


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.q = "Как считается оценка по Машинному обучению 2?"
        self.hit = dict(doc_id="one", title="Машинное обучение 2", doc_kind="syllabus")

    def test_followup(self):
        first = decide(self.q, None, None, [self.hit], False)
        self.assertIn("поток", first["answer"])
        history = [(self.q, first["answer"])]
        q = resolve("2026/2027", history)
        self.assertIn(self.q, q)
        period = period_for(q, True)
        self.assertEqual(period, "2026/2027")
        second = decide(q, period, None, [self.hit], False)
        self.assertEqual(second["status"], "clarify")
        self.assertIn("поток", second["answer"])
        self.assertNotIn("учебный год", second["answer"])

    def test_topic_change(self):
        h = [(self.q, "Уточни для расчёта год")]
        self.assertEqual(resolve("Как получить справку?", h), "Как получить справку?")
        self.assertEqual(resolve("2026/2027", []), "2026/2027")

    def test_no_other_version(self):
        self.assertEqual(
            decide(self.q, "2026/2027", ("one", "2025/2026"), [self.hit], False)[
                "status"
            ],
            "refuse",
        )
        self.assertEqual(
            decide(self.q, None, ("other", "2026/2027"), [self.hit], False)["status"],
            "refuse",
        )
        self.assertIsNone(decide(self.q, None, ("one", "2026/2027"), [self.hit], False))

    def test_course_scope(self):
        self.assertIsNone(decide("Куда пожаловаться?", None, None, [self.hit], False))
        self.assertIsNone(
            decide(
                "Можно использовать ChatGPT в домашке?", None, None, [self.hit], False
            )
        )
        self.assertEqual(
            suitable(self.q, [self.hit, dict(self.hit, title="Экономика")]), [self.hit]
        )
