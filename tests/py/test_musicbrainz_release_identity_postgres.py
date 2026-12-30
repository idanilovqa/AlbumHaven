"""Album release identity on real isolated PostgreSQL (Delivery 2, S1), rule by rule.

Each test owns an isolated database reset to the prepared baseline.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain
from music_app.services.musicbrainz_release_identity import RELEASE_MATCHER_VERSION, MusicBrainzAlbumReleaseProcessor
from music_app.services.musicbrainz_release_identity_postgres import (
    JOB_KIND,
    MusicBrainzReleaseIdentityPostgresRepository,
)
from music_app.services.musicbrainz_waiting_albums import stored_state_sql
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip

NOW = datetime(2026, 11, 14, 12, 0, tzinfo=timezone.utc)
AMBER = "00000000-0000-4000-8000-0000000000a1"
OTHER = "00000000-0000-4000-8000-000000000099"
GROUP = "00000000-0000-4000-8000-0000000000b1"
RELEASE = "00000000-0000-4000-8000-0000000000c1"


def _album_labels(connection, library_id, album_id):
    """An album's labels as the Problematic Files index reads them (``album_labels_column``)."""
    from music_app.services import musicbrainz_problem_labels as labels

    rows = connection.execute(
        "select " + labels.album_labels_column(library_id="%(library_id)s", album_id="%(album_id)s")
        + " as musicbrainz_labels", {"library_id": library_id, "album_id": album_id, **labels.LABEL_PARAMETERS})
    return labels.labels_by_album(rows.fetchall())[album_id]


def _seed(monkeypatch):
    # The Edits Queue is read at the tests' own time: its finished rows leave 7 days later.
    monkeypatch.setattr("music_app.services.musicbrainz_corrections_postgres._utc_now", lambda: NOW)
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    isolatedPostgres.reset_to_prepared_baseline(setup_url, runtime_url)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute(
            "select library.libraries.id from app.bootstrap_owners join library.libraries"
            " on library.libraries.owner_account_id = app.bootstrap_owners.account_id"
            " where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'").fetchone()["id"]
        ids = {}
        for key, name in (("amber", "Amberline"), ("other", "Other"), ("unmatched", "Nobody")):
            ids[key] = connection.execute(
                "insert into library.local_artists (library_id, artist_key, name, metadata)"
                " values (%s, %s, %s, '{}'::jsonb) returning id", (library_id, f"rel-{key}", name)).fetchone()["id"]
        albums = {}
        for artist, album, title in (("amber", "cedar", "Amber Cedar"), ("amber", "harbor", "Harbor Field"),
                                     ("other", "else", "Elsewhere"), ("unmatched", "none", "Nothing")):
            albums[album] = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
                " values (%s, %s, %s, %s, 1993, '{}'::jsonb) returning id",
                (library_id, ids[artist], f"rel-{album}", title)).fetchone()["id"]
            for number in (1, 2):
                connection.execute(
                    "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                    " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, 1, %s, 200, '{}'::jsonb)",
                    (library_id, albums[album], ids[artist], f"rel-{album}-{number}", f"Song {number}", number))
        connection.execute(
            "insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
            " values (%s, 'Amberline', %s), (%s, 'Other', %s)", (AMBER, NOW, OTHER, NOW))
        for artist, mbid in (("amber", AMBER), ("other", OTHER)):
            connection.execute(
                "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
                " decision_source, confidence, evidence_summary, matcher_version, first_observed_at, last_observed_at,"
                " created_at, updated_at, selected_at, last_verified_at)"
                " values (%s, %s, %s, 'matched', 'automatic', 1, 'ok', 5, %s, %s, %s, %s, %s, %s)",
                (library_id, ids[artist], mbid, NOW, NOW, NOW, NOW, NOW, NOW))
    repository = MusicBrainzReleaseIdentityPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": setup_url}, connect=lambda _url: isolatedPostgres._connect(setup_url))
    return setup_url, repository, ids, albums


class FakeResolverClient:
    """Stands in for resolve_album_releases' mirror: the module function is patched."""

    # The cover-credit idle step (0762) finds the mirror unanswering, so the worker goes idle.
    def lookup_release_recording_works(self, _release_mbid):
        return {"classification": "rate_limited"}

    def work_original_artist(self, _work_mbid):
        return {"classification": "rate_limited"}


def _outcome(context):
    by_title = {album["title"]: album for album in context["albums"]}
    albums = []
    if "Amber Cedar" in by_title:
        albums.append({"local_album_id": by_title["Amber Cedar"]["id"], "local_title": "Amber Cedar", "state": "release",
                       "title_agreement": "exact", "local_track_count": 1, "release_group_mbid": GROUP, "release_mbid": RELEASE, "disc_position": None,
                       "signals": ["track_count", "track_list", "year"], "diagnostic": None,
                       "main_disc": {"main_disc_count": 1, "source": "single_disc"},
                       "track_artists": [{"disc_number": 1, "track_number": 1, "artist": "Amberline",
                                          "artist_mbids": [AMBER]}],
                       "disc_names": [{"position": 1, "name": "Verse"}, {"position": 2, "name": "Chorus"}],
                       "artist_names": [{"name": "Amberline Trio", "kind": "member_of", "mbid": AMBER}],
                       # An order-exact album stores every pair too, and the release tracks no file holds.
                       "edition": {"match_quality": "order_exact", "track_order_differs": False,
                                   "track_pairing": [{"disc_number": 1, "track_number": 1, "release_disc": 1,
                                                      "release_position": 1, "length_delta_s": -1.5, "joined": False}],
                                   "unpaired_release_positions": [{"release_disc": 1, "release_position": 2}]}})
    if "Harbor Field" in by_title:
        albums.append({"local_album_id": by_title["Harbor Field"]["id"], "local_title": "Harbor Field", "state": "unresolved",
                       "release_group_mbid": None, "release_mbid": None, "disc_position": None, "signals": [],
                       "diagnostic": "tracks_differ"})
    if "Elsewhere" in by_title:
        albums.append({"local_album_id": by_title["Elsewhere"]["id"], "local_title": "Elsewhere", "state": "unresolved",
                       "release_group_mbid": None, "release_mbid": None, "disc_position": None, "signals": [],
                       "diagnostic": "no_title_match"})
    return {"classification": "complete", "albums": albums,
            "release_groups": {GROUP: {"id": GROUP, "title": "Amber Cedar", "primary_type": "Album",
                                       "secondary_types": [], "first_release_date": "1993-01-02",
                                       "genres": [{"name": "example genre", "count": 2}],
                                       "tags": [{"name": "example tag", "count": 3}]}} if "Amber Cedar" in by_title else {},
            "releases": {RELEASE: {"id": RELEASE, "title": "Amber Cedar", "date": "1993-01-02", "barcode": "0000000000017",
                                   "release_group_id": GROUP, "artist_credit": [], "media": []}}
            if "Amber Cedar" in by_title else {}}


def _rows(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return {row["album_key"]: row for row in connection.execute(
            "select album_key, state, release_group_mbid::text, release_mbid::text, diagnostic, main_disc_count,"
            " main_disc_source, track_artists, decision_source, artist_mbid::text, disc_names, artist_names,"
            " track_pairing, unpaired_release_positions"
            " from library.local_album_musicbrainz_releases").fetchall()}


def test_matched_artists_albums_get_a_release_or_a_stated_reason_and_nothing_else_changes(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    # Only artists with an identity are queued; the unmatched one is not.
    assert repository.enqueue(reason="test", observed_at=NOW) == 2
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    assert processor.process_next(worker_id="w") == {"processed": False, "state": "idle"}

    rows = _rows(setup_url)
    assert set(rows) == {"rel-cedar", "rel-harbor", "rel-else"}
    cedar = rows["rel-cedar"]
    assert (cedar["state"], cedar["release_group_mbid"], cedar["release_mbid"], cedar["artist_mbid"]) == (
        "release", GROUP, RELEASE, AMBER)
    assert (cedar["main_disc_count"], cedar["main_disc_source"]) == (1, "single_disc")
    assert cedar["track_artists"][0]["artist"] == "Amberline"
    assert cedar["disc_names"] == [{"position": 1, "name": "Verse"}, {"position": 2, "name": "Chorus"}]
    assert cedar["track_pairing"][0]["length_delta_s"] == -1.5 and cedar["track_pairing"][0]["joined"] is False
    assert cedar["unpaired_release_positions"] == [{"release_disc": 1, "release_position": 2}]
    assert rows["rel-harbor"]["disc_names"] == []
    assert cedar["artist_names"] == [{"name": "Amberline Trio", "kind": "member_of", "mbid": AMBER}]
    assert rows["rel-harbor"]["artist_names"] == []
    assert (rows["rel-harbor"]["state"], rows["rel-harbor"]["diagnostic"]) == ("unresolved", "tracks_differ")
    with isolatedPostgres._connect(setup_url) as connection:
        group = connection.execute("select primary_type, genres, tags from integration.musicbrainz_release_groups").fetchone()
        assert (group["primary_type"], group["genres"][0]["name"]) == ("Album", "example genre")
        assert group["tags"] == [{"name": "example tag", "count": 3}]
        assert connection.execute("select barcode from integration.musicbrainz_releases").fetchone()["barcode"] == \
            "0000000000017"
        # Remote releases never become local albums.
        assert connection.execute("select count(*) as n from library.local_albums").fetchone()["n"] == 4

    # Current decisions are not queued again; a changed artist match is.
    assert repository.enqueue(reason="test", observed_at=NOW) == 0
    processor.queue_artist(ids["amber"])
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as n from ops.metadata_enrichment_jobs where job_kind = %s"
                                  " and state = 'queued'", (JOB_KIND,)).fetchone()["n"] == 1


def test_gallery_cards_carry_every_release_group_genre_in_stored_order(monkeypatch):
    from music_app.services.library_browse_postgres import _album_genre_sql

    setup_url, repository, _ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW)
    while processor.process_next(worker_id="w").get("processed", True):
        pass
    genres = [{"name": f"genre {number:02d}", "count": 30 - number} for number in range(25)]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "update integration.musicbrainz_release_groups set genres = %s::jsonb",
            (__import__("json").dumps([genres[0], {"name": " ", "count": 9}, *genres[1:]]),))
        shown = {key: connection.execute(f"select {_album_genre_sql('%s::bigint')}", (albums[key],)).fetchone()["album_genres"]
                 for key in ("cedar", "harbor")}
    # Most-voted first as stored, blank names dropped, at most 20; an album without a group has none.
    assert shown == {"cedar": [genre["name"] for genre in genres[:20]], "harbor": None}


# A release group's other tags count as genres only where a stored, reviewed class says so (0412);
# moods and junk tags never show. They follow its genres, by votes, under the genre they name, each name once.
def test_gallery_cards_add_the_tags_classed_as_genres_after_the_release_groups_genres(monkeypatch):
    from music_app.services.library_browse_postgres import _album_genre_sql

    setup_url, repository, _ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW)
    while processor.process_next(worker_id="w").get("processed", True):
        pass
    tags = [{"name": "jazz", "count": 5}, {"name": "introspective", "count": 4}, {"name": "Fusion", "count": 2},
            {"name": "prog", "count": 3}, {"name": "seen live", "count": 3}, {"name": "unheard of", "count": 6}]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_release_groups set genres = %s::jsonb, tags = %s::jsonb",
                           (__import__("json").dumps([{"name": "jazz", "count": 5}]), __import__("json").dumps(tags)))
        for tag, kind, genre in [("fusion", "genre", None), ("prog", "genre", "progressive rock"),
                                 ("introspective", "mood", None), ("seen live", "junk", None)]:
            connection.execute(
                """insert into integration.musicbrainz_tag_classes (tag_normalized, computed_class, reviewed_class,
                     reviewed_genre_name, classified_at) values (%s, 'unclassified', %s, %s, now())
                   on conflict (tag_normalized) do update set reviewed_class = excluded.reviewed_class,
                     reviewed_genre_name = excluded.reviewed_genre_name""", (tag, kind, genre))
        shown = connection.execute(f"select {_album_genre_sql('%s::bigint')}", (albums["cedar"],)).fetchone()["album_genres"]
    # "unheard of" was never reviewed: an unclassified tag is not shown.
    assert shown == ["jazz", "progressive rock", "Fusion"]


def test_gallery_cards_leave_out_a_genre_or_genre_tag_voted_below_zero(monkeypatch):
    from music_app.services.library_browse_postgres import _album_genre_sql

    setup_url, repository, _ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW)
    while processor.process_next(worker_id="w").get("processed", True):
        pass
    genres = [{"name": "jazz", "count": 5}, {"name": "polka", "count": -2}, {"name": "ambient", "count": 0}]
    tags = [{"name": "Fusion", "count": 2}, {"name": "Skiffle", "count": -1}]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update integration.musicbrainz_release_groups set genres = %s::jsonb, tags = %s::jsonb",
                           (__import__("json").dumps(genres), __import__("json").dumps(tags)))
        for tag in ("fusion", "skiffle"):
            connection.execute(
                """insert into integration.musicbrainz_tag_classes (tag_normalized, computed_class, reviewed_class,
                     classified_at) values (%s, 'unclassified', 'genre', now())
                   on conflict (tag_normalized) do update set reviewed_class = excluded.reviewed_class""", (tag,))
        shown = connection.execute(f"select {_album_genre_sql('%s::bigint')}", (albums["cedar"],)).fetchone()["album_genres"]
    assert shown == ["jazz", "ambient", "Fusion"]


