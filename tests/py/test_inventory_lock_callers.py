"""The inventory publication lock's statement names who takes it, so a wait in the database's log says who waited."""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

from music_app.services import relation_projection_postgres as relations
from music_app.services import scan_cache_persistence as persistence

REPOSITORY = Path(__file__).resolve().parents[2]
LOCK = "select pg_advisory_xact_lock(hashtext('album-haven:local-inventory-publication'))"
TAKES_THE_LOCK = {"inventory_publication_advisory_lock_sql", "_inventory_publication_advisory_lock_sql"}
PASSES_A_CALLER = {"persist_targeted_inventory_mutation", "publish_folders", "publish"}


SCANS = {"scan_batch", "scan_cue", "quick_scan"}


@pytest.mark.parametrize("caller", sorted(set(relations.INVENTORY_LOCK_CALLERS) - SCANS))
def test_the_name_follows_the_unchanged_lock_call(caller):
    assert relations.inventory_publication_advisory_lock_sql(caller=caller) == f"{LOCK} /* {caller} */;"
    assert relations.inventory_publication_advisory_lock_sql(shared=True, caller=caller) == (
        f"{LOCK.replace('xact_lock', 'xact_lock_shared')} /* {caller} */;"
    )


@pytest.mark.parametrize("caller", sorted(SCANS))
def test_a_scans_lock_also_keeps_the_search_lists_short_for_its_transaction(caller):
    """In the same statement, so a scan asks the database nothing more, and only until its transaction ends."""
    assert relations.inventory_publication_advisory_lock_sql(caller=caller) == (
        f"{LOCK}, set_config('gin_pending_list_limit', '64', true) /* {caller} */;"
    )


def test_a_lock_taken_without_a_name_is_logged_as_unnamed():
    assert relations.inventory_publication_advisory_lock_sql() == f"{LOCK} /* unnamed */;"


def test_a_name_that_is_not_one_of_the_fixed_words_is_refused():
    with pytest.raises(ValueError):
        relations.inventory_publication_advisory_lock_sql(caller="*/ anything")


def test_the_cover_writers_bounded_lock_is_named_too():
    statement = persistence._bounded_cover_mutation_inventory_lock_sql()
    assert statement.count("/* cover_write */") == 1
    assert statement.startswith("select pg_advisory_xact_lock_shared(") and " from (select set_config(" in statement


def _calls():
    for folder in ("music_app", "scripts"):
        for path in sorted((REPOSITORY / folder).rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            if not any(name in source for name in TAKES_THE_LOCK | {"persist_targeted_inventory_mutation"}):
                continue
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.Call):
                    name = getattr(node.func, "attr", getattr(node.func, "id", ""))
                    yield f"{path.relative_to(REPOSITORY).as_posix()}:{node.lineno}", name, node


def test_every_place_that_takes_the_lock_names_itself():
    seen, unnamed, unknown = set(), [], []
    for place, name, node in _calls():
        if name not in TAKES_THE_LOCK | PASSES_A_CALLER:
            continue
        caller = next((keyword.value for keyword in node.keywords if keyword.arg == "caller"), None)
        if caller is None:
            unnamed.append(f"{place} {name}")
        elif isinstance(caller, ast.Constant):
            seen.add(caller.value)
            unknown += [] if caller.value in relations.INVENTORY_LOCK_CALLERS else [f"{place} {caller.value}"]
    assert not unnamed and not unknown
    # No word is left over, and "unnamed" is nobody's name.
    assert seen == set(relations.INVENTORY_LOCK_CALLERS) - {"unnamed"}


def test_a_targeted_saves_name_reaches_the_statement():
    taken = []

    class Stop(Exception):
        pass

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_error):
            return False

        def execute(self, sql, _params=None):
            taken.append(sql)
            raise Stop

    adapter = persistence.PostgresScanCacheAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://made-up"}, connect=lambda _url: Connection(),
    )
    for named, expected in (({"caller": "entry_update"}, "entry_update"), ({}, "unnamed")):
        with pytest.raises(Stop):
            adapter.persist_targeted_inventory_mutation(root_id="main", active_file_entries={}, **named)
        assert taken.pop() == f"{LOCK} /* {expected} */;"
