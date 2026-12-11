from __future__ import annotations

import json
import locale
import os
from pathlib import Path
import signal
import subprocess

from .jobs import JobRecord, load_job, mark_finished, mark_running, save_job
from .paths import repo_root


def _decode_worker_stdout(raw: bytes) -> str:
    """Decode worker stdout even if the child ignored UTF-8 mode.

    A worker launched without ``PYTHONIOENCODING``/``PYTHONUTF8`` writes its
    stdout with the locale encoding (cp1251 on many Windows installs). Reading
    that as strict UTF-8 raises and used to mark a successful job as failed.
    ``locale.getencoding()`` keeps reporting the real ANSI code page even when
    Python runs in UTF-8 mode, unlike ``locale.getpreferredencoding(False)``.
    """
    candidates = ["utf-8"]
    get_locale_encoding = getattr(locale, "getencoding", None)
    if get_locale_encoding is not None:
        candidates.append(get_locale_encoding())
    candidates.append(locale.getpreferredencoding(False))

    tried: set[str] = set()
    for encoding in candidates:
        if not encoding:
            continue
        key = encoding.lower().replace("-", "")
        if key in tried:
            continue
        tried.add(key)
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


def _parse_stdout_json(stdout_path: str) -> tuple[dict | None, str | None]:
    try:
        raw = Path(stdout_path).read_bytes()
    except OSError as exc:
        return None, f"Could not read worker stdout: {exc}"

    text = _decode_worker_stdout(raw)
    # The CLI may print lifecycle lines after the JSON result (or noise before
    # it), so a strict ``json.loads`` choked on "Extra data" and marked a
    # successful job as failed. Scan for the first JSON object instead.
    start = text.find("{")
    if start == -1:
        return None, "Could not parse worker JSON result: expected a JSON object"

    try:
        payload, _end = json.JSONDecoder().raw_decode(text[start:])
    except json.JSONDecodeError as exc:
        return None, f"Could not parse worker JSON result: {exc}"

    if not isinstance(payload, dict):
        return None, "Could not parse worker JSON result: expected a JSON object"
    return payload, None


def run_job(state_dir: Path, job_id: str) -> JobRecord:
    job = load_job(state_dir, job_id)

    try:
        with open(job.stdout_path, "w", encoding="utf-8") as stdout, open(
            job.stderr_path,
            "w",
            encoding="utf-8",
        ) as stderr:
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"
            process = subprocess.Popen(
                job.argv,
                cwd=repo_root(),
                stdout=stdout,
                stderr=stderr,
                text=True,
                env=env,
            )
            mark_running(job, pid=process.pid)
            save_job(state_dir, job)
            exit_code = process.wait()
    except OSError as exc:
        mark_finished(job, status="failed", exit_code=None, error=f"Could not start worker process: {exc}")
        save_job(state_dir, job)
        return job

    result, parse_error = _parse_stdout_json(job.stdout_path)
    if result is not None:
        Path(job.result_path).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    if exit_code == 0 and parse_error is None:
        mark_finished(job, status="succeeded", exit_code=exit_code)
    else:
        error = f"Worker process exited with code {exit_code}" if exit_code != 0 else parse_error
        mark_finished(job, status="failed", exit_code=exit_code, error=error)
    save_job(state_dir, job)
    return job


def cancel_process(pid: int) -> bool:
    try:
        if os.name == "nt":
            completed = subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            return completed.returncode == 0

        os.kill(pid, signal.SIGTERM)
        return True
    except OSError:
        return False
