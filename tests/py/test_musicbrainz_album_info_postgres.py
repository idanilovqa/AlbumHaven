"""MusicBrainz Info on real isolated PostgreSQL: read, save, repeat, stale and clear for one album."""
from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

import pytest

from music_app.services.musicbrainz_album_info import verify_reference
from music_app.services.musicbrainz_album_info_postgres import MusicBrainzAlbumInfoPostgresRepository
from music_app.services.musicbrainz_problem_labels import _EDITION_GAPS_SQL
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_album_info import BAND, GROUP, GUEST, LOCAL, PREVIOUS, RELEASE, TITLES, Client, _group, _release
from tests.py.test_musicbrainz_artist_migration_postgres import _dedicated_database_urls_or_skip
from tests.py.test_musicbrainz_problem_lifecycle_postgres import NOW, _seed_present_artist

ELSEWHERE = "88888888-8888-4888-8888-888888888888"
ARTIST = {"mbid": BAND, "canonical_name": "Harbourline", "artist_type": "Group", "disambiguation": "Swedish trio"}


@pytest.fixture
def album(monkeypatch):
    setup_url, runtime_url = _dedicated_database_urls_or_skip(monkeypatch)
    library_id, artist_id = _seed_present_artist(setup_url, runtime_url, "info")
    with isolatedPostgres._connect(setup_url) as connection:
        album_id = connection.execute(
            "select id from library.local_albums where album_key = 'info-album'").fetchone()["id"]
        connection.execute("update library.local_albums set title = 'Harbour Lights' where id = %s", (album_id,))
        connection.execute("delete from library.local_tracks where album_id = %s", (album_id,))
        for track in LOCAL:
            connection.execute(
                "insert into library.local_tracks (library_id, album_id, artist_id, track_key, title, disc_number,"
                " track_number, duration_seconds, metadata) values (%s, %s, %s, %s, %s, %s, %s, %s, '{}'::jsonb)",
                (library_id, album_id, artist_id, f"info-{track['track_number']}", track["title"],
                 track["disc_number"], track["track_number"], track["duration_seconds"]))
        account = connection.execute(
            "select account_id from app.bootstrap_owners where owner_key = 'local-bootstrap-owner'").fetchone()["account_id"]
    repository = MusicBrainzAlbumInfoPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": runtime_url}, connect=lambda _url: isolatedPostgres._connect(runtime_url))

    def rows(sql):
        with isolatedPostgres._connect(setup_url) as connection:
            return connection.execute(sql).fetchall()

    def save(verified, *, revision=None, at=NOW, actor=None):
        info = repository.read(album_key="info-album", actor_account_id=account)
        return repository.save(album_key="info-album", actor_account_id=actor or account,
                               revision=revision or info["revision"], verified=verified, artist=ARTIST,
                               observed_at=at, request_ref="test")

    return {"repository": repository, "account": account, "rows": rows, "save": save, "library_id": library_id,
            "artist_id": artist_id, "album_id": album_id, "setup_url": setup_url, "runtime_url": runtime_url}


def _verified(client=None, reference=RELEASE):
    context = {"title": "Harbour Lights", "year": None, "tracks": LOCAL}
    return verify_reference(reference, client=client or Client(groups={GROUP: _group()}, releases={RELEASE: _release()}),
                            album=context)


def test_opening_reads_the_album_and_writes_nothing(album):
    info = album["repository"].read(album_key="info-album", actor_account_id=album["account"])

    assert info["album"]["title"] == "Harbour Lights"
    assert (info["identity"], info["release"], info["suggestions"]) == (None, None, [])
    assert album["repository"].read(album_key="info-album", actor_account_id=987654) is None
    assert album["rows"]("select 1 from app.security_audit_events where reason_code like 'musicbrainz_album_info%'") == []