def test_a_version_scoped_to_uncertain_decisions_re_checks_only_them_unless_forced(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity_postgres as stored
    # A bump to 8 that can change only uncertain decisions; 7 re-checked everything.
    monkeypatch.setattr(stored, "RELEASE_MATCHER_SCOPES", {7: "all", 8: "uncertain"})
    monkeypatch.setattr(stored, "RELEASE_MATCHER_VERSION", 8)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        loose = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, null, 'rel-loose', 'Loose Leaf', '{}'::jsonb) returning id", (library_id,)).fetchone()["id"]
        for number in (1, 2):
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, track_key, title, disc_number, track_number,"
                " duration_seconds, metadata) values (%s, %s, %s, 'Leaf', 1, %s, 200, '{}'::jsonb)",
                (library_id, loose, f"rel-loose-{number}", number))
        # Every decision is current for 7: Amberline's and the loose album's are releases whose tracks
        # pair in order; Other's pairs them out of order.
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Amber Cedar', %s) on conflict do nothing", (GROUP, NOW))
        connection.execute(
            "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
            " refreshed_at) values (%s, %s, 'Amber Cedar', '[]'::jsonb, '[]'::jsonb, %s) on conflict do nothing",
            (RELEASE, GROUP, NOW))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, signals, decision_source, matcher_version, observed_at, match_quality, track_order_differs)"
            " select library_id, album_key, 'release', %s, %s, '{track_list}', 'automatic', 7, %s,"
            " case when album_key = 'rel-else' then 'reordered' else 'order_exact' end, album_key = 'rel-else'"
            " from library.local_albums where album_key in ('rel-cedar', 'rel-harbor', 'rel-else', 'rel-loose')",
            (GROUP, RELEASE, NOW))

    def queued():
        with isolatedPostgres._connect(setup_url) as connection:
            rows = connection.execute(
                "select local_artist_id, local_album_id from ops.metadata_enrichment_jobs"
                " where job_kind = %s and state = 'queued'", (JOB_KIND,)).fetchall()
            connection.execute("delete from ops.metadata_enrichment_jobs where job_kind = %s", (JOB_KIND,))
        return {row["local_artist_id"] or ("album", row["local_album_id"]) for row in rows}

    # Only the uncertain decision is due.
    assert repository.enqueue(reason="test", observed_at=NOW) == 1
    assert queued() == {ids["other"]}
    # A decision older than the last version that re-checks everything is due however certain.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set matcher_version = 6"
                           " where album_key = 'rel-harbor'")
    assert repository.enqueue(reason="test", observed_at=NOW) == 2
    assert queued() == {ids["other"], ids["amber"]}
    # A forced re-check queues every artist with an identity and every album without an artist.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set matcher_version = 8")
    assert repository.enqueue(reason="test", observed_at=NOW) == 0
    assert repository.enqueue(reason="test", observed_at=NOW, force=True) == 3
    assert queued() == {ids["other"], ids["amber"], ("album", loose)}


def test_a_version_scoped_to_parts_re_checks_only_titles_naming_one_without_a_release(monkeypatch):
    from music_app.services import musicbrainz_matching_done as done
    from music_app.services import musicbrainz_release_identity_postgres as stored
    setup_url, repository, ids, albums = _seed(monkeypatch)
    real = done.matching_done_sql("albums", "decision")
    monkeypatch.setattr(stored, "RELEASE_MATCHER_SCOPES", {7: "all", 8: "uncertain", 9: "parts"})
    monkeypatch.setattr(stored, "RELEASE_MATCHER_VERSION", 9)
    # Its statement was written with the real versions when the module was loaded.
    assert done._DONE_SQL.count(real) == 1
    monkeypatch.setattr(done, "_DONE_SQL", done._DONE_SQL.replace(real, done.matching_done_sql("albums", "decision")))

    def decided(title, state, *, version=8, quality=None, edition=None, note=None):
        """Whether the album, so titled and decided, is asked again; read alike by "the matcher is done"."""
        with isolatedPostgres._connect(setup_url) as connection:
            library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
            connection.execute("update library.local_albums set title = %s, metadata = jsonb_strip_nulls("
                               " metadata || jsonb_build_object('edition', %s::text)) where album_key = 'rel-else'",
                               (title, edition))
            connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                               " values (%s, 'Amber Cedar', %s) on conflict do nothing", (GROUP, NOW))
            connection.execute(
                "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
                " refreshed_at) values (%s, %s, 'Amber Cedar', '[]'::jsonb, '[]'::jsonb, %s) on conflict do nothing",
                (RELEASE, GROUP, NOW))
            # Another release of the group, one the matcher read before.
            connection.execute(
                "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, disambiguation,"
                " artist_credit, media, refreshed_at) values (%s, %s, 'Amber Cedar', %s, '[]'::jsonb, '[]'::jsonb, %s)"
                " on conflict (mbid) do update set disambiguation = excluded.disambiguation",
                (RELEASE[:-1] + ("0" if RELEASE[-1] != "0" else "1"), GROUP, note, NOW))
            connection.execute("delete from library.local_album_musicbrainz_releases where album_key = 'rel-else'")
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
                " release_mbid, diagnostic, signals, decision_source, matcher_version, observed_at, match_quality,"
                " track_order_differs) values (%s, 'rel-else', %s, %s, %s, %s, '{}', 'automatic', %s, %s, %s, %s)",
                (library_id, state, None if state == "unresolved" else GROUP, RELEASE if state == "release" else None,
                 "title_only" if state == "unresolved" else None, version, NOW, quality, quality == "reordered"))
            open_now = albums["else"] not in done.matching_done(
                connection, library_id=library_id, album_ids=[albums["else"]])
            connection.execute("delete from ops.metadata_enrichment_jobs where job_kind = %s", (JOB_KIND,))
        due = repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["other"]) == 1
        assert state == "unresolved" or due is open_now
        return due

    for title in ("Harbour Vol. 2", "Harbour II: Far Shore", "Гавань. Часть первая"):
        assert decided(title, "release_group") and decided(title, "unresolved")
        assert not decided(title, "release", quality="reordered") and not decided(title, "release_group", version=9)
    assert not decided("Harbour", "release_group") and not decided("Harbour", "unresolved")
    # The year of its edition refused every release of another year.
    assert decided("Harbour", "unresolved", edition="2005 remaster")
    assert not decided("Harbour", "release", edition="2005 remaster", quality="order_exact")
    # A release's note on one instrumental disc refused that release for all of its discs.
    assert decided("Harbour", "release", quality="order_exact", note="with instrumental bonus disc")
    assert not decided("Harbour", "release", quality="order_exact", note="with bonus disc")
    assert not decided("Harbour", "release", quality="order_exact", note="with instrumental bonus disc", version=9)
    # What an older version left is asked again as before.
    assert decided("Harbour", "release", version=7, quality="reordered")
    # A later version whose albums a migration lists asks none of these again by itself.
    monkeypatch.setattr(stored, "RELEASE_MATCHER_SCOPES", {7: "all", 8: "uncertain", 9: "parts", 10: "listed"})
    monkeypatch.setattr(stored, "RELEASE_MATCHER_VERSION", 10)
    assert not decided("Harbour Vol. 2", "release_group", version=9)
    assert decided("Harbour Vol. 2", "release_group", version=8)


def test_an_owners_manual_release_choice_is_never_replaced(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic,"
            " decision_source, matcher_version, observed_at) values (%s, 'rel-cedar', 'unresolved', 'title_only',"
            " 'manual', 1, %s)", (library_id, NOW))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    assert (_rows(setup_url)["rel-cedar"]["decision_source"], _rows(setup_url)["rel-cedar"]["state"]) == (
        "manual", "unresolved")


def test_a_manual_decision_keeps_its_choice_and_gets_its_own_groups_years(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    chosen = "00000000-0000-4000-8000-0000000000b2"
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, first_release_date, refreshed_at)"
            " values (%s, 'Chosen Cedar', '1977-10-28', %s)", (chosen, NOW))
        connection.execute(
            "update library.local_albums set title = 'Amber Cedar (2011 Remaster)'"
            " where library_id = %s and album_key = 'rel-cedar'", (library_id,))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " decision_source, matcher_version, observed_at) values (%s, 'rel-cedar', 'release_group', %s,"
            " 'manual', 1, %s)", (library_id, chosen, NOW))
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(
        {**context, "albums": [{**album, "title": album["title"].removesuffix(" (2011 Remaster)")}
                               for album in context["albums"]]}))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"

    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute(
            "select state, release_group_mbid::text, release_mbid::text, decision_source, original_year, edition_year,"
            " edition_kind from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'").fetchone()
    # The manual choice stands; only its original year fills in, from the chosen group. No edition is chosen.
    assert (row["state"], row["release_group_mbid"], row["release_mbid"], row["decision_source"]) == (
        "release_group", chosen, None, "manual")
    assert (row["original_year"], row["edition_year"], row["edition_kind"]) == (1977, None, None)


def test_an_automatic_decision_stores_its_groups_first_year(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    with isolatedPostgres._connect(setup_url) as connection:
        years = {row["album_key"]: (row["original_year"], row["edition_year"]) for row in connection.execute(
            "select album_key, original_year, edition_year from library.local_album_musicbrainz_releases")}
    assert years["rel-cedar"] == (1993, None)
    assert years["rel-harbor"] == (None, None)


def test_a_new_recordings_year_is_stored_kept_by_the_repair_and_given_to_a_manual_choice(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    listed = [{"release_mbid": RELEASE, "title": "Amber Cedar", "artist_credit": [], "tracks": {},
               "new_recording_year": 2006}]
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: {
        **_outcome(context), "group_editions": {GROUP: listed}})
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    def stored(source):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_album_musicbrainz_releases set decision_source = %s"
                               " where album_key = 'rel-cedar'", (source,))
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        assert processor.process_next(worker_id="w")["state"] == "succeeded"
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute("select original_year from library.local_album_musicbrainz_releases"
                                      " where album_key = 'rel-cedar'").fetchone()["original_year"]

    assert stored("automatic") == 2006
    assert repository.repair_original_years(limit=100, observed_at=NOW)["repaired"] == 0
    assert stored("manual") == 2006


def test_a_wrong_tag_year_is_proposed_to_the_edits_queue_until_it_matches(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    def match(release_year):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("update library.local_albums set release_year = %s where album_key = 'rel-cedar'",
                               (release_year,))
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        assert processor.process_next(worker_id="w")["state"] == "succeeded"
        with isolatedPostgres._connect(setup_url) as connection:
            return [(row["album_key"], row["field"], row["current_value"], row["proposed_value"], row["kind"])
                    for row in connection.execute(
                        "select album_key, field, current_value, proposed_value, kind"
                        " from library.local_album_musicbrainz_proposals order by album_key")]

    assert match(2011) == [("rel-cedar", "year", "2011", "1993", "original_year")]
    assert match(1993) == []


def test_a_reordered_release_proposes_its_track_order_per_album_until_the_files_match(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    edition = {}

    def outcome(context):
        found = _outcome(context)
        for album in found["albums"]:
            if album["local_title"] == "Amber Cedar":
                album["edition"] = edition
        return found

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    def match(quality, pairing, cause=None):
        edition.clear()
        edition.update({"match_quality": quality, "track_pairing": pairing, "track_order_differs": quality != "order_exact",
                        "track_order_cause": cause,
                        "file_runs": [{"local_track_id": 1, "release_disc": 1, "release_position": 1, "count": 2}]})
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        assert processor.process_next(worker_id="w")["state"] == "succeeded"
        with isolatedPostgres._connect(setup_url) as connection:
            return [(row["album_key"], row["field"], row["track_number"], row["current_value"], row["proposed_value"])
                    for row in connection.execute(
                        "select album_key, field, track_number, current_value, proposed_value"
                        " from library.local_album_musicbrainz_proposals where kind = 'track_order'"
                        " order by album_key, track_number, field")]

    swapped = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
               {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1}]
    assert match("reordered", swapped) == [("rel-cedar", "track_number", 1, "1", "2"),
                                           ("rel-cedar", "track_number", 2, "2", "1")]
    assert match("ambiguous", []) == [], "an uncertain pairing proposes no order"
    assert match("reordered", swapped) and match("order_exact", []) == [], "files in order: nothing left"
    # Title tags crossed between files already in order: moving the files would not fix them.
    assert match("reordered", swapped, "titles_on_wrong_files") == []
    # An untagged disc beside a tagged one, in order on release disc 2: only its disc is proposed.
    untagged = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1},
                {"disc_number": 0, "track_number": 1, "release_disc": 2, "release_position": 1}]
    assert match("order_exact", untagged) == [("rel-cedar", "disc_number", 1, "0", "2")]
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select track_order_cause from library.local_album_musicbrainz_releases"
                                  " where album_key = 'rel-cedar'").fetchone()["track_order_cause"] is None
    assert match("reordered", swapped, "alphabetical_order")
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute("select track_order_cause, file_runs from library.local_album_musicbrainz_releases"
                                    " where album_key = 'rel-cedar'").fetchone()
        assert (stored["track_order_cause"], stored["file_runs"]) == ("alphabetical_order", edition["file_runs"])
    # Two files holding each other's song move, unlike crossed title tags.
    assert match("reordered", swapped, "songs_exchanged") == match("reordered", swapped)
    assert match("order_exact", []) == []
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_album_musicbrainz_proposals (library_id, album_key, field, disc_number,"
            " track_number, current_value, proposed_value, kind, observed_at)"
            " select library_id, album_key, 'track_number', 1, 2, '2', '5', 'sequence_title', %s"
            " from library.local_albums where album_key = 'rel-cedar'", (NOW,))
    assert match("reordered", swapped) == [], "a place another kind holds: the order is not proposed in part"




def test_a_reordered_album_s_own_extra_track_is_proposed_after_the_whole_edition_as_an_extra(monkeypatch):
    # Local track 1 is not on the two-track edition; tracks 2 and 3 are its 1 and 2.
    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata) select library_id, id, artist_id, 'rel-cedar-3', 'Song 3',"
            " 1, 3, 200, '{}'::jsonb from library.local_albums where id = %s", (albums["cedar"],))

    def outcome(context):
        found = _outcome(context)
        found["albums"][0]["edition"] = {"match_quality": "reordered", "track_order_differs": True, "track_pairing": [
            {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1},
            {"disc_number": 1, "track_number": 3, "release_disc": 1, "release_position": 2}]}
        found["releases"][RELEASE]["media"] = [{"position": 1, "track_count": 2, "tracks": []}]
        return found

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    with isolatedPostgres._connect(setup_url) as connection:
        assert [tuple(row.values()) for row in connection.execute(
            "select track_number, current_value, proposed_value, extra from library.local_album_musicbrainz_proposals"
            " where kind = 'track_order' order by track_number")] == [
            (1, "1", "3", True), (2, "2", "1", False), (3, "3", "2", False)]

def test_an_album_whose_files_repeat_a_place_proposes_no_order_and_never_fails_its_batch(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    from music_app.services import musicbrainz_release_identity_postgres as writer
    swapped = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
               {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1}]
    # Two files of Harbor Field tagged disc 1, track 1.
    repeated = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
                {"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 1}]

    def outcome(context):
        found = _outcome(context)
        for album in found["albums"]:
            if album["local_title"] == "Harbor Field":
                album.update({key: value for key, value in found["albums"][0].items()
                              if key not in {"local_album_id", "local_title"}})
            album["edition"] = {"match_quality": "reordered", "track_order_differs": True,
                                "track_pairing": repeated if album["local_title"] == "Harbor Field" else swapped}
        return found

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)

    def proposed():
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
        assert processor.process_next(worker_id="w")["state"] == "succeeded"
        with isolatedPostgres._connect(setup_url) as connection:
            return sorted({row["album_key"] for row in connection.execute(
                "select album_key from library.local_album_musicbrainz_proposals where kind = 'track_order'")})

    assert proposed() == ["rel-cedar"]
    # Whatever an album's moves, one that names a place twice is left out and the batch is stored.
    real = writer.track_order_proposals
    monkeypatch.setattr(writer, "track_order_proposals", lambda pairing, **options: 2 * real(swapped, **options)
                        if pairing == repeated else real(pairing, **options))
    assert proposed() == ["rel-cedar"]

