from __future__ import annotations

import argparse
import sys

from .repo import GateError, discover

EXAMPLE_TESTS = "tests/test_example.py"


def _emit(line: str) -> None:
    print(line, file=sys.stderr)


def main(argv: list[str]) -> int:
    argparse.ArgumentParser(prog="mutation-gate check-config").parse_args(argv)
    try:
        test_command = discover().config.test_command
        print(test_command.format(tests=EXAMPLE_TESTS))
    except (KeyError, IndexError, ValueError) as exc:
        _emit(f"mutation-gate check-config: test_command does not render ({exc!r}) — "
              "a literal `${VAR}` must be written `${{VAR}}`.")
        return 2
    except (GateError, OSError) as exc:
        _emit(f"mutation-gate check-config refused: {exc}")
        return 2
    return 0