def test_the_album_names_its_artist_from_its_own_identity_then_its_artists_match_then_its_release(album):
    # An album belongs to an artist the application knows from any of three places; the window names the first.
    read = lambda: album["repository"].read(album_key="info-album", actor_account_id=album["account"])["identity"]
    # A pasted release of another artist changes ownership from that same artist, wherever it is known from.
    leaves = lambda: album["repository"].verify_context(
        album_key="info-album", actor_account_id=album["account"])["current"]
    where = f"library_id = {album['library_id']}"
    album["rows"]("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at) values"
                  f" ('{BAND}', 'Harbourline', now()), ('{GUEST}', 'Tidewater Signal', now()),"
                  f" ('{PREVIOUS}', 'Harbourline (UK)', now()) on conflict (mbid) do nothing returning mbid")
    album["rows"]("insert into integration.musicbrainz_release_groups (mbid, title, primary_type, first_release_date,"
                  f" refreshed_at) values ('{GROUP}', 'Harbour Lights', 'Album', '1998', now())"
                  " on conflict (mbid) do nothing returning mbid")
    assert read() is None

    # A release crediting two artists, for an album the application knows no artist of: both are named.
    album["rows"]("insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date,"
                  f" artist_credit, refreshed_at) values ('{RELEASE}', '{GROUP}', 'Harbour Lights', '1998',"
                  f" '[{{\"name\": \"Tidewater\", \"artist_mbid\": \"{GUEST}\", \"artist_name\": \"Tidewater Signal\","
                  f" \"join_phrase\": \" & \"}}, {{\"name\": \"Harbourline\", \"artist_mbid\": \"{BAND}\","
                  f" \"artist_name\": \"Harbourline\", \"join_phrase\": \"\"}}]'::jsonb, now())"
                  " on conflict (mbid) do nothing returning mbid")
    album["rows"]("insert into library.local_album_musicbrainz_releases (library_id, album_key, state,"
                  " release_group_mbid, release_mbid, signals, decision_source, matcher_version, observed_at)"
                  f" values ({album['library_id']}, 'info-album', 'release', '{GROUP}', '{RELEASE}',"
                  " '{track_list}', 'automatic', 18, now()) returning album_key")
    whole = album["repository"].read(album_key="info-album", actor_account_id=album["account"])
    assert whole["identity"] is None
    assert [(part["artist_mbid"], part["artist_name"], part["join_phrase"]) for part in whole["credits"]] == [
        (GUEST, "Tidewater Signal", " & "), (BAND, "Harbourline", "")]
    album["rows"](f"delete from library.local_album_musicbrainz_releases where {where} returning album_key")

    # Only the album's release names an artist.
    album["rows"]("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, artist_mbid,"
                  " release_group_mbid, signals, decision_source, matcher_version, observed_at)"
                  f" values ({album['library_id']}, 'info-album', 'release_group', '{GUEST}', '{GROUP}',"
                  " '{track_list}', 'automatic', 18, now()) returning album_key")
    assert (read()["artist_mbid"], read()["name"], read()["decision_source"]) == (GUEST, "Tidewater Signal", None)

    # The album's artist is matched, and the album has no identity of its own.
    album["rows"]("insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid,"
                  f" state, decision_source, evidence_summary) values ({album['library_id']}, {album['artist_id']},"
                  f" '{BAND}', 'matched', 'automatic', 'test') returning local_artist_id")
    assert (read()["artist_mbid"], read()["name"]) == (BAND, "Harbourline")
    assert leaves() == {"artist_mbid": BAND, "name": "Harbourline"}

    album["rows"]("insert into library.local_album_artist_identities (library_id, album_key, artist_mbid,"
                  f" decision_source, evidence, tag_differs, matcher_version) values ({album['library_id']},"
                  f" 'info-album', '{PREVIOUS}', 'manual', '{{}}'::jsonb, false, 18) returning album_key")
    assert (read()["artist_mbid"], read()["name"], read()["decision_source"]) == (PREVIOUS, "Harbourline (UK)", "manual")
    assert leaves() == {"artist_mbid": PREVIOUS, "name": "Harbourline (UK)"}

    # An artist whose name stands for several is no match of the album's.
    album["rows"](f"delete from library.local_album_artist_identities where {where} returning album_key")
    album["rows"](f"update library.local_artist_musicbrainz_matches set state = 'per_album', artist_mbid = null"
                  f" where {where} and local_artist_id = {album['artist_id']} returning state")
    assert read()["artist_mbid"] == GUEST
    assert leaves() == {"artist_mbid": GUEST, "name": "Tidewater Signal"}


def test_the_discogs_release_a_per_album_lookup_found_is_shown_and_the_artist_fallbacks_comes_first(album):
    read = lambda: album["repository"].read(album_key="info-album", actor_account_id=album["account"])
    before = read()
    assert before["discogs_release"] is None

    album["rows"]("insert into integration.discogs_releases (id, title, release_year, refreshed_at)"
                  " values (7301, 'Harbour Lights', '2004', now()), (7302, 'Harbour Lights (Reissue)', '2011', now())"
                  " returning id")
    album["rows"]("insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,"
                  " searched_signature, observed_at) select library_id, album_key, 'found', 7301, 'signature', now()"
                  " from library.local_albums where album_key = 'info-album' returning album_key")
    looked_up = read()
    assert looked_up["discogs_release"] == {"id": 7301, "title": "Harbour Lights", "year": "2004"}
    assert looked_up["revision"] != before["revision"]

    album["rows"]("insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id,"
                  " observed_at) select library_id, album_key, 7302, now() from library.local_albums"
                  " where album_key = 'info-album' returning album_key")
    assert read()["discogs_release"]["id"] == 7302


def test_saving_a_release_decides_that_album_manually_with_who_and_when(album):
    assert album["save"](_verified()) == "saved"

    (release,) = album["rows"](
        "select state, release_group_mbid::text, release_mbid::text, decision_source, decided_by_account_id,"
        " match_quality from library.local_album_musicbrainz_releases")
    assert (release["state"], release["release_group_mbid"], release["release_mbid"]) == ("release", GROUP, RELEASE)
    assert (release["decision_source"], release["decided_by_account_id"]) == ("manual", album["account"])
    assert release["match_quality"] == "order_exact"
    (identity,) = album["rows"]("select artist_mbid::text, decision_source, decided_at"
                                " from library.local_album_artist_identities")
    assert (identity["artist_mbid"], identity["decision_source"], identity["decided_at"]) == (BAND, "manual", NOW)
    (credit,) = album["rows"]("select artist_credit from integration.musicbrainz_release_groups")
    assert credit["artist_credit"][0]["artist_mbid"] == BAND
    info = album["repository"].read(album_key="info-album", actor_account_id=album["account"])
    assert info["identity"]["name"] == "Harbourline" and info["release"]["decision_source"] == "manual"


def _lacking(album, *, forget_pairing=False):
    """What Problematic Files reads as lacking of the album's edition; ``forget_pairing`` first empties its stored
    pairing, as a save that stored none left it."""
    with isolatedPostgres._connect(album["setup_url"]) as connection:
        if forget_pairing:
            connection.execute("update library.local_album_musicbrainz_releases set track_pairing = '[]'::jsonb")
        return connection.execute(
            f"select gaps.missing_tracks, gaps.missing_discs from library.local_albums albums"
            f" join lateral ({_EDITION_GAPS_SQL}) gaps on true where albums.album_key = 'info-album'").fetchone()


def test_a_release_saved_in_its_own_track_order_stores_its_pairing_and_lacks_no_disc(album):
    assert album["save"](_verified()) == "saved"

    (release,) = album["rows"]("select match_quality, track_pairing from library.local_album_musicbrainz_releases")
    assert release["match_quality"] == "order_exact"
    assert [(pair["track_number"], pair["release_disc"], pair["release_position"]) for pair in release["track_pairing"]] \
        == [(1, 1, 1), (2, 1, 2), (3, 1, 3)]
    lacking = _lacking(album)
    assert (lacking["missing_tracks"], lacking["missing_discs"]) == ([], [])
    # Without the pairing the same album was told its one disc is missing.
    assert [disc["position"] for disc in _lacking(album, forget_pairing=True)["missing_discs"]] == [1]


