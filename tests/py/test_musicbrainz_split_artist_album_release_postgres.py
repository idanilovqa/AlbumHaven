"""An album of a split artist name with no album identity yet, decided by its own release (matcher 11), on real
isolated PostgreSQL.

A local name MusicBrainz splits over several artists ("per_album") leaves each album to its own evidence. Such an
album without an album identity is compared all the same; a certain release then files it under the release's
credited artist automatically, through the album identity a library owner's choice also writes, so a later manual
choice still wins and the artist's own re-check keeps it. Recorded outcomes only: nothing calls MusicBrainz.
"""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from music_app.services import musicbrainz_release_identity as identity
from music_app.services.library_browse_postgres import _album_musicbrainz_release
from music_app.services.musicbrainz_correction_display import project_correction_display
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_flags_postgres import _run
from tests.py.test_musicbrainz_artistless_albums_postgres import _seed_artistless
from tests.py.test_musicbrainz_release_identity_postgres import (
    GROUP, NOW, OTHER, RELEASE, FakeResolverClient, _outcome, _seed)

LISTED_AGAIN = next((Path(__file__).resolve().parents[2] / "migrations" / "postgres").glob("0967_*.sql"))
ITS_YEAR = LISTED_AGAIN.with_name("0978_ask_again_albums_beside_a_group_of_their_year.sql")
SECOND = "00000000-0000-4000-8000-0000000000a9"


