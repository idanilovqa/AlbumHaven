"""What the library could contribute, on real isolated PostgreSQL (migrations 0650 and 0655): the lookups' answers keep the list
current by key, what the user did survives a re-check, and the page, evidence and state reads use it."""
from __future__ import annotations

import itertools
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from psycopg import sql

from music_app.services import musicbrainz_contributions_postgres as contributions
from music_app.services.musicbrainz_contributions import build_draft
from music_app.services import musicbrainz_seeding as seeding
from music_app.services.musicbrainz_seeding import is_barcode
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_artist_migration_postgres import leave_setup_database_migrated  # noqa: F401
from tests.py.test_musicbrainz_release_identity_postgres import _seed

pytestmark = pytest.mark.usefixtures("leave_setup_database_migrated")
_numbers = itertools.count(1)
NOW = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def library():
    with pytest.MonkeyPatch.context() as patch:
        setup_url, _repository, _ids, _albums = _seed(patch)
    with isolatedPostgres._connect(setup_url) as connection:
        library_id = connection.execute("select id from library.libraries where library_kind = 'local'").fetchone()["id"]
        account_id = connection.execute("select account_id from app.bootstrap_owners").fetchone()["account_id"]
    # The app's own role: what it may write is part of what is tested.
    runtime_url = isolatedPostgres.resolve_isolated_database_urls()[1]
    repository = contributions.MusicBrainzContributionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=lambda _url: isolatedPostgres._connect(runtime_url))
    return SimpleNamespace(url=setup_url, id=library_id, account=account_id, repository=repository)


def _sql(library, statement, params=None):
    with isolatedPostgres._connect(library.url) as connection:
        cursor = connection.execute(statement, params or {})
        return cursor.fetchall() if cursor.description else []


def _artist(library, *, mbid=None, name=None):
    number = next(_numbers)
    name = name or f"Lantern Choir {number}"
    row = _sql(library, "insert into library.local_artists (library_id, artist_key, name) values (%s, %s, %s) returning id",
               (library.id, f"lantern choir {number}", name))[0]
    if mbid:
        _sql(library, "insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at) values (%s, %s, now())",
             (mbid, f"Lantern Choir {number}"))
        _sql(library, "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
             " decision_source, confidence, evidence_summary, matcher_version, first_observed_at, last_observed_at,"
             " created_at, updated_at, selected_at, last_verified_at) values (%s, %s, %s, 'matched', 'automatic', 1, 'ok', 5,"
             " now(), now(), now(), now(), now(), now())", (library.id, row["id"], mbid))
    return SimpleNamespace(id=row["id"], key=f"lantern choir {number}", name=name, mbid=mbid)


def _album(library, artist=None, title=None):
    number = next(_numbers)
    artist = artist or _artist(library)
    title = title or f"Quiet Tide {number:03}"
    row = _sql(library, "insert into library.local_albums (library_id, artist_id, album_key, title, release_year)"
               " values (%s, %s, %s, %s, 1994) returning id", (library.id, artist.id, f"tide-{number}", title))[0]
    track = _sql(library, "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                 " track_number, duration_seconds) values (%s, %s, %s, %s, 'Ebb', 1, 1, 200) returning id",
                 (library.id, row["id"], artist.id, f"tide-{number}-1"))[0]
    return SimpleNamespace(id=row["id"], key=f"tide-{number}", title=title, artist=artist, track=track["id"])


def _flag(library, reason, *, album=None, artist=None, source="automatic"):
    _sql(library, "insert into library.musicbrainz_contribution_flags (library_id, target_kind, local_artist_id, album_key,"
         " source, reason, provider) values (%s, %s, %s, %s, %s, %s, %s)",
         (library.id, "album" if album else "artist", artist.id if artist else None, album.key if album else None, source, reason,
          "discogs" if reason in ("missing_from_discogs", "discogs_lacks_web_facts") else "musicbrainz"))


def _unflag(library, *, album=None, artist=None):
    _sql(library, "delete from library.musicbrainz_contribution_flags where library_id = %s and (album_key = %s or"
         " local_artist_id = %s)", (library.id, album.key if album else None, artist.id if artist else None))


def _release(library, album, *, primary="Album", **values):
    group, release = str(uuid.uuid4()), str(uuid.uuid4())
    _sql(library, "insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)"
         " values (%s, %s, %s, now())", (group, album.title, primary))
    _sql(library, "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date, country,"
         " barcode, artist_credit, media, refreshed_at) values (%s, %s, %s, %s, %s, %s, '[]', %s, now())",
         (release, group, album.title, values.get("date", "1994"), values.get("country", "GB"), values.get("barcode", "5012345678900"),
          json.dumps([{"position": 1, "tracks": [{"position": 1, "title": "Ebb", "length": None}]}])))
    _sql(library, "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
         " release_mbid, signals, matcher_version, observed_at) values (%s, %s, 'release', %s, %s, '{}', 1, now())"
         " on conflict (library_id, album_key) do update set state = 'release', diagnostic = null,"
         " release_group_mbid = excluded.release_group_mbid, release_mbid = excluded.release_mbid",
         (library.id, album.key, group, release))
    return SimpleNamespace(group=group, mbid=release)


def _items(library, *, album=None, artist=None):
    return {row["kind"]: row for row in _seen(library, "items.album_id = %(album)s or items.local_artist_id = %(artist)s",
                                              album=album.id if album else None, artist=artist.id if artist else None)}


def _seen(library, which, *, account=None, **values):
    """Items as one account sees them, the owner's unless another is named."""
    views = " ".join(f"when {condition} then '{view}'" for view, condition in contributions._IN_VIEW.items())
    return _sql(library, f"select items.*, {contributions._STATE} as state, work.state_at, work.chosen_fields,"
                f" work.account_id as state_by, work.return_key, work.returned_mbid, case {views} else 'hidden' end as view"
                f" from library.musicbrainz_contribution_items items {contributions._OWN_WORK} where {which}",
                {"account_id": account or library.account, **values})


def _save(library, item, state, fields=None, at=NOW, *, account=None, may_look_up=True, **more):
    return library.repository.save_state(item_id=item["id"], state=state, fields=fields, account_id=account or library.account,
                                         may_look_up=may_look_up, observed_at=at, **more)


def _viewer(library):
    """Another user of the library, with no right but to see it."""
    name = f"viewer.{uuid.uuid4().hex[:12]}"
    return _sql(library, "insert into app.accounts (display_name, account_kind, username_display, username_normalized,"
                " contact_email, contact_email_normalized) values (%(name)s, 'managed_user', %(name)s, %(name)s,"
                " %(name)s || '@example.test', %(name)s || '@example.test') returning id", {"name": name})[0]["id"]