def test_a_saved_release_of_two_discs_keeps_the_disc_the_album_holds_and_lacks_the_other(album):
    second = {"position": 2, "track_count": 2, "tracks": [
        {"position": index, "title": title, "length": 250000} for index, title in enumerate(["Low Water", "Slack Tide"], 1)]}
    both = {**_release(), "media": [*_release()["media"], second]}
    assert album["save"](_verified(Client(groups={GROUP: _group()}, releases={RELEASE: both}))) == "saved"

    (release,) = album["rows"]("select track_pairing from library.local_album_musicbrainz_releases")
    assert {pair["release_disc"] for pair in release["track_pairing"]} == {1}
    lacking = _lacking(album)
    assert [disc["position"] for disc in lacking["missing_discs"]] == [2]
    assert [gap["disc"] for gap in lacking["missing_tracks"]] == []


MATCHER_REASONS = ("missing_from_musicbrainz", "musicbrainz_no_matching_edition", "musicbrainz_incomplete")
RELEASE_REASONS = ("musicbrainz_tracklist_malformed", "musicbrainz_track_length_missing")


def _flag(album, *reasons, source="automatic"):
    for reason in reasons:
        album["rows"]("insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source,"
                      " reason) select library_id, 'album', album_key, '" + source + "', '" + reason + "'"
                      " from library.local_albums where album_key = 'info-album' returning id")


def _flags(album):
    return {(row["source"], row["reason"]) for row in album["rows"](
        "select source, reason from library.musicbrainz_contribution_flags where album_key = 'info-album'")}


def test_a_release_chosen_by_hand_takes_the_matchers_flags_from_the_album(album):
    _flag(album, *MATCHER_REASONS, *RELEASE_REASONS, "credit_repeats_artist")
    _flag(album, "missing_from_musicbrainz", source="manual")

    assert album["save"](_verified()) == "saved"

    assert _flags(album) == {("automatic", "credit_repeats_artist"), ("manual", "missing_from_musicbrainz")}


def test_confirming_the_matchers_own_release_keeps_what_was_said_of_that_release(album):
    assert album["save"](_verified()) == "saved"
    _doubt(album)
    _flag(album, *MATCHER_REASONS, *RELEASE_REASONS)

    assert album["save"](_verified(), at=NOW + timedelta(hours=1)) == "saved"

    assert _flags(album) == {("automatic", reason) for reason in RELEASE_REASONS}


def test_a_look_up_that_decided_the_same_again_refuses_no_save_and_one_that_changed_the_decision_does(album):
    _left_undecided(album)
    read = lambda: album["repository"].read(album_key="info-album", actor_account_id=album["account"])["revision"]
    opened = read()

    # The matcher looked again and stored what it had: only the row's times moved.
    album["rows"]("update library.local_album_musicbrainz_releases set updated_at = now() + interval '1 hour',"
                  " observed_at = now() + interval '1 hour' where album_key = 'info-album' returning album_key")
    assert read() == opened

    # Unlinked by someone meanwhile is a change the window would show.
    album["rows"](f"""insert into library.local_album_release_unlinks (library_id, album_key, unlinked_by_account_id,
        unlinked_at) values ({album['library_id']}, 'info-album', {album['account']}, now()) returning album_key""")
    assert read() != opened
    assert album["save"](_verified(), revision=opened) == "changed"
    (kept,) = album["rows"]("select state, decision_source from library.local_album_musicbrainz_releases")
    assert (kept["state"], kept["decision_source"]) == ("unresolved", "automatic"), "nothing written"

    album["rows"]("delete from library.local_album_release_unlinks where album_key = 'info-album' returning album_key")
    assert read() == opened
    assert album["save"](_verified(), revision=opened) == "saved"


def test_a_repeat_writes_nothing_and_a_stale_revision_is_refused(album):
    stale = album["repository"].read(album_key="info-album", actor_account_id=album["account"])["revision"]
    assert album["save"](_verified()) == "saved"
    assert album["save"](_verified(), revision=stale, at=NOW + timedelta(hours=1)) == "unchanged"
    assert len(album["rows"]("select 1 from app.security_audit_events"
                             " where reason_code = 'musicbrainz_album_info_saved'")) == 1

    group_only = Client(groups={GROUP: _group()}, editions={GROUP: []})
    assert album["save"](_verified(group_only, GROUP), revision=stale) == "changed"
    (release,) = album["rows"]("select state from library.local_album_musicbrainz_releases")
    assert release["state"] == "release", "nothing written on a stale revision"


