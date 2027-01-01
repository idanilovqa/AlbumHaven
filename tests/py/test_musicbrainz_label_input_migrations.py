"""library.musicbrainz_label_input is replaced whole by each migration that changes it: the last one applied must read
every table any of them reads, or a change of that table marks no album for the Problematic Files index."""
from __future__ import annotations

import re
from pathlib import Path

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations" / "postgres"
DEFINITION = re.compile(r"create or replace function library\.musicbrainz_label_input\(.*?^\$\$;", re.S | re.M)
# Read once and since dropped on purpose: none.
RETIRED: set[str] = set()


def _definitions() -> dict[str, str]:
    found = {}
    for path in sorted(MIGRATIONS.glob("*.sql")):
        match = DEFINITION.search(path.read_text(encoding="utf-8"))
        if match:
            found[path.name] = match.group(0)
    return found


def _tables(body: str) -> set[str]:
    return set(re.findall(r"^    when '(\w+)' then", body, re.M))


def test_the_last_definition_reads_every_table_an_earlier_one_reads():
    definitions = _definitions()
    last = max(definitions)
    every = set().union(*map(_tables, definitions.values())) - RETIRED

    assert _tables(definitions[last]) == every, f"{last} leaves out {sorted(every - _tables(definitions[last]))}"
    assert {"research_answers", "web_facts", "local_album_tag_exceptions"} <= every


def test_the_last_definition_reads_of_each_table_what_the_latest_earlier_one_reads():
    """A later body that reads a table differently changes on purpose; one that copies an older body loses a field."""
    definitions = _definitions()
    *earlier, last = sorted(definitions)

    def branch(name: str, table: str) -> str | None:
        found = re.search(rf"^    when '{table}' then(.*?)(?=^    when '|^  end)", definitions[name], re.S | re.M)
        return found and " ".join(re.sub(r"--[^\n]*", "", found.group(1)).split())

    for table in _tables(definitions[last]):
        before = next((branch(name, table) for name in reversed(earlier) if branch(name, table)), None)
        assert before in (None, branch(last, table)), table
