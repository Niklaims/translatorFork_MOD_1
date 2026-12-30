# -*- coding: utf-8 -*-
"""Гейт релиза: тег и версия обязаны согласоваться.

Заметки к релизу намеренно не требуются и не создаются.
"""
import argparse
import sys

try:
    import release_gate_common as gate
except ImportError:
    from tools import release_gate_common as gate


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--version-file", default="gemini_translator/version.py")
    args = parser.parse_args(argv)

    def job():
        version = gate.read_version(args.version_file)
        gate.require_final_version(version)
        gate.require_tag_matches(args.tag, version)
        print(f"release gate ok: {args.tag} matches {version}")

    return gate.run_gate(job)


if __name__ == "__main__":
    sys.exit(main())