def test_a_provider_failure_retries_the_job_and_stores_nothing(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases",
                        lambda context, client: {"classification": "provider_unavailable", "safe_error": "down"})
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "retry_wait"
    assert _rows(setup_url) == {}


def test_the_album_queue_waits_until_no_artist_job_is_due(monkeypatch):
    calls = []

    class Artists:
        def __init__(self):
            self.results = [{"processed": True, "state": "succeeded", "local_artist_id": 7},
                            {"processed": False, "state": "idle"}]

        def process_next(self, *, worker_id):
            calls.append("artist")
            return self.results.pop(0)

    class Albums:
        def queue_artist(self, local_artist_id):
            calls.append(("queue", local_artist_id))

        def process_next(self, *, worker_id):
            calls.append("album")
            return {"processed": True, "state": "succeeded"}

    combined = MusicBrainzEnrichmentChain(Artists(), Albums())
    combined.process_next(worker_id="w")
    combined.process_next(worker_id="w")
    assert calls == ["artist", ("queue", 7), "artist", "album"]


def test_album_details_name_the_last_main_disc_only_when_musicbrainz_decided(monkeypatch):
    from music_app.services.library_browse_postgres import _album_musicbrainz_release

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["state"] == "release":
                album["main_disc"] = {"main_disc_count": 2, "source": "original_release"}
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    three_discs = [{"disc_number": 1}, {"disc_number": 2}, {"disc_number": 3}]
    with isolatedPostgres._connect(setup_url) as connection:
        release = _album_musicbrainz_release(connection, albums["cedar"], three_discs)
        assert (release["state"], release["release_mbid"], release["last_main_disc_number"]) == ("release", RELEASE, 2)
        assert release["track_artists"][0]["artist"] == "Amberline"
        assert release["type_label"] == "Album"
        # The names the decision stored (0458) are the artist's other names in the header.
        connection.execute("""update library.local_album_musicbrainz_releases set artist_names =
                              '[{"name": "Amberline Quartet", "kind": "contained", "mbid": null}]'
                              where release_mbid is not null""")
        assert _album_musicbrainz_release(connection, albums["cedar"], three_discs)["artist_alternative_names"] == [
            "Amberline Quartet"]
        connection.execute("update integration.musicbrainz_release_groups set secondary_types = '{Live}'")
        assert _album_musicbrainz_release(connection, albums["cedar"], three_discs)["type_label"] == "Live"
        # Every local disc is main: nothing to split.
        assert _album_musicbrainz_release(connection, albums["cedar"], three_discs[:2])["last_main_disc_number"] is None
        # Unresolved and undecided albums keep the local guess.
        assert _album_musicbrainz_release(connection, albums["harbor"], three_discs) is None
        assert _album_musicbrainz_release(connection, albums["none"], three_discs) is None


def test_album_details_link_the_musicbrainz_page_of_the_matched_release_or_group(monkeypatch):
    """Regression: the server never sent release links, so Album Details showed none."""
    from music_app.services.library_browse_postgres import _album_release_pages

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert _album_release_pages(connection, albums["cedar"])[1] == [
            {"provider": "musicbrainz", "url": f"https://musicbrainz.org/release/{RELEASE}"}]
        connection.execute("update library.local_album_musicbrainz_releases set state = 'release_group',"
                           " release_mbid = null, match_quality = null where release_mbid is not null")
        assert _album_release_pages(connection, albums["cedar"])[1] == [
            {"provider": "musicbrainz", "url": f"https://musicbrainz.org/release-group/{GROUP}"}]
        # The negative: an unresolved or undecided album links nothing.
        assert _album_release_pages(connection, albums["harbor"])[1] == []
        assert _album_release_pages(connection, albums["none"])[1] == []


def test_lost_track_artists_show_the_release_credit_and_readable_ones_stay():
    from music_app.services.library_browse_postgres import _apply_musicbrainz_track_artists

    album = {"album_artist": "試験楽団", "musicbrainz_release": {"track_artists": [
        {"disc_number": 1, "track_number": 1, "artist": "試験楽団"},
        {"disc_number": 1, "track_number": 2, "artist": "試験楽団 & Guest"}]},
        "track_rows": [{"disc_number": 1, "track_number": 1, "secondary_artist": "??"},
                       {"disc_number": 1, "track_number": 2, "secondary_artist": "??"},
                       {"disc_number": 1, "track_number": 3, "secondary_artist": "Someone"}],
        "tracks": [{"artist": "??"}]}
    rows = _apply_musicbrainz_track_artists(album)["track_rows"]
    assert [row["secondary_artist"] for row in rows] == [None, "試験楽団 & Guest", "Someone"]
    # The tags the editor reads are untouched.
    assert album["tracks"] == [{"artist": "??"}]
    assert _apply_musicbrainz_track_artists({"track_rows": [{"secondary_artist": "??"}]})["track_rows"] == [
        {"secondary_artist": "??"}]


def test_a_released_albums_sub_sections_are_stored_and_cleared_with_its_release(monkeypatch):
    """S8: sub-sections belong to a certainly matched release only."""
    from music_app.services.library_browse_postgres import _album_release_pages

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    sections = [{"disc_number": 1, "track_number": 2, "section": "Where Paper Birds Rest"}]
    state = {"release": True}

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["state"] == "release":
                album["track_sections"] = sections
                if not state["release"]:
                    album.update(state="release_group", release_mbid=None, track_sections=[])
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    clock = {"now": NOW}
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                                 now=lambda: clock["now"])
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert _album_release_pages(connection, albums["cedar"])[0] == sections
        assert _album_release_pages(connection, albums["harbor"])[0] == []
    state["release"] = False
    # The second comparison is due a minute later: the processor claims it then.
    clock["now"] = NOW + timedelta(minutes=1)
    repository.enqueue(reason="test", observed_at=NOW + timedelta(minutes=1), local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert _album_release_pages(connection, albums["cedar"])[0] == []


def test_an_unavailable_discogs_check_keeps_the_headings_and_is_retried_until_answered(monkeypatch):
    """Hourly retries for a Discogs outage; a definitive answer ends them."""
    from music_app.services.library_browse_postgres import _album_release_pages

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    sections = [{"disc_number": 1, "track_number": 2, "section": "Where Paper Birds Rest"}]
    state = {"unavailable": False}

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["state"] == "release":
                album["track_sections"] = [] if state["unavailable"] else sections
                album["discogs_sections_unavailable"] = state["unavailable"]
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    state["unavailable"] = True
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert _album_release_pages(connection, albums["cedar"])[0] == sections
        row = connection.execute(
            "select discogs_section_attempts, discogs_section_first_failed_at, discogs_section_retry_at"
            " from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'").fetchone()
    assert (row["discogs_section_attempts"], row["discogs_section_first_failed_at"],
            row["discogs_section_retry_at"]) == (1, NOW, NOW + timedelta(hours=1))
    assert repository.claim_section_retry(now=NOW + timedelta(minutes=59)) is None
    due = repository.claim_section_retry(now=NOW + timedelta(hours=1))
    assert (due["release_mbid"], due["title"], due["first_failed_at"]) == (RELEASE, "Amber Cedar", NOW)
    # Held: a second lane does not take it again.
    assert repository.claim_section_retry(now=NOW + timedelta(hours=1)) is None
    repository.store_section_retry(row=due, track_sections=None, retry_at=NOW + timedelta(hours=2),
                                   observed_at=NOW + timedelta(hours=1))
    repository.store_section_retry(row=due, track_sections=[], retry_at=None, observed_at=NOW + timedelta(hours=2))
    with isolatedPostgres._connect(setup_url) as connection:
        row = connection.execute(
            "select discogs_section_attempts, discogs_section_retry_at, track_sections"
            " from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'").fetchone()
    assert (row["discogs_section_attempts"], row["discogs_section_retry_at"], row["track_sections"]) == (0, None, [])


def test_the_matched_edition_stores_its_track_order_for_the_data_correction(monkeypatch):
    """The edition is the stored release; a reordered album keeps its
    pairing and the note, and S4 reads them back. A non-release decision stores none."""
    from music_app.services.musicbrainz_release_identity_postgres import album_track_pairing

    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    pairing = [{"disc_number": 1, "track_number": 1, "release_disc": 1, "release_position": 2},
               {"disc_number": 1, "track_number": 2, "release_disc": 1, "release_position": 1}]

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            album["edition"] = {"match_quality": "reordered", "track_pairing": pairing, "track_order_differs": True}
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where album_key = 'rel-cedar'"
                                        ).fetchone()["library_id"]
        found = album_track_pairing(connection, library_id=library_id, album_key="rel-cedar")
        assert [(entry["disc_number"], entry["track_number"], entry["release_position"])
                for entry in found.pop("entries")] == [(1, 1, 2), (1, 2, 1)]
        assert found == {
            "release_mbid": RELEASE, "match_quality": "reordered", "track_order_differs": True,
            "pairing": {(1, 1): (1, 2), (1, 2): (1, 1)}}
        assert album_track_pairing(connection, library_id=library_id, album_key="rel-harbor") is None


def test_placeholder_tags_reach_the_resolver_filled_from_file_names_and_flagged_derived(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_artists where id = %s",
                                        (ids["amber"],)).fetchone()["library_id"]
        root = "C:\\fixture\\Root"
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, %s, 'main_library', true) returning id", (library_id, root)).fetchone()["id"]
        album_id = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, %s, 'rel-untagged', '', '{}'::jsonb) returning id", (library_id, ids["amber"])).fetchone()["id"]
        for number, (title, name) in enumerate((("Track 01", "01 - Low Tide.mp3"),
                                                 ("02 - Quiet Room", "02 - Quiet Room.mp3")), start=1):
            track_id = connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, 1, %s, 200, '{}'::jsonb)"
                " returning id", (library_id, album_id, ids["amber"], f"rel-untagged-{number}", title, number)
            ).fetchone()["id"]
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                " values (%s, %s, %s, '{\"scan_cache\": {\"stale\": false}}'::jsonb)",
                (track_id, root_id, f"{root}\\Amberline\\1997 - Harbour Lights\\{name}"))
    seen = []
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases",
                        lambda context, client: seen.append(context) or _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    assert processor.process_next(worker_id="w")["state"] == "succeeded"

    album = next(album for context in seen for album in context["albums"] if album["id"] == album_id)
    assert (album["title"], album["year"], album["derived"]) == ("Harbour Lights", 1997, ["title", "year"])
    assert [(track["title"], track["derived"]) for track in album["tracks"]] == [
        ("Low Tide", ["title"]), ("Quiet Room", ["title"])]
    # Albums with real tags reach the resolver unchanged.
    cedar = next(album for context in seen for album in context["albums"] if album["title"] == "Amber Cedar")
    assert cedar["derived"] == [] and all(track["derived"] == [] for track in cedar["tracks"])
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute("select state, parsed_album, updated_at from library.local_album_filename_evidence"
                                    " where album_key = 'rel-untagged'").fetchone()
    assert (stored["state"], stored["parsed_album"]) == ("parsed", "Harbour Lights")

    # A second job with unchanged names rewrites nothing.
    repository.enqueue(reason="test", observed_at=NOW + timedelta(minutes=1), local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select updated_at from library.local_album_filename_evidence"
                                  " where album_key = 'rel-untagged'").fetchone()["updated_at"] == stored["updated_at"]


def test_an_albums_leftover_song_sets_are_stored_with_its_decision_and_cleared_by_an_empty_list(monkeypatch):
    """LOCAL EXTRAS: record() writes each album's leftover sets in the album row's transaction; an
    album outcome without the list leaves its stored sets alone, an empty list clears them."""
    from music_app.services.album_local_extras import album_leftovers

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        track_ids = [row["id"] for row in connection.execute(
            "select id from library.local_tracks where album_id = %s order by id", (albums["cedar"],))]
    state = {"leftovers": [{"folder": "Amber Cedar/Bonus", "outcome": "none", "track_ids": track_ids[1:],
                            "signals": [], "diagnostic": None, "observed_at": NOW}]}

    def outcome(context):
        result = _outcome(context)
        for album in result["albums"]:
            if album["state"] == "release" and state["leftovers"] is not None:
                album["leftovers"] = state["leftovers"]
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    clock = {"now": NOW}
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                                 now=lambda: clock["now"])

    def run():
        repository.enqueue(reason="test", observed_at=clock["now"], local_artist_id=ids["amber"], force=True)
        processor.process_next(worker_id="w")
        clock["now"] += timedelta(minutes=1)
        with isolatedPostgres._connect(setup_url) as connection:
            return {key: [(row["folder"], row["outcome"], row["track_ids"]) for row in rows]
                    for key, rows in album_leftovers(connection, library_id, ["rel-cedar", "rel-harbor"]).items()}

    assert run() == {"rel-cedar": [("Amber Cedar/Bonus", "none", track_ids[1:])]}
    state["leftovers"] = None  # not computed this time: the stored sets stay
    assert run() == {"rel-cedar": [("Amber Cedar/Bonus", "none", track_ids[1:])]}
    state["leftovers"] = []
    assert run() == {}


def test_each_track_reaches_the_matcher_with_its_folder_under_the_library_root_and_never_its_path(monkeypatch):
    from psycopg.types.json import Jsonb

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = connection.execute(
            "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
            " values (%s, '/music-root/', 'main_library', true) returning id", (library_id,)).fetchone()["id"]
        for track_key, path in (("rel-cedar-1", "/music-root/Amber/Cedar/01.flac"),
                                ("rel-cedar-2", "/music-root/Amber/Cedar/Bonus/02.flac"),
                                ("rel-harbor-1", "/music-root/03.flac")):
            connection.execute(
                "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                " select id, %s, %s, %s from library.local_tracks where track_key = %s",
                (root_id, path, Jsonb({"scan_cache": {"stale": False}}), track_key))
    seen = {}

    def outcome(context):
        for album in context["albums"]:
            for track in album["tracks"]:
                seen[(album["title"], track["track_number"])] = track
        return _outcome(context)

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                     now=lambda: NOW).process_next(worker_id="w")

    assert {key: track.get("folder") for key, track in seen.items()} == {
        ("Amber Cedar", 1): "Amber/Cedar", ("Amber Cedar", 2): "Amber/Cedar/Bonus",
        ("Harbor Field", 1): ".", ("Harbor Field", 2): None}
    assert not any("music-root" in str(track) for track in seen.values())


def _music_root(connection, library_id):
    return connection.execute(
        "insert into library.library_roots (library_id, root_path, root_kind, is_active)"
        " values (%s, '/music-root/', 'main_library', true) returning id", (library_id,)).fetchone()["id"]


