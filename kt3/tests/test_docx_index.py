"""Проверка границ разделов DOCX на синтетических документах Word."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn

from fkn_assistant.index import INDEX_FORMAT, sections
from fkn_assistant.retrieval import retrieval_config


def set_outline(element, level):
    """Задаёт в разметке Word уровень структуры абзаца или стиля."""
    outline = OxmlElement("w:outlineLvl")
    outline.set(qn("w:val"), str(level))
    element.get_or_add_pPr().append(outline)


def read_sections(document):
    """Пропускает собранный DOCX через тот же загрузчик, что и документы реестра."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "guide.docx"
        document.save(path)
        return list(sections(path, {"short_title": "Памятка"}))


class DocxIndexTests(unittest.TestCase):
    def test_explicit_outline_splits_list_and_plain_paragraphs(self):
        """Сохраняет границы глав и подпись таблицы при смене способа оформления."""
        doc = Document()
        doc.add_heading("Подготовка", 1)
        doc.add_paragraph("Заполните анкету.")
        chapter = doc.add_paragraph("Размещение", style="List Paragraph")
        set_outline(chapter._p, 0)
        doc.add_paragraph("Выберите этаж.", style="List Paragraph")
        section = doc.add_paragraph("Бронирование")
        set_outline(section._p, 1)
        doc.add_paragraph("Укажите дату.")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "Время заезда"
        results = dict(read_sections(doc))
        self.assertEqual(results["Подготовка"], "Подготовка\nЗаполните анкету.")
        self.assertEqual(results["Размещение"], "Размещение\nВыберите этаж.")
        self.assertEqual(results["Бронирование"], "Бронирование\nУкажите дату.")
        self.assertEqual(results["Бронирование, табл. 1, строка 1"], "Время заезда")

    def test_inherited_level_and_body_override(self):
        """Проверяет наследование, сброс в обычный текст и пустые заголовки."""
        doc = Document()
        base = doc.styles.add_style("Раздел", WD_STYLE_TYPE.PARAGRAPH)
        set_outline(base.element, 8)
        style = doc.styles.add_style("Рубрика", WD_STYLE_TYPE.PARAGRAPH)
        style.base_style = base
        doc.add_paragraph("Введение")
        doc.add_paragraph("Порядок доступа", style=style)
        doc.add_heading("", 2)
        note = doc.add_paragraph("Вход свободный.", style=style)
        set_outline(note._p, 9)
        doc.add_paragraph("2. Укажите адрес.")
        self.assertEqual(
            read_sections(doc),
            [
                ("Памятка", "Введение"),
                ("Порядок доступа", "Порядок доступа\nВход свободный."),
                ("2.", "2. Укажите адрес."),
            ],
        )

    def test_cached_index_must_use_current_extraction(self):
        """Даже согласованные старые индекс и порог требуют новой сборки."""
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "index.json"
            threshold = Path(tmp) / "calibration.json"
            data = dict(
                collection="test",
                search_code=retrieval_config.search_fingerprint(),
                threshold=0.55,
            )
            threshold.write_text(json.dumps(data))
            with patch.object(retrieval_config, "MANIFEST", manifest):
                manifest.write_text(json.dumps(dict(collection="test")))
                with self.assertRaisesRegex(ValueError, "fkn-index"):
                    retrieval_config.calibration(threshold)
                manifest.write_text(
                    json.dumps(dict(collection="test", index_format=INDEX_FORMAT))
                )
                self.assertEqual(retrieval_config.calibration(threshold), data)
                threshold.write_text(json.dumps(data | {"collection": "old"}))
                with self.assertRaises(ValueError):
                    retrieval_config.calibration(threshold)
