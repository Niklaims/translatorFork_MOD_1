"""
Характеризация языка сводки автоперевода (наследник регресса
ui-widgets-a/bugs/1-auto-translate-summary-mixed-l).

Прежний виджет auto_translate_widget (с batch_tokens_spin и
_update_translation_profile_summary) полностью переработан в feat 112d112
(локальный auto-translate workflow) и стал алиасом AutoTranslatePipelineWidget.
Сводка «лимита пакета» в прежнем виде не существует; её место заняла сводка
этапа конвейера (StageCardWidget.update_stage_summary), которая во всех ветках
статусов строится полностью на русском языке.

Тест проверяет, что сводка этапа остаётся русскоязычной и не содержит
мохибейка («СЃРёРм» и т.п.), как требовал исходный регресс.
"""
import os
import unittest
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6 import QtWidgets

from gemini_translator.ui.widgets.auto_translate_pipeline_widget import StageCardWidget


class TranslationProfileSummaryLanguageTests(unittest.TestCase):
    """Сводка этапа конвейера остаётся на русском языке."""

    def setUp(self):
        self.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        self.card = StageCardWidget(stage_id="translation", title="Перевод")

    def tearDown(self):
        self.card.deleteLater()

    def test_summary_stays_russian_when_all_success(self):
        self.card._chapter_widgets = {
            "a": SimpleNamespace(status="success"),
            "b": SimpleNamespace(status="glossary_success"),
        }
        self.card.update_stage_summary()

        summary = self.card.subtitle_label.text()
        self.assertIn("Завершено", summary)
        self.assertNotIn("Batch limit", summary)
        self.assertNotIn("inherited from common settings", summary)

    def test_summary_stays_russian_when_errors(self):
        self.card._chapter_widgets = {
            "a": SimpleNamespace(status="error"),
            "b": SimpleNamespace(status="error_validation"),
        }
        self.card.update_stage_summary()

        summary = self.card.subtitle_label.text()
        self.assertIn("Ошибки", summary)

    def test_summary_stays_russian_when_in_progress(self):
        self.card._chapter_widgets = {
            "a": SimpleNamespace(status="in_progress"),
            "b": SimpleNamespace(status="pending"),
        }
        self.card.update_stage_summary()

        summary = self.card.subtitle_label.text()
        self.assertIn("Обработка", summary)

    def test_no_mojibake_filter_leftover_in_summary(self):
        # Мусорный фильтр "СЃРёРм" никогда ничего не отфильтровывал и не
        # должен встречаться в подписях после исправления/редизайна.
        self.card._chapter_widgets = {"a": SimpleNamespace(status="pending")}
        self.card.update_stage_summary()

        summary = self.card.subtitle_label.text()
        self.assertIn("В очереди", summary)
        self.assertNotIn("СЃРёРм", summary)


if __name__ == "__main__":
    unittest.main()