@pytest.fixture
def sound(album, monkeypatch):
    """The album without a release, and the release group its songs' sound suggests: approved, and saved by the lane."""
    from music_app.services import gallery_projection_postgres
    from music_app.services.sound_lookups import SoundLookupProcessor, save_release
    from music_app.services.sound_lookups_postgres import SoundLookups

    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain", lambda _config: None)
    connected = {"connect": lambda _url: isolatedPostgres._connect(album["setup_url"])}
    store = SoundLookups({"ALBUM_HAVEN_APP_DATABASE_URL": "isolated"}, **connected)

    def run(sql, params=()):
        with isolatedPostgres._connect(album["setup_url"]) as connection:
            connection.execute(sql, params)

    def approve():
        run("insert into library.local_album_musicbrainz_correction_decisions (library_id, album_key, field,"
            " current_value, proposed_value, decision, decided_by_account_id, decided_at)"
            " values (%s, 'info-album', 'release', '', %s, 'approved', %s, %s)"
            " on conflict (library_id, album_key, field, disc_number, track_number, current_value, proposed_value)"
            " do update set decision = excluded.decision", (album["library_id"], GROUP, album["account"], NOW))
        return store.claim_approved(now=NOW, lease=timedelta(minutes=10))

    class Answering(Client):
        """MusicBrainz, and what happens in the Edits Queue while it answers."""
        def lookup_release_group(self, mbid, **named):
            if sound.meanwhile:
                sound.meanwhile()
            return super().lookup_release_group(mbid, **named)

        def lookup_artist(self, _mbid):
            return {"classification": "matched", "artist": ARTIST}

    def save_approved(**named):
        return save_release({}, **named, repository=album["repository"],
                            client=Answering(groups={GROUP: _group()}, releases={RELEASE: _release()}))

    def save(claimed):
        return save_approved(library_id=claimed["library_id"], album_key=claimed["album_key"],
                             actor_account_id=claimed["decided_by_account_id"], now=NOW,
                             release_group_mbid=claimed["release_group_mbid"])

    def step(at=NOW):
        """One step of the lane, and the comparison it asks for."""
        return SoundLookupProcessor(
            store=store, client=None, ffmpeg_executable=None, asks_discogs=False, save_release=save_approved,
            compare=lambda: _corrections(album).refresh(observed_at=at), now=lambda: at).process_next(
                worker_id="sound-test").get("classification")

    def waiting():
        """The album's release in the Edits Queue, its approval and its look-up, as many as there are of each."""
        listed = [row for row in _corrections(album).album_rows(album_key="info-album") if row["kind"] == "sound_release"]
        return (len(listed), *(len(album["rows"](f"select 1 from library.{table} where album_key = 'info-album'")) for table in (
            "local_album_musicbrainz_correction_decisions", "sound_lookups")))

    run("insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic, matcher_version,"
        " observed_at) values (%s, 'info-album', 'unresolved', 'no_title_match', 1, %s)", (album["library_id"], NOW))
    run("insert into library.sound_lookups (library_id, album_key, result, release_group_mbid, due_at)"
        " values (%s, 'info-album', 'suggested', %s, %s)", (album["library_id"], GROUP, NOW + timedelta(days=30)))
    sound = SimpleNamespace(run=run, approve=approve, save=save, step=step, waiting=waiting, store=store, meanwhile=None)
    return sound


@pytest.mark.parametrize("taken_back", [
    "delete from library.local_album_musicbrainz_correction_decisions",
    "update library.local_album_musicbrainz_correction_decisions set decision = 'undone'"])
def test_an_approval_taken_back_before_the_save_saves_nothing_and_frees_the_look_up(album, sound, taken_back):
    def releases():
        return album["rows"]("select release_group_mbid::text as mbid from library.local_album_musicbrainz_releases"
                             " where album_key = 'info-album' and decision_source = 'manual'")

    claimed, sound.meanwhile = sound.approve(), lambda: sound.run(taken_back)
    assert sound.save(claimed) == "withdrawn" and releases() == []
    sound.store.hold(claimed, NOW)
    # The look-up is free: approved again, it is taken at once, and saved.
    claimed, sound.meanwhile = sound.approve(), None
    assert claimed is not None and sound.save(claimed) == "saved"
    assert [row["mbid"] for row in releases()] == [GROUP]


@pytest.mark.parametrize("when", ["before the save", "while MusicBrainz answers", "after the album was found open"])
@pytest.mark.parametrize("group", [ELSEWHERE, GROUP])
@pytest.mark.parametrize("by_hand", [False, True])
def test_an_approval_saved_late_never_replaces_a_release_decided_meanwhile(album, sound, monkeypatch, by_hand, group, when):
    from music_app.services import sound_lookups_postgres

    def stored():
        return album["rows"]("select state, release_group_mbid::text as mbid, decision_source, updated_at"
                             " from library.local_album_musicbrainz_releases where album_key = 'info-album'")

    def decide():
        sound.meanwhile = None
        verified = _verified(Client(groups={group: _group(group)}, editions={group: []}), group)
        assert album["save"](verified, at=NOW + timedelta(minutes=1)) == "saved"
        if not by_hand:  # As the matcher stores a certain match.
            sound.run("update library.local_album_musicbrainz_releases set decision_source = 'automatic',"
                      " decided_by_account_id = null, decided_at = null where album_key = 'info-album'")
        decided.extend(stored())

    def counted():
        """The sections and states of the Edits Queue that count the album's release found by sound."""
        return {row["section"] for row in album["rows"](
            "select section from library.local_album_musicbrainz_correction_groups"
            " where album_key = 'info-album' and grouping = 'sound_release'")}

    def found_open(connection, approval):
        state = asked(connection, approval)
        if not decided:
            decide()
        return state

    decided, asked = [], sound_lookups_postgres.approval_state
    sound.store.hold(sound.approve(), NOW)  # Approved, and the lane is behind.
    _corrections(album).refresh(observed_at=NOW)
    assert sound.waiting() == (1, 1, 1) and counted() == {"review", "state_approved_shown"}
    if when == "before the save":
        decide()
    elif when == "while MusicBrainz answers":
        sound.meanwhile = decide
    else:
        monkeypatch.setattr(sound_lookups_postgres, "approval_state", found_open)

    ended = sound.step()
    if when == "after the album was found open" and not (by_hand and group == GROUP):
        assert ended == "release_later"  # The save found another revision.
        ended = sound.step(NOW + timedelta(minutes=6))

    # The same release group is the approval done. Another ends it: nothing of it waits, and nothing is left approved.
    assert ended == ("release_saved" if group == GROUP else "release_not_open")
    assert sound.waiting() == (0, int(group == GROUP), 0) and counted() == set()
    # The release decided meanwhile is the one choice Log History names: the approval adds none.
    [logged] = album["rows"]("select payload::text as payload from ops.log_history_events")
    assert "MusicBrainz release chosen" in logged["payload"]
    [release] = stored()
    assert [release] == decided
    assert (release["mbid"], release["decision_source"]) == (group, "manual" if by_hand else "automatic")


def test_an_approval_waits_while_its_album_is_still_being_compared(album, sound):
    def compared(diagnostic):
        sound.run("update library.local_album_musicbrainz_releases set diagnostic = %s where album_key = 'info-album'",
                  (diagnostic,))

    sound.store.hold(sound.approve(), NOW)
    compared("budget_exhausted")
    assert sound.step() == "release_later" and sound.waiting()[1:] == (1, 1)
    compared("no_title_match")
    assert sound.step(NOW + timedelta(minutes=6)) == "release_saved"