def _add_file(connection, root_id, track_key, path, *, stale=False):
    from psycopg.types.json import Jsonb

    connection.execute(
        "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
        " select id, %s, %s, %s from library.local_tracks where track_key = %s",
        (root_id, path, Jsonb({"scan_cache": {"stale": stale}}), track_key))


def _process_amber(monkeypatch, repository, ids, seen):
    from music_app.services import musicbrainz_release_identity as module

    def outcome(context):
        for album in context["albums"]:
            seen.setdefault(album["title"], []).extend(track["track_number"] for track in album["tracks"])
        return _outcome(context)

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                     now=lambda: NOW).process_next(worker_id="w")


def test_an_album_whose_files_are_all_gone_is_not_matched_and_keeps_its_stored_decision(monkeypatch):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = _music_root(connection, library_id)
        for track_key in ("rel-cedar-1", "rel-cedar-2", "rel-harbor-1", "rel-harbor-2"):
            _add_file(connection, root_id, track_key, f"/music-root/{track_key}.flac")
    _process_amber(monkeypatch, repository, ids, {})
    assert _rows(setup_url)["rel-harbor"]["diagnostic"] == "tracks_differ"

    # Harbor Field's files leave the library: their rows stay, marked stale.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute(
            "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,stale}', 'true')"
            " where private_path like '/music-root/rel-harbor-%'")
    seen = {}
    _process_amber(monkeypatch, repository, ids, seen)

    assert seen == {"Amber Cedar": [1, 2]}
    harbor = _rows(setup_url)["rel-harbor"]
    assert (harbor["state"], harbor["diagnostic"]) == ("unresolved", "tracks_differ")


def test_an_album_of_loose_tracks_alone_is_not_matched_while_one_loose_track_leaves_the_rest_matched(monkeypatch):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = _music_root(connection, library_id)
        for track_key in ("rel-cedar-1", "rel-cedar-2", "rel-harbor-1", "rel-harbor-2"):
            _add_file(connection, root_id, track_key, f"/music-root/{track_key}.flac")
        # Every Harbor Field file is a loose track; one Amber Cedar file is, and the obsolete
        # mixed-folder label on the other is no label.
        for path, label in (("/music-root/rel-harbor-%", "Loose track in a shared folder"),
                            ("/music-root/rel-cedar-1%", "Loose track in a shared folder"),
                            ("/music-root/rel-cedar-2%", "Mixed album metadata in one folder")):
            connection.execute(
                "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,file_entry}',"
                " jsonb_build_object('local_album_membership_problem', %s::text)) where private_path like %s",
                (label, path))
    seen = {}
    _process_amber(monkeypatch, repository, ids, seen)
    assert seen == {"Amber Cedar": [2]}


def test_a_machine_decision_stored_for_an_album_of_loose_tracks_alone_is_out_of_scope_and_a_persons_is_not(
        monkeypatch):
    from music_app.services.loose_album_scope import out_of_scope_decision_sql

    setup_url, repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = _music_root(connection, library_id)
        for track_key in ("rel-cedar-1", "rel-cedar-2", "rel-harbor-1", "rel-harbor-2"):
            _add_file(connection, root_id, track_key, f"/music-root/{track_key}.flac")
    _process_amber(monkeypatch, repository, ids, {})
    scope = ("select decision.album_key, " + out_of_scope_decision_sql("decision", "albums") + " as out_of_scope"
             " from library.local_album_musicbrainz_releases decision join library.local_albums albums"
             " on albums.library_id = decision.library_id and albums.album_key = decision.album_key"
             " order by decision.album_key")
    with isolatedPostgres._connect(setup_url) as connection:
        assert [row["out_of_scope"] for row in connection.execute(scope).fetchall()] == [False, False]
        connection.execute(
            "update library.local_track_files set metadata = jsonb_set(metadata, '{scan_cache,file_entry}',"
            " jsonb_build_object('local_album_membership_problem', 'Loose track in a shared folder'))"
            " where private_path like '/music-root/rel-harbor-%' or private_path = '/music-root/rel-cedar-1.flac'")
        found = {row["album_key"]: row["out_of_scope"] for row in connection.execute(scope).fetchall()}
        assert found == {"rel-cedar": False, "rel-harbor": True}
        connection.execute("update library.local_album_musicbrainz_releases set decision_source = 'manual'"
                           " where album_key = 'rel-harbor'")
        assert not any(row["out_of_scope"] for row in connection.execute(scope).fetchall())


def test_an_album_image_split_by_its_cue_sheet_is_compared_as_the_tracks_its_sheet_plays(monkeypatch):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    sha = "a" * 64
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = _music_root(connection, library_id)
        _add_file(connection, root_id, "rel-cedar-1", "/music-root/Cedar/01.flac")
        # Track 2's file is a whole-album image; the sheet beside it plays it as track 3.
        _add_file(connection, root_id, "rel-cedar-2", "/music-root/Cedar/image.flac")
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, evidence_source, metadata)"
            " values (%s, %s, %s, 'rel-cedar-3', 'Song 3', 1, 3, 200, 'cue_program', '{}'::jsonb)",
            (library_id, albums["cedar"], ids["amber"]))
        program_id = connection.execute(
            "insert into library.cue_programs (library_id, library_root_id, source_kind, source_identity,"
            " source_bytes, revision_sha256, is_valid, is_active)"
            " values (%s, %s, 'external', 'Cedar/image.cue', 'x'::bytea, %s, true, true) returning id",
            (library_id, root_id, sha)).fetchone()["id"]
        media_id = connection.execute(
            "insert into library.cue_media_sources (library_id, library_root_id, private_path)"
            " values (%s, %s, '/music-root/Cedar/image.flac') returning id", (library_id, root_id)).fetchone()["id"]
        connection.execute(
            "insert into library.cue_track_segments (track_id, program_id, media_source_id, program_ordinal,"
            " start_frame, end_frame, source_revision_sha256)"
            " select id, %s, %s, 0, 0, 15000, %s from library.local_tracks where track_key = 'rel-cedar-3'",
            (program_id, media_id, sha))
        # Tracks 4 and 5 are CUE tracks the image's sheets no longer play: a replaced revision's (no segment) and a
        # retired sheet's (its program inactive). Their rows stay for a sheet that brings them back.
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, evidence_source, metadata)"
            " select %s, %s, %s, 'rel-cedar-' || n, 'Song ' || n, 1, n, 200, 'cue_program', '{}'::jsonb"
            " from generate_series(4, 5) n",
            (library_id, albums["cedar"], ids["amber"]))
        retired_program = connection.execute(
            "insert into library.cue_programs (library_id, library_root_id, source_kind, source_identity,"
            " source_bytes, revision_sha256, is_valid, is_active)"
            " values (%s, %s, 'embedded', 'Cedar/image.flac', 'x'::bytea, %s, true, false) returning id",
            (library_id, root_id, "b" * 64)).fetchone()["id"]
        connection.execute(
            "insert into library.cue_track_segments (track_id, program_id, media_source_id, program_ordinal,"
            " start_frame, end_frame, source_revision_sha256)"
            " select id, %s, %s, 0, 0, 15000, %s from library.local_tracks where track_key = 'rel-cedar-5'",
            (retired_program, media_id, "b" * 64))
    seen = {}
    _process_amber(monkeypatch, repository, ids, seen)

    assert sorted(seen["Amber Cedar"]) == [1, 3], "neither the image nor a CUE track no sheet plays is compared"


def test_an_edition_disc_sets_edition_is_stored_with_its_media_so_the_disc_shows_its_title(monkeypatch):
    """LOCAL EXTRAS: an edition_disc set names a disc of another edition; that edition's release is
    stored with its media, so Album Details reads "CD N • <medium title>" by key."""
    from music_app.services.album_local_extras import album_leftovers

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    edition = "00000000-0000-4000-8000-00000000e2e2"
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]

    class Client:
        def get_json(self, *args, **kwargs):
            return None, {}

        def search_recordings(self, title, artists):
            return {"classification": "complete",
                    "recordings": [{"id": None, "title": title, "artist_mbids": artists, "release_mbids": [edition]}]}

        def lookup_release_tracklist(self, mbid):
            return {"classification": "complete", "release": {
                "id": edition, "title": "Amber Cedar (Deluxe)", "status": "Official", "release_group_id": GROUP,
                "artist_credit": [], "media": [
                    {"position": 1, "title": None, "tracks": []},
                    {"position": 2, "title": "Bonus Disc", "tracks": self.songs}]}}

    client = Client()

    def outcome(context):
        result = _outcome(context)
        cedar = next(album for album in context["albums"] if album["title"] == "Amber Cedar")
        for track in cedar["tracks"]:
            track["folder"] = "Amber Cedar/Bonus"
        client.songs = [{"position": n, "title": track["title"],
                         "length": int(track["duration_seconds"] * 1000) if track.get("duration_seconds") else None}
                        for n, track in enumerate(cedar["tracks"], start=1)]
        module._add_leftovers(context, context["albums"], result, client)
        return result

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                     now=lambda: NOW).process_next(worker_id="w")

    with isolatedPostgres._connect(setup_url) as connection:
        rows = album_leftovers(connection, library_id, ["rel-cedar"])["rel-cedar"]
        stored = connection.execute(
            "select release_group_mbid::text as group_mbid, media from integration.musicbrainz_releases"
            " where mbid = %s", (edition,)).fetchone()
    assert [(row["outcome"], str(row["release_mbid"]), row["disc_position"]) for row in rows] == [
        ("edition_disc", edition, 2)]
    assert stored["group_mbid"] == GROUP
    assert [(medium["position"], medium["title"]) for medium in stored["media"]] == [(1, None), (2, "Bonus Disc")]


def _album_flags(setup_url):
    with isolatedPostgres._connect(setup_url) as connection:
        return sorted((row["album_key"], row["source"], row["reason"]) for row in connection.execute(
            "select album_key, source, reason from library.musicbrainz_contribution_flags where target_kind = 'album'"
        ).fetchall())


def _record_with_media(monkeypatch, repository, media):
    from music_app.services import musicbrainz_release_identity as module

    def outcome(context, client=None):
        result = _outcome(context)
        if RELEASE in result["releases"]:
            result["releases"][RELEASE]["media"] = media
            # The file at release track 2 is unconfirmed there (it names that place): a track without a
            # length gives its length nothing to agree with.
            for album in result["albums"]:
                for entry in (album.get("edition") or {}).get("unpaired_release_positions") or []:
                    entry.update(disc_number=1, track_number=entry["release_position"])
        return result
    monkeypatch.setattr(module, "resolve_album_releases", outcome)
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    while processor.process_next(worker_id="w").get("processed", True):
        pass


def _medium(*lengths):
    return [{"position": 1, "title": "", "format": "CD", "track_count": len(lengths), "tracks": [
        {"position": number, "title": f"Remote {number}", "length": length}
        for number, length in enumerate(lengths, start=1)]}]


