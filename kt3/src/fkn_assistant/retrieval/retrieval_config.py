"""Validation of the calibrated search configuration."""

import ast
import json
from hashlib import sha256
from pathlib import Path

from fkn_assistant.config import PACKAGE
from fkn_assistant.index import INDEX_FORMAT, MANIFEST


def _executable_ast(node: ast.AST) -> str:
    """Сериализует исполняемые части поискового кода без документации.

    Дерево только что разобрано для проверки калибровки. Удаляем первую
    инструкцию лишь при наличии docstring, сохраняя остальные литералы.
    """
    for child in ast.walk(node):
        if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(child, clean=False) is not None:
                child.body.pop(0)
    return ast.dump(node, include_attributes=False)


def search_fingerprint() -> str:
    """Вычисляет отпечаток фильтров, поиска и разреженного представления."""
    retrieval_symbols = {
        "PERIOD",
        "COURSE",
        "period_for",
        "eq",
        "Search",
        "terms",
        "sparse",
    }
    retrieval_nodes = []
    for filename in ("retrieval/search.py", "index.py"):
        for node in ast.parse((PACKAGE / filename).read_text()).body:
            if isinstance(node, ast.Assign):
                names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            else:
                names = {getattr(node, "name", None)}
            if names & retrieval_symbols:
                retrieval_nodes.append(_executable_ast(node))
    return sha256("\n".join(retrieval_nodes).encode()).hexdigest()


def calibration(path: Path | None = None) -> dict:
    """Возвращает порог лишь для совпадающих версии коллекции и логики поиска."""
    manifest = json.loads(MANIFEST.read_text())
    if manifest.get("index_format") != INDEX_FORMAT:
        raise ValueError(
            "Формат индекса изменился. Запусти fkn-index и повтори калибровку."
        )
    data = json.loads((path or MANIFEST.with_name("retrieval.json")).read_text())
    if (
        data["collection"] != manifest["collection"]
        or data["search_code"] != search_fingerprint()
    ):
        raise ValueError("Повтори калибровку на smoke текущей версии поиска")
    return data