def _split(setup_url, ids):
    """"Other" is a split name: its match is per_album, and its album "Elsewhere" has no identity, only the two
    artists it was suggested."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_artist_musicbrainz_matches set state = 'per_album', artist_mbid = null"
                           " where local_artist_id = %s", (ids["other"],))
        connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                           " values (%s, 'Other', %s)", (SECOND, NOW))
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-else'"
                                        ).fetchone()["library_id"]
        for mbid, favoured in ((OTHER, False), (SECOND, True)):
            connection.execute(
                "insert into library.local_album_artist_suggestions (library_id, album_key, artist_mbid, found_count,"
                " sampled_count, favoured, matcher_version, observed_at) values (%s, 'rel-else', %s, 1, 2, %s, 5, %s)",
                (library_id, mbid, favoured, NOW))
        connection.commit()


def _found(credit):
    """Elsewhere is a certain release credited to ``credit``."""
    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["local_title"] == "Elsewhere":
                album.update(state="release", release_group_mbid=GROUP, release_mbid=RELEASE, diagnostic=None,
                             signals=["track_count", "track_list"])
        if any(album["title"] == "Elsewhere" for album in context["albums"]):
            result["release_groups"] = {GROUP: {"id": GROUP, "title": "Elsewhere", "primary_type": "Album",
                                                "secondary_types": [], "first_release_date": "1993"}}
            result["releases"] = {RELEASE: {"id": RELEASE, "title": "Elsewhere", "date": "1993",
                                            "release_group_id": GROUP, "media": [],
                                            "artist_credit": [{"name": "Other", "artist_mbid": credit,
                                                               "join_phrase": ""}]}}
        return result
    return outcome


def _state(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        release = connection.execute("select state, decision_source from library.local_album_musicbrainz_releases"
                                     " where album_key = 'rel-else'").fetchone()
        identity = connection.execute("select artist_mbid::text, decision_source, evidence ->> 'method' as method"
                                      " from library.local_album_artist_identities where album_key = 'rel-else'"
                                      ).fetchone()
        suggestions = connection.execute("select count(*) as n from library.local_album_artist_suggestions"
                                         " where album_key = 'rel-else'").fetchone()["n"]
    return (release and (release["state"], release["decision_source"]),
            identity and (identity["artist_mbid"], identity["decision_source"], identity["method"]), suggestions)


def test_a_split_artists_undecided_album_is_compared_and_its_certain_release_files_it_under_the_credit(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _split(setup_url, ids)

    _run(monkeypatch, repository, ids, _found(OTHER))

    # The release decides the album, files it under the credited artist and ends its artist suggestions.
    assert _state(setup_url) == (("release", "automatic"), (OTHER, "automatic", "release"), 0)


def test_a_release_credited_to_no_suggested_artist_files_nothing(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _split(setup_url, ids)
    stranger = "00000000-0000-4000-8000-0000000000aa"
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                           " values (%s, 'Stranger', %s)", (stranger, NOW))
        connection.commit()

    _run(monkeypatch, repository, ids, _found(stranger))

    release, identity, suggestions = _state(setup_url)
    assert identity is None and suggestions == 2


def test_the_artists_recheck_and_a_later_manual_choice_keep_their_own_rules(monkeypatch):
    from music_app.services.musicbrainz_enrichment_postgres import MATCHER_VERSION, _replace_album_identities_sql

    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _split(setup_url, ids)
    _run(monkeypatch, repository, ids, _found(OTHER))

    # The artist's re-check certain of none of its albums keeps an identity a release decided.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(_replace_album_identities_sql(), {
            "local_artist_id": ids["other"], "album_identities": "[]", "matcher_version": MATCHER_VERSION,
            "observed_at": NOW + timedelta(hours=1)})
        connection.commit()
    assert _state(setup_url)[1] == (OTHER, "automatic", "release")

    # A manual identity is never replaced by a later release decision.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_artist_identities set artist_mbid = %s,"
                           " decision_source = 'manual', evidence = jsonb_build_object('method', 'manual_release')"
                           " where album_key = 'rel-else'", (SECOND,))
        connection.commit()
    _run(monkeypatch, repository, ids, _found(OTHER), at=NOW + timedelta(days=1))
    assert _state(setup_url)[1] == (SECOND, "manual", "manual_release")


def test_a_part_album_separated_from_a_split_album_is_filed_by_the_artists_its_name_was_suggested(monkeypatch):
    # Separating an album keeps its suggestions on the album it left: the part has none of its own until decided.
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _split(setup_url, ids)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-else'"
                                        ).fetchone()["library_id"]
        connection.execute("insert into library.local_albums (library_id, artist_id, album_key, title, release_year,"
                           " metadata) values (%s, %s, 'rel-else-base', 'Elsewhere Sessions', 1993, '{}'::jsonb)",
                           (library_id, ids["other"]))
        connection.execute("update library.local_album_artist_suggestions set album_key = 'rel-else-base'"
                           " where album_key = 'rel-else'")
        connection.commit()

    _run(monkeypatch, repository, ids, _found(OTHER))

    assert _state(setup_url)[1] == (OTHER, "automatic", "release")
    # The album it left keeps its suggestions: it is decided on its own.
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as n from library.local_album_artist_suggestions"
                                  " where album_key = 'rel-else-base'").fetchone()["n"] == 2


def test_a_split_artists_album_whose_files_are_all_gone_is_never_looked_up(monkeypatch):
    from tests.py.test_musicbrainz_release_identity_postgres import _add_file, _music_root

    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _split(setup_url, ids)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-else'"
                                        ).fetchone()["library_id"]
        root_id = _music_root(connection, library_id)
        # Its files left the library: their rows stay, marked stale.
        for track_key in ("rel-else-1", "rel-else-2"):
            _add_file(connection, root_id, track_key, f"/music-root/{track_key}.flac", stale=True)
        connection.commit()
    seen = []

    def outcome(context):
        seen.extend(album["title"] for album in context["albums"])
        return _found(OTHER)(context)

    _run(monkeypatch, repository, ids, outcome)

    assert "Elsewhere" not in seen
    assert _state(setup_url) == (None, None, 2)


def _certain(credit, *, name="Other", title="Elsewhere", signals=("durations", "track_count", "track_list"),
             quality="order_exact", joined=False):
    """Elsewhere is ``title``, credited to ``credit``, its tracks paired as ``quality``."""
    def outcome(context):
        result = _found(credit)(context)
        for album in result["albums"]:
            if album["local_title"] == "Elsewhere":
                album.update(signals=list(signals), edition={
                    "match_quality": quality, "track_pairing": [], "track_order_differs": quality != "order_exact",
                    "unpaired_release_positions": [], "track_order_cause": None, "file_runs": [],
                    "no_matching_edition": False})
        for release in (result.get("releases") or {}).values():
            release["title"] = title
            one = {"name": name, "artist_mbid": credit, "join_phrase": " & " if joined else ""}
            release["artist_credit"] = [one, {**one, "name": "Fen Ash", "join_phrase": ""}] if joined else [one]
        return result
    return outcome


def _unmatched(setup_url, ids, name="Other"):
    """The album's artist has no MusicBrainz match."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_artist_musicbrainz_matches set state = 'per_album', artist_mbid = null"
                           " where local_artist_id = %s", (ids["other"],))
        connection.execute("update library.local_artists set name = %s where id = %s", (name, ids["other"]))
        connection.commit()