def test_one_albums_flags_of_two_writers_coexist_and_each_writer_clears_only_its_own(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        # Another writer's reasons (the Edits Queue's credit check) on both albums this run decides.
        for album_key in ("rel-cedar", "rel-else"):
            connection.execute(
                "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
                " values (%s, 'album', %s, 'automatic', 'musicbrainz_credit_differs')", (library_id, album_key))
        # A stale "has no info" flag on the album that now resolves to a release.
        connection.execute(
            "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
            " values (%s, 'album', 'rel-cedar', 'automatic', 'missing_from_musicbrainz')", (library_id,))
    repository.enqueue(reason="test", observed_at=NOW)

    _record_with_media(monkeypatch, repository, _medium(200000, 200000))

    # A release titled like Harbor Field whose tracks differ: never matched, flagged as no matching edition.
    assert _album_flags(setup_url) == [
        ("rel-cedar", "automatic", "musicbrainz_credit_differs"),
        ("rel-else", "automatic", "missing_from_musicbrainz"),
        ("rel-else", "automatic", "musicbrainz_credit_differs"),
        ("rel-harbor", "automatic", "musicbrainz_no_matching_edition"),
    ]


def test_a_release_without_track_lengths_flags_its_album_until_musicbrainz_has_them(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    repository.enqueue(reason="test", observed_at=NOW)
    _record_with_media(monkeypatch, repository, _medium(200000, None))

    assert ("rel-cedar", "automatic", "musicbrainz_track_length_missing") in _album_flags(setup_url)
    from music_app.services import musicbrainz_problem_labels as labels
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, album_id = (lambda row: (row["library_id"], row["id"]))(connection.execute(
            "select library_id, id from library.local_albums where album_key = 'rel-cedar'").fetchone())
        # The release matcher's own reason on the same album shows beside it.
        connection.execute(
            "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
            " values (%s, 'album', 'rel-cedar', 'automatic', 'musicbrainz_no_matching_edition')", (library_id,))
        album = _album_labels(connection, library_id, album_id)
    item = labels.label_item({"problem_reasons": []}, album)
    # The release's titles differ from the files', so the album also needs a data correction.
    assert item["problem_reasons"] == [labels.EDITION_MISSING_LABEL, labels.REMOTE_INFO_LABEL,
                                       labels.DATA_CORRECTION_LABEL]
    remote = item["musicbrainz_remote_lengths"]
    assert (remote["field"], remote["missing"], remote["total"]) == ("track length", 1, 2)
    assert remote["rows"] == [{"disc_number": 1, "track_number": 2, "title_here": "Song 2", "length_here": 200,
                               "title_musicbrainz": "Remote 2"}]

    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    processor.queue_artist(ids["amber"])
    _record_with_media(monkeypatch, repository, _medium(200000, 201000))

    assert ("rel-cedar", "automatic", "musicbrainz_track_length_missing") not in _album_flags(setup_url)


def test_the_edits_queues_credit_and_part_number_flags_list_their_album_as_a_remote_info_update(monkeypatch):
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_problem_labels as labels
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, album_id = (lambda row: (row["library_id"], row["id"]))(connection.execute(
            "select library_id, id from library.local_albums where album_key = 'rel-else'").fetchone())
        # The Edits Queue writes one automatic album flag per reason (its 0413).
        for reason in ("credit_repeats_artist", "part_number_style"):
            connection.execute(
                "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
                " values (%s, 'album', 'rel-else', 'automatic', %s)", (library_id, reason))
        album = _album_labels(connection, library_id, album_id)
        listed = {row["album_id"] for row in connection.execute(
            labels.LABELLED_ALBUM_IDS_SQL, {"library_id": library_id}).fetchall()}

    item = labels.label_item({"problem_reasons": []}, album)
    assert item["problem_reasons"] == [labels.REMOTE_INFO_LABEL], "one label for both reasons"
    assert "musicbrainz_remote_lengths" not in item, "no track-length rows without that reason"
    assert album_id in listed


def test_a_decided_groups_editions_are_stored_once_per_group(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    rows = [{"release_mbid": RELEASE, "title": "Amber Cedar", "artist_credit": [
        {"name": "Amberline", "artist_mbid": None, "join_phrase": ""}], "tracks": {"1:1": [None, "Song 1"]}}]

    def outcome(context):
        return {**_outcome(context), "group_editions": {GROUP: rows},
                "group_originals": {GROUP: {"release_mbid": RELEASE, "tracks": [[1, 1, "Song 1", None]]}}}

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"], force=True)
    processor.process_next(worker_id="w")
    with isolatedPostgres._connect(setup_url) as connection:
        stored = connection.execute("select release_group_mbid::text, releases"
                                    " from integration.musicbrainz_release_group_editions").fetchall()
        original = connection.execute("select release_group_mbid::text, release_mbid::text, tracks"
                                      " from integration.musicbrainz_release_group_originals").fetchall()
    assert [(row["release_group_mbid"], row["releases"]) for row in stored] == [(GROUP, rows)]
    assert [tuple(row.values()) for row in original] == [(GROUP, RELEASE, [[1, 1, "Song 1", None]])]


def test_the_editions_backfill_browses_each_decided_group_once_and_requeues_only_a_changed_choice(monkeypatch):
    from music_app.services.musicbrainz_release_identity import backfill_release_group_editions

    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Amber Cedar', %s) on conflict do nothing", (GROUP, NOW))
        connection.execute(
            "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
            " refreshed_at) values (%s, %s, 'Amber Cedar', '[]'::jsonb, '[]'::jsonb, %s) on conflict do nothing",
            (RELEASE, GROUP, NOW))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, signals, decision_source, matcher_version, observed_at, match_quality)"
            " select library_id, album_key, 'release', %s, %s, '{track_list}', 'automatic', 6, %s, 'order_exact'"
            " from library.local_albums where album_key = 'rel-cedar'", (GROUP, RELEASE, NOW))
        tracks = connection.execute(
            "select tracks.title, tracks.duration_seconds from library.local_tracks tracks"
            " join library.local_albums albums on albums.id = tracks.album_id where albums.album_key = 'rel-cedar'"
            " order by tracks.track_number").fetchall()
        connection.commit()
    other = "00000000-0000-4000-8000-0000000000d9"

    def edition(mbid, credit):
        return {"id": mbid, "title": "Amber Cedar", "date": None, "artist_credit": [
            {"name": credit, "artist_mbid": None, "join_phrase": ""}], "media": [{"position": 1, "tracks": [
                {"position": number, "title": track["title"], "length": int((track["duration_seconds"] or 0) * 1000),
                 "recording_id": None} for number, track in enumerate(tracks, start=1)]}]}

    class Client:
        calls = []

        def release_group_editions(self, mbid):
            self.calls.append(mbid)
            return {"classification": "complete", "releases": [edition(RELEASE, "AL"), edition(other, "Amberline")]}

    progress = backfill_release_group_editions(repository, Client(), observed_at=NOW)

    assert progress == {"checked": 1, "total": 1, "requeued": 1, "completed": True}
    assert Client.calls == [GROUP]
    assert backfill_release_group_editions(repository, Client(), observed_at=NOW) is None, "the marker ends it"
    with isolatedPostgres._connect(setup_url) as connection:
        jobs = connection.execute("select reason, state from ops.metadata_enrichment_jobs").fetchall()
        stored = connection.execute("select count(*) as groups from integration.musicbrainz_release_group_editions"
                                    ).fetchone()["groups"]
        decision = connection.execute("select release_mbid::text from library.local_album_musicbrainz_releases"
                                      " where album_key = 'rel-cedar'").fetchone()["release_mbid"]
        marked = connection.execute(
            "select albums.album_key from library.musicbrainz_correction_refresh_marks marks"
            " join library.local_albums albums on albums.id = marks.album_id").fetchall()
    assert [(job["reason"], job["state"]) for job in jobs] == [("release_choice", "queued")]
    assert (stored, decision) == (1, RELEASE), "the group is stored; the decision is untouched"
    assert "rel-cedar" in {row["album_key"] for row in marked}, "its albums are compared again with the group"


def test_the_tags_backfill_looks_up_each_decided_group_without_tags_once_and_stores_it_as_a_resolve_does(monkeypatch):
    from music_app.services.musicbrainz_release_identity import backfill_release_group_tags

    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    tagged, gone = "00000000-0000-4000-8000-0000000000e1", "00000000-0000-4000-8000-0000000000e2"
    with isolatedPostgres._connect(setup_url) as connection:
        for mbid, tags in ((GROUP, None), (tagged, '[{"name": "kept", "count": 1}]'), (gone, None)):
            connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, tags, refreshed_at)"
                               " values (%s, 'Old', %s::jsonb, %s) on conflict do nothing", (mbid, tags, NOW))
        for key, mbid in (("rel-cedar", GROUP), ("rel-harbor", tagged), ("rel-else", gone), ("rel-none", GROUP)):
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
                " signals, decision_source, matcher_version, observed_at)"
                " select library_id, album_key, 'release_group', %s, '{}', 'automatic', 6, %s"
                " from library.local_albums where album_key = %s", (mbid, NOW, key))
        connection.commit()

    class Client:
        calls = []

        def lookup_release_group(self, mbid):
            self.calls.append(mbid)
            if mbid == gone:
                return {"classification": "not_found"}
            return {"classification": "complete", "release_group": {
                "id": mbid, "title": "Amber Cedar", "primary_type": "Album", "secondary_types": [],
                "genres": [{"name": "jazz", "count": 3}], "tags": [{"name": "fusion", "count": 2}], "series": []}}

    progress = backfill_release_group_tags(repository, Client(), observed_at=NOW)

    assert progress == {"checked": 2, "total": 2, "completed": True}
    assert sorted(Client.calls) == sorted([GROUP, gone]), "one lookup per group without tags, the tagged never"
    assert backfill_release_group_tags(repository, Client(), observed_at=NOW) is None, "the marker ends it"
    with isolatedPostgres._connect(setup_url) as connection:
        stored = {row["mbid"]: row for row in connection.execute(
            "select mbid::text, title, genres, tags from integration.musicbrainz_release_groups").fetchall()}
    assert (stored[GROUP]["title"], stored[GROUP]["genres"], stored[GROUP]["tags"]) == (
        "Amber Cedar", [{"name": "jazz", "count": 3}], [{"name": "fusion", "count": 2}])
    assert stored[tagged]["tags"] == [{"name": "kept", "count": 1}]
    assert stored[gone]["tags"] is None, "a group MusicBrainz no longer has stays unfetched, never stalls the pass"


def test_the_tags_backfill_stops_its_batch_at_an_unanswered_lookup_and_asks_again_next_time(monkeypatch):
    from music_app.services.musicbrainz_release_identity import backfill_release_group_tags

    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Old', %s) on conflict do nothing", (GROUP, NOW))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " signals, decision_source, matcher_version, observed_at)"
            " select library_id, album_key, 'release_group', %s, '{}', 'automatic', 6, %s"
            " from library.local_albums where album_key = 'rel-cedar'", (GROUP, NOW))
        connection.commit()

    class Down:
        def lookup_release_group(self, _mbid):
            return {"classification": "rate_limited"}

    assert backfill_release_group_tags(repository, Down(), observed_at=NOW) == {
        "checked": 0, "total": 1, "completed": False}
    assert backfill_release_group_tags(repository, Down(), observed_at=NOW)["completed"] is False


def test_the_refresh_looks_up_the_groups_asked_for_longest_ago_again_and_reads_no_other(monkeypatch):
    from datetime import timedelta

    from music_app.services import musicbrainz_release_identity_postgres as stored_module
    from music_app.services.musicbrainz_release_identity import refresh_release_groups

    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    gone, unused, fresh = (f"00000000-0000-4000-8000-0000000000f{n}" for n in (1, 2, 3))
    with isolatedPostgres._connect(setup_url) as connection:
        for mbid, days in ((GROUP, 40), (gone, 50), (unused, 60), (fresh, 29)):
            connection.execute(
                "insert into integration.musicbrainz_release_groups (mbid, title, genres, tags, refreshed_at)"
                " values (%(mbid)s, 'Old', '[{\"name\": \"rock\", \"count\": 1}]', '[]', %(at)s)"
                " on conflict (mbid) do update set title = excluded.title, genres = excluded.genres,"
                " refreshed_at = excluded.refreshed_at", {"mbid": mbid, "at": NOW - timedelta(days=days)})
        for key, mbid in (("rel-cedar", GROUP), ("rel-harbor", gone), ("rel-else", fresh)):
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
                " signals, decision_source, matcher_version, observed_at)"
                " select library_id, album_key, 'release_group', %s, '{}', 'automatic', 6, %s"
                " from library.local_albums where album_key = %s", (mbid, NOW, key))
        connection.commit()

    class Client:
        calls = []

        def lookup_release_group(self, mbid):
            self.calls.append(mbid)
            if mbid == gone:
                return {"classification": "not_found"}
            return {"classification": "complete", "release_group": {
                "id": mbid, "title": "Old", "primary_type": "Album", "secondary_types": [],
                "genres": [{"name": "jazz", "count": 3}], "tags": [{"name": "fusion", "count": 2}], "series": []}}

    assert refresh_release_groups(repository, Client(), observed_at=NOW) == {"checked": 3, "stored": 1}
    assert Client.calls == [gone, GROUP], "the oldest first; not the one no album uses, nor the fresh one"
    assert refresh_release_groups(repository, Client(), observed_at=NOW) is None, "each once in 30 days"
    with isolatedPostgres._connect(setup_url) as connection:
        rows = {row["mbid"]: row for row in connection.execute(
            "select mbid::text, genres, refreshed_at from integration.musicbrainz_release_groups").fetchall()}
        assert rows[GROUP]["genres"] == [{"name": "jazz", "count": 3}]
        assert rows[gone]["genres"] == rows[unused]["genres"] == [{"name": "rock", "count": 1}], "values stay"
        assert rows[gone]["refreshed_at"] == rows[unused]["refreshed_at"] == rows[GROUP]["refreshed_at"] == NOW
        assert rows[fresh]["refreshed_at"] == NOW - timedelta(days=29)
        # Among many groups looked up lately, the read touches only the waiting ones.
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
            " select md5('refresh-' || n)::uuid, 'Lately', %s from generate_series(1, 20000) n", (NOW,))
        connection.execute("analyze integration.musicbrainz_release_groups")
        plan = json.dumps(connection.execute(
            "explain (analyze, format json) " + stored_module._STALE_GROUPS, {"limit": 20, "now": NOW}).fetchone(),
            default=str)
    assert "musicbrainz_release_groups_refreshed_at_idx" in plan


def test_a_groups_editions_mark_its_albums_only_when_its_releases_change(monkeypatch):
    from music_app.services.musicbrainz_release_identity_postgres import _store_group_editions

    setup_url, _repository, _ids, _albums = _seed(monkeypatch)

    def rows(title):
        return [{"release_mbid": RELEASE, "title": title, "artist_credit": [], "tracks": {"1:1": [None, "Song 1"]}}]

    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Amber Cedar', %s) on conflict do nothing", (GROUP, NOW))
        connection.execute(
            "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
            " refreshed_at) values (%s, %s, 'Amber Cedar', '[]'::jsonb, '[]'::jsonb, %s) on conflict do nothing",
            (RELEASE, GROUP, NOW))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, signals, decision_source, matcher_version, observed_at, match_quality)"
            " select library_id, album_key, 'release', %s, %s, '{track_list}', 'automatic', 6, %s, 'order_exact'"
            " from library.local_albums where album_key in ('rel-cedar', 'rel-harbor')", (GROUP, RELEASE, NOW))
        _store_group_editions(connection, {GROUP: rows("Amber Cedar")}, NOW)

        def marked_after(title):
            connection.execute("delete from library.musicbrainz_correction_refresh_marks")
            _store_group_editions(connection, {GROUP: rows(title)}, NOW + timedelta(hours=1))
            return sorted(row["album_key"] for row in connection.execute(
                "select distinct albums.album_key from library.musicbrainz_correction_refresh_marks marks"
                " join library.local_albums albums on albums.id = marks.album_id").fetchall())

        unchanged = marked_after("Amber Cedar")
        retitled = marked_after("Amber Cedar (Deluxe)")
        connection.rollback()
    assert unchanged == [], "rewriting the same releases marks nothing"
    assert retitled == ["rel-cedar", "rel-harbor"], "a changed release marks every album decided in the group"


def test_0406_requeues_each_artist_once_with_its_first_reason_and_never_an_owners_choice(monkeypatch):
    from pathlib import Path

    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0406_*.sql")
    cases = {"disc": ("release", 2, "automatic", "Dark Rooms", "Dark Rooms"),
             "order": ("release", None, "automatic", "Dark Rooms", "Dark Rooms"),
             "titled": ("release", None, "automatic", "Dark Rooms (special edition)", "Dark Rooms"),
             "parts": ("unresolved", None, "automatic", None, "Dark Rooms"),
             "plain": ("unresolved", None, "automatic", None, "Dark Rooms"),
             "chosen": ("release", 2, "manual", "Dark Rooms", "Dark Rooms")}
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Dark Rooms', %s) on conflict do nothing", (GROUP, NOW))
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        named = {}
        for key, (state, disc, source, release_title, album_title) in cases.items():
            release = f"00000000-0000-4000-8000-00000000{len(named):04d}" if release_title else None
            if release:
                connection.execute(
                    "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, media,"
                    " refreshed_at) values (%s, %s, %s, %s, '[]'::jsonb, %s)",
                    (release, GROUP, release_title, json.dumps([{"name": f"Od {key}", "join_phrase": ""}]), NOW))
            named[key] = connection.execute(
                "insert into library.local_artists (library_id, artist_key, name, metadata)"
                " values (%s, %s, %s, '{}'::jsonb) returning id", (library_id, f"od-{key}", f"Od {key}")).fetchone()["id"]
            album_id = connection.execute(
                "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                " values (%s, %s, %s, %s, '{}'::jsonb) returning id",
                (library_id, named[key], f"od-{key}", album_title)).fetchone()["id"]
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, track_number)"
                " values (%s, %s, %s, %s, %s, 1)",
                (library_id, album_id, named[key], f"od-{key}-1", "Barque, Pt.1" if key == "parts" else "Barque"))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
                " release_mbid, disc_position, signals, decision_source, matcher_version, observed_at, match_quality,"
                " track_order_differs, diagnostic) values (%s, %s, %s, %s, %s, %s, '{track_list}', %s, 6, %s, %s, %s, %s)",
                (library_id, f"od-{key}", state, GROUP if release else None, release, disc, source, NOW,
                 ("reordered" if key == "order" else "order_exact") if release else None, key == "order",
                 None if release else "tracks_differ"))
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        requeued = {row["local_artist_id"]: row["reason"] for row in connection.execute(
            "select local_artist_id, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'musicbrainz_album_releases' and local_artist_id = any(%s)",
            (list(named.values()),)).fetchall()}
    assert requeued == {named["disc"]: "standalone_disc_release", named["order"]: "release_choice",
                        named["titled"]: "release_choice", named["parts"]: "track_title_forms"}


