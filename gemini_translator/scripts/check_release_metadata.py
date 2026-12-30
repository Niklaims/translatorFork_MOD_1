from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from gemini_translator.version import APP_VERSION, __version__


RELEASE_VERSION_PATTERN = re.compile(r"^\d+\.\d+\.\d+$")


def _is_release_mode_env_enabled() -> bool:
    value = (
        os.environ.get("GT_RELEASE_METADATA_MODE")
        or os.environ.get("GT_RELEASE_METADATA_STRICT")
        or ""
    ).strip().lower()
    return value in {"1", "true", "yes", "release", "strict"}


def check_release_metadata(project_root: Path | None = None, *, release: bool = False) -> list[str]:
    errors = []

    if APP_VERSION != f"V {__version__}":
        errors.append(
            f"APP_VERSION mismatch: expected 'V {__version__}', got {APP_VERSION!r}"
        )

    release_version = RELEASE_VERSION_PATTERN.fullmatch(str(__version__).strip()) is not None
    if release and not release_version:
        errors.append(
            f"Release mode requires a final semantic version, got {__version__!r}."
        )

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate release/version metadata.")
    parser.add_argument(
        "--release",
        action="store_true",
        help="Enable strict release checks: require a final semantic version.",
    )
    args = parser.parse_args(argv)

    release = args.release or _is_release_mode_env_enabled()
    errors = check_release_metadata(release=release)
    if errors:
        for error in errors:
            print(f"[release-metadata] {error}", file=sys.stderr)
        return 1
    mode = "release" if release else "dev"
    print(f"[release-metadata] OK ({mode}): {APP_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
