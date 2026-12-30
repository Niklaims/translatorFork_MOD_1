from pathlib import Path

from gemini_translator.scripts import check_release_metadata as release_metadata
from gemini_translator.scripts.check_release_metadata import check_release_metadata


def test_release_metadata_check_accepts_current_project():
    assert check_release_metadata() == []


def test_release_metadata_check_does_not_require_release_notes(tmp_path: Path):
    assert check_release_metadata(tmp_path) == []
    assert check_release_metadata(tmp_path, release=True) == []


def test_release_metadata_release_mode_rejects_dev_version(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(release_metadata, "__version__", "1.2.3-dev")
    monkeypatch.setattr(release_metadata, "APP_VERSION", "V 1.2.3-dev")

    errors = check_release_metadata(tmp_path, release=True)

    assert "Release mode requires a final semantic version, got '1.2.3-dev'." in errors
