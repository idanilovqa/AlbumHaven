"""An exception override never waits on a held publication (deadlock part 3, 6.5: no unbounded wait on a request).

Setting Interview or Non-album rarity on loose tracks marks their loose groups for Problematic Files. A save
or scan marks its groups under the inventory publication lock, so the override write tries that lock for a
bounded moment; while a publication holds it, the write keeps a durable intent, answers at once, and the drain
applies the intents under the lock once the publication ends, in order. Every read of the overrides already
shows a pending one, and a later write never lets an older intent overtake it.
"""
from __future__ import annotations

import psycopg
import pytest

from tests.py.test_ignored_repair_intents_postgres import ANSWER_SECONDS, _answered, _drained, _timed
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_index_two_writers_postgres import loose  # noqa: F401 (live fixture)
from tests.py.test_problematic_loose_groups_postgres import loose_library  # noqa: F401 (live fixture)


def _set(loose, value):
    from music_app.services.exception_overrides import set_track_exception_overrides

    return set_track_exception_overrides(loose.fixture.config, {path: value for path in loose.paths})


def _stored(loose):
    with psycopg.connect(loose.fixture.setup_url) as connection:
        return dict(connection.execute(
            "select track_key, override_payload ->> 'exception_type' from library.exception_overrides "
            "where track_key = any(%s)", (loose.paths,)).fetchall())


def _pending(loose):
    with psycopg.connect(loose.fixture.setup_url) as connection:
        return connection.execute(
            "select count(*) from library.exception_override_intents where failed_at is null").fetchone()[0]


def _shown(loose):
    from music_app.services.exception_overrides import load_exception_overrides

    overrides = load_exception_overrides(loose.fixture.config)
    return {path: overrides.get(path) for path in loose.paths}


def test_an_override_during_a_held_publication_answers_within_a_second_and_applies_after_it(loose):
    loose.clear_marks()
    save = loose.save()
    try:
        result, elapsed = _timed(lambda: _set(loose, "Non-album rarity"))
        # The page's optimistic update stands: the write answers with the values it was given.
        assert result == {path: "Non-album rarity" for path in loose.paths}
        assert elapsed < ANSWER_SECONDS, f"The override answered after {elapsed:.3f} s."
        assert _stored(loose) == {}
        assert _pending(loose) == 1
        # A reload reads the overrides: the pending one already shows.
        assert _shown(loose) == {path: "Non-album rarity" for path in loose.paths}
        assert loose.marked() == []
    finally:
        save.rollback()
        save.close()
    _drained(loose)
    assert _stored(loose) == {path: "Non-album rarity" for path in loose.paths}
    assert _pending(loose) == 0
    # Problematic Files re-checks both loose groups, as after a direct write.
    assert loose.marked() == ["strays a", "strays b"]


def test_an_override_with_no_publication_held_applies_at_once_and_keeps_no_intent(loose):
    from music_app.services.rule_state_postgres import RuleStatePostgresAdapter

    loose.clear_marks()
    adapter = RuleStatePostgresAdapter(loose.fixture.config)
    assert adapter.upsert_exception_overrides({path: "Interview" for path in loose.paths}) == "applied"
    assert _stored(loose) == {path: "Interview" for path in loose.paths}
    assert _pending(loose) == 0
    assert loose.marked() == ["strays a", "strays b"]


def test_a_later_write_is_never_overtaken_by_an_older_pending_intent(loose):
    """The Exception/Album rule clears an exception when the Album tag is set: that clear, written after the
    publication ends, applies the pending exception first and so has the last word."""
    from music_app.services.rule_state_postgres import RuleStatePostgresAdapter

    adapter = RuleStatePostgresAdapter(loose.fixture.config)
    save = loose.save()
    try:
        assert _answered(lambda: adapter.upsert_exception_overrides(
            {path: "Interview" for path in loose.paths})) == "pending"
    finally:
        save.rollback()
        save.close()
    assert adapter.upsert_exception_overrides({path: "" for path in loose.paths}) == "applied"
    assert _stored(loose) == {path: "" for path in loose.paths}
    assert _pending(loose) == 0
    assert _shown(loose) == {path: "" for path in loose.paths}


@pytest.mark.parametrize("pending_first", [False, True], ids=["alone", "after a pending override"])
def test_a_tag_edit_completed_on_its_own_takes_the_bounded_write(loose, pending_first):
    """Edit Tags' exception-only save completes its intent outside the tag save: its overrides take the same
    bounded write, and its intent still completes while a publication holds the library."""
    from music_app.services.rule_state_postgres import RuleStatePostgresAdapter
    from music_app.services.tag_edit_intents_postgres import PostgresTagEditIntentRepository

    repository = PostgresTagEditIntentRepository(loose.fixture.config)
    intent_id = repository.prepare_intent(
        library_root_identity="override-intents",
        changes=[{"path": path, "old_values": {"exception_type": ""},
                  "requested_values": {"exception_type": "Interview"}} for path in loose.paths],
    )
    save = loose.save()
    try:
        if pending_first:
            assert _answered(lambda: RuleStatePostgresAdapter(loose.fixture.config).upsert_exception_overrides(
                {path: "Non-album rarity" for path in loose.paths})) == "pending"
        _answered(lambda: repository.complete(intent_id, exception_updates={path: "Interview" for path in loose.paths}))
        assert _pending(loose) == (2 if pending_first else 1)
        assert _shown(loose) == {path: "Interview" for path in loose.paths}
        assert repository.request_status(intent_id) == "completed"
    finally:
        save.rollback()
        save.close()
    _drained(loose)
    assert _stored(loose) == {path: "Interview" for path in loose.paths}
    assert _pending(loose) == 0
