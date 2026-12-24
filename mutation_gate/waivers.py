"""Committed waivers (decisions 6, 11).

Any survivor blocks; proceeding means recording it here with a reason. The file
is also the tuning data for the catalogue — a pattern that keeps appearing as
an equivalent mutant gets retired from CATALOGUE.
"""

from __future__ import annotations

import json
import re
import tomllib
from fnmatch import fnmatchcase
from dataclasses import dataclass, fields, replace
from pathlib import Path

from .mutants import Mutant
from .repo import WAIVERS_NAME, Repo

_NUMERIC = re.compile(r"-?\d+(\.\d+)?")


@dataclass(frozen=True)
class Waiver:
    reason: str
    file: str = ""
    old: str = ""
    new: str = ""
    line: int = 0
    column: int = 0
    uncovered: bool = False
    # Model-V&V findings (dotfiles#56 decision 7): no-spec, no-citation, dangling,
    # tagged. A key left empty widens the waiver, as deleting `line` does above.
    check: str = ""
    test: str = ""
    ms: int = 0
    text: str = ""

    def covers(self, mutant: Mutant, every: list[Mutant] = (), lines: list[str] = ()) -> bool:
        if self.check or self.file != mutant.file:
            return False
        if self.uncovered:
            return True
        if self.text:
            return self._covers_by_text(mutant, every, lines)
        if self.line and self.line != mutant.line:
            return False
        if self.column and self.column != mutant.column:
            return False
        return self.old == mutant.old and self.new == mutant.new

    def _covers_by_text(self, mutant: Mutant, every: list[Mutant], lines: list[str]) -> bool:
        def same_site(m: Mutant) -> bool:
            return (m.old, m.new, line_text(lines, m.line)) == (self.old, self.new, self.text)

        if not same_site(mutant):
            return False
        if sum(map(same_site, every)) <= 1:
            return True
        return self.line == mutant.line and (not self.column or self.column == mutant.column)

    def covers_finding(self, check: str, file: str, test: str, ms: int, line: int) -> bool:
        if self.check != check:
            return False
        if self.file and self.file != file:
            return False
        if self.test and self.test != test:
            return False
        if self.line and self.line != line:
            return False
        return not self.ms or self.ms == ms


def line_text(lines: list[str], line: int) -> str:
    return lines[line - 1].strip() if 0 < line <= len(lines) else ""


def _ambiguous(entry: dict) -> bool:
    """A literal mutant is identified only by its value, so `old = "0"` without a
    line waives every `0 => 1` in the file — silently covering sites nobody looked
    at. That is the hole a waiver file exists to close, so refuse it."""
    old = str(entry.get("old", ""))
    return bool(old) and not entry.get("line") and _NUMERIC.fullmatch(old) is not None


def load(repo: Repo) -> list[Waiver]:
    path = repo.root / WAIVERS_NAME
    return parse(path.read_text(encoding="utf-8")) if path.exists() else []


def parse(toml: str) -> list[Waiver]:
    try:
        raw = tomllib.loads(toml)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{WAIVERS_NAME}: {exc}") from exc
    out = []
    for entry in raw.get("waiver", []):
        if not entry.get("reason"):
            raise ValueError(f"{WAIVERS_NAME}: a waiver for {entry.get('file')} has no reason")
        if _ambiguous(entry):
            raise ValueError(
                f"{WAIVERS_NAME}: waiver for {entry.get('file')} old={entry.get('old')!r} "
                "is a bare literal and needs `line = <n>`; without it it would waive "
                "every identical literal mutation in the file"
            )
        out.append(Waiver(**{**entry, "text": entry.get("text", "").strip()}))
    return out


def waived(
    waivers: list[Waiver], mutant: Mutant, every: list[Mutant] = (), lines: list[str] = ()
) -> Waiver | None:
    return next((w for w in waivers if w.covers(mutant, every, lines)), None)


def stale(
    waivers: list[Waiver], file: str, every_mutant: list[Mutant], lines: list[str] = ()
) -> list[Waiver]:
    """Waivers naming a site in `file` that the generator no longer produces.

    A waiver is keyed on line and column, so inserting anything above one moves its
    target out from under it. It then matches nothing, its mutant comes back as an
    unwaived survivor, and the run says only that something survived — never that a
    decision already recorded in the file stopped applying (dotfiles#88).

    `every_mutant` must be the whole file's mutants, not the diff's: the waiver whose
    line has drifted is exactly the one the changed-line set will not contain.
    """
    return [
        w for w in waivers
        if w.file == file and w.line and not w.uncovered and not w.check
        and not any(w.covers(m, every_mutant, lines) for m in every_mutant)
    ]