def test_a_different_tracklist_saves_as_a_pairing_nobody_trusts(album):
    client = Client(groups={GROUP: _group()}, releases={RELEASE: _release(titles=["Elsewhere", "Nowhere"])})
    assert album["save"](_verified(client)) == "saved"
    (release,) = album["rows"]("select match_quality, track_order_differs from library.local_album_musicbrainz_releases")
    assert (release["match_quality"], release["track_order_differs"]) == ("ambiguous", True)


def test_clear_unlinks_the_album_and_a_second_clear_changes_nothing(album):
    assert album["save"](_verified()) == "saved"
    assert album["save"](None, at=NOW + timedelta(hours=1)) == "saved"

    assert album["rows"]("select 1 from library.local_album_musicbrainz_releases") == []
    assert album["rows"]("select 1 from library.local_album_artist_identities") == []
    assert len(album["rows"]("select 1 from library.local_album_release_unlinks")) == 1
    assert album["save"](None, at=NOW + timedelta(hours=2)) == "unchanged"

    assert album["save"](_verified(), at=NOW + timedelta(hours=3)) == "saved"
    assert album["rows"]("select 1 from library.local_album_release_unlinks") == [], "a later save ends unlinked"


def test_picking_the_refused_release_ends_the_no_and_clearing_it_again_unlinks_the_album_whole(album):
    """An album that took songs of an unlinked one refuses that release alone (0973) until the user says otherwise."""
    assert album["save"](_verified()) == "saved"
    assert album["save"](None, at=NOW + timedelta(hours=1)) == "saved"
    with isolatedPostgres._connect(album["setup_url"]) as connection:
        connection.execute("update library.local_album_release_unlinks set only_this_release = true")

    assert album["save"](_verified(), at=NOW + timedelta(hours=2)) == "saved"
    assert [str(row["release_mbid"]) for row in album["rows"](
        "select release_mbid from library.local_album_musicbrainz_releases")] == [RELEASE]
    assert album["rows"]("select 1 from library.local_album_release_unlinks") == []

    assert album["save"](None, at=NOW + timedelta(hours=3)) == "saved"
    assert [(str(row["unlinked_release_mbid"]), row["only_this_release"]) for row in album["rows"](
        "select unlinked_release_mbid, only_this_release from library.local_album_release_unlinks")] == [(RELEASE, False)]


def _credit(album, name, kind="owner", album_key="info-album"):
    """The album credits ``name``, whom the library then lists."""
    album["rows"](f"""
        with artist as (
          insert into library.local_artists (library_id, artist_key, name, metadata)
          values ({album["library_id"]}, lower('{name}'), '{name}', '{{}}') on conflict (library_id, artist_key)
          do update set last_seen_at = now() returning id)
        insert into library.local_album_featured_artists (library_id, album_id, artist_id, featured_kind, metadata)
        select {album["library_id"]}, albums.id, artist.id, '{kind}', '{{"source": "runtime_scan_cache"}}'
        from artist join library.local_albums albums on albums.album_key = '{album_key}' returning id""")


def _filed_under(album, album_key="info-album"):
    return [row["name"] for row in album["rows"](
        "select artists.name from library.local_album_featured_artists credits"
        " join library.local_artists artists on artists.id = credits.artist_id"
        " join library.local_albums albums on albums.id = credits.album_id"
        f" where credits.featured_kind = 'owner' and albums.album_key = '{album_key}' order by artists.name")]


@pytest.fixture
def owned(album):
    """The album and a sibling, both under the band their tags name."""
    album["rows"]("update library.local_artists set artist_key = 'rowan vale', name = 'Rowan Vale',"
                  f" sort_name = 'rowan vale' where id = {album['artist_id']} returning id")
    album["rows"]("insert into library.local_albums (library_id, artist_id, album_key, title, metadata)"
                  f" values ({album['library_id']}, {album['artist_id']}, 'info-sibling', 'Sibling', '{{}}') returning id")
    for album_key in ("info-album", "info-sibling"):
        _credit(album, "Rowan Vale", album_key=album_key)
    return album


def test_a_saved_release_of_another_band_files_that_album_under_it_and_unlinking_returns_it(owned):
    assert owned["save"](_verified()) == "saved"
    assert _filed_under(owned) == ["Harbourline"]
    assert _filed_under(owned, "info-sibling") == ["Rowan Vale"], "no other album moves"
    (stored,) = owned["rows"]("select artist_id, album_key from library.local_albums where album_key = 'info-album'")
    assert stored["artist_id"] == owned["artist_id"], "the tags' artist stays the album's own"

    assert owned["save"](None, at=NOW + timedelta(hours=1)) == "saved"
    assert _filed_under(owned) == ["Rowan Vale"]
    assert owned["rows"]("select 1 from library.local_artists where name = 'Harbourline'") == [], \
        "a band left without albums is retired"


def test_a_later_choice_moves_the_album_once_and_its_own_band_takes_it_back(owned):
    def credited(name, mbid):
        credit = [{"name": name, "artist_mbid": mbid, "artist_name": name, "join_phrase": ""}]
        return _verified(Client(groups={GROUP: _group(credit=credit)}, releases={RELEASE: _release(credit=credit)}))

    owned["rows"]("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at) values"
                  f" ('{PREVIOUS}', 'Rowan Vale', now()), ('{GUEST}', 'Guest Swell', now()) returning mbid")
    assert owned["save"](credited("Harbourline", BAND)) == "saved"
    assert owned["save"](credited("Guest Swell", GUEST), at=NOW + timedelta(hours=1)) == "saved"
    assert _filed_under(owned) == ["Guest Swell"]
    assert owned["save"](credited("Rowan Vale", PREVIOUS), at=NOW + timedelta(hours=2)) == "saved"
    assert _filed_under(owned) == ["Rowan Vale"]


