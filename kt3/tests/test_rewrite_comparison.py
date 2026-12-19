import json
import tempfile
import unittest
from pathlib import Path

from fkn_assistant.evaluation.report import compare


class ComparisonTests(unittest.TestCase):
    def test_pairs_all_repeats_and_rejects_missing_observations(self):
        """Проверяет учёт каждого повтора и отклонение неполной пары прогонов."""
        with tempfile.TemporaryDirectory() as tmp:
            runs = []
            fields = ["gold_hit_5", "gold_hit_20", "cited_gold_document", "status_ok"]
            for variant in ("rag-b0-reference", "rag-b1-rewrite"):
                run = Path(tmp) / variant
                runs.append(run)
                (run / "responses").mkdir(parents=True)
                settings = dict.fromkeys(
                    (
                        "dataset_sha256",
                        "profiles_sha256",
                        "latency_scope",
                        "index",
                        "retrieval_calibration",
                        "prompt",
                        "schema",
                        "request_options",
                        "history_enabled",
                        "runtime_versions",
                    )
                )
                settings.update(variant=variant, case_ids=["A", "B"], repeats=3)
                (run / "run.json").write_text(json.dumps({"settings": settings}))
                for cid in settings["case_ids"]:
                    for repeat in (1, 2, 3):
                        passed = (
                            cid == "A" and repeat > 1 and variant == "rag-b1-rewrite"
                        )
                        row = {
                            "case_id": cid,
                            "repeat": repeat,
                            "model": "mock-version",
                            "trace": {"calls": 1},
                            "error": None,
                            "latency_sec": 1,
                            "checks": dict.fromkeys(fields, passed),
                            "usage": {"total_tokens": 5},
                        }
                        (run / "responses" / f"{cid}-{repeat}.json").write_text(
                            json.dumps(row)
                        )
            report = compare(*runs)
            self.assertEqual(report["pairs"], 6)
            self.assertEqual(report["metrics"]["gold_hit_5"]["improved"], 2)
            self.assertEqual(report["metrics"]["gold_hit_5"]["delta_pp"], 33.33)
            self.assertEqual(report["left_cost"]["tokens"], 30)
            (runs[1] / "responses" / "B-2.json").unlink()
            with self.assertRaisesRegex(ValueError, "Incomplete paired run"):
                compare(*runs)
