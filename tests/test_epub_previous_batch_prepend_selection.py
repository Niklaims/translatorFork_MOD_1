import os
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6 import QtCore, QtWidgets

from gemini_translator.ui.dialogs.epub import EpubHtmlSelectorDialog
from gemini_translator.ui.dialogs.setup import InitialSetupDialog


def _write_epub(path, ordered_titles):
    """Собирает EPUB, в котором главы идут в порядке ordered_titles."""
    manifest = "\n".join(
        f'<item id="c{i}" href="chapter_{i}.xhtml" media-type="application/xhtml+xml"/>'
        for i in range(1, len(ordered_titles) + 1)
    )
    spine = "\n".join(
        f'<itemref idref="c{i}"/>' for i in range(1, len(ordered_titles) + 1)
    )
    opf = f"""<?xml version="1.0"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0">
  <metadata><dc:title xmlns:dc="http://purl.org/dc/elements/1.1/">Book</dc:title></metadata>
  <manifest>{manifest}</manifest>
  <spine>{spine}</spine>
</package>"""
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("META-INF/container.xml", """<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>""")
        archive.writestr("OEBPS/content.opf", opf)
        for index, title in enumerate(ordered_titles, start=1):
            archive.writestr(
                f"OEBPS/chapter_{index}.xhtml",
                f"<html><body><h1>{title}</h1></body></html>",
            )
    return [f"OEBPS/chapter_{i}.xhtml" for i in range(1, len(ordered_titles) + 1)]


def test_swap_selection_picks_prepended_new_chapters(tmp_path):
    """Новые главы в начале нового исходника: выбор должна попасть именно
    на них, а не на хвост старых глав."""
    new_file = tmp_path / "new.epub"
    chapters = _write_epub(
        new_file,
        ["Глава 101", "Глава 102", "Глава 103"]
        + [f"Глава {i}" for i in range(1, 101)],
    )

    selected = InitialSetupDialog._chapters_after_previous_translated_titles(
        str(new_file),
        chapters,
        [f"Глава {i}" for i in range(1, 101)],
    )

    assert selected == chapters[:3]


def test_swap_selection_keeps_appended_new_chapters(tmp_path):
    """Старый сценарий (новые главы после старых) не должен сломаться."""
    new_file = tmp_path / "new.epub"
    chapters = _write_epub(
        new_file,
        [f"Глава {i}" for i in range(1, 101)]
        + ["Глава 101", "Глава 102", "Глава 103"],
    )

    selected = InitialSetupDialog._chapters_after_previous_translated_titles(
        str(new_file),
        chapters,
        [f"Глава {i}" for i in range(1, 101)],
    )

    assert selected == chapters[-3:]


def test_swap_selection_prepended_partial_old_tail(tmp_path):
    """В начале вставлены новые главы, а в хвосте — только ЧАСТЬ старой
    переведённой пачки: выбор должен попасть на новые главы в начале."""
    new_file = tmp_path / "new.epub"
    chapters = _write_epub(
        new_file,
        ["Глава 101", "Глава 102"]
        + [f"Глава {i}" for i in range(50, 101)],
    )

    selected = InitialSetupDialog._chapters_after_previous_translated_titles(
        str(new_file),
        chapters,
        [f"Глава {i}" for i in range(1, 101)],
    )

    assert selected == chapters[:2]


def _make_dialog(chapter_titles, previous_titles):
    chapters = [
        f"OEBPS/chapter_{index}.xhtml"
        for index in range(1, len(chapter_titles) + 1)
    ]
    dialog = EpubHtmlSelectorDialog(
        "new-book.epub",
        previous_translated_chapter_titles=previous_titles,
    )
    dialog.all_chapters = chapters
    dialog.untranslated_chapters = list(chapters)
    dialog._chapter_title_cache = dict(zip(chapters, chapter_titles))
    dialog.list_widget = QtWidgets.QListWidget()
    dialog.list_widget.setSelectionMode(
        QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection
    )
    dialog._size_cache = {path: 100 for path in chapters}
    return dialog, chapters


def _selection_state(dialog):
    return {
        dialog.list_widget.item(index).data(QtCore.Qt.ItemDataRole.UserRole):
            dialog.list_widget.item(index).isSelected()
        for index in range(dialog.list_widget.count())
    }


def test_selector_prepends_new_chapters_to_selection(qapp):
    """В окне выбора глав новые главы в начале книги тоже выделяются."""
    dialog, chapters = _make_dialog(
        ["Глава 101", "Глава 102", "Глава 103"]
        + [f"Глава {i}" for i in range(1, 101)],
        [f"Глава {i}" for i in range(1, 101)],
    )
    try:
        assert dialog._apply_previous_source_title_cutoff() is True
        dialog._show_all_chapters()

        state = _selection_state(dialog)
        assert all(state[path] for path in chapters[:3])
        assert all(not state[path] for path in chapters[3:])
    finally:
        dialog.close()