def test_0410_requeues_albums_with_stored_sections_once_and_never_an_owners_choice(monkeypatch):
    # Stored sub-sections lacked the heading a disc opens with: each album with stored sections,
    # from MusicBrainz or a Discogs fallback, has its artist's job queued once.
    from pathlib import Path

    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    section = json.dumps([{"disc_number": 1, "track_number": 8, "section": "Part Two"}])
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        for key, source, sections in (("rel-cedar", "automatic", section), ("rel-else", "manual", section),
                                      ("rel-none", "automatic", "[]")):
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
                " decision_source, matcher_version, observed_at, diagnostic, track_sections)"
                " values (%s, %s, 'unresolved', '{}', %s, 6, %s, 'tracks_differ', %s::jsonb)",
                (library_id, key, source, NOW, sections))
        connection.execute("insert into integration.discogs_releases (id, title, refreshed_at) values (7, 'Harbor', %s)",
                           (NOW,))
        connection.execute(
            "insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id, observed_at,"
            " track_sections) values (%s, 'rel-harbor', 7, %s, %s::jsonb)", (library_id, NOW, section))
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        queued = connection.execute(
            "select target_kind, local_artist_id, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'musicbrainz_album_releases'").fetchall()
        assert [tuple(row.values()) for row in queued] == [("artist", ids["amber"], "track_sections")]


def test_0410_requeues_releases_dated_after_their_groups_first_year_once_and_never_an_owners_choice(monkeypatch):
    # The edition of the group's original year now comes first: each automatic release decision
    # dated in another year than its group's first release has its artist's job queued once.
    from pathlib import Path

    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    groups = {"rel-cedar": ("00000000-0000-4000-8000-0000000000a1", "1998-04", "2007"),
              "rel-harbor": ("00000000-0000-4000-8000-0000000000a2", "1998", "1998-05-02"),
              "rel-else": ("00000000-0000-4000-8000-0000000000a3", "1998", "2007")}
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        for key, (group, first, dated) in groups.items():
            release = group[:-2] + "b" + group[-1]
            connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, first_release_date,"
                               " refreshed_at) values (%s, 'Vela', %s, %s)", (group, first, NOW))
            connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title,"
                               " release_date, refreshed_at) values (%s, %s, 'Vela', %s, %s)",
                               (release, group, dated, NOW))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
                " decision_source, matcher_version, observed_at, release_group_mbid, release_mbid)"
                " values (%s, %s, 'release', '{}', %s, 6, %s, %s, %s)",
                (library_id, key, "manual" if key == "rel-else" else "automatic", NOW, group, release))
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        queued = connection.execute(
            "select target_kind, local_artist_id, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'musicbrainz_album_releases'").fetchall()
        assert [tuple(row.values()) for row in queued] == [("artist", ids["amber"], "original_year_edition")]


def test_0410_requeues_decisions_on_a_pseudo_release_once_and_never_an_owners_choice(monkeypatch):
    # A pseudo-release now gives way to the release it translates: each automatic decision on one
    # has its artist's job queued once.
    from pathlib import Path

    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    group = "00000000-0000-4000-8000-0000000000c1"
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Vela', %s)", (group, NOW))
        for key, source, status in (("rel-harbor", "automatic", "Pseudo-Release"), ("rel-else", "manual", "Pseudo-Release"),
                                    ("rel-cedar", "automatic", "Official")):
            release = group[:-2] + {"rel-harbor": "d1", "rel-else": "d2", "rel-cedar": "d3"}[key]
            connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, status,"
                               " refreshed_at) values (%s, %s, 'Vela', %s, %s)", (release, group, status, NOW))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
                " decision_source, matcher_version, observed_at, release_group_mbid, release_mbid)"
                " values (%s, %s, 'release', '{}', %s, 6, %s, %s, %s)", (library_id, key, source, NOW, group, release))
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        queued = connection.execute(
            "select target_kind, local_artist_id, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'musicbrainz_album_releases'").fetchall()
        assert [tuple(row.values()) for row in queued] == [("artist", ids["amber"], "pseudo_release")]


def test_0410_requeues_decisions_on_a_release_with_named_media_once_and_never_an_owners_choice(monkeypatch):
    # A medium title is a CD name now: each automatic decision on a release whose media carry a
    # name ("Verse", not a bare "CD 2") has its artist's job queued once.
    from pathlib import Path

    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    group = "00000000-0000-4000-8000-0000000000e1"
    media = {"rel-cedar": [{"title": None}, {"title": "Chorus"}], "rel-harbor": [{"title": "CD 1"}, {"title": "CD 2"}],
             "rel-else": [{"title": "Verse"}, {"title": "Chorus"}]}
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Vela', %s)", (group, NOW))
        for index, (key, titles) in enumerate(media.items(), start=1):
            release = f"{group[:-2]}e{index + 1}"
            connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media,"
                               " refreshed_at) values (%s, %s, 'Vela', %s::jsonb, %s)",
                               (release, group, json.dumps(titles), NOW))
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
                " decision_source, matcher_version, observed_at, release_group_mbid, release_mbid)"
                " values (%s, %s, 'release', '{}', %s, 6, %s, %s, %s)",
                (library_id, key, "manual" if key == "rel-else" else "automatic", NOW, group, release))
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        queued = connection.execute(
            "select target_kind, local_artist_id, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'musicbrainz_album_releases'").fetchall()
        assert [tuple(row.values()) for row in queued] == [("artist", ids["amber"], "disc_names")]


def test_0410_requeues_a_flat_album_of_a_multi_disc_release_once_and_never_an_owners_choice(monkeypatch):
    # A flat folder of a release on several discs now stores each track's release disc: each
    # automatic whole-release decision whose local tracks sit on one disc has its artist's job
    # queued once. One disc of a larger release is one medium already.
    from pathlib import Path

    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    group = "00000000-0000-4000-8000-0000000000f1"
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Vela', %s)", (group, NOW))
        release = group[:-2] + "f2"
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media,"
                           " refreshed_at) values (%s, %s, 'Vela', '[{}, {}]'::jsonb, %s)", (release, group, NOW))
        for key, source, disc in (("rel-cedar", "automatic", None), ("rel-harbor", "automatic", 1),
                                  ("rel-else", "manual", None)):
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
                " decision_source, matcher_version, observed_at, release_group_mbid, release_mbid, disc_position)"
                " values (%s, %s, 'release', '{}', %s, 6, %s, %s, %s, %s)",
                (library_id, key, source, NOW, group, release, disc))
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        queued = connection.execute(
            "select target_kind, local_artist_id, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'musicbrainz_album_releases'").fetchall()
        assert [tuple(row.values()) for row in queued] == [("artist", ids["amber"], "flat_multi_disc")]


def test_0410_requeues_automatic_release_group_decisions_once_and_never_an_owners_choice(monkeypatch):
    # The edition choice now compares every edition of the group: each automatic group-only
    # decision has its artist's job queued once.
    from pathlib import Path

    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    group = "00000000-0000-4000-8000-0000000000d1"
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Vela', %s)", (group, NOW))
        for key, source in (("rel-cedar", "automatic"), ("rel-else", "manual")):
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
                " decision_source, matcher_version, observed_at, release_group_mbid)"
                " values (%s, %s, 'release_group', '{}', %s, 6, %s, %s)", (library_id, key, source, NOW, group))
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        queued = connection.execute(
            "select target_kind, local_artist_id, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'musicbrainz_album_releases'").fetchall()
        assert [tuple(row.values()) for row in queued] == [("artist", ids["amber"], "release_group_editions")]


def test_0410_requeues_automatic_decisions_with_unpaired_or_waiting_local_extras_once(monkeypatch):
    # Copies of a paired song and songs on the release itself were stored as LOCAL EXTRAS, and an
    # unclear pairing left its songs waiting for good: each automatic decision holding such a set
    # has its artist's job queued once. A set found on another release stays.
    from pathlib import Path

    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    group = "00000000-0000-4000-8000-0000000000e1"
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Vela', %s)", (group, NOW))
        release = group[:-2] + "e2"
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media,"
                           " refreshed_at) values (%s, %s, 'Vela', '[{}]'::jsonb, %s)", (release, group, NOW))
        for key, source, outcome in (("rel-cedar", "automatic", "none"), ("rel-harbor", "automatic", "own_release"),
                                     ("rel-else", "manual", "waiting")):
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
                " decision_source, matcher_version, observed_at, release_group_mbid, release_mbid)"
                " values (%s, %s, 'release', '{}', %s, 6, %s, %s, %s)", (library_id, key, source, NOW, group, release))
            connection.execute(
                "insert into library.local_album_musicbrainz_leftovers (library_id, album_key, folder, outcome,"
                " track_ids, release_mbid, observed_at) values (%s, %s, 'Vela', %s, array[1], %s, %s)",
                (library_id, key, outcome, release if outcome == "own_release" else None, NOW))
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        queued = connection.execute(
            "select target_kind, local_artist_id, reason from ops.metadata_enrichment_jobs"
            " where job_kind = 'musicbrainz_album_releases'").fetchall()
        assert [tuple(row.values()) for row in queued] == [("artist", ids["amber"], "leftovers")]


def _run_0410_twice(connection):
    from pathlib import Path

    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    connection.execute("delete from ops.metadata_enrichment_jobs")
    connection.commit()
    for _run in range(2):
        connection.execute(migration.read_text(encoding="utf-8"))
        connection.commit()
    return [tuple(row.values()) for row in connection.execute(
        "select target_kind, local_artist_id, reason from ops.metadata_enrichment_jobs"
        " where job_kind = 'musicbrainz_album_releases' order by reason").fetchall()]


def test_0410_requeues_albums_with_file_name_evidence_once_and_never_an_owners_choice(monkeypatch):
    # File names are read per file now: each album with file-name evidence whose decision is not
    # manual has its artist's job queued once.
    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Vela', %s)", (GROUP, NOW))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
            " decision_source, matcher_version, observed_at, release_group_mbid)"
            " values (%s, 'rel-else', 'release_group', '{}', 'manual', 6, %s, %s)", (library_id, NOW, GROUP))
        for key in ("rel-cedar", "rel-else"):
            connection.execute(
                "insert into library.local_album_filename_evidence (library_id, subject_kind, album_key, state,"
                " reason, names_signature) values (%s, 'album', %s, 'filename_unparsed', 'no_pattern', 'v')",
                (library_id, key))
        assert _run_0410_twice(connection) == [("artist", ids["amber"], "filename_evidence")]


def test_0410_requeues_every_automatic_release_decision_once_to_store_each_pair(monkeypatch):
    # Every release decision now stores each pair and the release tracks no file holds.
    setup_url, _repository, ids, _albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Vela', %s)", (GROUP, NOW))
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media,"
                           " refreshed_at) values (%s, %s, 'Vela', '[{}]'::jsonb, %s)", (RELEASE, GROUP, NOW))
        for key, source in (("rel-cedar", "automatic"), ("rel-else", "manual")):
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
                " decision_source, matcher_version, observed_at, release_group_mbid, release_mbid, match_quality,"
                " track_pairing) values (%s, %s, 'release', '{}', %s, 6, %s, %s, %s, 'order_exact',"
                " '[{\"disc_number\": 1, \"track_number\": 1, \"release_disc\": 1, \"release_position\": 1}]')",
                (library_id, key, source, NOW, GROUP, RELEASE))
        assert _run_0410_twice(connection) == [("artist", ids["amber"], "track_pairing")]


def test_0410_requeues_copy_albums_once_and_a_change_of_copy_marks_its_artist_again(monkeypatch):
    # A copy album decides no release ('duplicate'). The migration requeues today's automatic copies
    # once; afterwards a copy mark that appears or goes away requeues the album's artist (or the album,
    # when it has no artist), and an update that leaves the mark as it was queues nothing.
    from pathlib import Path

    setup_url, _repository, ids, albums = _seed(monkeypatch)
    [migration] = Path(__file__).resolve().parents[2].glob("migrations/postgres/0410_*.sql")
    copy = json.dumps({"album_id": albums["harbor"], "album_key": "rel-harbor"})

    def jobs(connection):
        return sorted((row["target_kind"], row["local_artist_id"] or row["local_album_id"], row["reason"])
                      for row in connection.execute(
                          "select target_kind, local_artist_id, local_album_id, reason from ops.metadata_enrichment_jobs"
                          " where job_kind = 'musicbrainz_album_releases'").fetchall())

    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums limit 1").fetchone()["library_id"]
        loose = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
            " values (%s, null, 'rel-loose', 'Loose Ends', '{}'::jsonb) returning id", (library_id,)).fetchone()["id"]
        for key, source in (("rel-cedar", "automatic"), ("rel-else", "manual"), ("rel-loose", "automatic"),
                            ("rel-none", "automatic")):
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
                " decision_source, matcher_version, observed_at, diagnostic)"
                " values (%s, %s, 'unresolved', '{}', %s, 6, %s, 'tracks_differ')", (library_id, key, source, NOW))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, signals,"
            " decision_source, matcher_version, observed_at, diagnostic)"
            " values (%s, 'rel-harbor', 'unresolved', '{}', 'automatic', 6, %s, 'duplicate')", (library_id, NOW))
        # Today's copies: cedar (automatic), else (a manual choice), loose (no artist); none is a plain album.
        for album_id in (albums["cedar"], albums["else"], loose):
            connection.execute("update library.local_albums set metadata = jsonb_set(metadata, '{stray_duplicate_of}', %s)"
                               " where id = %s", (copy, album_id))
        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.commit()
        for _run in range(2):
            connection.execute(migration.read_text(encoding="utf-8"))
            connection.commit()
        assert jobs(connection) == [("album", loose, "copy_album"), ("artist", ids["amber"], "copy_album")]

        connection.execute("delete from ops.metadata_enrichment_jobs")
        connection.execute("update library.local_albums set metadata = metadata || '{\"note\": 1}'::jsonb"
                           " where id = any(%s)", ([albums["cedar"], loose],))
        connection.execute("update library.local_albums set metadata = jsonb_set(metadata, '{stray_duplicate_of}', 'null')"
                           " where id = %s", (albums["none"],))
        assert jobs(connection) == [], "the copy mark did not change"
        connection.execute("update library.local_albums set metadata = metadata - 'stray_duplicate_of'"
                           " where id = any(%s)", ([albums["cedar"], albums["else"], loose],))
        connection.execute("update library.local_albums set metadata = jsonb_set(metadata, '{stray_duplicate_of}', %s)"
                           " where id = %s", (copy, albums["none"]))
        connection.commit()
        assert jobs(connection) == [("album", loose, "copy_album"), ("artist", ids["amber"], "copy_album"),
                                    ("artist", ids["unmatched"], "copy_album")], "never a manual choice"


