"""Проверки привязки порога к исполняемому коду поиска."""

import ast
import json
import unittest

from fkn_assistant.config import BASE
from fkn_assistant.retrieval.retrieval_config import _executable_ast, search_fingerprint


class CalibrationTests(unittest.TestCase):
    def test_pinned_search_matches(self):
        """Сверяет исходники с порогом, поставляемым для этой коллекции."""
        pinned = json.loads((BASE / "infra/retrieval-calibration.json").read_text())
        self.assertEqual(pinned["search_code"], search_fingerprint())

    def test_only_docstrings_are_ignored(self):
        """Смена документации не влияет на порог, а новая логика требует проверки."""
        plain = 'class Search:\n    def run(self):\n        return "current"'
        documented = 'class Search:\n    "Поиск"\n    def run(self):\n        "Фильтр"\n        return "current"'
        changed = documented.replace("current", "all")
        expected = _executable_ast(ast.parse(plain))
        self.assertEqual(expected, _executable_ast(ast.parse(documented)))
        self.assertNotEqual(expected, _executable_ast(ast.parse(changed)))
