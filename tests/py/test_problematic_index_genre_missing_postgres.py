"""An album whose MusicBrainz release group carries no genre is listed under "MBID: Remote info update needed"
(migration 0964, real Postgres).

The flag follows the gallery card's rule for the release group's own names, is set and cleared where the group or
the album's decision is written, and never for a group that was not looked up. The label and its filter keep their
one name; the item stores the genre reason for the album's detail.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from psycopg.types.json import Jsonb

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_problematic_index_musicbrainz_labels_postgres import (  # noqa: F401 (fixture)
    _album, _by_name, _clear_marks, _marked, _page, _sql, labelled_library,
)

REMOTE = "MBID: Remote info update needed"
FLAG = "musicbrainz_genre_missing"
GROUP, OTHER_GROUP = "00000000-0000-4000-8000-000000000964", "00000000-0000-4000-8000-000000000965"
ROCK = [{"name": "rock", "count": 3}]


def _group(fixture, mbid=GROUP, *, genres=(), tags=()):
    """A stored release group; ``tags=None`` is one never looked up."""
    _sql(fixture, "insert into integration.musicbrainz_release_groups (mbid, title, genres, tags, refreshed_at)"
                  " values (%(mbid)s, 'Plain Album', %(genres)s, %(tags)s, now())"
                  " on conflict (mbid) do update set genres = excluded.genres, tags = excluded.tags",
         {"mbid": mbid, "genres": Jsonb(list(genres)), "tags": None if tags is None else Jsonb(list(tags))})


def _decide(fixture, album, mbid=GROUP):
    _sql(fixture, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                  " release_group_mbid, decision_source, matcher_version, observed_at)"
                  " values (%(library_id)s, %(album_key)s, 'release_group', %(mbid)s, 'automatic', 1, now())"
                  " on conflict (library_id, album_key) do update set release_group_mbid = excluded.release_group_mbid",
         {**album, "mbid": mbid})


def _flagged(fixture, album, reason=FLAG):
    return bool(_sql(fixture, "select 1 from library.musicbrainz_contribution_flags where library_id = %(library_id)s"
                              " and album_key = %(album_key)s and source = 'automatic' and reason = %(reason)s",
                     {**album, "reason": reason}))


def test_live_an_album_of_a_looked_up_group_without_a_genre_is_listed_for_its_genre(labelled_library):
    fixture = labelled_library
    plain = _album(fixture, "Plain Album")
    _group(fixture)
    _clear_marks(fixture)

    _decide(fixture, plain)

    assert _flagged(fixture, plain) and _marked(fixture, plain), "the decision flags and marks its album itself"
    page = _page(fixture)
    item = _by_name(page)["Plain Album"]
    assert REMOTE in item["problem_reasons"], "the label on the album keeps its one name"
    assert item["musicbrainz_remote_reasons"] == ["genre"]
    assert [name for name in page["problem_reason_types"] if name.startswith(REMOTE)] == [REMOTE], "one filter entry"
    assert [row["name"] for row in _page(fixture, reasons=(REMOTE,), query="plain")["items"]] == ["Plain Album"]


def test_live_a_group_not_looked_up_raises_nothing_until_its_tags_are_stored(labelled_library):
    fixture = labelled_library
    plain = _album(fixture, "Plain Album")
    _group(fixture, tags=None)
    _decide(fixture, plain)
    assert not _flagged(fixture, plain), "never looked up: MusicBrainz may well have a genre"

    _clear_marks(fixture)
    _group(fixture, tags=[{"name": "seen live", "count": 2}])
    assert _flagged(fixture, plain) and _marked(fixture, plain), "looked up, and no tag is a genre"

    _clear_marks(fixture)
    _group(fixture, tags=[{"name": "seen live", "count": 2}])
    assert not _marked(fixture, plain), "a group stored again unchanged marks nothing"

    _group(fixture, genres=ROCK)
    assert not _flagged(fixture, plain) and _marked(fixture, plain)
    assert REMOTE not in _by_name(_page(fixture))["Plain Album"]["problem_reasons"]


@pytest.mark.parametrize(("genres", "tags", "shows"), [
    (ROCK, [], True),
    ([{"name": "rock", "count": -1}], [], False),
    ([{"name": "  ", "count": 2}], [], False),
    ([], [{"name": "Shoe Gaze", "count": 1}], True),
    ([], [{"name": "Shoe Gaze", "count": -2}], False),
    ([], [{"name": "seen live", "count": 9}], False),
])
def test_live_the_flag_follows_the_cards_rule_for_the_groups_own_names(labelled_library, genres, tags, shows):
    from music_app.services.library_browse_postgres import _album_genre_sql

    fixture = labelled_library
    plain = _album(fixture, "Plain Album")
    _sql(fixture, "insert into integration.musicbrainz_tag_classes (tag_normalized, computed_class, reviewed_class,"
                  " reviewed_genre_name, classified_at) values ('shoe gaze', 'unclassified', 'genre', 'shoegaze', now()),"
                  " ('seen live', 'junk', null, null, now())"
                  " on conflict (tag_normalized) do update set reviewed_class = excluded.reviewed_class,"
                  " reviewed_genre_name = excluded.reviewed_genre_name, computed_class = excluded.computed_class")
    _group(fixture, genres=genres, tags=tags)
    _decide(fixture, plain)

    [card] = _sql(fixture, f"select {_album_genre_sql('albums.id')} from library.local_albums albums"
                           " where albums.id = %(id)s", dict(plain))
    assert bool(card["album_genres"]) is shows, "the card, with no Discogs release and no matched artist"
    assert _flagged(fixture, plain) is not shows


def test_live_a_decision_moved_or_removed_takes_its_flag_along(labelled_library):
    fixture = labelled_library
    plain, quiet = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    _group(fixture)
    _group(fixture, OTHER_GROUP, genres=ROCK)
    _decide(fixture, plain)
    _decide(fixture, quiet)
    assert _flagged(fixture, plain) and _flagged(fixture, quiet)

    _decide(fixture, plain, OTHER_GROUP)
    assert not _flagged(fixture, plain) and _flagged(fixture, quiet), "only the album whose decision moved"

    _sql(fixture, "delete from library.local_album_musicbrainz_releases where album_key = %(album_key)s", dict(quiet))
    assert not _flagged(fixture, quiet)


def test_live_the_one_filter_lists_the_genre_with_the_labels_other_reasons(labelled_library):
    fixture = labelled_library
    plain, quiet = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    _group(fixture)
    _decide(fixture, plain)
    _sql(fixture, "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key,"
                  " source, reason) values (%(library_id)s, 'album', %(album_key)s, 'automatic',"
                  " 'credit_repeats_artist')", dict(quiet))

    page = _page(fixture)
    items = _by_name(page)
    assert items["Plain Album"]["musicbrainz_remote_reasons"] == ["genre"]
    assert items["Quiet Album"]["musicbrainz_remote_reasons"] == ["credit"], "each reason its details can word"
    _sql(fixture, "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key,"
                  " source, reason) values (%(library_id)s, 'album', %(album_key)s, 'automatic',"
                  " 'part_number_style')", dict(plain))
    assert _by_name(_page(fixture))["Plain Album"]["musicbrainz_remote_reasons"] == ["genre", "parts"]
    assert [name for name in page["problem_reason_types"] if name.startswith(REMOTE)] == [REMOTE]
    listed = sorted(row["name"] for row in _page(fixture, reasons=(REMOTE,), query="album")["items"])
    assert listed == ["Plain Album", "Quiet Album"]
    counts = {row["filter_reason"]: row["item_count"] for row in _sql(
        fixture, "select filter_reason, item_count from library.problematic_index_reason_counts"
                 " where filter_reason like %(label)s", {"label": f"{REMOTE}%"})}
    assert counts == {REMOTE: 2}, "both are counted under the label's one name"


def test_live_the_one_time_pass_flags_albums_decided_before_and_ends(labelled_library):
    from music_app.services.musicbrainz_release_identity_postgres import MusicBrainzReleaseIdentityPostgresRepository

    fixture = labelled_library
    plain, quiet = _album(fixture, "Plain Album"), _album(fixture, "Quiet Album")
    _group(fixture)
    _group(fixture, OTHER_GROUP, genres=ROCK)
    _decide(fixture, plain)
    _decide(fixture, quiet, OTHER_GROUP)
    # As before the migration: the decisions are there, the flag is not.
    _sql(fixture, "delete from library.musicbrainz_contribution_flags where reason = %(reason)s", {"reason": FLAG})
    repository = MusicBrainzReleaseIdentityPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": fixture.setup_url},
        connect=lambda _url: isolatedPostgres._connect(fixture.setup_url))
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    first = repository.backfill_genre_missing_flags(limit=1, observed_at=now)
    assert first == {"checked": 1, "total": 2, "completed": False}, "a batch at a time, with its progress"
    assert _flagged(fixture, plain)
    second = repository.backfill_genre_missing_flags(limit=1, observed_at=now)
    assert second == {"checked": 2, "total": 2, "completed": False}
    assert repository.backfill_genre_missing_flags(limit=1, observed_at=now) == {
        "checked": 2, "total": 2, "completed": True}
    assert repository.backfill_genre_missing_flags(limit=1, observed_at=now) is None, "once"
    assert _flagged(fixture, plain) and not _flagged(fixture, quiet)