def test_a_less_than_certain_decision_stores_its_marker_and_a_certain_one_none(monkeypatch):
    setup_url, repository, _ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    def outcome(context, client=None):
        result = _outcome(context)
        for album in result["albums"]:
            if album["local_title"] == "Amber Cedar":
                album["signals"] = ["track_list", "durations", "incomplete", "partial_copy", "year"]
        return result
    monkeypatch.setattr(module, "resolve_album_releases", outcome)
    repository.enqueue(reason="test", observed_at=NOW)
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    while processor.process_next(worker_id="w").get("processed", True):
        pass
    with isolatedPostgres._connect(setup_url) as connection:
        rows = {row["album_key"]: (row["certainty_tier"], row["uncertain_evidence"]) for row in connection.execute(
            "select album_key, certainty_tier, uncertain_evidence from library.local_album_musicbrainz_releases")}
        assert rows["rel-cedar"] == ("cautious", ["incomplete", "partial_copy"])
        assert rows["rel-harbor"] == (None, None) and rows["rel-else"] == (None, None)
        # Read by tier through a partial index of only the marked decisions.
        definition = connection.execute(
            "select indexdef from pg_indexes where indexname = 'local_album_musicbrainz_releases_uncertain_idx'"
        ).fetchone()["indexdef"]
        assert "(library_id, certainty_tier, album_key)" in definition and "certainty_tier IS NOT NULL" in definition
    # A partial copy is flagged for Problematic Files as missing tracks, in the summary item and its detail.
    assert ("rel-cedar", "automatic", "musicbrainz_incomplete") in _album_flags(setup_url)
    from music_app.services import musicbrainz_problem_labels as labels
    with isolatedPostgres._connect(setup_url) as connection:
        library_id, album_id = (lambda row: (row["library_id"], row["id"]))(connection.execute(
            "select library_id, id from library.local_albums where album_key = 'rel-cedar'").fetchone())
        album = _album_labels(connection, library_id, album_id)
    item = labels.label_item({"problem_reasons": []}, album)
    assert labels.MISSING_TRACKS_LABEL in item["problem_reasons"]
    assert labels.MISSING_TRACKS_LABEL in labels.carry_labels(item, {"key": "x", "problem_reasons": []})["problem_reasons"]


def test_a_flagged_folders_album_titled_as_the_artist_names_its_artist_to_the_matcher(monkeypatch):
    """G-ROW-20: "Elsewhere" by "Other" shares a flagged folder with Amberline's album "Other";
    the matcher reads "Amberline" as the folder's artist. An unflagged folder, or the same title
    in another folder, names nobody."""
    from psycopg.types.json import Jsonb

    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    flagged = Jsonb({"scan_cache": {"stale": False, "file_entry": {
        "local_album_membership_problem": "Mixed album metadata in one folder"}}})
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = _music_root(connection, library_id)
        named = connection.execute(
            "insert into library.local_albums (library_id, artist_id, album_key, title, release_year, metadata)"
            " values (%s, %s, 'rel-named', 'Other', 1993, '{}'::jsonb) returning id",
            (library_id, ids["amber"])).fetchone()["id"]
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata) values (%s, %s, %s, 'rel-named-1', 'Song', 1, 1, 200, '{}'::jsonb)",
            (library_id, named, ids["amber"]))

        def place(folder, *, flag):
            for track_key, name in (("rel-named-1", "01.flac"), ("rel-else-1", "02.flac")):
                connection.execute("delete from library.local_track_files where track_id ="
                                   " (select id from library.local_tracks where track_key = %s)", (track_key,))
                connection.execute(
                    "insert into library.local_track_files (track_id, library_root_id, private_path, metadata)"
                    " select id, %s, %s, %s from library.local_tracks where track_key = %s",
                    (root_id, f"/music-root/{folder(track_key)}/{name}",
                     flagged if flag else Jsonb({"scan_cache": {"stale": False}}), track_key))
            connection.commit()

    def folder_artist():
        seen = {}

        def outcome(context):
            seen.update({album["title"]: album.get("folder_artist") for album in context["albums"]})
            return _outcome(context)

        monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
        repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["other"], force=True)
        MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(),
                                         now=lambda: NOW).process_next(worker_id="w")
        return seen["Elsewhere"]

    with isolatedPostgres._connect(setup_url) as connection:
        place(lambda _key: "Amberline/Other", flag=True)
    assert folder_artist() == "Amberline"
    with isolatedPostgres._connect(setup_url) as connection:
        place(lambda _key: "Amberline/Other", flag=False)
    assert folder_artist() is None
    with isolatedPostgres._connect(setup_url) as connection:
        place(lambda key: "Amberline/Other" if key == "rel-named-1" else "Loose", flag=True)
    assert folder_artist() is None


def _sweep(repository, processor, reason):
    queued = repository.enqueue(reason=reason, observed_at=NOW)
    while processor.process_next(worker_id="w")["processed"]:
        pass
    return queued


def test_a_sweep_queues_an_artist_only_for_an_album_its_job_compares(monkeypatch):
    """Two artists of a placeholder name, one never matched and one with an identity on another of its albums, and
    an album whose files are gone: a second sweep finds nothing due."""
    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    def outcome(context, client):
        compared.append((context["local_name"], sorted(album["title"] for album in context["albums"])))
        return {"classification": "complete", "releases": {}, "release_groups": {}, "albums": [
            {"local_album_id": album["id"], "local_title": album["title"], "state": "unresolved", "signals": [],
             "release_group_mbid": None, "release_mbid": None, "disc_position": None, "diagnostic": "no_title_match"}
            for album in context["albums"]]}

    compared = []
    monkeypatch.setattr(module, "resolve_album_releases", outcome)
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        connection.execute("update library.local_artists set name = 'Unknown Artist' where id = %s", (ids["unmatched"],))
        root_id = _music_root(connection, library_id)
        for number in (1, 2):
            _add_file(connection, root_id, f"rel-harbor-{number}", f"/music-root/Harbor/0{number}.flac", stale=True)
    assert _sweep(repository, processor, "test") == 3
    assert sorted(compared) == [("Amberline", ["Amber Cedar"]), ("Other", ["Elsewhere"]), ("Unknown Artist", ["Nothing"])]
    assert _sweep(repository, processor, "test") == 0, "an album no job compares never keeps its artist due"


def test_the_songs_of_each_disc_image_are_read_with_the_images_disc(monkeypatch):
    setup_url, repository, ids, albums = _seed(monkeypatch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select library_id from library.local_albums where id = %s",
                                        (albums["cedar"],)).fetchone()["library_id"]
        root_id = _music_root(connection, library_id)
        connection.execute("delete from library.local_tracks where album_id = %s", (albums["cedar"],))
        for disc in (1, 2, 3):
            sha, path = str(disc) * 64, f"/music-root/Cedar/CD{disc}.flac"
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds, evidence_source, metadata)"
                " select %s, %s, %s, 'rel-cedar-' || %s || '-' || n, case when n = 0 then 'Image' else 'Song ' || n end,"
                " case when n = 0 then %s end, greatest(n, 1), 200, case when n > 0 then 'cue_program' end, '{}'::jsonb"
                " from generate_series(0, 2) n", (library_id, albums["cedar"], ids["amber"], disc, disc))
            _add_file(connection, root_id, f"rel-cedar-{disc}-0", path)
            program_id = connection.execute(
                "insert into library.cue_programs (library_id, library_root_id, source_kind, source_identity,"
                " source_bytes, revision_sha256, is_valid, is_active)"
                " values (%s, %s, 'external', %s, 'x'::bytea, %s, true, true) returning id",
                (library_id, root_id, f"Cedar/CD{disc}.cue", sha)).fetchone()["id"]
            media_id = connection.execute(
                "insert into library.cue_media_sources (library_id, library_root_id, private_path)"
                " values (%s, %s, %s) returning id", (library_id, root_id, path)).fetchone()["id"]
            connection.execute(
                "insert into library.cue_track_segments (track_id, program_id, media_source_id, program_ordinal,"
                " start_frame, end_frame, source_revision_sha256)"
                " select id, %s, %s, track_number - 1, (track_number - 1) * 15000, track_number * 15000, %s"
                " from library.local_tracks where evidence_source = 'cue_program' and track_key like %s",
                (program_id, media_id, sha, f"rel-cedar-{disc}-%"))
    repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"])
    job = repository.claim_due_job(worker_id="w", now=NOW, lease_duration=timedelta(minutes=5))
    [context] = repository.load_context(job_id=job["id"], worker_id="w")
    [cedar] = [album for album in context["albums"] if album["title"] == "Amber Cedar"]
    assert sorted(((track["disc_number"], track["cue_disc"], track["track_number"]) for track in cedar["tracks"]), key=str) == [(None, disc, number) for disc in (1, 2, 3) for number in (1, 2)]


def test_a_join_that_no_edition_confirms_and_an_unclear_one_are_stored(monkeypatch):
    """0484: the bonus files' numbers or name may decide a join; 0476 asked an edition of every one."""
    setup_url, repository, _ids, albums = _seed(monkeypatch)
    from music_app.services.musicbrainz_release_identity_postgres import _store_bonus_joins

    row = {"bonus_album_id": albums["harbor"], "main_album_id": albums["cedar"], "state": "joined", "reason": None,
           "release_mbid": None, "bonus_track_ids": [1, 2], "bonus_signature": "bonus", "main_signature": "main",
           "bonus_places": None, "bonus_disc": 2, "main_track_ids": [3, 4]}
    read = ("select state, reason, main_album_key, release_mbid, bonus_places, bonus_disc, main_track_ids"
            " from library.album_bonus_joins")
    with isolatedPostgres._connect(setup_url) as connection:
        _store_bonus_joins(connection, [{"bonus_joins": [row]}], [albums["harbor"], albums["cedar"]], NOW)
        assert [tuple(stored.values()) for stored in connection.execute(read)] == [
            ("joined", None, "rel-cedar", None, None, 2, [3, 4])]
        # Decided again: the songs change with the signature, in its statement.
        again = {**row, "main_signature": "main ii", "main_track_ids": [3, 4, 5]}
        _store_bonus_joins(connection, [{"bonus_joins": [again]}], [albums["harbor"], albums["cedar"]], NOW)
        assert [tuple(stored.values()) for stored in connection.execute(
            "select main_signature, main_track_ids from library.album_bonus_joins")] == [("main ii", [3, 4, 5])]
        for reason in ("bonus_numbers_unclear", "main_disc"):
            apart = {**row, "main_album_id": None, "state": "apart", "reason": reason, "main_signature": None,
                     "bonus_disc": None, "main_track_ids": None}
            _store_bonus_joins(connection, [{"bonus_joins": [apart]}], [albums["harbor"], albums["cedar"]], NOW)
            assert [tuple(stored.values()) for stored in connection.execute(read)] == [
                ("apart", reason, None, None, None, None, None)]


def test_a_bonus_only_join_decision_is_stored_by_album_key_and_outlives_the_bonus_album(monkeypatch):
    """0476: the matcher's decision names both albums by key; an album it no longer decides loses its row."""
    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    joins = [{"bonus_album_id": albums["harbor"], "main_album_id": albums["cedar"], "state": "joined", "reason": None,
              "release_mbid": RELEASE, "bonus_track_ids": [1, 2], "bonus_signature": "bonus", "main_signature": "main"}]

    def outcome(context):
        found = _outcome(context)
        found["bonus_joins"] = joins
        return found

    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    processor.queue_artist(ids["amber"])
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    read = ("select bonus_album_key, state, reason, source, main_album_key, release_mbid::text, bonus_track_ids,"
            " bonus_signature, main_signature from library.album_bonus_joins")
    with isolatedPostgres._connect(setup_url) as connection:
        assert [dict(row) for row in connection.execute(read)] == [{
            "bonus_album_key": "rel-harbor", "state": "joined", "reason": None, "source": "musicbrainz",
            "main_album_key": "rel-cedar", "release_mbid": RELEASE, "bonus_track_ids": [1, 2],
            "bonus_signature": "bonus", "main_signature": "main"}]
        # The bonus album's row retired: the decision stays (no foreign key on the albums).
        connection.execute("delete from library.local_tracks where album_id = %s", (albums["harbor"],))
        connection.execute("delete from library.local_albums where id = %s", (albums["harbor"],))
        assert connection.execute("select count(*) as n from library.album_bonus_joins").fetchone()["n"] == 1

    # A later job that decides no join for its albums removes theirs; the retired album's decision is not its own.
    joins[:] = []
    processor.queue_artist(ids["amber"])
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    with isolatedPostgres._connect(setup_url) as connection:
        assert [row["bonus_album_key"] for row in connection.execute(read)] == ["rel-harbor"]
        connection.execute(
            "insert into library.album_bonus_joins (library_id, bonus_album_key, state, reason, bonus_track_ids,"
            " bonus_signature) select library_id, album_key, 'apart', 'songs_overlap', '{}', 'x'"
            " from library.local_albums where id = %s", (albums["cedar"],))
    processor.queue_artist(ids["amber"])
    assert processor.process_next(worker_id="w")["state"] == "succeeded"
    with isolatedPostgres._connect(setup_url) as connection:
        assert [row["bonus_album_key"] for row in connection.execute(read)] == ["rel-harbor"]


def test_only_artists_with_a_bonus_join_candidate_are_decided_again(monkeypatch):
    """After a full matching run, the join decisions come from a re-decide of those artists alone."""
    setup_url, repository, ids, albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: NOW)
    assert repository.enqueue(reason="test", observed_at=NOW) == 2
    while processor.process_next(worker_id="w").get("processed", True):
        pass
    assert repository.enqueue_bonus_join_candidates(observed_at=NOW) == 0, "no two albums share a group yet"

    with isolatedPostgres._connect(setup_url) as connection:
        # Harbor Field (two songs) and a third song on Amber Cedar: both in Amber Cedar's group.
        connection.execute("update library.local_album_musicbrainz_releases set release_group_mbid = %s,"
                           " state = 'release_group', diagnostic = null where album_key = 'rel-harbor'", (GROUP,))
        connection.execute(
            "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
            " track_number, duration_seconds, metadata) select library_id, id, artist_id, 'rel-cedar-3', 'Song 3',"
            " 1, 3, 200, '{}'::jsonb from library.local_albums where id = %s", (albums["cedar"],))
        # Another artist's album in the same group is never a candidate.
        connection.execute("update library.local_album_musicbrainz_releases set release_group_mbid = %s,"
                           " state = 'release_group', diagnostic = null where album_key = 'rel-else'", (GROUP,))
    assert repository.enqueue_bonus_join_candidates(observed_at=NOW) == 1
    with isolatedPostgres._connect(setup_url) as connection:
        queued = connection.execute("select local_artist_id from ops.metadata_enrichment_jobs where job_kind = %s"
                                    " and state = 'queued'", (JOB_KIND,)).fetchall()
        assert [row["local_artist_id"] for row in queued] == [ids["amber"]]
        # Once decided, the pair is no candidate any more.
        connection.execute(
            "insert into library.album_bonus_joins (library_id, bonus_album_key, state, reason, bonus_track_ids,"
            " bonus_signature) select library_id, album_key, 'apart', 'songs_overlap', '{}', 'x'"
            " from library.local_albums where id = %s", (albums["harbor"],))
        connection.execute("delete from ops.metadata_enrichment_jobs where job_kind = %s", (JOB_KIND,))
    assert repository.enqueue_bonus_join_candidates(observed_at=NOW) == 0


