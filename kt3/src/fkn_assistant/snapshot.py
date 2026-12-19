"""Доступ к зафиксированному набору учебных профилей и вопросов КТ2."""

import subprocess

DATA_COMMIT = "6c56bcbcf06f6cba296bb9674a43bf6739887cc0"


def snapshot(repository, filename):
    """Читает байты файла из закреплённого коммита КТ2 без переключения рабочей ветки."""
    return subprocess.check_output(
        ["git", "-C", str(repository), "show", f"{DATA_COMMIT}:KT-2/{filename}"]
    )
