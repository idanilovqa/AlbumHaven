"""Every stored query text with named parameters is one psycopg can run: a bare "%" operator in it fails at once, but
only against a database, where the test of a text may be skipped."""
from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest
from psycopg import ProgrammingError
from psycopg._queries import _split_query

_ROOT = Path(__file__).resolve().parents[2]
_STATEMENT = re.compile(r"\b(select|insert|update|delete)\b", re.IGNORECASE)


def test_every_module_level_query_with_named_parameters_parses():
    failed, checked = [], 0
    for path in sorted((_ROOT / "music_app").rglob("*.py")):
        if "%(" not in path.read_text(encoding="utf-8"):
            continue
        module = importlib.import_module(".".join(path.relative_to(_ROOT).with_suffix("").parts))
        for name, text in vars(module).items():
            if isinstance(text, str) and "%(" in text and _STATEMENT.search(text):
                checked += 1
                try:
                    _split_query(text.encode(), "utf-8")
                except ProgrammingError as error:
                    failed.append(f"{path.name} {name}: {error}")
    assert checked > 400 and not failed, failed


def test_a_bare_percent_operator_is_found():
    with pytest.raises(ProgrammingError):
        _split_query(b"select id % 168 from t where id = %(id)s", "utf-8")