def test_a_flag_lists_its_album_and_an_untouched_row_goes_with_it(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row = _items(library, album=album)["add_release"]
    assert (row["title"], row["artist"], row["target_mbid"], row["state"], row["view"]) == (
        album.title, album.artist.name, None, "new", "open")
    _unflag(library, album=album)
    assert _items(library, album=album) == {}


def test_a_flagged_edition_and_each_gap_of_a_decided_release_name_their_entity(library):
    album = _album(library)
    release = _release(library, album, primary=None)
    for reason in ("musicbrainz_track_length_missing", "credit_repeats_artist"):
        _flag(library, reason, album=album, source="automatic")
    rows = _items(library, album=album)
    assert {kind: str(row["target_mbid"]) for kind, row in rows.items()} == {
        "track_lengths": release.mbid, "credits": release.mbid, "release_type": release.group}
    _sql(library, "update integration.musicbrainz_release_groups set primary_type = 'Album' where mbid = %s", (release.group,))
    assert set(_items(library, album=album)) == {"track_lengths", "credits"}


def _choose(library, album, chosen, *, by=None):
    """A type as the type editor leaves it: the choice and the album's decided type. ``None`` takes it back."""
    if chosen is None:
        _sql(library, "delete from library.local_album_type_choices where album_id = %s", (album.id,))
        _sql(library, "update library.local_album_types set album_type = 'studio', source = 'musicbrainz' where album_id = %s",
             (album.id,))
        return
    _sql(library, "insert into library.local_album_type_choices (album_id, album_type, chosen_by) values (%s, %s, %s)"
         " on conflict (album_id) do update set album_type = excluded.album_type, chosen_by = excluded.chosen_by",
         (album.id, chosen, by or library.account))
    _sql(library, "insert into library.local_album_types (album_id, library_id, album_type, source, release_key)"
         " values (%s, %s, %s, 'user', %s) on conflict (album_id) do update set album_type = excluded.album_type,"
         " source = 'user'", (album.id, library.id, chosen, f"album:{album.id}"))


def test_a_chosen_type_musicbrainz_has_otherwise_is_listed_and_follows_the_choice_and_musicbrainz(library):
    album = _album(library)
    release = _release(library, album, primary="Album")
    assert _items(library, album=album) == {}
    _choose(library, album, "single")
    row = _items(library, album=album)["release_type"]
    assert str(row["target_mbid"]) == release.group
    # The review names both types, and whose choice it is.
    for account, name in ((library.account, "Set by you"), (_viewer(library), "Set in this library")):
        item, context = library.repository.load(account_id=account, item_id=row["id"])
        [field] = build_draft(item["kind"], context)["fields"]
        assert (field["current"], field["value"], field["sources"][0]["name"]) == ("Album", "Single", name)
    # Another choice keeps the row; one MusicBrainz already has, one it has no type for, and none at all end it.
    _choose(library, album, "live")
    assert _items(library, album=album)["release_type"]["id"] == row["id"]
    for chosen in ("studio", "boxset", None):
        _choose(library, album, chosen)
        assert _items(library, album=album) == {}, chosen
    # MusicBrainz's own change of type is followed too.
    _choose(library, album, "live")
    _sql(library, "update integration.musicbrainz_release_groups set secondary_types = '{Live,Compilation}' where mbid = %s",
         (release.group,))
    assert _items(library, album=album) == {}
    _sql(library, "update integration.musicbrainz_release_groups set primary_type = 'EP' where mbid = %s", (release.group,))
    assert set(_items(library, album=album)) == {"release_type"}


def test_a_type_the_app_derived_is_never_listed_against_musicbrainz_s_own(library):
    album = _album(library)
    _release(library, album, primary="Album")
    _sql(library, "insert into library.local_album_types (album_id, library_id, album_type, source, release_key)"
         " values (%s, %s, 'single', 'discogs', %s) on conflict (album_id) do update set album_type = 'single',"
         " source = 'discogs'", (album.id, library.id, f"album:{album.id}"))
    assert _items(library, album=album) == {}


def test_the_list_and_the_review_agree_on_when_a_type_differs(library):
    groups = [("Album", []), ("album", ["Live"]), ("Album", ["Compilation", "Live"]), ("EP", []), ("Single", ["Remix"]),
              ("Album", ["DJ-mix"]), ("Album", ["Mixtape/Street"]), ("Other", []), ("Broadcast", ["Live"]), ("Album", ["Demo"])]
    for chosen, types in seeding.RELEASE_TYPES.items():
        for primary, secondary in groups:
            differs = _sql(library, "select library.album_type_differs_on_musicbrainz(%s, %s, %s) as differs",
                           (chosen, primary, secondary))[0]["differs"]
            assert differs is not seeding.has_release_types([primary, *secondary], types), (chosen, primary, secondary)
    for chosen in ("boxset", "split", "unknown", None):
        assert _sql(library, "select library.album_type_differs_on_musicbrainz(%s, 'Album', '{}') as differs",
                    (chosen,))[0]["differs"] is False
    assert _sql(library, "select library.album_type_differs_on_musicbrainz('single', null, '{}') as differs")[0]["differs"] is False


def _titles_json(*titles):
    return json.dumps([{"position": str(number), "disc": 1, "title": title, "length": None} for number, title in enumerate(titles, 1)])


def _on_discogs(library, album, release, *titles):
    """The album found as this Discogs release, with these tracks."""
    _sql(library, "insert into integration.discogs_releases (id, title, release_year, country, barcodes, tracks, refreshed_at)"
         " values (%s, %s, '1994', null, '{}', %s, now())", (release, album.title, _titles_json(*titles)))
    _sql(library, "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
         " searched_signature, observed_at) values (%s, %s, 'found', %s, 'x', now())", (library.id, album.key, release))


def _title_row(library, album):
    """The album's open title row's release, or False where it has no such row."""
    row = _items(library, album=album).get("tracklist")
    return row["target_mbid"] and str(row["target_mbid"]) if row and row["is_open"] else False


def test_a_heading_among_the_tracks_is_listed_without_a_release(library):
    album = _album(library)
    _flag(library, "musicbrainz_tracklist_malformed", album=album)
    # Titles are proposed only where a source outside the files states them: here, once Discogs has the release.
    assert _items(library, album=album) == {}
    _on_discogs(library, album, 790001, "Ebb")
    assert {kind: row["target_mbid"] for kind, row in _items(library, album=album).items()} == {"tracklist": None}
    # Discogs has another title than the files: nothing would be shown, so nothing is listed.
    _sql(library, "update integration.discogs_releases set tracks = %s where id = 790001", (_titles_json("Flood"),))
    assert _title_row(library, album) is False


def test_titles_are_listed_only_while_discogs_states_the_files_own_and_musicbrainz_another(library):
    album = _album(library)
    release = _release(library, album)  # MusicBrainz's one track is "Ebb", and so is the file's.
    _on_discogs(library, album, 790002, "Ebb")
    _flag(library, "part_number_style", album=album)
    assert _title_row(library, album) is False, "all three agree"

    def discogs(*titles):
        _sql(library, "update integration.discogs_releases set tracks = %s where id = 790002", (_titles_json(*titles),))

    def file(column, title):
        _sql(library, f"update library.local_tracks set {column} = %s where id = %s", (title, album.track))

    discogs("Neap Tide")
    assert _title_row(library, album) is False, "the file has not Discogs's title"
    file("title", "Neap-tide!")
    assert _title_row(library, album) == release.mbid, "a song's new title is followed; punctuation makes no other title"
    file("corrected_title", "Slack")
    assert _title_row(library, album) is False, "a corrected title stands for the tag"
    file("corrected_title", None)
    discogs("Neap Tide", "Flood")
    assert _title_row(library, album) is False, "another number of tracks is not compared"
    discogs("Neap Tide")
    assert _title_row(library, album) == release.mbid
    _sql(library, "update integration.musicbrainz_releases set media = %s where mbid = %s",
         (json.dumps([{"position": 1, "tracks": [{"position": 1, "title": "Neap Tide", "length": None}]}]), release.mbid))
    assert _title_row(library, album) is False, "MusicBrainz has it now"
    # Titles in other letters are compared by the review alone, so they stay listed.
    discogs("\u041f\u0440\u0438\u043b\u0438\u0432")
    assert _title_row(library, album) == release.mbid


def test_an_album_s_new_answer_lists_its_titles_only_with_one_to_propose(library):
    album = _album(library)
    release = _release(library, album)
    _sql(library, "update integration.musicbrainz_releases set media = %s where mbid = %s",
         (json.dumps([{"position": 1, "tracks": [{"position": 1, "title": "Neap Tide", "length": None}]}]), release.mbid))
    _sql(library, "insert into integration.discogs_releases (id, title, release_year, country, barcodes, tracks, refreshed_at)"
         " values (790004, %s, '1994', null, '{}', %s, now())", (album.title, _titles_json("Flood")))
    _flag(library, "part_number_style", album=album)
    # Each answer below reaches the list only by the trigger of the album's own answers.
    _on_discogs(library, album, 790003, "Ebb")
    assert _title_row(library, album) == release.mbid

    def found(discogs_release):
        _sql(library, "update library.local_album_discogs_lookups set discogs_release_id = %s where album_key = %s",
             (discogs_release, album.key))

    found(790004)
    assert _title_row(library, album) is False, "Discogs's other release has not the file's title"
    found(790003)
    assert _title_row(library, album) == release.mbid
    _release(library, album)
    assert _title_row(library, album) is False, "MusicBrainz's other release has the title the file and Discogs have"


def test_the_rows_with_no_title_to_propose_go_once_unless_a_user_did_something_with_them(library):
    def listed(number, title):
        """An album whose title row is there, though the files, Discogs and MusicBrainz agree unless ``title`` is another."""
        album = _album(library)
        release = _release(library, album)
        _on_discogs(library, album, 790010 + number, "Ebb")
        _flag(library, "part_number_style", album=album)
        _sql(library, "update integration.musicbrainz_releases set media = %s where mbid = %s",
             (json.dumps([{"position": 1, "tracks": [{"position": 1, "title": title, "length": None}]}]), release.mbid))
        _sql(library, "insert into library.musicbrainz_contribution_items (library_id, kind, album_id, target_mbid, title, artist)"
             " values (%s, 'tracklist', %s, %s, %s, %s) on conflict do nothing",
             (library.id, album.id, release.mbid, album.title, album.artist.name))
        return album

    empty, touched, proposing = listed(1, "Ebb"), listed(2, "Ebb"), listed(3, "Neap Tide")
    _save(library, _items(library, album=touched)["tracklist"], "dismissed")
    before = _items(library, album=touched)
    migration = Path(__file__).parents[2] / "migrations/postgres/0663_list_titles_and_read_albums_by_one_refresh.sql"
    with isolatedPostgres._connect(library.url) as connection:
        connection.execute(migration.read_text(encoding="utf-8"))
    assert _items(library, album=empty) == {}
    assert _items(library, album=touched) == before and before["tracklist"]["is_open"]
    assert _title_row(library, proposing)


def test_no_title_the_review_would_propose_is_left_off_the_list(library):
    cases = ("Ebb", "\u00c9bb", "ebb.", "Flood", "Ebb (Live)", "\u00d8bb")
    for number, (stated, own) in enumerate(itertools.product(cases, cases)):
        album = _album(library)
        _release(library, album)
        _sql(library, "update library.local_tracks set title = %s where id = %s", (own, album.track))
        _on_discogs(library, album, 790100 + number, stated)
        _flag(library, "part_number_style", album=album)
        item = {"library_id": library.id, "album_id": album.id, "kind": "tracklist", "series_mbid": None,
                "recording_mbid": None, "local_artist_id": None}
        with isolatedPostgres._connect(library.url) as connection:
            proposed = build_draft("tracklist", contributions.load_context(connection, item, library.account))["fields"]
        assert _title_row(library, album) or not proposed, (stated, own)
        if stated == own == "Flood":
            assert proposed and _title_row(library, album)


def test_submitted_is_the_users_word_queues_a_lookup_and_applies_once_musicbrainz_has_it(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row = _items(library, album=album)["add_release"]
    assert _save(library, row, "opened", ["title", "barcode"])["view"] == "open"
    assert _save(library, row, "submitted")["view"] == "submitted"
    saved = _items(library, album=album)["add_release"]
    assert (saved["chosen_fields"], saved["state_by"], saved["lookup_due_at"]) == (
        ["title", "barcode"], library.account, NOW + contributions._FIRST_ASK)
    # No lookup starts with the word: it would run before MusicBrainz has the edit. The row waits, then its artist is due.
    assert _sql(library, "select 1 from ops.musicbrainz_lookup_requests where album_key = %s", (album.key,)) == []
    assert library.repository.take_due_lookups(now=NOW + timedelta(minutes=69))["artists"] == []
    assert library.repository.take_due_lookups(now=NOW + contributions._FIRST_ASK)["artists"] == [album.artist.id]
    _release(library, album)
    _unflag(library, album=album)
    done = _items(library, album=album)["add_release"]
    assert (done["view"], done["is_open"], done["lookup_due_at"]) == ("applied", False, None)


def test_the_release_musicbrainz_made_is_kept_by_its_key_once_and_asked_for_when_it_can_be_found(library):
    album, other = _album(library), _album(library)
    for each in (album, other):
        _flag(library, "missing_from_musicbrainz", album=each)
    row, foreign = _items(library, album=album)["add_release"], _items(library, album=other)["add_release"]
    key, made = str(uuid.uuid4()), str(uuid.uuid4())

    def returned(item, with_key, mbid=made):
        return library.repository.save_returned(item_id=item["id"], return_key=with_key, release_mbid=mbid,
                                                account_id=library.account, may_look_up=True, observed_at=NOW)

    assert returned(row, key) is None, "no form was opened with this key"
    _save(library, row, "opened", ["title"], return_key=key)
    assert returned(foreign, key) is None and returned(row, str(uuid.uuid4())) is None
    saved = returned(row, key)
    assert (saved["view"], saved["state"], saved["returned_mbid"]) == ("submitted", "submitted", made)
    stored = _items(library, album=album)["add_release"]
    assert (stored["return_key"], str(stored["returned_mbid"]), stored["state_by"], stored["lookup_due_at"], stored["chosen_fields"]) == (
        None, made, library.account, NOW + timedelta(minutes=70), ["title"])
    assert _sql(library, "select 1 from ops.musicbrainz_lookup_requests where album_key = %s", (album.key,)) == [], "too early to find it"
    assert returned(row, key, str(uuid.uuid4())) is None, "a key is used once"
    # The user's word after it changes nothing that came back; taking the item back forgets it.
    assert _save(library, row, "submitted")["returned_mbid"] == made
    assert _save(library, row, "new")["returned_mbid"] is None
    assert _items(library, album=album)["add_release"]["return_key"] is None
    # "I submitted it" said before MusicBrainz's own button was pressed keeps the way back open.
    _save(library, row, "opened", return_key=key)
    assert _save(library, row, "submitted")["returned_mbid"] is None
    assert returned(row, key)["returned_mbid"] == made


def test_a_gap_that_closed_without_musicbrainz_is_not_called_applied(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    _save(library, _items(library, album=album)["add_release"], "submitted")
    _unflag(library, album=album)
    assert _items(library, album=album)["add_release"]["view"] == "hidden"


def _put_away(library, row, account=None):
    """A row as an earlier version stored it when the user put it away."""
    _sql(library, "insert into library.musicbrainz_contribution_work (account_id, item_id, state, state_at)"
         " values (%s, %s, 'dismissed', now()) on conflict (account_id, item_id) do update set state = 'dismissed'",
         (account or library.account, row["id"]))


def test_a_row_put_away_before_is_listed_again_as_new(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row = _items(library, album=album)["add_release"]
    _put_away(library, row)
    listed = _items(library, album=album)["add_release"]
    assert (listed["view"], listed["state"]) == ("open", "new")
    page = library.repository.page(account_id=library.account, view="open", search=album.title)
    assert [item["id"] for item in page["items"]] == [row["id"]] and page["counts"] == {"add_release": 1}
    assert library.repository.load(account_id=library.account, item_id=row["id"]) is not None
    # It is worked on like any other row.
    assert _save(library, row, "opened")["state"] == "opened"
    assert "dismissed" not in contributions.STATES and "dismissed" not in contributions.VIEWS


@pytest.mark.parametrize("closed_for, state", [("1 hour", "submitted"), ("2 days", "new")])
def test_a_gap_that_only_blinked_keeps_what_the_user_did(library, closed_for, state):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row = _items(library, album=album)["add_release"]
    _save(library, row, "submitted")
    _unflag(library, album=album)
    _sql(library, "update library.musicbrainz_contribution_items set closed_at = now() - %s::interval where id = %s", (closed_for, row["id"]))
    _flag(library, "missing_from_musicbrainz", album=album)
    again = _items(library, album=album)["add_release"]
    assert (again["id"], again["state"], again["lookup_due_at"] is not None) == (row["id"], state, state == "submitted")


def _discogs(library, album, how, **values):
    number = next(_numbers) + 700_000
    release = _release(library, album, date=None, country=None, barcode=None)
    _sql(library, "insert into integration.discogs_releases (id, title, release_year, country, barcodes, refreshed_at)"
         " values (%s, %s, '1994', 'UK', %s, now())", (number, album.title, values.get("barcodes", ["5012345678900"])))
    _sql(library, "insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
         " searched_signature, observed_at) values (%s, %s, 'found', %s, 'x', now())", (library.id, album.key, number))
    _sql(library, "insert into integration.discogs_release_musicbrainz_releases (discogs_release_id, state, release_mbid, how,"
         " checked_at) values (%s, 'found', %s, %s, now())", (number, release.mbid, how))
    return SimpleNamespace(id=number, release=release)


def test_what_a_discogs_edition_says_and_the_release_lacks(library):
    album = _album(library)
    discogs = _discogs(library, album, "url_relation")
    item = _items(library, album=album)["release_details"]
    row, context = library.repository.load(account_id=library.account, item_id=item["id"])
    draft = build_draft(row["kind"], context)
    assert {field["key"]: (field["value"], field["on"]) for field in draft["fields"]} == {
        "barcode": ("5012345678900", True), "date": ("1994", True), "country": ("United Kingdom", True)}
    _sql(library, "update integration.musicbrainz_releases set barcode = '5012345678900', release_date = '1994', country = 'GB'"
         " where mbid = %s", (discogs.release.mbid,))
    assert "release_details" not in _items(library, album=album)


def test_a_release_is_listed_for_its_details_only_while_the_review_has_a_value_to_show(library):
    album = _album(library)
    discogs = _discogs(library, album, "url_relation")
    # A region is no country MusicBrainz can be told: with the barcode and the date there, nothing is left to copy.
    _sql(library, "update integration.discogs_releases set country = 'UK & Europe' where id = %s", (discogs.id,))
    _sql(library, "update integration.musicbrainz_releases set barcode = '5012345678900', release_date = '1994'"
         " where mbid = %s", (discogs.release.mbid,))
    assert "release_details" not in _items(library, album=album)
    values = lambda *given: _sql(library, "select library.release_detail_values(%s, %s, %s, %s, %s, %s) as found", given)[0]["found"]
    assert values(None, "", None, ["5012345678900", "123"], "1994-03", "uk") == {
        "barcode": "5012345678900", "date": "1994-03", "country": "GB"}
    assert values("x", "1994", "GB", ["5012345678900"], "1994", "UK") == {}
    assert values(None, None, None, ["5012345678900", "4006381333931"], None, "USA & Canada") == {}


def test_the_database_names_a_discogs_country_as_the_edition_check_does(library):
    from music_app.services.discogs_edition_scoring import _COUNTRY_CODES

    # Every name of the source, as it is and in capitals (in Python, whatever the database's locale), accents included.
    names = list(_COUNTRY_CODES)
    assert any(not name.isascii() for name in names)
    rows = _sql(library, "select place, library.discogs_country_code(given) as code, library.discogs_country_code(loud) as loud"
                         " from unnest(%s::text[], %s::text[]) with ordinality as named(given, loud, place)",
                (names, [name.upper() for name in names]))
    assert {names[row["place"] - 1]: (row["code"], row["loud"]) for row in rows} == {
        name: (code, code) for name, code in _COUNTRY_CODES.items()}
    assert _sql(library, "select library.discogs_country_code('gb') as code, library.discogs_country_code('UK & Europe') as none")[0] == {
        "code": "GB", "none": None}


def test_an_answer_stored_again_as_it_was_refreshes_nothing_and_a_changed_one_does(library):
    album = _album(library)
    release = _release(library, album, primary=None)
    gone = "delete from library.musicbrainz_contribution_items where album_id = %s"
    decided = "update library.local_album_musicbrainz_releases set {} where album_key = %s"
    # An item that is gone comes back only with a refresh.
    _sql(library, gone, (album.id,))
    _sql(library, decided.format("observed_at = now()"), (album.key,))
    assert _items(library, album=album) == {}
    _sql(library, decided.format("state = 'release_group', release_mbid = null"), (album.key,))
    row = _items(library, album=album)["release_type"]
    assert (str(row["target_mbid"]), row["title"], row["artist"]) == (release.group, album.title, album.artist.name)


def test_a_missing_discogs_link_is_asked_for_by_itself(library):
    _sql(library, "update library.musicbrainz_contribution_items set lookup_due_at = null")
    album = _album(library)
    discogs = _discogs(library, album, "tracks")
    _sql(library, "update integration.musicbrainz_releases set barcode = '5012345678900', release_date = '1994', country = 'GB'"
         " where mbid = %s", (discogs.release.mbid,))
    _save(library, _items(library, album=album)["release_details"], "submitted")
    assert library.repository.take_due_lookups(now=NOW + timedelta(days=1))["discogs_releases"] == [discogs.id]
    library.repository.store_discogs_link(discogs_release_id=discogs.id, release_mbids=[])
    assert _items(library, album=album)["release_details"]["view"] == "submitted"
    library.repository.store_discogs_link(discogs_release_id=discogs.id, release_mbids=[discogs.release.mbid])
    assert _items(library, album=album)["release_details"]["view"] == "applied"


def test_a_missing_album_s_whole_form_is_read_by_key(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row, context = library.repository.load(account_id=library.account, item_id=_items(library, album=album)["add_release"]["id"])
    fields = {field["key"]: field for field in build_draft(row["kind"], context)["fields"]}
    assert fields["title"]["inputs"] == [["name", album.title]]
    assert fields["disc-1-titles"]["value"] == ["1. Ebb"]
    # No file name, folder or path is among what is prepared.
    assert "tide-" not in json.dumps(list(fields.values()))


def test_an_album_in_one_file_offers_no_length_for_a_song(library):
    album = _album(library)
    release = _release(library, album)
    _sql(library, "update library.local_album_musicbrainz_releases set signals = '{durations,whole_release_in_one_file}'"
         " where album_key = %s", (album.key,))
    tracks = [{"position": place, "title": title, "length": None} for place, title in enumerate(("Ebb", "Neap"), 1)]
    _sql(library, "update integration.musicbrainz_releases set media = %s where mbid = %s",
         (json.dumps([{"position": 1, "tracks": tracks}]), release.mbid))
    _flag(library, "musicbrainz_track_length_missing", album=album)
    row, context = library.repository.load(account_id=library.account, item_id=_items(library, album=album)["track_lengths"]["id"])
    assert build_draft(row["kind"], context)["fields"] == []


def test_an_artist_s_missing_link_aliases_and_members(library):
    artist = _artist(library, mbid=str(uuid.uuid4()), name="Lantern Quire")
    discogs = next(_numbers) + 800_000
    _sql(library, "insert into integration.discogs_artists (id, name, refreshed_at) values (%s, 'Lantern Quire (2)', now())", (discogs,))
    _sql(library, "insert into library.local_artist_discogs_identities (library_id, local_artist_id, state, discogs_artist_id,"
         " observed_at) values (%s, %s, 'found', %s, now())", (library.id, artist.id, discogs))
    assert set(_items(library, artist=artist)) == {"artist_link", "aliases"}
    _sql(library, "insert into integration.musicbrainz_artist_aliases (artist_mbid, alias_name, alias_normalized, provenance,"
         " observed_at) values (%s, 'LANTERN QUIRE', 'lantern quire', 'test', now())", (artist.mbid,))
    assert set(_items(library, artist=artist)) == {"artist_link"}
    _sql(library, "update integration.musicbrainz_artists set discogs_artist_id = %s where mbid = %s", (discogs, artist.mbid))
    assert _items(library, artist=artist) == {}
    _sql(library, "insert into library.web_facts (library_id, subject_kind, local_artist_id, field, value, url, site, read_at,"
         " confidence, provider, model) values (%s, 'artist', %s, 'member', 'Ada North', 'https://page.example/x',"
         " 'page.example', now(), 'high', 'claude', 'm')", (library.id, artist.id))
    _flag(library, "musicbrainz_lacks_web_facts", artist=artist)
    item = _items(library, artist=artist)["memberships"]
    row, context = library.repository.load(account_id=library.account, item_id=item["id"])
    assert [field["value"] for field in build_draft(row["kind"], context)["fields"]] == ["Ada North"]


def test_members_only_discogs_lists_are_offered_off_and_applied_once_musicbrainz_names_them(library):
    group, ada, ben = _artist(library, mbid=str(uuid.uuid4())), str(uuid.uuid4()), str(uuid.uuid4())
    discogs = next(_numbers) + 800_000
    _sql(library, "insert into integration.discogs_artists (id, name, refreshed_at, relationships_read_at)"
         " values (%s, %s, now(), now())", (discogs, group.name))
    _sql(library, "update integration.musicbrainz_artists set discogs_artist_id = %s where mbid = %s", (discogs, group.mbid))
    _sql(library, "insert into library.local_artist_discogs_identities (library_id, local_artist_id, state, discogs_artist_id,"
         " observed_at) values (%s, %s, 'found', %s, now())", (library.id, group.id, discogs))
    _sql(library, "update integration.musicbrainz_family_artists set due_at = null where mbid = %s", (group.mbid,))
    _sql(library, "insert into integration.discogs_artist_relationships (discogs_artist_id, kind, related_discogs_artist_id,"
         " name, active, position) values (%(id)s, 'member', %(id)s + 1, 'Ada North', true, 1),"
         " (%(id)s, 'member', %(id)s + 2, 'Ben South (3)', false, 2), (%(id)s, 'group', %(id)s + 3, 'Tide Union', true, 1)",
         {"id": discogs})
    # MusicBrainz's page of the group was not read whole yet: the two lists are not compared.
    assert _items(library, artist=group) == {}
    _sql(library, "update integration.musicbrainz_family_artists set read_at = now(), complete = true where mbid = %s", (group.mbid,))
    item = _items(library, artist=group)["memberships"]
    assert item["target_mbid"] == uuid.UUID(group.mbid)

    def offered():
        row, context = library.repository.load(account_id=library.account, item_id=item["id"])
        return [(field["value"], field["on"]) for field in build_draft(row["kind"], context)["fields"]]

    assert offered() == [("Ada North", False), ("Ben South", False)]
    # MusicBrainz knows one by the Discogs link of her own page, which names the group.
    _sql(library, "insert into integration.musicbrainz_family_artists (mbid, name, discogs_artist_id) values"
         " (%s, 'A. North', %s), (%s, 'B. South', null)", (ada, discogs + 1, ben))
    _sql(library, "insert into integration.musicbrainz_artist_relationships (artist_mbid, position, related_mbid,"
         " relationship_type, forward, ended) values (%s, 1, %s, 'member of band', true, false)", (ada, group.mbid))
    assert offered() == [("Ben South", False)]

    # After "submitted" Delivery 7's worker reads the group's page again. It names the other another way; his own
    # page, read after it, has his Discogs link.
    assert _save(library, item, "submitted")["view"] == "submitted"
    assert _sql(library, "select due_at from integration.musicbrainz_family_artists where mbid = %s", (group.mbid,))[0]["due_at"] == NOW
    _sql(library, "insert into integration.musicbrainz_artist_relationships (artist_mbid, position, related_mbid,"
         " relationship_type, forward, ended) values (%s, 1, %s, 'member of band', false, false)", (group.mbid, ben))
    assert _items(library, artist=group)["memberships"]["view"] == "submitted"
    _sql(library, "update integration.musicbrainz_family_artists set discogs_artist_id = %s where mbid = %s", (discogs + 2, ben))
    assert _items(library, artist=group)["memberships"]["view"] == "applied"
    # Discogs's own list changing is followed too: a member it adds opens the row again, and one it drops closes it.
    _sql(library, "insert into integration.discogs_artist_relationships (discogs_artist_id, kind, related_discogs_artist_id,"
         " name, active, position) values (%(id)s, 'member', %(id)s + 4, 'Cy West', true, 3)", {"id": discogs})
    assert _items(library, artist=group)["memberships"]["view"] != "applied"
    _sql(library, "delete from integration.discogs_artist_relationships where discogs_artist_id = %s and position = 3"
         " and kind = 'member'", (discogs,))
    applied = _items(library, artist=group)["memberships"]
    assert applied["view"] == "applied"

    # Long after, the group's page is read again, as Delivery 7 stores it: the artist, then its rows deleted and put
    # back, in one transaction. The applied row is not opened and lost in between.
    def read_again(*, with_members):
        with isolatedPostgres._connect(library.url) as connection, connection.transaction():
            connection.execute("update library.musicbrainz_contribution_items set closed_at = now() - interval '2 days'"
                               " where id = %s", (applied["id"],))
            connection.execute("update integration.musicbrainz_family_artists set read_at = read_at + interval '1 day'"
                               " where mbid = %s", (group.mbid,))
            connection.execute("delete from integration.musicbrainz_artist_relationships where artist_mbid = %s", (group.mbid,))
            if with_members:
                connection.execute(
                    "insert into integration.musicbrainz_artist_relationships (artist_mbid, position, related_mbid,"
                    " relationship_type, forward, ended) values (%s, 1, %s, 'member of band', false, false)", (group.mbid, ben))
        return _items(library, artist=group)["memberships"]

    again = read_again(with_members=True)
    assert (again["id"], again["view"]) == (applied["id"], "applied")
    # A page that no longer names him opens the gap again.
    assert read_again(with_members=False)["view"] == "open"


def _recording(library, artist, title="Ebb", length=200_000):
    """On a release of its own."""
    mbid = str(uuid.uuid4())
    _sql(library, "insert into integration.musicbrainz_recordings (mbid, title, title_key, length_ms, artist_credit, artist_mbid,"
         " works_checked_at, refreshed_at) values (%s, %s, %s, %s, 'Lantern Choir', %s, now(), now())", (mbid, title, title.casefold(), length, artist))
    _sql(library, "insert into integration.musicbrainz_release_recordings (release_mbid, medium_position, track_position,"
         " recording_mbid, title) values (%s, 1, 1, %s, %s)", (str(uuid.uuid4()), mbid, title))
    return mbid


def _identify(library, album, recording, release=None):
    _sql(library, "insert into library.local_track_identities (track_id, library_id, state, recording_mbid, release_mbid,"
         " matcher_version, observed_at) values (%s, %s, 'matched', %s, %s, 1, now())", (album.track, library.id, recording, release))


def test_a_song_without_a_work_and_a_possible_duplicate(library):
    album, artist, release = _album(library), str(uuid.uuid4()), str(uuid.uuid4())
    own, twin = _recording(library, artist), _recording(library, artist)
    _recording(library, artist, length=260_000)
    work = str(uuid.uuid4())
    _identify(library, album, own, release)
    _sql(library, "insert into integration.musicbrainz_works (mbid, title, refreshed_at) values (%s, 'Ebb', now())", (work,))
    _sql(library, "insert into library.inferred_recording_works (library_id, recording_mbid, work_mbid, basis,"
         " evidence_recording_mbid, evidence_count, inferred_at) values (%s, %s, %s, '{same_artist,same_title}', %s, 1, now())",
         (library.id, own, work, twin))
    about = {row["kind"]: row for row in library.repository.about(account_id=library.account, by="album_key", value=album.key)}
    assert set(about) == {"recording_work", "duplicate_recordings"}
    row, context = library.repository.load(account_id=library.account, item_id=about["recording_work"]["id"])
    assert build_draft(row["kind"], context)["page"] == f"https://musicbrainz.org/recording/{own}/edit"
    # Submitted: the release is read again, for its recordings and their works.
    _sql(library, "insert into integration.musicbrainz_release_recording_reads (release_mbid, checked_at) values (%s, now())", (release,))
    _save(library, about["recording_work"], "submitted")
    assert _sql(library, "select 1 from integration.musicbrainz_release_recording_reads where release_mbid = %s", (release,)) == []
    assert _sql(library, "select album_id from library.track_identity_marks where album_id = %s", (album.id,))
    # The inference goes as soon as MusicBrainz links a work.
    _sql(library, "insert into integration.musicbrainz_recording_works (recording_mbid, work_mbid) values (%s, %s)", (own, work))
    _sql(library, "delete from library.inferred_recording_works where recording_mbid = %s", (own,))
    kept, = _seen(library, "items.recording_mbid = %(own)s and items.kind = 'recording_work'", own=own)
    assert kept["view"] == "applied"
    # Two tracks of one release are two recordings.
    for number, mbid in enumerate((own, twin), 1):
        _sql(library, "insert into integration.musicbrainz_release_recordings (release_mbid, medium_position, track_position,"
             " recording_mbid, title) values (%s, 1, %s, %s, 'Ebb')", (release, number, mbid))
    assert "duplicate_recordings" not in {row["kind"] for row in library.repository.about(account_id=library.account, by="album_key", value=album.key)}


def test_two_local_recordings_spelled_differently_are_one_pair_and_merged_once_no_release_holds_one(library):
    artist = str(uuid.uuid4())
    own, twin = _recording(library, artist, "Ebb and Flow"), _recording(library, artist, "Ebb And Flow")
    albums = [_album(library), _album(library)]
    _identify(library, albums[0], own)
    _identify(library, albums[1], twin)
    pair, = library.repository.about(account_id=library.account, by="album_key", value=albums[0].key)
    assert (pair["kind"], {pair["recording_mbid"], pair["other_mbid"]}) == ("duplicate_recordings", {own, twin})
    _save(library, pair, "submitted")
    # MusicBrainz merged them: the second album's track is the first recording, and no release holds the other.
    _sql(library, "update library.local_track_identities set recording_mbid = %s where track_id = %s", (own, albums[1].track))
    _sql(library, "delete from integration.musicbrainz_release_recordings where recording_mbid = %s", (twin,))
    assert _seen(library, "items.id = %(id)s", id=pair["id"])[0]["view"] == "applied"


def test_facts_that_went_without_musicbrainz_are_not_applied(library):
    artist = _artist(library, mbid=str(uuid.uuid4()))
    fact = ("insert into library.web_facts (library_id, subject_kind, local_artist_id, field, value, url, site, read_at,"
            " confidence, provider, model) values (%s, 'artist', %s, 'begin', %s, 'https://page.example/x', 'page.example',"
            " now(), 'high', 'claude', 'm')")
    _sql(library, fact, (library.id, artist.id, "1990"))
    _flag(library, "musicbrainz_lacks_web_facts", artist=artist)
    _save(library, _items(library, artist=artist)["artist_facts"], "submitted")
    _sql(library, "delete from library.web_facts where local_artist_id = %s", (artist.id,))
    assert _items(library, artist=artist)["artist_facts"]["view"] == "hidden"
    _sql(library, fact, (library.id, artist.id, "1990"))
    assert _items(library, artist=artist)["artist_facts"]["view"] == "submitted"
    _sql(library, "update library.web_facts set musicbrainz_has_at = now() where local_artist_id = %s", (artist.id,))
    assert _items(library, artist=artist)["artist_facts"]["view"] == "applied"


def _found(library, text, **more):
    return library.repository.page(account_id=library.account, view="open", search=text, **more)


def test_the_search_finds_titles_and_artists_in_any_letter_case_and_kinds_by_name(library):
    choir = _artist(library, name="Хор Маяка")
    mine = [_album(library, title="Saltmarsh Ébène"), _album(library, title="Тихий Прилив"), _album(library, choir, "Marram")]
    for album in mine:
        _flag(library, "missing_from_musicbrainz", album=album)
    other = _artist(library, name="Eelgrass Trio")
    _flag(library, "missing_from_musicbrainz", artist=other)
    titles = lambda text, **more: {row["title"] for row in _found(library, text, **more)["items"]}
    for text in ("saltmarsh", "SALTMARSH", "marsh eb", "ÉBÈNE", "ebene"):
        assert titles(text) == {"Saltmarsh Ébène"}, text
    for text in ("тихий", "ТИХИЙ", "Тихий прил", "ИЙ ПРИ"):
        assert titles(text) == {"Тихий Прилив"}, text
    for text in ("хор маяка", "ХОР МАЯКА"):
        assert titles(text) == {"Marram"}, text
    # A kind the typed text names is found beside the titles and artists that hold it.
    kinds = lambda text, **more: {row["kind"] for row in _found(library, text, **more)["items"]}
    assert kinds("eelgrass") == {"add_artist"} and kinds("zzzz", search_kinds=["add_artist"]) == {"add_artist"}
    assert kinds("тихий", search_kinds=["add_artist"]) == {"add_artist", "add_release"}
    # The counts are of what was found; the characters of a pattern are letters like any other.
    assert _found(library, "тихий")["counts"] == {"add_release": 1}
    assert titles("100%") == set() and titles("a_b") == set() and titles("zzzz") == set()
    # Too short to narrow anything: the list as it is.
    assert contributions.search_patterns(" a ") == (None, None)
    assert contributions.search_patterns(" Аб  В_ ") == ("%аб в\\_%", "%d0b0d0b120d0b25f%")
    assert len(_found(library, "a")["items"]) >= 4


def test_a_search_pages_through_what_it_finds_and_reads_the_trigram_index(library):
    for number in range(contributions.PAGE_SIZE + 3):
        _flag(library, "missing_from_musicbrainz", album=_album(library, title=f"Кулик {number:02} Sandpiper"))
    for number in range(40):
        _flag(library, "missing_from_musicbrainz", album=_album(library, title=f"Чайка Kelp {number:02}"))
    first = _found(library, "КУЛИК")
    assert len(first["items"]) == contributions.PAGE_SIZE and first["counts"] == {"add_release": contributions.PAGE_SIZE + 3}
    second = _found(library, "sandPIPER", after=(first["next"]["title"], first["next"]["id"]))
    assert len(second["items"]) == 3 and second["next"] is None and second["counts"] is None
    assert not {row["id"] for row in first["items"]} & {row["id"] for row in second["items"]}
    # Two letters narrow the list already, in either script.
    assert _found(library, "КУ")["counts"] == {"add_release": contributions.PAGE_SIZE + 3}
    assert _found(library, "LP")["counts"] == {"add_release": 40}
    # The index of 0658 answers a Cyrillic search itself, whatever the database's locale: with the table scan priced
    # out the plan reads it, and it hands over the found rows only, not the table's.
    found, found_hex = contributions.search_patterns("кулик")
    with isolatedPostgres._connect(library.url) as connection:
        connection.execute("set enable_seqscan = off")
        plan = connection.execute(
            """explain (analyze, format json) select items.id from library.musicbrainz_contribution_items items
               where library.search_text_hex(items.search_text) like %s and items.search_text like %s""",
            (found_hex, found)).fetchone()["QUERY PLAN"]
    nodes, reads = [plan[0]["Plan"]], []
    while nodes:
        node = nodes.pop()
        nodes += node.get("Plans", [])
        if node.get("Index Name") == "musicbrainz_contribution_items_search_trgm":
            reads.append(node["Actual Rows"])
    assert len(reads) == 1 and contributions.PAGE_SIZE + 3 <= reads[0] < contributions.PAGE_SIZE + 20, plan


def test_the_list_pages_by_title_and_counts_each_kind(library, monkeypatch):
    monkeypatch.setattr(contributions, "PAGE_SIZE", 2)
    titles = ["aaa one", "Aaa Three", "aaa two"]
    for title in titles:
        _flag(library, "missing_from_musicbrainz", album=_album(library, title=title))
    first = library.repository.page(account_id=library.account, view="open", kinds=["add_release"])
    assert [item["title"] for item in first["items"]] == ["aaa one", "Aaa Three"]
    assert first["counts"]["add_release"] >= 3
    second = library.repository.page(account_id=library.account, view="open", kinds=["add_release"], after=(first["next"]["title"], first["next"]["id"]))
    assert (second["items"][0]["title"], second["counts"]) == ("aaa two", None)
    assert library.repository.page(account_id=library.account, view="applied", kinds=["aliases"])["items"] == []


def test_a_rename_follows_and_a_deleted_album_takes_its_rows(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    _sql(library, "update library.local_albums set title = 'Loud Tide' where id = %s", (album.id,))
    _sql(library, "update library.local_artists set name = 'Paper Harbour' where id = %s", (album.artist.id,))
    row = _items(library, album=album)["add_release"]
    assert (row["title"], row["sort_title"], row["artist"]) == ("Loud Tide", "loud tide", "Paper Harbour")
    _sql(library, "delete from library.local_albums where id = %s", (album.id,))
    assert _items(library, album=album) == {}


def test_a_correction_shows_at_once_and_its_undo_brings_the_tag_back(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)

    def shown():
        row = _items(library, album=album)["add_release"]
        fields = {field["key"]: field for field in build_draft("add_release", library.repository.load(account_id=library.account, item_id=row["id"])[1])["fields"]}
        return row["title"], row["artist"], fields["title"]["value"], fields["artist"]["value"], fields["disc-1-titles"]["value"]

    tags = (album.title, album.artist.name, album.title, album.artist.name, ["1. Ebb"])
    assert shown() == tags
    _sql(library, "update library.local_tracks set corrected_title = 'Ebb Tide', corrected_track_number = 3 where id = %s", (album.track,))
    _sql(library, "update library.local_albums set corrected_title = 'Calm Tide', corrected_album_artist = 'Paper Choir'"
         " where id = %s", (album.id,))
    corrected = ("Calm Tide", "Paper Choir", "Calm Tide", "Paper Choir", ["1. Ebb Tide"])
    assert shown() == corrected
    # Neither a renamed artist nor a new check of the album brings the tag back while the correction stands.
    _sql(library, "update library.local_artists set name = name || ' II' where id = %s", (album.artist.id,))
    _flag(library, "musicbrainz_no_matching_edition", album=album)
    assert shown() == corrected
    _sql(library, "update library.local_artists set name = %s where id = %s", (album.artist.name, album.artist.id))
    _sql(library, "update library.local_tracks set corrected_title = null, corrected_track_number = null where id = %s", (album.track,))
    _sql(library, "update library.local_albums set corrected_title = null, corrected_album_artist = null where id = %s", (album.id,))
    assert shown() == tags


def test_a_corrected_number_orders_the_tracks_unless_two_would_share_a_place(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    second = _sql(library, "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                  " track_number, duration_seconds) values (%s, %s, %s, %s, 'Neap', 1, 2, 200) returning id",
                  (library.id, album.id, album.artist.id, f"{album.key}-2"))[0]["id"]
    item = _items(library, album=album)["add_release"]["id"]

    def titles():
        fields = build_draft("add_release", library.repository.load(account_id=library.account, item_id=item)[1])["fields"]
        return next(field["value"] for field in fields if field["key"] == "disc-1-titles")

    _sql(library, "update library.local_tracks set corrected_track_number = 3 where id = %s", (album.track,))
    assert titles() == ["1. Neap", "2. Ebb"]
    # A track moving to another disc: its new disc is not stored, so it keeps its place.
    _sql(library, "update library.local_tracks set corrected_track_number = null where id = %s", (album.track,))
    _sql(library, "update library.local_tracks set corrected_track_number = 1 where id = %s", (second,))
    assert titles() == ["1. Ebb", "2. Neap"]
    # The album a second time, in another folder: one copy's songs.
    for number, title in ((1, "Ebb"), (2, "Neap")):
        _sql(library, "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
             " track_number, duration_seconds) values (%s, %s, %s, %s, %s, 1, %s, 201) returning id",
             (library.id, album.id, album.artist.id, f"{album.key}-copy-{number}", title, number))
    assert titles() == ["1. Ebb", "2. Neap"]


def test_a_discogs_gap_is_never_said_to_be_submitted(library):
    album = _album(library)
    _flag(library, "missing_from_discogs", album=album)
    row = _items(library, album=album)["discogs_missing"]
    assert _save(library, row, "submitted") is None
    assert _save(library, row, "opened") is None and _items(library, album=album)["discogs_missing"]["view"] == "open"


def _discogs_check(library, album, **stored):
    """Delivery 4's edition check of an album, with what it says Discogs lacks."""
    values = {"discogs_lacks": None, "searched": None, "search_outdated": False, "not_on_discogs": None, **stored}
    _sql(library, "insert into library.local_album_discogs_editions (library_id, album_key, state, searched_signature,"
         " scorer_version, observed_at, discogs_lacks, searched, search_outdated, not_on_discogs)"
         " values (%s, %s, 'not_found', 'x', 1, now(), %s, %s, %s, %s) on conflict (library_id, album_key) do update"
         " set discogs_lacks = excluded.discogs_lacks, searched = excluded.searched,"
         " search_outdated = excluded.search_outdated, not_on_discogs = excluded.not_on_discogs",
         (library.id, album.key, values["discogs_lacks"], json.dumps(values["searched"]) if values["searched"] else None,
          values["search_outdated"], values["not_on_discogs"]))


def test_the_album_s_year_is_read_to_be_shown_and_is_no_release_date(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row, context = library.repository.load(account_id=library.account, item_id=_items(library, album=album)["add_release"]["id"])
    assert context["album"]["year"] == 1994
    assert "date" not in {field["key"] for field in build_draft(row["kind"], context)["fields"]}


def test_what_the_discogs_edition_check_lacks_is_listed_with_a_link_and_nothing_prepared(library):
    album, other = _album(library, title="zzz lacking one"), _album(library, title="zzz lacking two")
    _discogs_check(library, album, discogs_lacks="album", searched={"asked": ["zzz lacking one"], "compared": 2})
    _discogs_check(library, other, discogs_lacks="edition", searched={"closest": {"id": 4502, "title": "zzz lacking two"}})
    listed = library.repository.page(account_id=library.account, view="open", kinds=["discogs_missing"])
    assert {album.title, other.title} <= {item["title"] for item in listed["items"]}
    assert listed["counts"]["discogs_missing"] >= 2

    row, context = library.repository.load(account_id=library.account, item_id=_items(library, album=album)["discogs_missing"]["id"])
    assert build_draft(row["kind"], context) == {"mode": "link", "page": "https://www.discogs.com/", "fields": [], "notes": []}
    edition = build_draft("discogs_missing", library.repository.load(
        account_id=library.account, item_id=_items(library, album=other)["discogs_missing"]["id"])[1])
    assert (edition["mode"], edition["page"], edition["fields"]) == ("link", "https://www.discogs.com/release/4502", [])
    for state in ("prepared", "opened", "submitted"):
        assert _save(library, row, state) is None

    # The check is outdated by an edit, the owner put it away, or a release was found after all: nothing is listed.
    _discogs_check(library, album, discogs_lacks="album", search_outdated=True)
    assert "discogs_missing" not in _items(library, album=album)
    _discogs_check(library, album, discogs_lacks="album", not_on_discogs="album")
    assert "discogs_missing" not in _items(library, album=album)
    _discogs_check(library, album, discogs_lacks="edition", not_on_discogs="album")
    assert "discogs_missing" in _items(library, album=album)
    _discogs(library, other, "url_relation")
    assert "discogs_missing" not in _items(library, album=other)


def test_a_submitted_edit_is_asked_about_again_a_limited_number_of_times(library):
    _sql(library, "update library.musicbrainz_contribution_items set lookup_due_at = null")
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    _save(library, _items(library, album=album)["add_release"], "submitted")
    assert library.repository.take_due_lookups(now=NOW + timedelta(minutes=69)) == {
        "artists": [], "discogs_releases": [], "series": []}
    when, asked = NOW, 0
    for _day in range(80):
        when += timedelta(days=1)
        asked += library.repository.take_due_lookups(now=when)["artists"] == [album.artist.id]
    assert asked == contributions._LOOKUPS
    assert _items(library, album=album)["add_release"]["view"] == "submitted"


def test_the_first_fill_runs_in_batches_and_the_page_says_how_far_it_is(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    # As before the fill: the stored answer is there, its row is not.
    _sql(library, "delete from library.musicbrainz_contribution_items where album_id = %s returning id", (album.id,))
    _sql(library, "insert into library.musicbrainz_contribution_fill (library_id, total) values (%s, 3)"
         " on conflict (library_id) do update set step = 'albums', after_id = 0, after_recording = null, done = 0,"
         " completed_at = null returning library_id", (library.id,))
    assert "add_release" not in _items(library, album=album)
    assert library.repository.page(account_id=library.account, view="open")["filling"]["total"] == 3
    # Three steps for this library (albums, artists, recordings); another test's library may be filled first.
    assert sum(library.repository.fill_next() for _ in range(40)) >= 3 and not library.repository.fill_next()
    assert "add_release" in _items(library, album=album)
    assert library.repository.page(account_id=library.account, view="open")["filling"] is None
    # A batch smaller than the library: the place moves on, and an exact multiple takes one empty batch more.
    second = _album(library, artist=album.artist)
    _sql(library, "update library.musicbrainz_contribution_fill set step = 'albums', after_id = 0, done = 0,"
         " completed_at = null where library_id = %s returning library_id", (library.id,))
    albums = sorted(row["id"] for row in _sql(library, "select id from library.local_albums where library_id = %s", (library.id,)))
    assert second.id in albums and len(albums) >= 2
    steps = []
    for _ in range(len(albums) + 1):
        _sql(library, "select library.fill_contributions(1)")
        steps.append(_sql(library, "select step, after_id, done from library.musicbrainz_contribution_fill"
                          " where library_id = %s", (library.id,))[0])
    assert [step["after_id"] for step in steps] == [*albums, 0]
    assert [step["step"] for step in steps] == [*["albums"] * len(albums), "artists"]
    assert steps[-1]["done"] == len(albums)
    rights = _sql(library, """
        select has_table_privilege('album_haven_app', 'library.musicbrainz_contribution_fill', 'update') as writes,
               has_function_privilege('public', 'library.fill_contributions(integer)', 'execute') as everyone""")[0]
    assert rights == {"writes": False, "everyone": False}


def test_the_app_may_record_a_state_but_never_write_the_list_itself(library):
    rights = _sql(library, """
        select has_table_privilege('album_haven_app', 'library.musicbrainz_contribution_items', 'insert') as adds,
               has_table_privilege('album_haven_app', 'library.musicbrainz_contribution_items', 'delete') as removes,
               has_column_privilege('album_haven_app', 'library.musicbrainz_contribution_items', 'title', 'update') as renames,
               has_table_privilege('album_haven_app', 'library.musicbrainz_contribution_work', 'insert') as decides,
               has_table_privilege('public', 'library.musicbrainz_contribution_items', 'select')
                 or has_table_privilege('public', 'library.musicbrainz_contribution_work', 'select')
                 or has_function_privilege('public', 'library.refresh_series_contributions(uuid[])', 'execute') as everyone""")[0]
    assert rights == {"adds": False, "removes": False, "renames": False, "decides": True, "everyone": False}


@pytest.mark.parametrize("barcode, valid", [("5012345678900", True), ("012345678905", True), ("5012345678901", False), ("", False), (None, False)])
def test_the_database_and_the_form_agree_on_a_barcode(library, barcode, valid):
    assert _sql(library, "select library.is_valid_barcode(%s) as valid", (barcode,))[0]["valid"] is valid is is_barcode(barcode)


def test_what_one_user_did_is_neither_seen_nor_changed_by_another(library):
    album, viewer = _album(library), _viewer(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row, key = _items(library, album=album)["add_release"], str(uuid.uuid4())
    _save(library, row, "opened", ["title", "barcode"], return_key=key)

    def seen(account):
        found, = library.repository.about(account_id=account, by="album_key", value=album.key)
        return found["state"], found["chosen_fields"], found["view"]

    assert (seen(library.account), seen(viewer)) == (("opened", ["title", "barcode"], "open"), ("new", None, "open"))
    assert library.repository.load(account_id=viewer, item_id=row["id"])[0]["chosen_fields"] is None
    # The owner's way back from MusicBrainz is not another's.
    assert library.repository.save_returned(item_id=row["id"], return_key=key, release_mbid=str(uuid.uuid4()),
                                            account_id=viewer, may_look_up=False, observed_at=NOW) is None

    def listed(account, view):
        page = library.repository.page(account_id=account, view=view, kinds=["add_release"])
        return row["id"] in [item["id"] for item in page["items"]], page["counts"].get("add_release", 0)

    before = listed(library.account, "open")[1], listed(viewer, "open")[1]
    _save(library, row, "submitted", account=viewer, may_look_up=False)
    assert seen(viewer)[2] == "submitted" and seen(library.account) == ("opened", ["title", "barcode"], "open")
    assert listed(viewer, "submitted") == (True, 1) and listed(library.account, "submitted")[0] is False
    assert (listed(library.account, "open")[1], listed(viewer, "open")[1]) == (before[0], before[1] - 1)
    _save(library, row, "new", account=viewer, may_look_up=False)
    assert (seen(library.account)[0], seen(viewer)[0]) == ("opened", "new")
    # Applied is the history of the one who sent it.
    _release(library, album)
    _unflag(library, album=album)
    assert listed(library.account, "applied")[0] and listed(viewer, "applied") == (False, 0)


def test_a_user_who_may_not_start_lookups_starts_none(library):
    album, viewer = _album(library), _viewer(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row = _items(library, album=album)["add_release"]

    def asked():
        item = _items(library, album=album)["add_release"]
        requests = _sql(library, "select 1 from ops.musicbrainz_lookup_requests where album_key = %s", (album.key,))
        return item["lookup_wanted"], item["lookup_due_at"], len(requests)

    key = str(uuid.uuid4())
    _save(library, row, "opened", account=viewer, may_look_up=False, return_key=key)
    kept = library.repository.save_returned(item_id=row["id"], return_key=key, release_mbid=str(uuid.uuid4()),
                                            account_id=viewer, may_look_up=False, observed_at=NOW)
    assert kept["view"] == "submitted" and asked() == (False, None, 0)
    assert _save(library, row, "submitted", account=viewer, may_look_up=False)["view"] == "submitted"
    assert asked() == (False, None, 0)
    # The owner's word starts them, and they end with the last word taken back.
    _save(library, row, "submitted")
    assert asked() == (True, NOW + contributions._FIRST_ASK, 0)
    _save(library, row, "new")
    assert asked()[:2] == (True, NOW + contributions._FIRST_ASK), "the viewer's word still stands"
    _save(library, row, "new", account=viewer, may_look_up=False)
    assert asked()[:2] == (False, None)


def _missing(library, series, *numbers, name="The Harbour List"):
    groups = {number: str(uuid.uuid4()) for number in numbers}
    for number, group in groups.items():
        _sql(library, "insert into library.musicbrainz_series_missing_albums (library_id, series_mbid, series_name,"
             " release_group_mbid, title, artist, list_number, sources) values (%s, %s, %s, %s, %s, 'Lantern Choir', %s, %s)",
             (library.id, series, name, group, f"Tide {number}", number,
              json.dumps([{"name": "book.example", "url": "https://book.example/list"}])))
    return groups


def _series_items(library, series):
    return _seen(library, "items.series_mbid = %(series)s", series=series)


def test_a_series_is_listed_once_and_filled_round_by_round(library):
    series = str(uuid.uuid4())
    groups = _missing(library, series, "10", "9", "101")
    row, = _series_items(library, series)
    assert (row["kind"], row["title"], str(row["target_mbid"]), row["view"]) == ("series_albums", "The Harbour List", series, "open")
    _item, context = library.repository.load(account_id=library.account, item_id=row["id"])
    draft = build_draft("series_albums", context)
    assert [field["label"] for field in draft["fields"]] == ["Tide 9", "Tide 10", "Tide 101"]
    assert draft["form"]["url"] == f"https://musicbrainz.org/series/{series}/edit"

    # A viewer's word is enough: reading whether an album is in a series changes no match.
    viewer = _viewer(library)
    _save(library, row, "submitted", [f"album:{groups[number]}" for number in ("9", "10")], account=viewer, may_look_up=False)
    due = library.repository.take_due_lookups(now=NOW + timedelta(days=1))
    asked, = [found for found in due["series"] if found["mbid"] == series]
    assert asked == {"library_id": library.id, "mbid": series, "release_groups": sorted((groups["9"], groups["10"]))}

    def listed(*numbers):
        library.repository.store_series_albums(library_id=library.id, series_mbid=series,
                                               release_group_mbids=[groups[number] for number in numbers])
        return _seen(library, "items.series_mbid = %(series)s", account=viewer, series=series)[0]

    assert listed("9")["view"] == "submitted"
    rest = listed("10")
    assert (rest["view"], rest["chosen_fields"], rest["lookup_wanted"], rest["lookup_due_at"]) == ("open", None, False, None)
    _save(library, row, "submitted", [f"album:{groups['101']}"], account=viewer, may_look_up=False)
    assert listed("101")["view"] == "applied"


def test_an_album_musicbrainz_lists_is_never_offered_for_its_series(library):
    album, series = _album(library), str(uuid.uuid4())
    group = _release(library, album).group
    row = ("insert into library.musicbrainz_series_missing_albums (library_id, series_mbid, series_name, release_group_mbid,"
           " title, sources) values (%s, %s, 'The Harbour List', %s, 'Tide', '[{\"name\": \"a\", \"url\": \"https://a.example\"}]')"
           " on conflict (library_id, series_mbid, release_group_mbid) do update set stated_at = now(), musicbrainz_has_at = null")
    _sql(library, row, (library.id, series, group))
    assert len(_series_items(library, series)) == 1
    _sql(library, "insert into integration.musicbrainz_series (mbid, name, refreshed_at) values (%s, 'The Harbour List', now())", (series,))
    _sql(library, "insert into integration.musicbrainz_release_group_series (release_group_mbid, series_mbid) values (%s, %s)",
         (group, series))
    assert _series_items(library, series) == []
    # The list is read again: MusicBrainz still has the album.
    _sql(library, row, (library.id, series, group))
    assert _series_items(library, series) == []


def test_what_was_recorded_before_goes_to_the_account_it_was_recorded_for(library):
    """0655 on a database that still has 0650's shared state."""
    album, other = _album(library), _album(library)
    for each in (album, other):
        _flag(library, "missing_from_musicbrainz", album=each)
    mine, nobodys = _items(library, album=album)["add_release"], _items(library, album=other)["add_release"]
    _sql(library, "alter table library.musicbrainz_contribution_items add column state text not null default 'new',"
         " add column chosen_fields text[], add column state_by bigint, add column state_at timestamptz,"
         " add column return_key uuid, add column returned_mbid uuid")
    for item, account in ((mine, library.account), (nobodys, None)):
        _sql(library, "update library.musicbrainz_contribution_items set state = 'submitted', state_at = %s, state_by = %s,"
             " chosen_fields = '{title}', lookup_wanted = true, lookup_due_at = %s where id = %s", (NOW, account, NOW, item["id"]))
    migration = Path(__file__).parents[2] / "migrations/postgres/0655_give_each_user_their_own_contributions.sql"
    _sql(library, "update library.musicbrainz_contribution_items set lookup_wanted = false, lookup_due_at = null where id = %s", (nobodys["id"],))
    _sql(library, migration.read_text(encoding="utf-8").replace("%", "%%"))
    moved = _items(library, album=album)["add_release"]
    assert (moved["view"], moved["state_by"], moved["state_at"], moved["chosen_fields"], moved["lookup_wanted"], moved["lookup_due_at"]) == (
        "submitted", library.account, NOW, ["title"], True, NOW)
    assert _items(library, album=other)["add_release"]["view"] == "open"
    _unflag(library, album=album)
    assert _items(library, album=album)["add_release"]["view"] == "hidden", "the functions still work after a second run"


# Their statements write one row or a few: a release or an artist looked up, the artists of one split name.
_GIVEN_A_FEW_ROWS = {"refresh_contributions_by_release", "refresh_contributions_by_artist_names"}


def _matching_statements(source):
    """The statements of a trigger function that match the old rows with the new ones, without their INTO."""
    chunks = re.sub(r"--.*", "", source).split(";")
    both = [chunk for chunk in chunks if re.search(r"\bnew_rows\b", chunk) and re.search(r"\bold_rows\b", chunk)]
    return [re.sub(r"\binto\s+\w+(\s*,\s*\w+)*", "", re.search(r"(?m)^\s*(?:select|with)\b.*", chunk, re.S)[0])
            for chunk in both]


def _nodes(node):
    yield node
    for child in node.get("Plans", ()):
        yield from _nodes(child)


def _matches_by_full_join(plan):
    # A plan does not name the changed rows it reads, only the join's condition does.
    return any({"old_rows", "new_rows"} <= set(re.findall(r"\b(?:old|new)_rows\b", node.get("Hash Cond", "")
                                                          + node.get("Merge Cond", "")))
               for node in _nodes(plan) if node.get("Join Type") == "Full")


def test_the_plan_kept_from_an_update_of_one_row_suits_many(library):
    """A session keeps the plan a trigger's statement got in its first call. Each is planned here inside a trigger of
    its own table, for one updated row: anything but a full join may compare each old row with each new one."""
    album = _album(library)
    _discogs(library, album, "tracks")
    _choose(library, album, "live")
    _identify(library, album, _recording(library, str(uuid.uuid4())))
    with isolatedPostgres._connect(library.url) as connection:
        watched = connection.execute("""
            select functions.proname as name, functions.prosrc as source, triggers.tgrelid::regclass::text as target,
                   (select attname from pg_attribute where attrelid = triggers.tgrelid and attnum > 0
                     and not attisdropped and attidentity = '' and attgenerated = '' order by attnum limit 1) as writable
            from pg_trigger triggers join pg_proc functions on functions.oid = triggers.tgfoid
            where functions.proname like 'refresh_contributions_by_%'
              and triggers.tgoldtable is not null and triggers.tgnewtable is not null
            order by 1, 3""").fetchall()
        connection.execute("create temp table plans (name text, target text, plan json)")
        connection.execute("""
            create function pg_temp.keep_plans() returns trigger language plpgsql as $$
            declare plan json;
            begin
              for place in 1 .. tg_nargs - 1 loop
                begin
                  execute 'explain (format json) ' || tg_argv[place] into plan;
                  insert into pg_temp.plans values (tg_argv[0], tg_relid::regclass::text, plan);
                exception when undefined_column then
                  null;  -- The statement is for another table of the same function.
                end;
              end loop;
              return null;
            end $$""")
        expected, updates = set(), []
        for number, row in enumerate(watched):
            statements = _matching_statements(row["source"])
            if not statements or row["name"] in _GIVEN_A_FEW_ROWS:
                continue
            expected.add(row["name"])
            target, column = sql.Identifier(*row["target"].split(".")), sql.Identifier(row["writable"])
            connection.execute(sql.SQL(
                "create trigger {} after update on {} referencing old table as old_rows new table as new_rows"
                " for each statement execute function pg_temp.keep_plans({})").format(
                    sql.Identifier(f"keep_plans_{number}"), target,
                    sql.SQL(", ").join(map(sql.Literal, (row["name"], *statements)))))
            updates.append(sql.SQL("update {0} set {1} = {1} where ctid = (select ctid from {0} limit 1)").format(
                target, column))
        for update in updates:
            connection.execute(update)
        plans = connection.execute("select name, target, plan from pg_temp.plans").fetchall()
        connection.rollback()
    assert expected >= {"refresh_contributions_by_album_type", "refresh_contributions_by_release_group",
                        "refresh_contributions_by_discogs_release", "refresh_contributions_by_recording",
                        "refresh_contributions_by_recording_text", "refresh_contributions_by_song_title"}
    assert {row["name"] for row in plans} == expected
    assert [(row["name"], row["target"]) for row in plans if not _matches_by_full_join(row["plan"][0]["Plan"])] == []
    # Whether a save of songs changed a title is told by its own rows: no table is read to find out that none did.
    assert [node["Relation Name"] for row in plans if row["name"] == "refresh_contributions_by_song_title"
            for node in _nodes(row["plan"][0]["Plan"]) if "Relation Name" in node] == []


def test_a_large_change_after_a_change_of_one_row_lists_every_album(library):
    """In one session: the type of one release group goes, then those of all the others."""
    many = 300
    with isolatedPostgres._connect(library.url) as connection:
        connection.execute("insert into library.local_albums (library_id, artist_id, album_key, title)"
                           " select %s, %s, 'wide-' || n, 'Wide ' || n from generate_series(1, %s) n",
                           (library.id, _artist(library).id, many))
        connection.execute("insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)"
                           " select md5('wide-' || n)::uuid, 'Wide ' || n, 'Album', now() from generate_series(1, %s) n",
                           (many,))
        connection.execute("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                           " release_group_mbid, signals, matcher_version, observed_at) select %s, 'wide-' || n,"
                           " 'release_group', md5('wide-' || n)::uuid, '{}', 1, now() from generate_series(1, %s) n",
                           (library.id, many))
        listed = ("select count(*) as count from library.musicbrainz_contribution_items items join library.local_albums"
                  " albums on albums.id = items.album_id where albums.album_key like 'wide-%' and items.is_open"
                  " and items.kind = 'release_type'")
        change = "update integration.musicbrainz_release_groups set primary_type = null where title like 'Wide %'"
        assert connection.execute(listed).fetchone()["count"] == 0
        connection.execute(f"{change} and mbid = md5('wide-1')::uuid")
        assert connection.execute(listed).fetchone()["count"] == 1
        connection.execute(change)
        assert connection.execute(listed).fetchone()["count"] == many
        connection.rollback()
