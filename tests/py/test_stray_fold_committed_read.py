"""The committed fold read and the bounded stray rule, against the links the publication stores.

A completed save answers with the folds of its committed albums (owner, 2026-11-29, "Fold immediately").
That read is the publication's rule over the stored rows, so on a published library it must name exactly
the stored links of the albums it scopes. The rule pairs only the albums that can be a stray; the same SQL
with every same-title album as a possible stray is the reference it must agree with, on hand-made cases and
on generated libraries.
"""
from __future__ import annotations

import random
from collections import defaultdict

import pytest

from tests.e2e.support import isolatedPostgres
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_stray_fold_decision import ACCENTED, PLAIN, TITLES, _album, _refresh_every_album

SONGS = (*TITLES, ("Fourth Song", 190), ("Fifth Song", 240), ("Sixth Song", 180))


def _reference_rule():
    from music_app.services import scoped_relation_projection as rule

    assert rule.STRAY_RULE_CTES.count("from possible_strays small") == 1
    return rule.STRAY_RULE_CTES.replace("from possible_strays small", "from paired_albums small")


def _albums(fixture):
    """Every album: its tracks' paths, title identity and the album it folds into."""
    with isolatedPostgres._connect(fixture.runtime_url) as connection:
        rows = connection.execute(
            """
            select albums.id, files.private_path, library.duplicate_identity_text(albums.title) as identity,
              (albums.metadata #>> '{stray_duplicate_of,album_id}')::bigint as owner_id
            from library.local_track_files files
            join library.local_tracks tracks on tracks.id = files.track_id
            join library.local_albums albums on albums.id = tracks.album_id
            where files.scan_cache_stale is false
            """
        ).fetchall()
    albums = defaultdict(lambda: {"paths": set()})
    for row in rows:
        albums[row["id"]]["paths"].add(row["private_path"])
        albums[row["id"]].update(identity=row["identity"], owner=row["owner_id"])
    return dict(albums)


def _committed(fixture, paths):
    from music_app.services.stray_fold_decision import decide_committed_folds

    answer = decide_committed_folds(fixture.config, {path: {"album": "unchanged"} for path in paths})
    assert answer["ok"] is True
    return {frozenset(album["track_paths"]): frozenset(album["folds_into"]) for album in answer["albums"]}


def _assert_committed_reads_the_links(fixture):
    """For every album: the committed read of its files names the stored folds of its title scope."""
    albums = _albums(fixture)
    for album_id, album in albums.items():
        # The rule scopes the album and the albums folded into it by their title identities.
        identities = {album["identity"]} | {other["identity"] for other in albums.values() if other["owner"] == album_id}
        expected = {
            frozenset(other["paths"]): frozenset(albums[other["owner"]]["paths"])
            for other in albums.values()
            if other["owner"] and other["identity"] in identities and other["identity"]
        }
        assert _committed(fixture, album["paths"]) == expected, f"album {album_id}"


def _links_under(fixture, monkeypatch, rule_ctes):
    from music_app.services import scoped_relation_projection as rule

    with monkeypatch.context() as scoped:
        scoped.setattr(rule, "STRAY_RULE_CTES", rule_ctes)
        _refresh_every_album(fixture)
    return {album_id: album["owner"] for album_id, album in _albums(fixture).items()}


def _retitle(fixture, titles):
    """A seed stores one album per tag set, so same-title albums are made by retitling stored ones."""
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for stored, title in titles.items():
            connection.execute("update library.local_albums set title = %s where title = %s", (title, stored))
        connection.commit()


def _several_sources(fixture):
    stray = _album(fixture, "Stray", "Stray", artist="Guest", titles=TITLES[:1])
    three = _album(fixture, "Three", "Three")
    five = _album(fixture, "Five", "Five", artist="Other Artist", titles=SONGS[:5])
    fixture.seed(*stray, *three, *five)
    _retitle(fixture, {"Stray": PLAIN, "Three": PLAIN, "Five": ACCENTED})


def _tied_sources(fixture):
    stray = _album(fixture, "Stray", "Stray", artist="Guest", titles=TITLES[:1])
    first = _album(fixture, "First", "First")
    second = _album(fixture, "Second", "Second", artist="Other Artist")
    fixture.seed(*stray, *first, *second)
    _retitle(fixture, {"Stray": PLAIN, "First": PLAIN, "Second": ACCENTED})


def _equal_size_tie(fixture):
    first, second = _album(fixture, "One", "One"), _album(fixture, "Two", "Two")
    fixture.seed(*first, *second)
    _retitle(fixture, {"One": PLAIN, "Two": ACCENTED})


def _unfolded(fixture):
    _equal_size_tie(fixture)
    _refresh_every_album(fixture)
    _retitle(fixture, {ACCENTED: "Loud Winter"})


def _split_copy(fixture):
    whole = _album(fixture, "Whole", "Whole")
    copy = _album(fixture, "Copy", "Copy", artist="Guest", titles=TITLES[:1])
    second = fixture.entry("Guest/Copy/01b.flac", album="Copy", artist="Guest")
    second.update(album_artist="Guest", title=TITLES[0][0], track_number=1, duration_seconds=TITLES[0][1], year=1971)
    fixture.seed(*whole, *copy, second)
    _retitle(fixture, {"Whole": PLAIN, "Copy": ACCENTED})


def _compilation_without_artist_row(fixture, album_artist):
    _equal_size_tie(fixture)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        connection.execute(
            """update library.local_albums set artist_id = null,
                 metadata = (metadata - 'stray_duplicate_of' - 'album_artist')
                   || jsonb_strip_nulls(jsonb_build_object('album_artist', %s::text))""",
            (album_artist,),
        )
        connection.commit()