def test_a_certain_album_of_an_unmatched_artist_is_its_releases_artists_and_follows_that_release(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _unmatched(setup_url, ids)

    _run(monkeypatch, repository, ids, _certain(OTHER))
    assert _state(setup_url)[1] == (OTHER, "automatic", "release")
    # Looked up again, now as that artist's album: it stays.
    _run(monkeypatch, repository, ids, _certain(OTHER), at=NOW + timedelta(days=1))
    assert _state(setup_url)[1] == (OTHER, "automatic", "release")
    # No longer certain: the identity it gave ends.
    _run(monkeypatch, repository, ids, _certain(OTHER, signals=("track_count", "track_list", "closest_edition")),
         at=NOW + timedelta(days=2))
    assert _state(setup_url)[1] is None
    # The artist itself gains no match from one album.
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select artist_mbid from library.local_artist_musicbrainz_matches"
                                  " where local_artist_id = %s", (ids["other"],)).fetchone()["artist_mbid"] is None


def test_an_album_gets_no_identity_from_an_unsure_joined_or_otherwise_titled_release(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _unmatched(setup_url, ids)
    for day, outcome in enumerate((
            _certain(OTHER, signals=("track_count", "track_list", "closest_edition")), _certain(OTHER, quality="reordered"),
            _certain(OTHER, title="Night Ferries"), _certain(OTHER, joined=True))):
        _run(monkeypatch, repository, ids, outcome, at=NOW + timedelta(days=day))
        assert _state(setup_url)[1] is None
    # A tag joining the credited artist with another keeps both names.
    _unmatched(setup_url, ids, "Other & Fen Ash")
    _run(monkeypatch, repository, ids, _certain(OTHER), at=NOW + timedelta(days=9))
    assert _state(setup_url)[1] is None


@pytest.mark.parametrize(("tag", "joined", "artist"), [
    ("Other", False, OTHER), ("Other", True, None), ("Other & Fen Ash", False, None)])
def test_a_joint_credit_never_gives_the_albums_artist_header_an_identity_or_a_name(monkeypatch, tag, joined, artist):
    """A gallery header joins the cards that name one MusicBrainz artist, and lists the other names Album Details reads
    from the release's credit: an album two artists share brings neither to the header of one of them."""
    setup_url, repository, ids, albums = _seed(monkeypatch)
    _unmatched(setup_url, ids, tag)
    _run(monkeypatch, repository, ids, _certain(OTHER, joined=joined))
    assert _state(setup_url)[0] == ("release", "automatic")
    assert _card_artist(setup_url, "rel-else") == artist
    with isolatedPostgres._connect(setup_url) as connection:
        release = _album_musicbrainz_release(connection, albums["else"], [])
    assert str(release["release_mbid"]) == RELEASE and release["artist_alternative_names"] == []


def _card_artist(setup_url, album_key):
    """The MusicBrainz artist the album's gallery card names."""
    payload = {"albums": [{"key": album_key, "name": "A", "album_artist": "Other"}]}
    project_correction_display({"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, payload,
                               connect=lambda _url: isolatedPostgres._connect(setup_url))
    return payload["albums"][0].get("album_artist_mbid")


def test_a_certain_album_without_a_local_artist_carries_its_releases_artist_itself(monkeypatch):
    setup_url, repository, _ids, albums = _seed_artistless(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_albums set title = 'Elsewhere',"
                           " metadata = '{\"album_artist\": \"Other\"}'::jsonb where album_key = 'rel-va'")
        connection.execute("delete from ops.metadata_enrichment_jobs where local_album_id is distinct from %s",
                           (albums["va"],))
        connection.commit()
    asked = []

    def outcome(context, client):
        asked.append((context["local_artist_id"], [album["title"] for album in context["albums"]]))
        return _certain(OTHER)(context)

    monkeypatch.setattr(identity, "resolve_album_releases", outcome)
    processor = identity.MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"

    assert asked == [(None, ["Elsewhere"])]
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute("select artist_mbid::text, decision_source, tag_differs"
                                    " from library.local_album_artist_identities where album_key = 'rel-va'").fetchone()
        album = connection.execute("select artist_id from library.local_albums where album_key = 'rel-va'").fetchone()
    assert (stored["artist_mbid"], stored["decision_source"], stored["tag_differs"]) == (OTHER, "automatic", False)
    assert album["artist_id"] is None, "the album gets no local artist from it"
    assert _card_artist(setup_url, "rel-va") == OTHER


def test_another_name_of_a_certain_album_is_never_shown_by_its_artist_alone(monkeypatch):
    """The name in place of the tag comes from the change the Edits Queue lists, which can be undone, alone."""
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _unmatched(setup_url, ids, "Harbour Lights")
    _run(monkeypatch, repository, ids, _certain(OTHER))
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute("select artist_mbid::text, tag_differs from library.local_album_artist_identities"
                                    " where album_key = 'rel-else'").fetchone()
    assert (stored["artist_mbid"], stored["tag_differs"]) == (OTHER, False)


def _list_again(setup_url, step=LISTED_AGAIN):
    """The jobs ``step`` (0967) queues, by reason and owner."""
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.execute(step.read_text(encoding="utf-8"))
        connection.commit()
        return [(row["reason"], row["local_artist_id"]) for row in connection.execute(
            "select reason, local_artist_id from ops.metadata_enrichment_jobs order by id").fetchall()]


def test_a_certain_album_decided_before_takes_its_artist_without_a_request(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _unmatched(setup_url, ids)
    _run(monkeypatch, repository, ids, _certain(OTHER))
    with isolatedPostgres._connect(setup_url) as connection:  # As an earlier version left it.
        connection.execute("delete from library.local_album_artist_identities")
        connection.commit()

    assert _list_again(setup_url) == [("certain_album_artist", ids["other"])]

    def asked(*_args, **_kwargs):
        raise AssertionError("this job looks nothing up")
    monkeypatch.setattr(identity, "resolve_album_releases", asked)
    monkeypatch.setattr(repository, "load_context", asked)
    processor = identity.MusicBrainzAlbumReleaseProcessor(repository=repository, client=object(),
                                                          now=lambda: NOW + timedelta(days=1))
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    assert _state(setup_url)[1] == (OTHER, "automatic", "release")
    assert _list_again(setup_url) == [], "nothing is left to ask"


def test_an_album_two_rules_name_is_looked_up_once(monkeypatch):
    """Two crossed titles on a certain album of an artist without a match: one job, the one that asks."""
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _unmatched(setup_url, ids)
    _run(monkeypatch, repository, ids, _certain(OTHER))
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_artist_identities")
        media = [{"position": 1, "tracks": [{"position": 1, "title": "Song 2"}, {"position": 2, "title": "Song 1"}]}]
        connection.execute("update integration.musicbrainz_releases set media = %s::jsonb where mbid = %s",
                           (json.dumps(media), RELEASE))
        tracks = connection.execute("select id, track_number from library.local_tracks where track_key like 'rel-else-%%'"
                                    " order by track_number").fetchall()
        connection.execute("update library.local_album_musicbrainz_releases set track_pairing = %s::jsonb"
                           " where album_key = 'rel-else'", (json.dumps([
                               {"local_track_id": track["id"], "release_disc": 1, "release_position": track["track_number"]}
                               for track in tracks]),))
        connection.commit()
    assert _list_again(setup_url) == [("release_rules_19", ids["other"])]


def test_being_looked_up_again_changes_nothing_a_person_chose_or_approved(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _unmatched(setup_url, ids)
    _run(monkeypatch, repository, ids, _certain(OTHER))
    tables = ("local_album_musicbrainz_releases", "local_album_artist_identities",
              "local_album_musicbrainz_correction_decisions")

    def chosen():
        with isolatedPostgres._connect(setup_url) as connection:
            return [[dict(row) for row in connection.execute(
                f"select * from library.{table} where album_key = 'rel-else' order by 1, 2, 3, 4").fetchall()]
                for table in tables]

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                           " values (%s, 'Fen Ash', %s)", (SECOND, NOW))
        connection.execute("update library.local_album_musicbrainz_releases set decision_source = 'manual'"
                           " where album_key = 'rel-else'")
        connection.execute("update library.local_album_artist_identities set decision_source = 'manual',"
                           " artist_mbid = %s, evidence = '{\"method\": \"owner\"}'::jsonb where album_key = 'rel-else'", (SECOND,))
        for decision, title in (("approved", "Song One"), ("undone", "Song Uno")):
            connection.execute(
                "insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
                " disc_number, track_number, current_value, proposed_value, decision, decided_at, local_track_id)"
                " select albums.library_id, albums.album_key, 'title', 1, 1, 'Song 1', %s, %s, %s, tracks.id"
                " from library.local_albums albums join library.local_tracks tracks"
                " on tracks.album_id = albums.id and tracks.track_number = 1"
                " where albums.album_key = 'rel-else'", (title, decision, NOW))
        connection.commit()
    before = chosen()
    assert [len(rows) for rows in before] == [1, 1, 2]

    for day, outcome in enumerate((_certain(OTHER), _certain(OTHER, title="Night Ferries", quality="reordered"),
                                   _certain(OTHER, signals=("track_count", "closest_edition"))), 1):
        _run(monkeypatch, repository, ids, outcome, at=NOW + timedelta(days=day))
        assert chosen() == before
    assert _list_again(setup_url) == [], "an album a person decided is on no list"


def test_only_albums_whose_artist_change_applied_by_itself_are_compared_again(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        for key, kind, mode in (("rel-cedar", "album_artist_renamed", "auto"), ("rel-harbor", "case", "auto"),
                                ("rel-else", "album_artist_renamed", "review")):
            connection.execute("insert into library.local_album_musicbrainz_correction_rows (library_id, album_key,"
                               " field, current_value, proposed_value, kind, mode) select library_id, album_key,"
                               " 'album_artist', 'Ada North', 'Fen Ash', %s, %s from library.local_albums"
                               " where album_key = %s", (kind, mode, key))
        connection.commit()
    _list_again(setup_url)
    with isolatedPostgres._connect(setup_url) as connection:
        marked = connection.execute(
            "select albums.album_key, runs.total_albums from library.musicbrainz_correction_refresh_marks marks"
            " join library.musicbrainz_correction_refresh_runs runs on runs.id = marks.run_id"
            " join library.local_albums albums on albums.id = marks.album_id where runs.reason = 'rules-22'").fetchall()
    assert [(row["album_key"], row["total_albums"]) for row in marked] == [("rel-cedar", 1)]


def test_which_credit_names_an_albums_artist():
    from music_app.services.musicbrainz_release_identity_postgres import names_album_artist

    row = {"artist_mbid": OTHER, "canonical_name": "Ada North", "credited_name": "Ada North", "local_name": "A. North",
           "title": "Quiet Harbour", "release_title": "Quiet Harbour"}
    assert names_album_artist(row) and names_album_artist({**row, "local_name": None})
    assert names_album_artist({**row, "local_name": "North & Vale", "canonical_name": "North & Vale",
                               "credited_name": "North & Vale"})
    assert not names_album_artist({**row, "local_name": "Ada North & Fen Ash"})
    assert not names_album_artist({**row, "release_title": "Night Ferries"})
    assert not names_album_artist({**row, "artist_mbid": "89ad4ac3-39f7-470e-963a-56509c546377"})


def _undated_in_an_older_group(monkeypatch):
    """"Elsewhere" and "Amber Cedar", both of 1993, on one undated release of a group begun in 1975."""
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _certain(OTHER))

    def change(statement, *values):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute(statement, values)
            connection.commit()

    change("update integration.musicbrainz_release_groups set first_release_date = '1975' where mbid = %s", GROUP)
    change("update integration.musicbrainz_releases set release_date = null where mbid = %s", RELEASE)
    change("update library.local_albums set release_year = 1993 where album_key in ('rel-else', 'rel-cedar')")
    return setup_url, ids, change


def test_an_album_sharing_an_older_group_with_one_of_another_year_is_asked_again_once(monkeypatch):
    setup_url, ids, change = _undated_in_an_older_group(monkeypatch)
    assert _list_again(setup_url, ITS_YEAR) == [], "no album of another year holds the group"

    change("update library.local_albums set release_year = 1975 where album_key = 'rel-cedar'")
    # The album of the group's own year is right where it is.
    assert _list_again(setup_url, ITS_YEAR) == [("group_of_its_year", ids["other"])]

    change("update integration.musicbrainz_releases set release_date = '1993-04' where mbid = %s", RELEASE)
    assert _list_again(setup_url, ITS_YEAR) == [], "a reissue of the album's year"

    change("update integration.musicbrainz_releases set release_date = null where mbid = %s", RELEASE)
    change("update library.local_album_musicbrainz_releases set decision_source = 'manual' where album_key = 'rel-else'")
    assert _list_again(setup_url, ITS_YEAR) == [], "a person chose it"


def test_an_album_beside_a_stored_group_of_its_title_and_year_is_asked_again(monkeypatch):
    setup_url, ids, change = _undated_in_an_older_group(monkeypatch)
    sibling = "00000000-0000-4000-8000-0000000000b7"
    change("insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
           " select %s, title, '1993-05', refreshed_at from integration.musicbrainz_release_groups where mbid = %s",
           sibling, GROUP)
    change("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, refreshed_at)"
           " select %s, %s, title, artist_credit, refreshed_at from integration.musicbrainz_releases where mbid = %s",
           "00000000-0000-4000-8000-0000000000c7", sibling, RELEASE)
    # Both albums are of its year.
    assert sorted(_list_again(setup_url, ITS_YEAR)) == sorted(
        ("group_of_its_year", ids[artist]) for artist in ("amber", "other"))

    change("update integration.musicbrainz_release_groups set first_release_date = '1984' where mbid = %s", sibling)
    assert _list_again(setup_url, ITS_YEAR) == []


DISCS_OF_ONE_RELEASE = LISTED_AGAIN.with_name("0997_ask_again_albums_held_for_discs_of_one_release.sql")


def _two_discs_of_one_release(context):
    """Both of the artist's albums are held for the one release: "Amber Cedar" for its first disc, "Harbor Field"
    for its second."""
    result = _outcome(context)
    held = next((album for album in result["albums"] if album["local_title"] == "Amber Cedar"), None)
    for album in result["albums"] if held else ():
        if album["local_title"] == "Harbor Field":
            album.update({**held, "local_album_id": album["local_album_id"], "local_title": "Harbor Field",
                          "disc_position": 2})
    if held:
        held["disc_position"] = 1
    return result


def test_albums_held_for_two_discs_of_one_release_are_asked_again_once_and_not_when_joined_or_on_one_disc(monkeypatch):
    """0997: one job for the artist of two albums on two discs of a release, none over an active job, none once the
    two are joined, and none for two albums held for the same disc."""
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    setup_url, repository, ids, albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _two_discs_of_one_release)
    with isolatedPostgres._connect(setup_url) as connection:
        assert [(row["album_key"], row["state"], row["disc_position"]) for row in connection.execute(
            "select album_key, state, disc_position from library.local_album_musicbrainz_releases"
            " where album_key in ('rel-cedar', 'rel-harbor') order by album_key")] == [
                ("rel-cedar", "release", 1), ("rel-harbor", "release", 2)]

    assert _list_again(setup_url, DISCS_OF_ONE_RELEASE) == [("release_rules_22", ids["amber"])]
    with isolatedPostgres._connect(setup_url) as connection:  # Applied again over its own queued job.
        connection.execute(DISCS_OF_ONE_RELEASE.read_text(encoding="utf-8"))
        connection.commit()
        assert connection.execute("select count(*) as jobs from ops.metadata_enrichment_jobs").fetchone()["jobs"] == 1

        connection.execute("update library.local_album_musicbrainz_releases set disc_position = 1"
                           " where album_key = 'rel-harbor'")
        connection.commit()
    assert _list_again(setup_url, DISCS_OF_ONE_RELEASE) == [], "two albums held for the same disc"

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set disc_position = 2"
                           " where album_key = 'rel-harbor'")
        joined = {"bonus_album_id": albums["harbor"], "main_album_id": albums["cedar"], "state": "joined",
                  "reason": None, "release_mbid": None, "bonus_track_ids": [1, 2], "bonus_signature": "bonus",
                  "main_signature": "main", "bonus_places": None, "bonus_disc": 2, "main_track_ids": [3, 4]}
        _store_bonus_joins(connection, [{"bonus_joins": [joined]}], [albums["harbor"], albums["cedar"]], NOW)
        connection.commit()
    assert _list_again(setup_url, DISCS_OF_ONE_RELEASE) == [], "the two are joined already"


BOX_VOLUMES = LISTED_AGAIN.with_name("0974_keep_the_volumes_of_a_box_apart.sql")


def _join_of_the_two_discs(connection, albums, *, applied):
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    joined = {"bonus_album_id": albums["harbor"], "main_album_id": albums["cedar"], "state": "joined",
              "reason": None, "release_mbid": None, "bonus_track_ids": [1, 2], "bonus_signature": "bonus",
              "main_signature": "main", "bonus_places": None, "bonus_disc": 2, "main_track_ids": [3, 4]}
    _store_bonus_joins(connection, [{"bonus_joins": [joined]}], [albums["harbor"], albums["cedar"]], NOW)
    connection.execute("update library.album_bonus_joins set applied_at = %s where bonus_album_key = 'rel-harbor'",
                       (NOW if applied else None,))
    connection.commit()


def _join_and_queue(connection):
    """The stored join of the second disc, and what the one-time queueing of stored joins queues of it."""
    row = connection.execute("select library_id, state, reason, applied_at is not null as applied"
                             " from library.album_bonus_joins where bonus_album_key = 'rel-harbor'").fetchone()
    connection.execute("delete from library.album_separation_due")
    queued = connection.execute("select queued from library.queue_stored_album_bonus_joins(%s, 0, 500)",
                                (row["library_id"],)).fetchone()["queued"]
    return (row["state"], row["reason"], row["applied"]), int(queued)


def test_a_join_of_two_discs_that_is_not_applied_waits_apart_until_the_albums_are_decided_again(monkeypatch):
    """0974: the albums held for two discs of one release are asked again once, and a join of theirs that is decided
    and not applied is held apart meanwhile, so the one-time queueing of stored joins queues nothing of it."""
    setup_url, repository, ids, albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _two_discs_of_one_release)
    with isolatedPostgres._connect(setup_url) as connection:
        _join_of_the_two_discs(connection, albums, applied=False)
        assert _join_and_queue(connection) == (("joined", None, False), 1), "queued while it stands joined"
        connection.rollback()

    assert _list_again(setup_url, BOX_VOLUMES) == [("release_rules_23", ids["amber"])]
    with isolatedPostgres._connect(setup_url) as connection:
        assert _join_and_queue(connection) == (("apart", "uncertain_match", False), 0)
        connection.rollback()
        connection.execute(BOX_VOLUMES.read_text(encoding="utf-8"))  # Applied again over its own queued job.
        connection.commit()
        assert connection.execute("select count(*) as jobs from ops.metadata_enrichment_jobs").fetchone()["jobs"] == 1
        # The reason the matcher stores for the volumes of a box is one the table takes.
        connection.execute("update library.album_bonus_joins set reason = 'box_volumes'"
                           " where bonus_album_key = 'rel-harbor'")
        connection.rollback()


def test_an_applied_join_of_two_discs_is_left_alone_and_its_albums_are_not_asked_again(monkeypatch):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _two_discs_of_one_release)
    with isolatedPostgres._connect(setup_url) as connection:
        _join_of_the_two_discs(connection, albums, applied=True)

    assert _list_again(setup_url, BOX_VOLUMES) == []
    with isolatedPostgres._connect(setup_url) as connection:
        assert _join_and_queue(connection)[0] == ("joined", None, True)
        connection.rollback()
