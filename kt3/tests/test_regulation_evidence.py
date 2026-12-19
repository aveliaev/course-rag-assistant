"""Мобильные ответы на вопросы по вымышленным правилам проката."""

import unittest

from test_detailed_sources import passage

from fkn_assistant.api.mobile import _display_text
from fkn_assistant.retrieval.detailed_sources import detailed_evidence


class RegulationEvidenceTests(unittest.TestCase):
    def setUp(self):
        """Фиксирует первый результат поиска для всех тестов ранжирования."""
        self.primary = passage("rent", 1, "Оборудование выдаётся под подпись.")

    def test_limit_with_units_in_same_document(self):
        """Совпавшее число из правила о сроке обработки не определяет срок проката."""
        times = [
            passage(
                f"office-{i}",
                1,
                "Оборудование выдают через 12 часов. Срок ответа — до двух суток.",
            )
            for i in range(5)
        ]
        limit = passage("rent", 2, "Оборудование выдают максимум на 12 суток.")
        hits = [self.primary, *times, limit]
        selected = detailed_evidence("Можно взять оборудование на 12 суток?", hits)
        self.assertEqual(selected[:2], [self.primary, limit])
        self.assertEqual(len(selected), 5)
        self.assertEqual(hits[-1], limit)

    def test_match_terms_together(self):
        """Совпадение слов в разных условиях уступает совпадению словосочетания."""
        unrelated = passage(
            "club",
            1,
            "Срок аренды любого оборудования указан при выдаче звукового кабеля.",
        )
        target = passage("rent", 2, "Срок аренды звукового оборудования — неделя.")
        hits = [self.primary, unrelated, target]
        selected = detailed_evidence("Срок аренды звукового оборудования?", hits)
        self.assertEqual(selected[1], target)

    def test_short_abbreviation_in_rule(self):
        """Сохраняет признак подразделения, даже если его название короче четырёх букв."""
        other = passage("other", 1, "Журнал ЦОД хранится до конца года.")
        target = passage("rent", 2, "Журнал ЦРТ хранится три года.")
        selected = detailed_evidence(
            "Сколько хранится журнал ЦРТ?", [self.primary, other, target]
        )
        self.assertEqual(selected[1], target)

    def test_no_shared_features_retains_search_order(self):
        """При отсутствии совпадений оставляет прежний порядок."""
        hits = [
            self.primary,
            passage("rent", 2, "Возврат только лично."),
            passage("other", 1, "Страховку покрывает клуб."),
        ]
        self.assertEqual(detailed_evidence("Где хранится инвентарь?", hits), hits)


class DisplayCitationTests(unittest.TestCase):
    def test_hide_only_checked_markup(self):
        """Удаляет ссылки только при наличии всех проверенных карточек."""
        self.assertEqual(
            _display_text(
                "Пункт S2 [ см. S1 и S3 ] открыт 【S1】.\nИсточники: S1, S3.",
                {"S1", "S3"},
            ),
            "Пункт S2 открыт.",
        )

    def test_separate_brackets_in_source_line(self):
        """Обрабатывает перечисление нескольких подтверждённых источников в конце."""
        text = "Открыто. Источники: [S1], [S3]."
        self.assertEqual(_display_text(text, {"S1", "S3"}), "Открыто.")

    def test_do_not_silently_hide_unverified_references(self):
        """Оставляет видимыми неподтверждённые ссылки для проверки."""
        text = "См. S1 [S2, S3]. Источник: S4."
        self.assertEqual(_display_text(text, {"S1", "S2"}), text)


class SearchExpansionTests(unittest.TestCase):
    def test_only_unique_regulations_can_extend_candidates(self):
        """Второй запрос расширяет поиск норм без примеси программ дисциплин."""
        from fkn_assistant.retrieval.detailed_sources import combine_regulations

        first = passage("kit", 1, "Инвентарь предоставляют на семестр.")
        extra = passage("kit", 2, "При утрате инвентаря нужно обратиться к диспетчеру.")
        course = passage("sports", 1, "Взял и потерял мяч.") | {"doc_kind": "syllabus"}
        hits = combine_regulations([first], [course, first, extra, extra])
        self.assertEqual(hits, [first, extra])
        self.assertEqual(
            detailed_evidence("Потерял мяч", hits, hint="утрата инвентаря")[0], first
        )
