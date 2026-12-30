"""What the library could contribute, on real isolated PostgreSQL (migration 0650): the lookups' answers keep the list
current by key, what the user did survives a re-check, and the page, evidence and state reads use it."""
from __future__ import annotations

import itertools
import json
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from music_app.services import musicbrainz_contributions_postgres as contributions
from music_app.services.musicbrainz_contributions import build_draft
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
    rows = _sql(library, "select * from library.musicbrainz_contribution_items where album_id = %s or local_artist_id = %s",
                (album.id if album else None, artist.id if artist else None))
    return {row["kind"]: row for row in rows}


def _save(library, item, state, fields=None, at=NOW):
    return library.repository.save_state(item_id=item["id"], state=state, fields=fields, account_id=library.account, observed_at=at)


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


def test_a_heading_among_the_tracks_is_listed_without_a_release(library):
    album = _album(library)
    _flag(library, "musicbrainz_tracklist_malformed", album=album)
    assert {kind: row["target_mbid"] for kind, row in _items(library, album=album).items()} == {"tracklist": None}


def test_submitted_is_the_users_word_queues_a_lookup_and_applies_once_musicbrainz_has_it(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row = _items(library, album=album)["add_release"]
    assert _save(library, row, "opened", ["title", "barcode"])["view"] == "open"
    assert _save(library, row, "submitted")["view"] == "submitted"
    saved = _items(library, album=album)["add_release"]
    assert (saved["chosen_fields"], saved["state_by"], saved["lookup_due_at"]) == (
        ["title", "barcode"], library.account, NOW + timedelta(days=1))
    assert _sql(library, "select target_kind, mode, state from ops.musicbrainz_lookup_requests where album_key = %s", (album.key,)) == [
        {"target_kind": "album", "mode": "queue", "state": "queued"}]
    _release(library, album)
    _unflag(library, album=album)
    done = _items(library, album=album)["add_release"]
    assert (done["view"], done["is_open"], done["lookup_due_at"]) == ("applied", False, None)


def test_the_release_musicbrainz_made_is_kept_by_its_key_once_and_the_album_looked_up_at_once(library):
    album, other = _album(library), _album(library)
    for each in (album, other):
        _flag(library, "missing_from_musicbrainz", album=each)
    row, foreign = _items(library, album=album)["add_release"], _items(library, album=other)["add_release"]
    key, made = str(uuid.uuid4()), str(uuid.uuid4())

    def returned(item, with_key, mbid=made):
        return library.repository.save_returned(item_id=item["id"], return_key=with_key, release_mbid=mbid,
                                                account_id=library.account, observed_at=NOW)

    assert returned(row, key) is None, "no form was opened with this key"
    library.repository.save_state(item_id=row["id"], state="opened", fields=["title"], account_id=library.account,
                                  observed_at=NOW, return_key=key)
    assert returned(foreign, key) is None and returned(row, str(uuid.uuid4())) is None
    saved = returned(row, key)
    assert (saved["view"], saved["state"], saved["returned_mbid"]) == ("submitted", "submitted", made)
    stored = _items(library, album=album)["add_release"]
    assert (stored["return_key"], str(stored["returned_mbid"]), stored["state_by"], stored["lookup_due_at"], stored["chosen_fields"]) == (
        None, made, library.account, NOW + timedelta(minutes=70), ["title"])
    assert _sql(library, "select target_kind, mode, state from ops.musicbrainz_lookup_requests where album_key = %s", (album.key,)) == [
        {"target_kind": "album", "mode": "search", "state": "running"}]
    assert returned(row, key, str(uuid.uuid4())) is None, "a key is used once"
    # The user's word after it changes nothing that came back; taking the item back forgets it.
    assert _save(library, row, "submitted")["returned_mbid"] == made
    assert _save(library, row, "new")["returned_mbid"] is None
    assert _items(library, album=album)["add_release"]["return_key"] is None
    # "I submitted it" said before MusicBrainz's own button was pressed keeps the way back open.
    library.repository.save_state(item_id=row["id"], state="opened", fields=None, account_id=library.account,
                                  observed_at=NOW, return_key=key)
    assert _save(library, row, "submitted")["returned_mbid"] is None
    assert returned(row, key)["returned_mbid"] == made
    assert _sql(library, "select has_column_privilege('album_haven_app', 'library.musicbrainz_contribution_items',"
                " 'returned_mbid', 'update') as keeps")[0] == {"keeps": True}


def test_a_gap_that_closed_without_musicbrainz_is_not_called_applied(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    _save(library, _items(library, album=album)["add_release"], "submitted")
    _unflag(library, album=album)
    assert _items(library, album=album)["add_release"]["view"] == "hidden"


def test_a_dismissal_outlives_a_re_check_and_can_be_taken_back(library):
    album = _album(library)
    _flag(library, "missing_from_musicbrainz", album=album)
    row = _items(library, album=album)["add_release"]
    _save(library, row, "dismissed")
    _unflag(library, album=album)
    _sql(library, "update library.musicbrainz_contribution_items set closed_at = now() - interval '9 days' where id = %s", (row["id"],))
    _flag(library, "missing_from_musicbrainz", album=album)
    assert _items(library, album=album)["add_release"]["view"] == "dismissed"
    assert _save(library, row, "new")["view"] == "open"
    assert _items(library, album=album)["add_release"]["state_at"] is None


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
    row, context = library.repository.load(item_id=item["id"])
    draft = build_draft(row["kind"], context)
    assert {field["key"]: (field["value"], field["on"]) for field in draft["fields"]} == {
        "barcode": ("5012345678900", True), "date": ("1994", True), "country": ("United Kingdom", True)}
    _sql(library, "update integration.musicbrainz_releases set barcode = '5012345678900', release_date = '1994', country = 'GB'"
         " where mbid = %s", (discogs.release.mbid,))
    assert "release_details" not in _items(library, album=album)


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
    row, context = library.repository.load(item_id=_items(library, album=album)["add_release"]["id"])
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
    row, context = library.repository.load(item_id=_items(library, album=album)["track_lengths"]["id"])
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
    row, context = library.repository.load(item_id=item["id"])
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
        row, context = library.repository.load(item_id=item["id"])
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
    about = {row["kind"]: row for row in library.repository.about(by="track_id", value=album.track)}
    assert set(about) == {"recording_work", "duplicate_recordings"}
    assert {row["kind"] for row in library.repository.about(by="album_key", value=album.key)} == set(about)
    row, context = library.repository.load(item_id=about["recording_work"]["id"])
    assert build_draft(row["kind"], context)["page"] == f"https://musicbrainz.org/recording/{own}/edit"
    # Submitted: the release is read again, for its recordings and their works.
    _sql(library, "insert into integration.musicbrainz_release_recording_reads (release_mbid, checked_at) values (%s, now())", (release,))
    _save(library, about["recording_work"], "submitted")
    assert _sql(library, "select 1 from integration.musicbrainz_release_recording_reads where release_mbid = %s", (release,)) == []
    assert _sql(library, "select album_id from library.track_identity_marks where album_id = %s", (album.id,))
    # The inference goes as soon as MusicBrainz links a work.
    _sql(library, "insert into integration.musicbrainz_recording_works (recording_mbid, work_mbid) values (%s, %s)", (own, work))
    _sql(library, "delete from library.inferred_recording_works where recording_mbid = %s", (own,))
    kept = _sql(library, "select view from library.musicbrainz_contribution_items where recording_mbid = %s and kind = 'recording_work'", (own,))
    assert kept == [{"view": "applied"}]
    # Two tracks of one release are two recordings.
    for number, mbid in enumerate((own, twin), 1):
        _sql(library, "insert into integration.musicbrainz_release_recordings (release_mbid, medium_position, track_position,"
             " recording_mbid, title) values (%s, 1, %s, %s, 'Ebb')", (release, number, mbid))
    assert "duplicate_recordings" not in {row["kind"] for row in library.repository.about(by="track_id", value=album.track)}


def test_two_local_recordings_spelled_differently_are_one_pair_and_merged_once_no_release_holds_one(library):
    artist = str(uuid.uuid4())
    own, twin = _recording(library, artist, "Ebb and Flow"), _recording(library, artist, "Ebb And Flow")
    albums = [_album(library), _album(library)]
    _identify(library, albums[0], own)
    _identify(library, albums[1], twin)
    pair, = library.repository.about(by="album_key", value=albums[0].key)
    assert (pair["kind"], {pair["recording_mbid"], pair["other_mbid"]}) == ("duplicate_recordings", {own, twin})
    _save(library, pair, "submitted")
    # MusicBrainz merged them: the second album's track is the first recording, and no release holds the other.
    _sql(library, "update library.local_track_identities set recording_mbid = %s where track_id = %s", (own, albums[1].track))
    _sql(library, "delete from integration.musicbrainz_release_recordings where recording_mbid = %s", (twin,))
    assert _sql(library, "select view from library.musicbrainz_contribution_items where id = %s", (pair["id"],)) == [{"view": "applied"}]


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


def test_the_list_pages_by_title_and_counts_each_kind(library, monkeypatch):
    monkeypatch.setattr(contributions, "PAGE_SIZE", 2)
    titles = ["aaa one", "Aaa Three", "aaa two"]
    for title in titles:
        _flag(library, "missing_from_musicbrainz", album=_album(library, title=title))
    first = library.repository.page(view="open", kind="add_release")
    assert [item["title"] for item in first["items"]] == ["aaa one", "Aaa Three"]
    assert first["counts"]["add_release"] >= 3
    second = library.repository.page(view="open", kind="add_release", after=(first["next"]["title"], first["next"]["id"]))
    assert (second["items"][0]["title"], second["counts"]) == ("aaa two", None)
    assert library.repository.page(view="applied", kind="aliases")["items"] == []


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
        fields = {field["key"]: field for field in build_draft("add_release", library.repository.load(item_id=row["id"])[1])["fields"]}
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
        fields = build_draft("add_release", library.repository.load(item_id=item)[1])["fields"]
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


def test_a_discogs_gap_is_only_ever_dismissed(library):
    album = _album(library)
    _flag(library, "missing_from_discogs", album=album)
    row = _items(library, album=album)["discogs_missing"]
    assert _save(library, row, "submitted") is None
    assert _save(library, row, "dismissed")["view"] == "dismissed"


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


def test_what_the_discogs_edition_check_lacks_is_listed_with_a_link_and_nothing_prepared(library):
    album, other = _album(library, title="zzz lacking one"), _album(library, title="zzz lacking two")
    _discogs_check(library, album, discogs_lacks="album", searched={"asked": ["zzz lacking one"], "compared": 2})
    _discogs_check(library, other, discogs_lacks="edition", searched={"closest": {"id": 4502, "title": "zzz lacking two"}})
    listed = library.repository.page(view="open", kind="discogs_missing")
    assert {album.title, other.title} <= {item["title"] for item in listed["items"]}
    assert listed["counts"]["discogs_missing"] >= 2

    row, context = library.repository.load(item_id=_items(library, album=album)["discogs_missing"]["id"])
    assert build_draft(row["kind"], context) == {"mode": "link", "page": "https://www.discogs.com/", "fields": [], "notes": []}
    edition = build_draft("discogs_missing", library.repository.load(
        item_id=_items(library, album=other)["discogs_missing"]["id"])[1])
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
    assert library.repository.take_due_lookups(now=NOW + timedelta(hours=23)) == {"artists": [], "discogs_releases": []}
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
    assert library.repository.page(view="open")["filling"]["total"] == 3
    # Three steps for this library (albums, artists, recordings); another test's library may be filled first.
    assert sum(library.repository.fill_next() for _ in range(40)) >= 3 and not library.repository.fill_next()
    assert "add_release" in _items(library, album=album)
    assert library.repository.page(view="open")["filling"] is None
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
               has_column_privilege('album_haven_app', 'library.musicbrainz_contribution_items', 'state', 'update') as decides,
               has_table_privilege('public', 'library.musicbrainz_contribution_items', 'select') as everyone""")[0]
    assert rights == {"adds": False, "removes": False, "renames": False, "decides": True, "everyone": False}


@pytest.mark.parametrize("barcode, valid", [("5012345678900", True), ("012345678905", True), ("5012345678901", False), ("", False), (None, False)])
def test_the_database_and_the_form_agree_on_a_barcode(library, barcode, valid):
    assert _sql(library, "select library.is_valid_barcode(%s) as valid", (barcode,))[0]["valid"] is valid is is_barcode(barcode)