@pytest.mark.parametrize("matched", [False, True], ids=["by its name", "by its MusicBrainz artist"])
def test_the_album_joins_the_band_the_library_already_has(owned, matched):
    assert owned["repository"].known_artist(BAND) is False
    _credit(owned, "The Harbourline" if matched else "harbourline", album_key="info-sibling")
    if matched:
        owned["rows"]("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                      f" values ('{BAND}', 'Harbourline', now()) returning mbid")
        owned["rows"]("insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state,"
                      f" artist_mbid, decision_source, confidence, evidence_summary, matcher_version, first_observed_at,"
                      " last_observed_at, created_at, updated_at, selected_at, last_verified_at)"
                      f" select library_id, id, 'matched', '{BAND}', 'automatic', 1, 'ok', 5, now(), now(), now(), now(),"
                      " now(), now()"
                      " from library.local_artists where name = 'The Harbourline' returning id")
    assert owned["save"](_verified()) == "saved"
    assert _filed_under(owned) == ["The Harbourline" if matched else "harbourline"]


def test_an_album_shared_by_several_bands_returns_to_all_and_stays_where_the_band_is_one_of_them(owned):
    _credit(owned, "Guest Swell")
    _credit(owned, "Third Tide", kind="featured_track_artist")
    assert owned["save"](_verified()) == "saved"
    assert _filed_under(owned) == ["Harbourline"]
    assert owned["save"](None, at=NOW + timedelta(hours=1)) == "saved"
    assert _filed_under(owned) == ["Guest Swell", "Rowan Vale"], "the band only this album named is back too"

    _credit(owned, "Harbourline")
    assert owned["save"](_verified(), at=NOW + timedelta(hours=2)) == "saved"
    assert _filed_under(owned) == ["Guest Swell", "Harbourline", "Rowan Vale"]
    assert len(owned["rows"]("select 1 from library.local_album_featured_artists"
                             " where featured_kind = 'featured_track_artist'")) == 1


def test_a_release_that_differs_from_the_album_is_stored_and_moves_nothing(owned):
    def longer():
        return _verified(Client(groups={GROUP: _group()}, releases={
            RELEASE: _release(titles=[*TITLES, "Bonus Swell", "Second Swell"])}))

    assert longer()["check"]["outcome"] == "differs"
    assert owned["save"](longer()) == "saved"
    assert len(owned["rows"]("select 1 from library.local_album_musicbrainz_releases where album_key = 'info-album'")) == 1
    assert _filed_under(owned) == ["Rowan Vale"]
    identity = owned["repository"].read(album_key="info-album", actor_account_id=owned["account"])["identity"]
    assert (identity["name"], identity["stays_under"]) == ("Harbourline", "Rowan Vale"), "the window says it stayed"


def test_a_release_that_differs_takes_back_an_earlier_move(owned):
    assert owned["save"](_verified()) == "saved"
    assert _filed_under(owned) == ["Harbourline"]
    moved = owned["repository"].read(album_key="info-album", actor_account_id=owned["account"])["identity"]
    assert (moved["name"], moved["stays_under"]) == ("Harbourline", None), "a moved album belongs to its new artist"
    credit = [{"name": "Guest Swell", "artist_mbid": GUEST, "artist_name": "Guest Swell", "join_phrase": ""}]
    owned["rows"]("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at)"
                  f" values ('{GUEST}', 'Guest Swell', now()) returning mbid")
    other = _verified(Client(groups={GROUP: _group(credit=credit)}, releases={
        RELEASE: _release(credit=credit, titles=[*TITLES, "Bonus Swell", "Second Swell"])}))
    assert owned["save"](other, at=NOW + timedelta(hours=1)) == "saved"
    assert _filed_under(owned) == ["Rowan Vale"]


def _corrections(album):
    from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

    return MusicBrainzCorrectionsPostgresRepository(
        {"ALBUM_HAVEN_APP_DATABASE_URL": album["setup_url"]},
        connect=lambda _url: isolatedPostgres._connect(album["setup_url"]))


def _doubt(album):
    """The stored release becomes the matcher's own, which it is unsure of."""
    album["rows"]("update library.local_album_musicbrainz_releases set certainty_tier = 'cautious', uncertain_evidence ="
                  " array['bonus_extras'], decision_source = 'automatic', decided_by_account_id = null, decided_at = null"
                  " where album_key = 'info-album' returning album_key")


def _tier(album):
    (stored,) = album["rows"]("select certainty_tier, uncertain_evidence from library.local_album_musicbrainz_releases"
                              " where album_key = 'info-album'")
    return stored["certainty_tier"], stored["uncertain_evidence"]


def test_a_move_made_by_hand_never_waits_in_the_edits_queue(owned):
    corrections = _corrections(owned)

    def artist_rows():
        corrections.refresh(observed_at=NOW)
        return [(row["proposed_value"], row["state"]) for row in corrections.album_rows(album_key="info-album")
                if row["field"] == "album_artist"]

    assert owned["save"](_verified()) == "saved"
    # The matcher itself was unsure of this very release before: its correction waits.
    owned["rows"]("delete from library.local_album_featured_artists where metadata ? 'filed_by_choice' returning id")
    _doubt(owned)
    owned["rows"]("delete from library.local_album_artist_identities where album_key = 'info-album' returning album_key")
    _credit(owned, "Rowan Vale")
    assert artist_rows() == [("Harbourline", "pending")]

    assert owned["save"](_verified(), at=NOW + timedelta(hours=1)) == "saved"
    assert _filed_under(owned) == ["Harbourline"]
    assert artist_rows() == [("Harbourline", "applied")], "nothing about the band waits"
    assert _tier(owned) == (None, None)


def test_a_release_that_differs_keeps_the_matchers_doubt_and_applies_no_album_field(owned):
    longer = _verified(Client(groups={GROUP: _group()}, releases={
        RELEASE: _release(titles=[*TITLES, "Bonus Swell", "Second Swell"])}))
    assert longer["check"]["outcome"] == "differs"
    assert owned["save"](_verified()) == "saved"
    _doubt(owned)
    assert owned["save"](longer, at=NOW + timedelta(hours=1)) == "saved"
    assert _tier(owned) == ("cautious", ["bonus_extras"])
    corrections = _corrections(owned)
    corrections.refresh(observed_at=NOW)
    own = {row["field"]: row["state"] for row in corrections.album_rows(album_key="info-album")
           if row["field"] in ("album", "year", "album_artist")}
    assert "album_artist" in own and set(own.values()) == {"pending"}


@pytest.mark.parametrize("origin", [None, "removed_correction", "confirmed_edit"],
                         ids=["neither", "refused", "set by the user"])
def test_a_title_the_user_set_or_refused_stays_after_a_matching_save(owned, origin):
    owned["rows"]("update library.local_albums set title = 'Harbor Nights' where album_key = 'info-album' returning id")
    assert owned["save"](_verified()) == "saved"
    if origin:
        owned["rows"](f"""insert into library.local_album_tag_exceptions (library_id, album_key, field, user_value,
            musicbrainz_value, release_mbid, origin, created_at) values ({owned["library_id"]}, 'info-album', 'album',
            'Harbor Nights', 'Harbour Lights', '{RELEASE}', '{origin}', now()) returning id""")
    _doubt(owned)
    assert owned["save"](_verified(), at=NOW + timedelta(hours=1)) == "saved"
    corrections = _corrections(owned)
    corrections.refresh(observed_at=NOW)
    rows = {row["field"]: row["state"] for row in corrections.album_rows(album_key="info-album")}
    (album,) = owned["rows"]("select title, corrected_title from library.local_albums where album_key = 'info-album'")
    assert rows["album_artist"] == "applied", "the band still applies"
    assert (album["title"], album["corrected_title"]) == ("Harbor Nights", None if origin else "Harbour Lights")


def test_an_unknown_actor_writes_nothing(album):
    assert album["save"](_verified(), actor=987654, revision="x") == "not_found"
    assert album["rows"]("select 1 from library.local_album_musicbrainz_releases") == []


def test_a_release_saved_through_the_route_lists_its_changes_without_another_save(album, monkeypatch):
    import time
    from dataclasses import replace

    from music_app.services import musicbrainz_corrections_postgres as corrections
    from tests.py.asgi_testing import run_asgi_request
    from tests.py.test_musicbrainz_album_info_asgi import PATH, REVIEW, _app
    from tests.py.test_musicbrainz_enrichment_asgi import actor_with

    album["rows"]("update library.local_tracks set title = 'cold front' where album_id = %d and title = 'Cold Front'"
                  " returning id" % album["album_id"])
    url = album["setup_url"]
    monkeypatch.setattr(corrections, "_REFRESH_ENABLED", {url})
    monkeypatch.setattr(corrections, "_REFRESH_RUNNING", {})
    monkeypatch.setattr("music_app.services.gallery_projection_postgres.queue_journaled_relation_drain", lambda _config: None)

    def listed():
        return [(row["field"], row["current_value"], row["proposed_value"])
                for row in _corrections(album).album_rows(album_key="info-album") if row["field"] == "title"]

    revision = album["repository"].read(album_key="info-album", actor_account_id=album["account"])["revision"]
    app = _app(album["repository"], actor=replace(actor_with(REVIEW), account_id=album["account"]))
    app.state.config = {**app.state.config, "ALBUM_HAVEN_APP_DATABASE_URL": url}
    assert listed() == []
    status, _headers, _body = run_asgi_request(app, "PUT", PATH, json_body={
        "album_key": "info-album", "revision": revision, "reference": RELEASE})
    assert status == 200
    deadline = time.monotonic() + 30
    while corrections._REFRESH_RUNNING and time.monotonic() < deadline:
        time.sleep(0.05)
    assert listed() == [("title", "cold front", "Cold Front")]


def _undo(album, *, at):
    """Undo of the album's last chosen release, as its Log History entry asks for it."""
    import asyncio

    from music_app.services.musicbrainz_history_undo import HistoryUndo

    (entry,) = album["rows"]("select id from library.musicbrainz_release_choices order by id desc limit 1")
    reference = f"release_choice:{entry['id']}"
    undo = HistoryUndo({"ALBUM_HAVEN_APP_DATABASE_URL": album["runtime_url"]},
                       connect=lambda _url: isolatedPostgres._connect(album["runtime_url"]), now=lambda: at)
    return undo, reference, lambda: asyncio.run(undo.undo(reference, actor_account_id=album["account"]))


def _musicbrainz_rows(album):
    """Everything stored of the album's match, as rows."""
    from music_app.services.musicbrainz_release_choice import _TABLES

    return {table: sorted(str(row["kept"]) for row in album["rows"](
        f"select to_jsonb(kept)::text as kept from library.{table} kept where album_key = 'info-album'"))
        for table in _TABLES}


@pytest.fixture
def quiet_undo(album, monkeypatch):
    """The follow-ups an Undo queues are other tests' own."""
    from music_app.services import gallery_projection_postgres, library_browse_postgres
    queued = []
    monkeypatch.setattr(gallery_projection_postgres, "queue_journaled_relation_drain",
                        lambda *_args, **_kwargs: queued.append("gallery"))
    monkeypatch.setattr(library_browse_postgres, "schedule_musicbrainz_correction_refresh",
                        lambda *_args: queued.append("comparison"))
    return queued


def _left_undecided(album, agreeing=len(LOCAL)):
    """The album as the matcher leaves it: no release, a flag, and the release it proposes; ``agreeing`` of its
    songs are that release's (None: only titled alike, as stored before a release needed its songs)."""
    album["rows"](f"""with stored as (
        insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)
        values ('{GROUP}', 'Harbour Lights', now()) on conflict (mbid) do nothing returning 1)
      insert into library.local_album_musicbrainz_releases (library_id, album_key, state, diagnostic, decision_source,
        matcher_version, observed_at)
      select {album['library_id']}, 'info-album', 'unresolved', 'tracks_differ', 'automatic', 19, now()
      where (select count(*) from stored) >= 0 returning library_id""")
    album["rows"](f"""insert into library.local_album_musicbrainz_release_suggestions (library_id, album_key, rank,
        release_group_mbid, title_agrees, tracks_agree, track_count, artist_name, release_track_count, release_year,
        matcher_version, observed_at)
      values ({album['library_id']}, 'info-album', 1, '{GROUP}', true, {'null' if agreeing is None else agreeing},
              {len(LOCAL)}, 'Harbourline', 12, 1998, 19, now()) returning rank""")
    _flag(album, "musicbrainz_no_matching_edition")


def test_an_undecided_album_reads_its_candidates_with_their_artist_songs_and_both_pages(album):
    _left_undecided(album)
    album["rows"](f"""with release as (
        insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)
        values ('{RELEASE}', '{GROUP}', 'Harbour Lights', now()) returning mbid), discogs as (
        insert into integration.discogs_releases (id, title, refreshed_at) values (9109751, 'Harbour Lights', now())
        returning id)
      insert into integration.discogs_release_musicbrainz_releases (discogs_release_id, state, release_mbid, how, checked_at)
      select discogs.id, 'found', release.mbid, 'url_relation', now() from release, discogs returning state""")

    info = album["repository"].read(album_key="info-album", actor_account_id=album["account"])

    assert info["suggestions"] == [{
        "release_group_mbid": GROUP, "title": "Harbour Lights", "year": 1998, "title_agrees": True,
        "tracks_agree": len(LOCAL), "track_count": len(LOCAL), "artist_name": "Harbourline", "release_track_count": 12,
        "musicbrainz_url": f"https://musicbrainz.org/release-group/{GROUP}",
        "discogs_url": "https://www.discogs.com/release/9109751"}]


@pytest.mark.parametrize("agreeing", [None, 0, 1])
def test_an_undecided_album_reads_no_release_its_songs_do_not_support(album, agreeing):
    # Stored before a release needed the album's songs: titled alike, or with one song of several.
    assert len(LOCAL) > 2
    _left_undecided(album, agreeing)
    assert album["repository"].read(album_key="info-album", actor_account_id=album["account"])["suggestions"] == []


def test_undo_of_a_chosen_release_puts_the_album_back_as_it_was(owned, quiet_undo):
    _left_undecided(owned)
    before = _musicbrainz_rows(owned)
    assert owned["save"](_verified()) == "saved"
    assert _filed_under(owned) == ["Harbourline"] and _musicbrainz_rows(owned) != before
    (logged,) = owned["rows"]("select payload from ops.log_history_events where payload::text like '%release_choice:%'")
    assert "MusicBrainz release chosen" in str(logged["payload"])

    undo, reference, run = _undo(owned, at=NOW + timedelta(hours=1))
    assert undo.assess(reference)["state"] == "ready"
    assert run() == {"undone": True}

    assert _musicbrainz_rows(owned) == before
    assert _filed_under(owned) == ["Rowan Vale"]
    assert undo.assess(reference)["state"] == "undone"
    assert quiet_undo == ["gallery", "comparison"]


def test_undo_of_a_second_choice_files_the_album_under_the_first_ones_band_again(owned, quiet_undo):
    credit = [{"name": "Guest Swell", "artist_mbid": GUEST, "artist_name": "Guest Swell", "join_phrase": ""}]
    other = _verified(Client(groups={GROUP: _group(credit=credit)}, releases={RELEASE: _release(credit=credit)}))
    owned["rows"]("insert into integration.musicbrainz_artists (mbid, canonical_name, refreshed_at) values"
                  f" ('{GUEST}', 'Guest Swell', now()) returning mbid")
    assert owned["save"](_verified()) == "saved"
    first = _musicbrainz_rows(owned)
    assert _filed_under(owned) == ["Harbourline"]
    assert owned["save"](other, at=NOW + timedelta(hours=1)) == "saved"
    assert _filed_under(owned) == ["Guest Swell"]

    _undo_of_last, _reference, run = _undo(owned, at=NOW + timedelta(hours=2))
    assert run() == {"undone": True}

    assert _musicbrainz_rows(owned) == first
    assert _filed_under(owned) == ["Harbourline"]


def test_undo_leaves_out_what_the_user_set_for_a_song_that_is_gone(album, quiet_undo):
    album["rows"](f"insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
                  f" values ('{GROUP}', 'Harbour Lights', now()) on conflict (mbid) do nothing returning mbid")
    album["rows"](f"insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, refreshed_at)"
                  f" values ('{RELEASE}', '{GROUP}', 'Harbour Lights', now()) on conflict (mbid) do nothing returning mbid")
    (song,) = album["rows"](f"select max(id) as id from library.local_tracks where album_id = {album['album_id']}")
    for field, track in (("album", "null"), ("title", song["id"])):
        album["rows"](f"""insert into library.local_album_tag_exceptions (library_id, album_key, field, local_track_id,
            user_value, musicbrainz_value, release_mbid, origin, created_at) values ({album["library_id"]}, 'info-album',
            '{field}', {track}, 'Own Words', 'Harbour Lights', '{RELEASE}', 'confirmed_edit', now()) returning id""")
    assert album["save"](_verified()) == "saved"
    album["rows"](f"delete from library.local_tracks where id = {song['id']} returning id")

    _undo_of_last, _reference, run = _undo(album, at=NOW + timedelta(hours=1))

    assert run() == {"undone": True}
    assert album["rows"]("select field, user_value from library.local_album_tag_exceptions") == [
        {"field": "album", "user_value": "Own Words"}]


def test_a_chosen_release_changed_again_since_cannot_be_undone(album, quiet_undo):
    from music_app.services.musicbrainz_release_choice import CHANGED_SINCE

    assert album["save"](_verified()) == "saved"
    undo, reference, run = _undo(album, at=NOW + timedelta(hours=2))
    assert album["save"](None, at=NOW + timedelta(hours=1)) == "saved"
    unlinked = _musicbrainz_rows(album)

    assert undo.assess(reference) == {"state": "refused", "reason": CHANGED_SINCE}
    assert run() == {"refused": CHANGED_SINCE}
    assert _musicbrainz_rows(album) == unlinked and quiet_undo == []