def test_an_album_no_job_finishes_is_asked_first_once_and_then_waits_for_the_usual_re_check(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    asked, clock = [], {"now": NOW}

    def resolve(context, client):
        # Harbor Field takes every request: an album after it is not reached.
        asked.append([(album["title"], album["stored_state"]) for album in context["albums"]])
        reached, results = True, []
        for album in context["albums"]:
            reached = reached and album["title"] != "Harbor Field"
            results.append({"local_album_id": album["id"], "local_title": album["title"], "state": "unresolved",
                            "signals": [], "diagnostic": "no_title_match" if reached else "budget_exhausted"})
        return {"classification": "complete", "albums": results, "release_groups": {}, "releases": {}}

    monkeypatch.setattr(module, "resolve_album_releases", resolve)
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: clock["now"])
    monkeypatch.setattr(processor, "_size_new_series", lambda _observed_at: None)
    assert repository.enqueue(reason="test", observed_at=NOW, local_artist_id=ids["amber"]) == 1

    processor.process_next(worker_id="w")
    clock["now"] = NOW + module.ASK_WAITING_AGAIN_IN
    processor.process_next(worker_id="w")

    assert asked == [[("Amber Cedar", None), ("Harbor Field", None)],
                     [("Harbor Field", "waiting"), ("Amber Cedar", "decided")]]
    assert {key: row["diagnostic"] for key, row in _rows(setup_url).items()} == {
        "rel-cedar": "no_title_match", "rel-harbor": "budget_exhausted"}
    with isolatedPostgres._connect(setup_url) as connection:
        assert connection.execute("select count(*) as n from ops.metadata_enrichment_jobs where job_kind = %s"
                                  " and state <> 'succeeded'", (JOB_KIND,)).fetchone()["n"] == 0
    sweep = {"reason": "album_release_sweep", "local_artist_id": ids["amber"]}
    assert repository.enqueue(**sweep, observed_at=clock["now"] + timedelta(minutes=15)) == 0
    # One a lost next job left waiting is the sweep's.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set signals = '{}'"
                           " where album_key = 'rel-harbor'")
    assert repository.enqueue(**sweep, observed_at=clock["now"] + timedelta(minutes=15)) == 1
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from ops.metadata_enrichment_jobs where job_kind = %s", (JOB_KIND,))
        connection.execute("update library.local_album_musicbrainz_releases set signals = '{asked_first}'"
                           " where album_key = 'rel-harbor'")
    assert repository.enqueue(**sweep, observed_at=clock["now"] + timedelta(days=31)) == 1


def test_the_albums_an_earlier_matcher_left_waiting_still_wait_unless_all_are_checked_again(monkeypatch):
    """A version that re-checks only the albums it queued leaves the others' turns as they were."""
    setup_url, _repository, _ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    sweeps = [version for version, scope in module.RELEASE_MATCHER_SCOPES.items() if scope != "named"]
    states = {}
    for version in (max(sweeps) - 1, max(sweeps), module.RELEASE_MATCHER_VERSION):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("delete from library.local_album_musicbrainz_releases"
                               " where album_key in ('rel-harbor', 'rel-cedar')")
            connection.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                               " diagnostic, matcher_version, observed_at) select library_id, album_key, 'unresolved',"
                               " case album_key when 'rel-harbor' then 'budget_exhausted' else 'no_title_match' end, %s, %s"
                               " from library.local_albums where album_key in ('rel-harbor', 'rel-cedar')", (version, NOW))
            states[version] = {row["album_key"]: row["state"] for row in connection.execute(
                "select album_key, " + stored_state_sql("decision") + " as state"
                " from library.local_album_musicbrainz_releases decision"
                " where album_key in ('rel-harbor', 'rel-cedar')").fetchall()}
    waits = {"rel-harbor": "waiting", "rel-cedar": "decided"}
    assert states == {max(sweeps) - 1: dict.fromkeys(waits), max(sweeps): waits, module.RELEASE_MATCHER_VERSION: waits}


def test_an_unlinked_album_is_looked_up_once_and_not_by_every_sweep(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module
    from music_app.services.musicbrainz_album_unlink import unlink

    clock = {"now": NOW}
    monkeypatch.setattr(module, "resolve_album_releases", lambda context, client: _outcome(context))
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: clock["now"])
    monkeypatch.setattr(processor, "_size_new_series", lambda _observed_at: None)

    def look_up(minutes):
        clock["now"] = NOW + timedelta(minutes=minutes)
        processor.process_next(worker_id="w")

    def swept(**later):
        return repository.enqueue(reason="album_release_sweep", local_artist_id=ids["amber"], observed_at=NOW + timedelta(**later))

    assert swept(minutes=0) == 1
    look_up(0)
    assert swept(minutes=15) == 0, "every album is decided"
    with isolatedPostgres._connect(setup_url) as connection:
        album = connection.execute("select library_id from library.local_albums where album_key = 'rel-cedar'").fetchone()
        assert unlink(connection, album["library_id"], "rel-cedar", None, NOW + timedelta(minutes=20))
        # The sweep alone, without the look up the unlink itself queues.
        connection.execute("delete from ops.metadata_enrichment_jobs where state = 'queued'")
    assert swept(minutes=21) == 1, "not looked up since the unlink"
    look_up(22)

    assert "rel-cedar" not in _rows(setup_url), "what the user unlinked stays unlinked"
    assert swept(minutes=37) == 0, "its look up is done: no job every 15 minutes"
    # A new album of the artist is still found, and the unlinked one is looked up again with the usual re-check.
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = 'rel-harbor'")
    assert swept(minutes=38) == 1
    look_up(39)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set observed_at = %s", (NOW + timedelta(days=31),))
    assert swept(days=29) == 0
    assert swept(days=31) == 1


def test_an_album_without_a_release_is_asked_again_once_a_week_at_its_artists_hour(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    hour = datetime(2024, 1, 1, tzinfo=timezone.utc) + timedelta(hours=ids["amber"] % 168)
    hour += ((NOW - hour) // timedelta(days=7) + 1) * timedelta(days=7)

    def decided(state, observed_at):
        with isolatedPostgres._connect(setup_url) as connection:
            connection.execute("delete from ops.metadata_enrichment_jobs where job_kind = %s", (JOB_KIND,))
            connection.execute("delete from library.local_album_musicbrainz_releases")
            connection.execute(
                "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                " select md5(album_key)::uuid, title, now() from library.local_albums on conflict (mbid) do nothing")
            connection.execute(
                "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                " select md5(album_key || 'r')::uuid, md5(album_key)::uuid, title, now() from library.local_albums"
                " on conflict (mbid) do nothing")
            connection.execute(
                "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
                " release_mbid, matcher_version, observed_at, diagnostic)"
                " select library_id, album_key, %(state)s, case when %(state)s = 'release' then md5(album_key)::uuid end,"
                " case when %(state)s = 'release' then md5(album_key || 'r')::uuid end, %(version)s, %(at)s,"
                " case when %(state)s <> 'release' then 'no_title_match' end from library.local_albums",
                {"state": state, "version": RELEASE_MATCHER_VERSION, "at": observed_at})

    def due(at, weekly=True):
        return repository.enqueue(reason="album_release_sweep", local_artist_id=ids["amber"], observed_at=at, weekly=weekly)

    decided("unresolved", hour - timedelta(days=5))
    assert due(hour - timedelta(minutes=1)) == 0, "not before its hour"
    assert due(hour + timedelta(minutes=1), weekly=False) == 0, "not by the first sweep after a start"
    assert due(hour + timedelta(minutes=1)) == 1
    decided("unresolved", hour + timedelta(minutes=2))
    assert due(hour + timedelta(days=6, hours=23)) == 0, "once a week"
    assert due(hour + timedelta(days=7)) == 1
    decided("unresolved", hour - timedelta(days=1))
    assert due(hour + timedelta(days=1)) == 0, "asked a day before its hour: the next week"
    decided("release", hour - timedelta(days=5))
    assert due(hour + timedelta(minutes=1)) == 0, "a release is asked again after 30 days"


def test_a_release_an_album_holds_stays_while_the_jobs_requests_end_before_it(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    clock, seen = {"now": NOW}, []
    results = {"unfinished": False}

    def resolve(context, client):
        seen.append({album["title"]: (album["stored_state"], album["stored_release"]) for album in context["albums"]})
        outcome = _outcome(context)
        if results["unfinished"]:
            for album in outcome["albums"]:
                album.update(state="unresolved", release_mbid=None, release_group_mbid=None, diagnostic="no_title_match",
                             unfinished=True)
        return outcome

    monkeypatch.setattr(module, "resolve_album_releases", resolve)
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: clock["now"])
    monkeypatch.setattr(processor, "_size_new_series", lambda _observed_at: None)
    processor.queue_artist(ids["amber"])
    processor.process_next(worker_id="w")

    def held():
        with isolatedPostgres._connect(setup_url) as connection:
            return {row["album_key"]: dict(row) for row in connection.execute(
                "select * from library.local_album_musicbrainz_releases where state = 'release'").fetchall()}

    before = held()
    assert before
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("update library.local_album_musicbrainz_releases set matcher_version = matcher_version - 1")
    results["unfinished"], clock["now"] = True, NOW + timedelta(days=1)
    processor.queue_artist(ids["amber"])
    for _job in range(4):
        processor.process_next(worker_id="w")
        clock["now"] += module.ASK_WAITING_AGAIN_IN

    after = held()
    assert after.keys() == before.keys()
    for key, row in after.items():
        assert set(row["signals"]) == {*before[key]["signals"], "asked_first"}
        assert row["matcher_version"] == module.RELEASE_MATCHER_VERSION
        changed = {"signals", "observed_at", "updated_at"}
        assert {name: value for name, value in row.items() if name not in changed} == {
            name: value for name, value in before[key].items() if name not in changed}
    assert len(seen) <= 4 and repository.enqueue(
        reason="album_release_sweep", local_artist_id=ids["amber"], observed_at=clock["now"]) == 0
    # A whole comparison clears the mark.
    results["unfinished"] = False
    processor.queue_artist(ids["amber"])
    processor.process_next(worker_id="w")
    assert {key: row["signals"] for key, row in held().items()} == {key: row["signals"] for key, row in before.items()}


def test_a_release_group_an_album_holds_stays_until_musicbrainz_answers_whole(monkeypatch):
    setup_url, repository, ids, _albums = _seed(monkeypatch)
    from music_app.services import musicbrainz_release_identity as module

    clock, result = {"now": NOW}, {"diagnostic": "budget_exhausted"}

    def resolve(context, client):
        return {**_outcome({"albums": []}), "albums": [
            {"local_album_id": album["id"], "local_title": album["title"], "state": "unresolved", "release_mbid": None,
             "release_group_mbid": None, "disc_position": None, "signals": [], **result} for album in context["albums"]]}

    monkeypatch.setattr(module, "resolve_album_releases", resolve)
    processor = MusicBrainzAlbumReleaseProcessor(repository=repository, client=FakeResolverClient(), now=lambda: clock["now"])
    monkeypatch.setattr(processor, "_size_new_series", lambda _observed_at: None)
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Amber Cedar', %s)", (GROUP, NOW))
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " signals, matcher_version, observed_at) select library_id, album_key, 'release_group', %s, '{year}', %s, %s"
            " from library.local_albums where album_key = 'rel-cedar'", (GROUP, module.RELEASE_MATCHER_VERSION, NOW))

    def after_jobs():
        clock["now"] += timedelta(hours=1)
        processor.queue_artist(ids["amber"])
        for _job in range(4):
            processor.process_next(worker_id="w")
            clock["now"] += module.ASK_WAITING_AGAIN_IN
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute(
                "select state, release_group_mbid::text as held, diagnostic, signals"
                " from library.local_album_musicbrainz_releases where album_key = 'rel-cedar'").fetchone()

    row = after_jobs()
    assert (row["state"], row["held"], row["diagnostic"]) == ("release_group", GROUP, None)
    assert set(row["signals"]) == {"year", "asked_first"}
    assert repository.enqueue(
        reason="album_release_sweep", local_artist_id=ids["amber"], observed_at=clock["now"]) == 0, "it had its turn"
    # A whole answer that MusicBrainz has no such album replaces it.
    result["diagnostic"] = "no_title_match"
    row = after_jobs()
    assert (row["state"], row["held"], row["diagnostic"]) == ("unresolved", None, "no_title_match")


def test_a_main_album_s_context_names_its_joined_records_with_their_edition(monkeypatch):
    """The matcher sets a joined record's songs aside and labels them by the record's edition (0476)."""
    setup_url, repository, ids, albums = _seed(monkeypatch)
    media = [{"position": 1, "tracks": [{"position": 1, "title": "Song 1", "length": 200000}]}]
    with isolatedPostgres._connect(setup_url) as connection:
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                           " values (%s, 'Amber Cedar', %s)", (GROUP, NOW))
        connection.execute("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, media,"
                           " refreshed_at) values (%s, %s, 'Amber Cedar', %s, %s)",
                           (RELEASE, GROUP, json.dumps(media), NOW))
        connection.execute(
            "insert into library.album_bonus_joins (library_id, bonus_album_key, state, main_album_key, release_mbid,"
            " bonus_track_ids, bonus_signature, main_signature) select library_id, 'rel-gone', 'joined', album_key,"
            " %s, '{7,8}', 'b', 'm' from library.local_albums where id = %s", (RELEASE, albums["cedar"]))
    assert repository.enqueue(reason="test", local_artist_id=ids["amber"], observed_at=NOW) == 1
    job = repository.claim_due_job(worker_id="w", now=NOW, lease_duration=timedelta(minutes=10))
    contexts = repository.load_context(job_id=job["id"], worker_id="w")
    by_title = {album["title"]: album for context in contexts for album in context["albums"]}
    assert by_title["Amber Cedar"]["bonus_joins"] == [{
        "release_mbid": RELEASE, "track_ids": [7, 8],
        "edition": {"id": RELEASE, "release_group_id": GROUP, "media": media}}]
    assert by_title["Harbor Field"]["bonus_joins"] is None
