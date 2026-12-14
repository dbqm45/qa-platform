"""Which stories and acceptance criteria a scenario covers, read from its tags.

A scenario names a story with the tag ``@PAY-124`` and one of its acceptance
criteria with ``@PAY-124:AC-2`` (a tag cannot hold ``/``). The keys become the
``items`` of ``tests.completed``; the criteria go into the JUnit report's test
case names, as ``PAY-124/AC-2``, which is what DI Definition looks for.

Pure: tags in, keys and criteria out. Any other tag is ignored.
"""

import re
from collections.abc import Iterable
from typing import NamedTuple

_KEY = r"[A-Z][A-Z0-9]+-[0-9]+"
_KEY_TAG = re.compile(rf"^({_KEY})(?::(AC-[0-9]+))?$")

# DI Definition's reading of a test name (packages/core/src/connectors/tests.ts, ``testRefs``):
# a key, then a criterion (``PAY-124/AC-2``, ``TSK-57 AC-1``, ``PAY-125 \u203a AC-3``); or a key in
# the class and a criterion in the name.
_REF = re.compile(rf"\b({_KEY})\s*(?:/|:|\u203a|>|\s)\s*(AC-\d+)\b")
_AC = re.compile(r"\b(AC-\d+)\b")
_KEY_ONLY = re.compile(rf"\b({_KEY})\b")


class Criterion(NamedTuple):
    """One acceptance criterion of a story, e.g. ``PAY-124`` and ``AC-2``."""

    item: str
    ac: str

    def __str__(self) -> str:
        return f"{self.item}/{self.ac}"


def item_keys(tags: Iterable[str]) -> tuple[str, ...]:
    """Story keys the tags name (``@PAY-124`` or ``@PAY-124:AC-2``), first seen first."""
    keys = (m.group(1) for m in map(_KEY_TAG.fullmatch, tags) if m)
    return tuple(dict.fromkeys(keys))


def criteria(tags: Iterable[str]) -> tuple[Criterion, ...]:
    """Acceptance criteria the tags name (``@PAY-124:AC-2``), first seen first."""
    found = (
        Criterion(m.group(1), m.group(2)) for m in map(_KEY_TAG.fullmatch, tags) if m and m.group(2)
    )
    return tuple(dict.fromkeys(found))


def named_criteria(name: str, classname: str = "") -> tuple[Criterion, ...]:
    """The criteria DI Definition finds in a test case's name and class."""
    found: dict[Criterion, None] = {}
    for text in (name, classname):
        for m in _REF.finditer(text):
            if not m.group(1).startswith("AC-"):
                found[Criterion(m.group(1), m.group(2))] = None
    if not found and classname:
        key = _KEY_ONLY.search(classname)
        if key and not key.group(1).startswith("AC-"):
            for m in _AC.finditer(name):
                found[Criterion(key.group(1), m.group(1))] = None
    return tuple(found)


def traced_name(name: str, classname: str, tags: Iterable[str]) -> str:
    """``name`` with the tagged criteria it does not already name, e.g.
    ``Retry sends the payment again [PAY-124/AC-2]``; unchanged when it names them all."""
    named = set(named_criteria(name, classname))
    missing = [str(c) for c in criteria(tags) if c not in named]
    return f"{name} [{', '.join(missing)}]" if missing else name
