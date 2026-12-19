"""Versioned dev fixtures and deterministic evaluation sampling."""

import json
from hashlib import sha256

from fkn_assistant.snapshot import DATA_COMMIT as DATA_COMMIT
from fkn_assistant.snapshot import snapshot as snapshot

FORM_CONTEXT = {
    "temp_pass": ("full_name", "study_group"),
    "enrollment_certificate": (
        "full_name",
        "faculty",
        "educational_program",
        "level",
        "course",
    ),
}


def digest(data):
    """Возвращает шестнадцатеричную контрольную сумму SHA-256 входных байтов."""
    return sha256(data).hexdigest()


def write_json(path, value):
    """Сохраняет JSON через временный файл рядом с целевым, затем атомарно заменяет результат."""
    temp = path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temp.replace(path)


def fixed_sample(cases, count, minimum_forms=False):
    """Формирует воспроизводимую выборку по категориям с опциональной квотой на формы."""
    groups = {}
    for case in cases:
        groups.setdefault(case["category"], []).append(case)
    for group in groups.values():
        group.sort(key=lambda x: digest(x["id"].encode()))
    selected = []
    if minimum_forms:
        for category in FORM_CONTEXT:
            selected.extend(groups.pop(category, []))
    while len(selected) < count:
        for category in sorted(groups):
            if groups[category] and len(selected) < count:
                selected.append(groups[category].pop(0))
        if not any(groups.values()):
            break
    return selected
