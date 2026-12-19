"""Проверка документации и направления импортов без запуска приложения и модели."""

import ast
import re
import subprocess
from collections import Counter
from importlib.util import resolve_name
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = Path("design-doc/kt3/src/fkn_assistant")
# Проверяем именованные объявления в принятом в проекте стиле, включая private.
SWIFT = re.compile(
    r"^\s*(?:(?:private|fileprivate|internal|public|open|static|class|mutating|"
    r"override|convenience|required|nonisolated|final)\s+)*(?:func\s+\w+|init[?!]?\s*\()"
)
JS = re.compile(r"^\s*(?:function \w+\(|const \w+ = (?:\([^)]*\)|\w+) =>)")


def imports(node, module):
    """Разрешает абсолютные и относительные импорты, включая from package import name."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            yield alias.name
    elif isinstance(node, ast.ImportFrom):
        parent = resolve_name("." * node.level + (node.module or ""), module)
        for alias in node.names:
            yield f"{parent}.{alias.name}"


def python_checks(path, source, counts):
    """Проверяет docstring каждой функции и зависимости между серверными пакетами."""
    layers = path.relative_to(PACKAGE).parts if path.is_relative_to(PACKAGE) else ()
    package = ".".join(("fkn_assistant", *layers[:-1]))
    for node in ast.walk(ast.parse(source, filename=str(path))):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            counts["Python"] += 1
            if not (ast.get_docstring(node) or "").strip():
                yield f"{path}:{node.lineno} — нет docstring у {node.name}"
        if not layers or layers[0] == "evaluation":
            continue
        for name in imports(node, package):
            if name.split(".")[:2] == ["fkn_assistant", "evaluation"]:
                yield f"{path}:{node.lineno} — рабочий код зависит от экспериментов"
            if layers[0] != "api" and name.split(".")[:2] == ["fkn_assistant", "api"]:
                if layers[0] not in {"mobile_api.py", "sandbox_api.py"}:
                    yield f"{path}:{node.lineno} — внутренний модуль зависит от HTTP"


def declaration_checks(path, source, counts):
    """Ищет DocC и JSDoc над именованными функциями клиента и шаблона панели."""
    swift = path.suffix == ".swift"
    pattern = SWIFT if swift else JS
    lines = source.splitlines()
    for i, line in enumerate(lines):
        if not pattern.match(line):
            continue
        counts["Swift" if swift else "JavaScript"] += 1
        before = i - 1
        while swift and before >= 0 and lines[before].lstrip().startswith("@"):
            before -= 1
        previous = lines[before].strip() if before >= 0 else ""
        if swift:
            present = previous.startswith("///") and previous[3:].strip()
        else:
            present = previous.endswith("*/") and "/**" in source_before(lines, before)
        if not present:
            yield f"{path}:{i + 1} — нет описания функции"


def source_before(lines, index):
    """Возвращает блок комментария, заканчивающийся прямо над объявлением JavaScript."""
    block = [lines[index].strip()]
    while index > 0 and block[-1].startswith("*"):
        index -= 1
        block.append(lines[index].strip())
    return "\n".join(reversed(block))


def main():
    """Проверяет файлы проекта из Git, включая новые ещё не добавленные исходники."""
    names = subprocess.check_output(
        [
            "git",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            "*.py",
            "*.swift",
            "design-doc/kt4/dashboard/template.html",
        ],
        cwd=ROOT,
        text=True,
    )
    counts = Counter()
    problems = []
    for name in sorted(set(names.split("\0")) - {""}):
        path = Path(name)
        if not (ROOT / path).is_file():
            continue
        source = (ROOT / path).read_text(encoding="utf-8")
        check = python_checks if path.suffix == ".py" else declaration_checks
        problems.extend(check(path, source, counts))
    if problems:
        raise SystemExit("\n".join(problems))
    print("OK", dict(counts))


if __name__ == "__main__":
    main()
