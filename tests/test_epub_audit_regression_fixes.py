# -*- coding: utf-8 -*-
"""Регрессии, найденные аудитом EPUB-пайплайна."""
import os
import tempfile
import zipfile
from types import SimpleNamespace
from unittest import mock

from gemini_translator.utils.epub_analyzer import EpubAnalyzer
import gemini_translator.utils.epub_analyzer as analyzer_module
from gemini_translator.ui.dialogs.epub import EpubHtmlSelectorDialog
from gemini_translator.utils.epub_json import json_model_to_epub
from gemini_translator.utils.project_manager import TranslationProjectManager
from gemini_translator.utils.project_migrator import ProjectMigrator


def test_epub_analyzer_unescapes_header_entities():
    analyzer = EpubAnalyzer("book.epub")
    assert analyzer._extract_header_text(
        "<html><body><h1>Глава &laquo;5&raquo; &amp; эпилог</h1></body></html>"
    ) == "Глава «5» & эпилог"


def test_epub_analyzer_does_not_flag_number_match_from_other_culture():
    class _FakeCulture:
        English = "en"
        Chinese = "zh"
        Japanese = "ja"

    def fake_recognize_number(text, culture):
        if culture == _FakeCulture.English:
            return [SimpleNamespace(text="Chapter 7", resolution={"value": "7"})]
        if culture == _FakeCulture.Chinese:
            return [SimpleNamespace(text="第5章", resolution={"value": "5"})]
        return []

    with tempfile.TemporaryDirectory() as tmp:
        epub_path = os.path.join(tmp, "book.epub")
        with zipfile.ZipFile(epub_path, "w") as zf:
            zf.writestr("05.xhtml", "<html><body><h1>第5章</h1><p>Текст</p></body></html>")

        with mock.patch.object(analyzer_module, "RECOGNIZERS_AVAILABLE", True), \
                mock.patch.object(analyzer_module, "Culture", _FakeCulture, create=True), \
                mock.patch.object(analyzer_module, "recognize_number", fake_recognize_number, create=True):
            issues = EpubAnalyzer(epub_path).analyze()

        assert not any(issue.get("type") == "num_mismatch_group" for issue in issues)


def test_find_untracked_files_prefers_longest_suffix(tmp_path):
    project_folder = tmp_path / "project"
    chapter_dir = project_folder / "OEBPS"
    chapter_dir.mkdir(parents=True)
    (chapter_dir / "ch1_translated.html").write_text("<p>x</p>", encoding="utf-8")

    epub_path = tmp_path / "book.epub"
    with zipfile.ZipFile(epub_path, "w") as zf:
        zf.writestr("OEBPS/ch1.xhtml", "<html><body><p>x</p></body></html>")

    manager = TranslationProjectManager(str(project_folder))
    with mock.patch(
        "gemini_translator.api.config.all_translated_suffixes",
        return_value=["translated.html", "_translated.html"],
    ):
        untracked = manager.find_untracked_files(str(epub_path))

    assert untracked == [("OEBPS/ch1.xhtml", "_translated.html", "OEBPS/ch1_translated.html")]


def test_project_migrator_ghost_check_normalizes_backslashes(tmp_path):
    map_file = tmp_path / "translation_map.json"
    map_file.write_text("{}", encoding="utf-8")

    class _FakeProjectManager:
        map_file_path = str(map_file)

        def validate_map_with_filesystem(self):
            return []

        def _build_epub_structure_map(self, _path):
            return {"OEBPS/chapter.xhtml"}

        def get_all_originals(self):
            return ["OEBPS\\chapter.xhtml"]

        def find_untracked_files(self, _path):
            return []

    class _Communicator:
        def __init__(self):
            self.ghosts = []

        def ask_cleanup_ghosts(self, entries):
            self.ghosts.extend(entries)
            return False

    communicator = _Communicator()
    migrator = ProjectMigrator(str(tmp_path), str(tmp_path / "book.epub"), _FakeProjectManager())
    ok, _message = migrator.ensure_project_is_modern_and_synced(communicator)

    assert ok is True
    assert communicator.ghosts == []


def test_json_model_to_epub_rewrites_encoding_and_clamps_zip_date(tmp_path):
    model = {
        "entries": [
            {
                "zip_metadata": {
                    "path": "OEBPS/ch1.xhtml",
                    "date_time": [1970, 1, 1, 0, 0, 0],
                },
                "content_type": "document",
                "encoding": "ascii",
                "document": {
                    "source_encoding": "ascii",
                    "has_body_wrapper": True,
                    "prefix_html": (
                        '<?xml version="1.0" encoding="ascii"?>'
                        '<html xmlns="http://www.w3.org/1999/xhtml"><body>'
                    ),
                    "suffix_html": "</body></html>",
                    "body": {
                        "kind": "root",
                        "children": [
                            {
                                "kind": "tag",
                                "tag": "p",
                                "children": [{"kind": "text", "text": "Привет"}],
                            }
                        ],
                    },
                },
            }
        ]
    }
    output_path = tmp_path / "out.epub"

    json_model_to_epub(model, str(output_path))

    with zipfile.ZipFile(output_path, "r") as zf:
        info = zf.getinfo("OEBPS/ch1.xhtml")
        assert info.date_time[0] >= 1980
        content = zf.read("OEBPS/ch1.xhtml").decode("utf-8")
    assert 'encoding="utf-8"' in content
    assert "Привет" in content


def test_previous_batch_selection_returns_none_on_symmetric_ambiguity():
    current = ["Новая 0", "Глава 1", "Глава 2", "Новая 3"]
    previous = ["Глава 1", "Глава 2"]

    assert EpubHtmlSelectorDialog._previous_batch_selection(current, previous) is None
