import json
import locale
from pathlib import Path
import sys

from gemini_translator.mcp.jobs import create_job, load_job
from gemini_translator.mcp.worker import _decode_worker_stdout, cancel_process, run_job


def test_run_job_writes_result_and_marks_success(tmp_path):
    job = create_job(
        tmp_path,
        "fake",
        [
            sys.executable,
            "-c",
            "import json; print(json.dumps({'ok': True, 'value': 7}))",
        ],
        project=None,
        epub=None,
    )

    result = run_job(tmp_path, job.id)
    loaded = load_job(tmp_path, job.id)

    assert result.status == "succeeded"
    assert loaded.status == "succeeded"
    assert loaded.exit_code == 0
    assert json.loads(Path(loaded.result_path).read_text(encoding="utf-8")) == {"ok": True, "value": 7}


def test_run_job_marks_nonzero_exit_as_failed(tmp_path):
    job = create_job(
        tmp_path,
        "fake",
        [sys.executable, "-c", "import sys; sys.stderr.write('bad\\n'); sys.exit(3)"],
        project=None,
        epub=None,
    )

    result = run_job(tmp_path, job.id)

    assert result.status == "failed"
    assert result.exit_code == 3
    assert "bad" in Path(result.stderr_path).read_text(encoding="utf-8")


def test_run_job_preserves_invalid_json_stdout(tmp_path):
    job = create_job(
        tmp_path,
        "fake",
        [sys.executable, "-c", "print('not json')"],
        project=None,
        epub=None,
    )

    result = run_job(tmp_path, job.id)

    assert result.status == "failed"
    assert "Could not parse worker JSON result" in result.error


def test_run_job_ignores_trailing_stdout_after_json(tmp_path):
    # CLI печатает JSON-итог, а следом строку жизненного цикла: строгий
    # json.loads валил такую задачу на "Extra data", хотя она успешна.
    job = create_job(
        tmp_path,
        "fake",
        [
            sys.executable,
            "-c",
            (
                "import json; "
                "print(json.dumps({'ok': True, 'value': 7})); "
                "print('[WORKER LIFECYCLE] thread finished')"
            ),
        ],
        project=None,
        epub=None,
    )

    result = run_job(tmp_path, job.id)

    assert result.status == "succeeded"
    assert json.loads(Path(result.result_path).read_text(encoding="utf-8")) == {"ok": True, "value": 7}


def test_cancel_process_returns_false_for_missing_pid():
    assert cancel_process(999999999) is False


def test_decode_worker_stdout_prefers_utf8():
    raw = json.dumps({"note": "Привет"}, ensure_ascii=False).encode("utf-8")

    assert _decode_worker_stdout(raw) == '{"note": "Привет"}'


def test_decode_worker_stdout_falls_back_to_locale_codepage(monkeypatch):
    raw = json.dumps({"note": "Привет"}, ensure_ascii=False).encode("cp1251")
    monkeypatch.setattr(locale, "getencoding", lambda: "cp1251", raising=False)
    monkeypatch.setattr(locale, "getpreferredencoding", lambda do_setlocale=True: "cp1251")

    assert _decode_worker_stdout(raw) == '{"note": "Привет"}'


def test_run_job_decodes_non_utf8_stdout_as_success(tmp_path):
    # Дочерний процесс печатает cp1251 в обход PYTHONIOENCODING: раньше строгое
    # чтение stdout как UTF-8 валило уже успешную задачу.
    job = create_job(
        tmp_path,
        "fake",
        [
            sys.executable,
            "-c",
            (
                "import json, sys; "
                "sys.stdout.buffer.write("
                "json.dumps({'note': 'Привет'}, ensure_ascii=False).encode('cp1251'))"
            ),
        ],
        project=None,
        epub=None,
    )

    result = run_job(tmp_path, job.id)

    assert result.status == "succeeded"
    assert result.exit_code == 0
    assert json.loads(Path(result.result_path).read_text(encoding="utf-8")) == {"note": "Привет"}
