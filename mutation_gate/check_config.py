from __future__ import annotations

import argparse
import sys

from . import waivers
from .repo import GateError, discover

EXAMPLE_TESTS = "tests/test_example.py"


def _emit(line: str) -> None:
    print(line, file=sys.stderr)


def _render(label: str, test_command: str) -> str:
    try:
        return test_command.format(tests=EXAMPLE_TESTS)
    except (KeyError, IndexError, ValueError) as exc:
        raise ValueError(
            f"{label} does not render ({exc!r}) — a literal `${{VAR}}` must be written `${{{{VAR}}}}`."
        ) from exc


def main(argv: list[str]) -> int:
    argparse.ArgumentParser(prog="mutation-gate check-config").parse_args(argv)
    try:
        repo = discover()
        waivers.load(repo)
        config = repo.config
        lines = [_render("test_command", config.test_command)]
        for name, language in config.languages.items():
            rendered = _render(f"languages.{name}.test_command", language.test_command)
            lines.append(f"languages.{name}: {rendered}")
    except (GateError, OSError, ValueError) as exc:
        _emit(f"mutation-gate check-config refused: {exc}")
        return 2
    print("\n".join(lines))
    return 0
