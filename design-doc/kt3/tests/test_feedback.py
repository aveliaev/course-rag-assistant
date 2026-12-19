import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx

from fkn_assistant.evaluation import judge_validation
from fkn_assistant.evaluation.feedback import OUT, forms, metrics, rank, read
from fkn_assistant.evaluation.judge_validation import scores
from fkn_assistant.evaluation.prompt_versions import versions
from fkn_assistant.retrieval.search import Search


class FeedbackTests(unittest.TestCase):
    def test_rank(self):
        """Проверяет позицию первого совпадения и границу топ-20."""
        self.assertEqual(rank(["x"] * 20 + ["ref"], {"ref"}), 0)
        self.assertEqual(rank(["x", "b", "a"], {"a", "b"}), 2)
        self.assertEqual(metrics([2, 0])["mrr20"], 0.25)

    def test_judge(self):
        """Проверяет расчёт согласия по парным бинарным меткам."""
        r = scores(
            dict(a="fail", b="fail", c="pass"), dict(a="pass", b="fail", c="pass")
        )
        self.assertEqual(r["matrix"], [[1, 1], [0, 1]])
        self.assertEqual(r["missed_errors"], ["a"])
        self.assertAlmostEqual(r["macro_f1"], 2 / 3)
        self.assertIsNone(scores({"x": "pass"}, {"x": "pass"})["kappa"])
        with self.assertRaises(ValueError):
            scores({"x": "pass"}, {"y": "pass"})

    def test_split(self):
        """Проверяет формирование разделённых наборов для независимой оценки."""
        temp = self.enterContext(tempfile.TemporaryDirectory())
        with patch.object(judge_validation, "OUT", Path(temp)):
            judge_validation.packet()
        with zipfile.ZipFile(Path(temp) / "review-v2.zip") as z:
            s = json.loads(z.read("split.json"))
            self.assertEqual((len(s["calibration"]), len(s["validation"])), (20, 30))
            self.assertEqual(len(set(s["calibration"] + s["validation"])), 50)
            self.assertEqual(
                {json.loads(x)["case_id"] for x in z.read("final.jsonl").splitlines()},
                set(s["calibration"] + s["validation"]),
            )

    def test_versions(self):
        """Проверяет повторную синхронизацию трёх промптов без создания дублей."""
        saved = {}

        def serve(req):
            """Имитирует хранение и выдачу версий промптов в памяти."""
            if req.method == "POST":
                r = json.loads(req.content)
                saved[r["name"]] = dict(r, version=1)
                return httpx.Response(200, json=saved[r["name"]])
            name = req.url.path.split("/")[-1]
            if name not in saved:
                return httpx.Response(404)
            return httpx.Response(200, json=saved[name])

        with httpx.Client(
            base_url="http://localhost", transport=httpx.MockTransport(serve)
        ) as client:
            self.assertEqual(versions(client), versions(client))
            self.assertEqual(len(saved), 3)

    def test_filter(self):
        """Проверяет, что поиск без указанного года расширяется только в режиме уточнения."""
        search = Search.__new__(Search)
        search.programs = []
        profile = {"level": "Бакалавриат", "admission_year": 2026}

        def filters(period, flag):
            """Возвращает фильтр для сравнения режимов поиска при одинаковом профиле."""
            return search.filters("Формула?", profile, period, discovery=flag)

        self.assertNotEqual(filters(None, True), filters(None, False))
        self.assertEqual(filters("2026/2027", True), filters("2026/2027", False))

    def test_no_submission(self):
        """Проверяет, что прогоны распознавания намерений не отправили заявки."""
        self.assertFalse(any(x["applications"] for x in read(OUT / "intent.jsonl")))
        self.assertEqual(forms()["stress_intent"]["n"], 14)

    def test_fixed(self):
        """Сверяет фиксированные пары с извлечённым первым фрагментом источника."""
        with zipfile.ZipFile(OUT / "fixed-review.zip") as z:
            rows = json.loads(z.read("pairs.json"))
            self.assertEqual(len(rows), 67)
            for x in rows:
                self.assertTrue(
                    any(
                        a["answer"] == x["sources"][0]["text"][:740]
                        or "[email]" in x["sources"][0]["text"]
                        for a in x["answers"]
                    )
                )
