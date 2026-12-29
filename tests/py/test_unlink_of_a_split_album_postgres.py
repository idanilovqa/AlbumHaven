"""An unlinked album whose songs went to several albums, on real isolated PostgreSQL.

Each of the new albums keeps the no, and it is about that one release alone: any other release is matched as usual. An
unlink of an album that did not split still means that no match is ever picked for it (0271). Recorded outcomes only:
nothing calls MusicBrainz.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from music_app.services.empty_local_album_retirement import retire_vacated_local_albums
from music_app.services.musicbrainz_album_info_postgres import MusicBrainzAlbumInfoPostgresRepository
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_flags_postgres import _run
from tests.py.test_musicbrainz_release_identity_postgres import GROUP, NOW, RELEASE, _outcome, _seed
from tests.py.test_musicbrainz_unlinked_suggestions_postgres import _decision, _suggestions, _unlink

ANOTHER = "00000000-0000-4000-8000-0000000000c2"  # another release of the same group


def _unlinked(monkeypatch):
    """Amber Cedar, matched, then unlinked and looked up again."""
    setup_url, repository, ids, albums = _seed(monkeypatch)
    _run(monkeypatch, repository, ids, _outcome)
    _unlink(setup_url, "rel-cedar")
    _run(monkeypatch, repository, ids, _outcome, at=NOW + timedelta(days=1))
    return setup_url, repository, ids, albums


def _move_songs(setup_url, albums, ids, *titles):
    """Amber Cedar's two songs go to new albums of these titles, in turn, and it is retired."""
    with isolatedPostgres._connect(setup_url) as connection:
        new = [connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
            " select library_id, %s, %s, %s, 1993, '{}'::jsonb from library.local_albums where id = %s returning id",
            (ids["amber"], "rel-" + title.lower().replace(" ", "-"), title, albums["cedar"])).fetchone()["id"]
            for title in titles]
        moves = []
        for number in (1, 2):
            target = new[(number - 1) % len(new)]
            connection.execute("update library.local_tracks set album_id = %s where album_id = %s and track_number = %s",
                               (target, albums["cedar"], number))
            moves.append((albums["cedar"], target))
        retire_vacated_local_albums(connection, moves)
        assert connection.execute("select 1 from library.local_albums where id = %s",
                                  (albums["cedar"],)).fetchone() is None


def _found(**release_of):
    """An outcome in which each title below is found on the release given for it."""
    def outcome(context):
        result = _outcome({"albums": [{**album, "title": "Amber Cedar"} for album in context["albums"][:1]]})
        found, groups, releases = result["albums"][0], result["release_groups"], result["releases"]
        titles = {name.replace("_", " "): release for name, release in release_of.items()}
        return {"classification": "complete", "release_groups": groups,
                "releases": {**releases, ANOTHER: {**releases[RELEASE], "id": ANOTHER, "date": "1994-02-03"}},
                "albums": [{**found, "local_album_id": album["id"], "local_title": album["title"],
                            "release_mbid": titles[album["title"]]}
                           for album in context["albums"] if album["title"] in titles]}
    return outcome


def _unlinks(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["album_key"]: (str(row["unlinked_release_mbid"]), row["only_this_release"])
                for row in connection.execute("select album_key, unlinked_release_mbid, only_this_release"
                                              " from library.local_album_release_unlinks").fetchall()}


def _shown_as_unlinked(setup_url, album_key):
    with isolatedPostgres._connect(setup_url) as connection:
        account = connection.execute("select account_id from app.bootstrap_owners"
                                     " where owner_key = 'local-bootstrap-owner'").fetchone()["account_id"]
    info = MusicBrainzAlbumInfoPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return info.read(album_key=album_key, actor_account_id=account)["unlinked"]


def test_each_new_album_is_matched_to_any_release_but_the_unlinked_one(monkeypatch):
    setup_url, repository, ids, albums = _unlinked(monkeypatch)

    _move_songs(setup_url, albums, ids, "Cedar East", "Cedar West")

    assert _unlinks(setup_url) == {"rel-cedar-east": (RELEASE, True), "rel-cedar-west": (RELEASE, True)}
    assert not _shown_as_unlinked(setup_url, "rel-cedar-east"), "nothing was refused yet"
    with isolatedPostgres._connect(setup_url) as connection:
        assert [row["reason"] for row in connection.execute(
            "select reason from ops.metadata_enrichment_jobs where state = 'queued' and local_artist_id = %s"
            " and job_kind = 'musicbrainz_album_releases'", (ids["amber"],)).fetchall()] == ["album_split"]

    # The look up finds the unlinked release for one and another release for the other.
    later = datetime.now(timezone.utc) + timedelta(hours=1)
    _run(monkeypatch, repository, ids, _found(Cedar_East=RELEASE, Cedar_West=ANOTHER), at=later)

    assert _decision(setup_url, "rel-cedar-east") is None, "never matched to the unlinked release"
    assert [group for _rank, group, *_ in _suggestions(setup_url, "rel-cedar-east")] == [GROUP]
    assert _shown_as_unlinked(setup_url, "rel-cedar-east")
    assert _decision(setup_url, "rel-cedar-west") == ("release", ANOTHER, "automatic")
    assert _suggestions(setup_url, "rel-cedar-west") == []
    assert not _shown_as_unlinked(setup_url, "rel-cedar-west")

    # Another release found later is taken; the unlinked one found after that ends the match, and is not taken.
    _run(monkeypatch, repository, ids, _found(Cedar_East=ANOTHER, Cedar_West=ANOTHER), at=later + timedelta(days=1))
    assert _decision(setup_url, "rel-cedar-east") == ("release", ANOTHER, "automatic")
    assert _suggestions(setup_url, "rel-cedar-east") == []
    _run(monkeypatch, repository, ids, _found(Cedar_East=RELEASE, Cedar_West=ANOTHER), at=later + timedelta(days=2))
    assert _decision(setup_url, "rel-cedar-east") is None
    assert _decision(setup_url, "rel-cedar-west") == ("release", ANOTHER, "automatic")
    assert set(_unlinks(setup_url)) == {"rel-cedar-east", "rel-cedar-west"}, "the no stays with both"


def test_an_unlinked_album_that_is_only_renamed_is_still_never_matched(monkeypatch):
    setup_url, repository, ids, albums = _unlinked(monkeypatch)

    _move_songs(setup_url, albums, ids, "Cedar East")

    assert _unlinks(setup_url) == {"rel-cedar-east": (RELEASE, False)}
    assert _shown_as_unlinked(setup_url, "rel-cedar-east")
    _run(monkeypatch, repository, ids, _found(Cedar_East=ANOTHER),
         at=datetime.now(timezone.utc) + timedelta(hours=1))
    assert _decision(setup_url, "rel-cedar-east") is None
    assert [group for _rank, group, *_ in _suggestions(setup_url, "rel-cedar-east")] == [GROUP]


def test_the_no_to_one_release_goes_along_when_a_new_album_is_renamed_or_split_again(monkeypatch):
    setup_url, _repository, ids, albums = _unlinked(monkeypatch)
    _move_songs(setup_url, albums, ids, "Cedar East", "Cedar West")
    with isolatedPostgres._connect(setup_url) as connection:
        east = connection.execute("select id from library.local_albums where album_key = 'rel-cedar-east'").fetchone()

    _move_songs(setup_url, {"cedar": east["id"]}, ids, "Cedar North")

    assert _unlinks(setup_url) == {"rel-cedar-north": (RELEASE, True), "rel-cedar-west": (RELEASE, True)}