CASES = {
    "folds_into_a_twin": _equal_size_tie,
    "unfolds_after_a_retitle": _unfolded,
    "split_copy": _split_copy,
    "compilation_named": lambda fixture: _compilation_without_artist_row(fixture, "Various Artists"),
    "compilation_unnamed": lambda fixture: _compilation_without_artist_row(fixture, ""),
    "stray_with_several_sources": _several_sources,
    "tie_for_the_best_source": _tied_sources,
}


@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
def test_live_the_bounded_rule_and_the_committed_read_agree_with_the_reference(
    watcher_repair_inventory, monkeypatch, case,
):
    from music_app.services import scoped_relation_projection as rule

    fixture = watcher_repair_inventory
    case(fixture)

    reference = _links_under(fixture, monkeypatch, _reference_rule())
    assert _links_under(fixture, monkeypatch, rule.STRAY_RULE_CTES) == reference
    _assert_committed_reads_the_links(fixture)


def test_live_the_named_cases_fold_as_the_rule_says(watcher_repair_inventory, monkeypatch):
    """The cases above are not vacuous: each stray folds into the source the rule chooses."""
    fixture = watcher_repair_inventory
    _several_sources(fixture)
    _refresh_every_album(fixture)
    albums = _albums(fixture)
    by_size = {len(album["paths"]): album_id for album_id, album in albums.items()}
    assert albums[by_size[1]]["owner"] == by_size[5], "the stray folds into its largest source"
    assert albums[by_size[3]]["owner"] is None


def _generated_library(fixture, seed):
    rng = random.Random(seed)
    titles = (PLAIN, ACCENTED, "Live", "Greatest Hits")
    artists = ("Twin Artist", "Other Artist", "Guest", "Various Artists")
    entries, retitles, compilations = [], {}, []
    # An album with an artist row is unique by artist, title, year and edition (local_albums_semantic_identity_key),
    # so a retitle takes a title still free for its artist and year. The plain and accented titles are two keys
    # of one duplicate identity, so twins remain.
    taken = set()
    for number in range(40):
        artist, year = rng.choice(artists), rng.choice((1971, 1971, 1999))
        stored = f"Generated {seed} {number}"
        songs = rng.sample(SONGS, rng.choice((1, 1, 2, 3, 3, 4, 5, 6)))
        for position, (title, duration) in enumerate(songs, start=1):
            for copy in ("", "b") if rng.random() < 0.08 else ("",):
                entry = fixture.entry(f"{artist}/G{number}/{position:02}{copy}.flac", album=stored, artist=artist)
                entry.update(album_artist=artist, title=title, track_number=position, year=year,
                             duration_seconds=duration + rng.choice((0, 0, 1, 2, 3, 5)))
                entries.append(entry)
        compilation = rng.random() < 0.15
        if compilation:
            compilations.append((stored, rng.choice(("Various Artists", "", None))))
        free = [title for title in rng.sample(titles, len(titles)) if compilation or (artist, year, title) not in taken]
        if free:
            retitles[stored] = free[0]
            if not compilation:
                taken.add((artist, year, free[0]))
    fixture.seed(*entries)
    with isolatedPostgres._connect(fixture.setup_url) as connection:
        for stored, album_artist in compilations:
            connection.execute(
                """update library.local_albums set artist_id = null,
                     metadata = (metadata - 'album_artist')
                       || jsonb_strip_nulls(jsonb_build_object('album_artist', %s::text))
                   where title = %s""",
                (album_artist, stored),
            )
        connection.commit()
    _retitle(fixture, retitles)


@pytest.mark.parametrize("seed", range(6))
def test_live_generated_libraries_fold_the_same_under_the_bounded_rule(watcher_repair_inventory, monkeypatch, seed):
    from music_app.services import scoped_relation_projection as rule

    fixture = watcher_repair_inventory
    _generated_library(fixture, seed)

    reference = _links_under(fixture, monkeypatch, _reference_rule())
    assert any(reference.values()), "a generated library with no fold proves nothing"
    assert _links_under(fixture, monkeypatch, rule.STRAY_RULE_CTES) == reference
    _assert_committed_reads_the_links(fixture)


def test_live_the_committed_read_is_the_timeout_and_one_statement(watcher_repair_inventory, monkeypatch):
    import psycopg

    fixture = watcher_repair_inventory
    _several_sources(fixture)
    _refresh_every_album(fixture)
    stray = next(album for album in _albums(fixture).values() if len(album["paths"]) == 1)
    statements = []
    original = psycopg.Cursor.execute

    def execute(cursor, query, *args, **kwargs):
        result = original(cursor, query, *args, **kwargs)
        statements.append(cursor.rowcount if cursor.pgresult is not None else None)
        return result

    with monkeypatch.context() as counted:
        counted.setattr(psycopg.Cursor, "execute", execute)
        folds = _committed(fixture, stray["paths"])

    assert len(folds) == 1
    # The timeout, then the decision answering only the album that folds.
    assert len(statements) == 2 and statements[1] == 1, statements


def test_live_the_committed_read_says_where_its_time_went(watcher_repair_inventory):
    """A check that took long explains itself: waiting for a connection, a first short statement, the server
    planning the check, or running it. The same for a save that folds nothing."""
    from music_app.services.edit_tag_timings import collect_persistence_stages

    fixture = watcher_repair_inventory
    _several_sources(fixture)
    _refresh_every_album(fixture)
    albums = _albums(fixture)
    for album in albums.values():
        with collect_persistence_stages() as stages:
            folds = _committed(fixture, album["paths"])
        assert list(stages) == ["connection", "first_statement", "planning", "execution"]
        assert all(took >= 0 for took in stages.values()) and stages["planning"] > 0, stages
        assert frozenset(album["paths"]) in folds or album["owner"] is None
