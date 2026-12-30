from pathlib import Path
import importlib.util


def test_main_uses_shared_app_version():
    import gemini_translator
    from gemini_translator.version import APP_VERSION, __version__

    main_path = Path(__file__).resolve().parents[1] / "main.py"
    spec = importlib.util.spec_from_file_location("translatorfork_main_version_check", main_path)
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)

    assert APP_VERSION == f"V {__version__}"
    assert gemini_translator.APP_VERSION == APP_VERSION
    assert gemini_translator.__version__ == __version__
    assert main.APP_VERSION == APP_VERSION


def test_release_notes_files_do_not_exist():
    root = Path(__file__).resolve().parents[1]

    assert list(root.glob("RELEASE_NOTES_v*.md")) == []
    assert not (root / "docs" / "release_notes").exists()