def uncovered_waived(waivers: list[Waiver], file: str) -> Waiver | None:
    return next((w for w in waivers if w.uncovered and fnmatchcase(file, w.file)), None)


def finding_waived(
    waivers: list[Waiver], check: str, file: str, test: str = "", ms: int = 0, line: int = 0
) -> Waiver | None:
    return next((w for w in waivers if w.covers_finding(check, file, test, ms, line)), None)


def suggest_finding(check: str, file: str, test: str = "", ms: int = 0) -> str:
    keys = [f'check = "{check}"', f'file = "{file}"']
    if test:
        keys.append(f'test = "{test}"')
    if ms:
        keys.append(f"ms = {ms}")
    return (
        "[[waiver]]\n" + "\n".join(keys) + "\n"
        'reason = "REPLACE ME — why no spec line can or should back this"\n'
    )


def suggest(mutant: Mutant, text: str = "") -> str:
    """Always scoped to the one site: `_ambiguous` refuses a bare literal without
    a line, and one line can hold two mutants with identical text. Widening is a
    decision to make by deleting a key."""
    text_key = f'text = """{text}"""\n' if text else ""
    return (
        "[[waiver]]\n"
        f'file = "{mutant.file}"\n'
        f"line = {mutant.line}\n"
        f"column = {mutant.column}\n"
        f'old = """{mutant.old}"""\n'
        f'new = """{mutant.new}"""\n'
        f"{text_key}"
        'reason = "REPLACE ME — why no test can or should kill this"\n'
    )


def suggest_uncovered(file: str) -> str:
    return (
        "[[waiver]]\n"
        f'file = "{file}"\n'
        "uncovered = true\n"
        'reason = "REPLACE ME — why this file has no covering tests"\n'
    )


def path(repo: Repo) -> Path:
    return repo.root / WAIVERS_NAME


def find_text_mismatch_source(
    waiver: Waiver, every_mutant: list[Mutant], lines: list[str]
) -> str | None:
    for m in every_mutant:
        same_site = (m.file, m.line, m.old, m.new) == (waiver.file, waiver.line, waiver.old, waiver.new)
        if same_site and (not waiver.column or waiver.column == m.column):
            source = line_text(lines, m.line)
            return source if waiver.text and waiver.text != source else None
    return None


def find_moved_mutant(waiver: Waiver, wvs: list[Waiver], every_mutant: list[Mutant]) -> Mutant | None:
    """None on a rival waiver or mutant, where picking is a guess. None with `text`:
    a unique match reading the same is already covered, so any other reads differently."""
    mutation = (waiver.file, waiver.old, waiver.new)
    matches = [m for m in every_mutant if (m.file, m.old, m.new) == mutation]
    rivals = sum((w.file, w.old, w.new) == mutation for w in wvs)
    if waiver.text or len(matches) != 1 or rivals != 1 or matches[0].line == waiver.line:
        return None
    return matches[0]


def _toml_value(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, default=str).replace("\x7f", "\\u007f")


def suggest_moved(waiver: Waiver, mutant: Mutant) -> str:
    moved = replace(waiver, line=mutant.line, column=mutant.column if waiver.column else 0)
    keys = [f"{f.name} = {_toml_value(getattr(moved, f.name))}" for f in fields(moved) if getattr(moved, f.name)]
    return "\n".join(["[[waiver]]", *keys, ""])


def find_proven_mutant(
    waiver: Waiver, base_lines: list[str], every_mutant: list[Mutant], lines: list[str]
) -> Mutant | None:
    """The base text identifies the waived site only while it is unique in the base file."""
    source = line_text(base_lines, waiver.line)
    if sum(line.strip() == source for line in base_lines) != 1:
        return None
    mutation = (waiver.file, waiver.old, waiver.new, source)
    matches = [m for m in every_mutant if (m.file, m.old, m.new, line_text(lines, m.line)) == mutation]
    if len(matches) != 1 or matches[0].line == waiver.line:
        return None
    return matches[0]


_LINE_KEY = re.compile(r"(\s*line\s*=\s*)(\d+)(\s*(?:#.*)?)$")


def find_line_keys(toml: str) -> dict[int, Waiver]:
    """Keyed on the physical row of each `line = N`. Every row shaped like one is renumbered to its
    negated row and the file reparsed, so a look-alike inside a string never reaches `line`."""
    rows = toml.split("\n")
    for number, row in enumerate(rows, 1):
        if match := _LINE_KEY.match(row):
            rows[number - 1] = f"{match[1]}-{number}{match[3]}"
    return {
        -marked.line: waiver
        for waiver, marked in zip(parse(toml), parse("\n".join(rows)))
        if marked.line < 0
    }
