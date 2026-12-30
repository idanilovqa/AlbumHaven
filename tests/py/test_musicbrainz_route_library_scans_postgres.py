"""The MusicBrainz and playback routes that read library tables read them by key (BI-20).

Each group of routes that share a read opens through the real middleware stack on a real migrated database, in a
small and a production-size library, and counts the table rows Postgres read to answer (`scanned_rows`). With the
library grow its release decisions, the corrections waiting for approval, the finished lookups, the tag
write records and the listens; the selected albums and one page of every list stay the same. MusicBrainz, Last.fm
and the media decoder are doubles; Postgres, the routes and the files are real.
"""
from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import threading
import time
import traceback
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest

from music_app.services.musicbrainz_album_filing import unfile_album
from tests.e2e.support import isolatedPostgres
from tests.py.asgi_testing import decode_json
from tests.py.bounded_interactions import OperationCounts, _checked_in_entries, largest_reads, measure_scale_pair
from tests.py.live_route_scans import counting_postgres, settle_background_writes
from tests.py.musicbrainz_songs_mirror import BAND as SONG_BAND
from tests.py.musicbrainz_songs_mirror import SongsMirror, recording, recording_id, relation, work, work_id
from tests.py.test_isolated_postgres_live import watcher_repair_inventory  # noqa: F401 (live fixture)
from tests.py.test_musicbrainz_album_info import LOCAL as INFO_TRACKS
from tests.py.test_musicbrainz_album_info import RELEASE as INFO_RELEASE
from tests.py.test_musicbrainz_album_info import BAND, GROUP as INFO_GROUP, Client, _group, _release
from tests.py.test_musicbrainz_artist_undecided_postgres import ARTISTS, GERMAN, _suggestion
from tests.py.test_musicbrainz_corrections_postgres import _credit, _decide, _medium, _store_release
from tests.py.test_musicbrainz_release_identity_postgres import NOW
from tests.py.test_route_library_sql_scans_postgres import _add_remote, _Library

SMALL, PRODUCTION = 20, 1000
# Every list a route pages through holds more than two pages at both sizes, so a page is a page in each.
APPLIED, WAITING = 90, 130
ONE_FILE = "00000000-0000-4000-8000-0000000000f1"
SERIES = "00000000-0000-4000-8000-0000000000f2"
CLIENT_ID = "11111111-2222-4333-8444-555555555555"
_ORIGIN = "http://testserver"


def _flac(path, seconds=10, **tags) -> None:
    from mutagen import flac

    streaminfo = struct.pack(">HH", 4096, 4096) + bytes(6)
    # 44.1 kHz, 2 channels, 16 bits.
    streaminfo += ((44100 << 44) | (1 << 41) | (15 << 36) | 44100 * seconds).to_bytes(8, "big") + bytes(16)
    Path(path).write_bytes(b"fLaC" + bytes((0x80,)) + len(streaminfo).to_bytes(3, "big") + streaminfo + bytes(4096))
    audio = flac.FLAC(path)
    for name, value in tags.items():
        audio[name] = [value]
    audio.save()


class _InfoClient(Client):
    def lookup_artist(self, mbid):
        return {"classification": "matched", "artist": {
            "mbid": mbid, "canonical_name": "Harbourline", "artist_type": "Group", "disambiguation": ""}}


class _MusicBrainzLibrary(_Library):
    def __init__(self, fixture, tmp_path, monkeypatch):
        # One time for both sizes: the queue's totals hold a row for each hour applied rows leave in.
        self.applied_at = datetime.now(timezone.utc)
        from music_app.routes import api_wave_b_asgi_routes, musicbrainz_new_album_asgi, playback_control_asgi
        from music_app.services.lastfm import LastfmSession, LastfmSubmissionOutcome
        from music_app.services.musicbrainz_enrichment_api import build_musicbrainz_enrichment_api_service

        seed = fixture.seed
        fixture.seed = lambda *entries, **options: seed(*entries, *self._extra_entries(), **options)
        super().__init__(fixture, tmp_path, monkeypatch)
        config = self.app.state.config
        config["ALBUM_HAVEN_MB_FILE_WRITES_ENABLED"] = True
        self.app.state.auth_policy_config["trusted_origins"] = [_ORIGIN]
        self.app.state.musicbrainz_enrichment_api_service = build_musicbrainz_enrichment_api_service(config)
        self.app.state.musicbrainz_album_info_client = _InfoClient(
            groups={INFO_GROUP: _group()}, releases={INFO_RELEASE: _release()})
        monkeypatch.setattr(musicbrainz_new_album_asgi, "mirror_browse",
                            lambda _config: lambda _mbid, _title: {"classification": "complete", "titles": []})
        for routes in (api_wave_b_asgi_routes, playback_control_asgi):
            monkeypatch.setattr(routes, "get_saved_lastfm_session",
                                lambda *_args, **_kwargs: LastfmSession("listener", "session", NOW.isoformat()))
            monkeypatch.setattr(routes, "scrobble_track", lambda *_args, **_kwargs: LastfmSubmissionOutcome(
                sent=True, accepted=1, outcome="accepted"))
        monkeypatch.setattr(api_wave_b_asgi_routes, "update_now_playing",
                            lambda *_args, **_kwargs: LastfmSubmissionOutcome(sent=True, accepted=1, outcome="accepted"))

    def _extra_entries(self):
        entry = self.fixture.entry
        found = [entry(f"Queue Artist/{name} {number:03d}/01.flac", artist="Queue Artist", album=f"{name} {number:03d}")
                 for name, count in (("applied", APPLIED), ("waiting", WAITING)) for number in range(count)]
        found += [entry("Split Artist/Undecided Album/01.flac", artist="Split Artist", album="Undecided Album")]
        info = [entry(f"Info Artist/Info Album/{track['track_number']:02d}.flac", artist="Info Artist", album="Info Album")
                for track in INFO_TRACKS]
        for item, track in zip(info, INFO_TRACKS):
            item.update(track)
        one_file = entry("One File Artist/One File Album/one file.flac", artist="One File Artist", album="One File Album")
        one_file["duration_seconds"] = 600
        self.one_file = one_file["path"]
        # Combine moves an album's files: the warm and the counted request of each size take an album of their own.
        self.combined, self.combine_uses = [], 0
        for number in (1, 2):
            album = f"Combined Album {uuid4().hex[:8]}"
            parts = [entry(f"Combine Artist/{album}{suffix}/{track:02d}.flac", artist="Combine Artist", album=album)
                     for track, suffix in ((1, ""), (2, " (more)"))]
            for track, part in enumerate(parts, start=1):
                part.update(track_number=track, title=f"Song {track}")
                _flac(part["path"], title=part["title"], artist="Combine Artist", albumartist="Combine Artist",
                      album=album, tracknumber=str(track))
            self.combined.append([part["path"] for part in parts])
            found += parts
        # An album whose songs are separate files in a rare lossless format, for its conversion's dialog.
        rare = [entry(f"Rare Artist/Rare Album/{track:02d}.wv", artist="Rare Artist", album="Rare Album")
                for track in (1, 2)]
        for track, item in enumerate(rare, start=1):
            item.update(track_number=track, title=f"Rare Song {track}")
        found += [*info, one_file, *rare]
        for item in found:
            item["album_artist"] = item["artist"]
        return found

    def grow(self, album_count: int) -> None:
        super().grow(album_count)
        _flac(self.track_paths[0], title="Written Title", artist="Selected Artist", album="Selected Album")
        with isolatedPostgres._connect(self.fixture.setup_url) as connection:
            self.library_id = self.actor.current_library_id
            self.split_key = self._key(connection, "Undecided Album")
            self.info_key = self._key(connection, "Info Album")
            self.one_file_key = self._key(connection, "One File Album")
            self.rare_key = self._key(connection, "Rare Album")
            self.artist_id = connection.execute(
                "select artist_id from library.local_albums where id = %s", (self.album_id,)).fetchone()["artist_id"]
            self._add_release_decisions(connection)
            self._add_lookups(connection)
            self._add_writes_and_listens(connection)
        # Applied now: a row applied longer ago than the queue keeps finished rows would have left it.
        self.corrections().refresh(observed_at=self.applied_at)
        _applied_again(self)
        self._build_series_tree()
        isolatedPostgres.settle_maintenance(self.fixture.setup_url)

    def _key(self, connection, title: str) -> str:
        return connection.execute("select album_key from library.local_albums where library_id = %s and title = %s",
                                  (self.actor.current_library_id, title)).fetchone()["album_key"]

    def _add_release_decisions(self, connection) -> None:
        """Every album has its release: "applied" albums differ by case alone (applied automatically), every other
        by an edition suffix (waiting for approval). Each release is in a group of its own, as a library's albums are
        (albums of one group are editions of each other), and all are in one series."""
        params = {"library_id": self.library_id, "series": SERIES, "now": NOW}
        albums = (" from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id"
                  " where albums.library_id = %(library_id)s and artists.name not in"
                  " ('Split Artist', 'Info Artist', 'One File Artist', 'Combine Artist')")
        connection.execute(
            "insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)"
            " select md5('scan group' || albums.album_key)::uuid, albums.title, %(now)s"
            + albums + " on conflict (mbid) do nothing", params)
        connection.execute(
            "insert into integration.musicbrainz_series (mbid, name, series_type, refreshed_at)"
            " values (%(series)s, 'Scan Series', 'Release group series', %(now)s) on conflict (mbid) do nothing", params)
        connection.execute(
            "insert into integration.musicbrainz_release_group_series (release_group_mbid, series_mbid)"
            " select md5('scan group' || albums.album_key)::uuid, %(series)s" + albums + " on conflict do nothing", params)
        connection.execute(
            "insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, artist_credit, refreshed_at)"
            " select md5('scan' || albums.album_key)::uuid, md5('scan group' || albums.album_key)::uuid,"
            "        case when albums.title like 'applied %%' then initcap(albums.title) else 'The ' || albums.title end,"
            "        jsonb_build_array(jsonb_build_object('name', artists.name, 'join_phrase', '')), %(now)s"
            + albums + " on conflict (mbid) do nothing", params)
        connection.execute(
            "insert into library.local_album_musicbrainz_releases (library_id, album_key, state, release_group_mbid,"
            " release_mbid, matcher_version, observed_at, match_quality, certainty_tier, uncertain_evidence)"
            " select albums.library_id, albums.album_key, 'release', md5('scan group' || albums.album_key)::uuid,"
            "        md5('scan' || albums.album_key)::uuid, 4, %(now)s, 'order_exact',"
            # The matcher holds back on every release but an "applied" album's: its album title waits for approval.
            "        case when albums.title not like 'applied %%' then 'cautious' end,"
            "        case when albums.title not like 'applied %%' then array['bonus_extras'] end"
            + albums + " on conflict (library_id, album_key) do nothing", params)
        if connection.execute("select 1 from integration.musicbrainz_releases where mbid = %s", (ONE_FILE,)).fetchone() is None:
            media = [_medium(1, *((f"Part {number}", "One File Artist") for number in (1, 2, 3)))]
            for track in media[0]["tracks"]:
                track["length"] = 200_000
            _store_release(connection, ONE_FILE, "One File Album", _credit("One File Artist"), media)
        connection.execute("delete from library.local_album_musicbrainz_releases where album_key = %s", (self.one_file_key,))
        _decide(connection, self.one_file_key, release=ONE_FILE, signals=("durations", "whole_release_in_one_file"))

    def _add_lookups(self, connection) -> None:
        """Every album has a finished lookup, each in a batch of its own: those of
        the queue artist's albums still show as cards, the rest were deleted. Jobs of every artist are done."""
        params = {"library_id": self.library_id, "base": NOW - timedelta(days=30)}
        connection.execute("delete from ops.musicbrainz_lookup_requests where library_id = %(library_id)s", params)
        connection.execute("delete from ops.musicbrainz_lookup_batches where library_id = %(library_id)s", params)
        connection.execute("delete from ops.metadata_enrichment_jobs where library_id = %(library_id)s", params)
        connection.execute(
            "insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, job_kind, reason, state, completed_at)"
            " select library_id, id, 'musicbrainz_album_releases', 'scan', 'succeeded', %(base)s"
            " from library.local_artists where library_id = %(library_id)s", params)
        connection.execute(
            """
            create temporary table scan_albums on commit drop as
            select albums.library_id, albums.artist_id, albums.album_key, artists.name = 'Queue Artist' as shown,
                   %(base)s + row_number() over (order by artists.name <> 'Queue Artist', albums.album_key)
                              * interval '1 second' as at
            from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
            where albums.library_id = %(library_id)s and (artists.name = 'Queue Artist' or artists.name like 'Artist %%')
            """, params)
        connection.execute(
            "insert into ops.musicbrainz_lookup_batches (library_id, started_at, finished_at, dismissed_at)"
            " select library_id, at, at, case when shown then null else at end from scan_albums")
        connection.execute(
            "insert into ops.musicbrainz_lookup_requests (library_id, target_kind, local_artist_id, album_key, mode,"
            " state, requested_at, batch_id, started_at, finished_at, outcome)"
            " select albums.library_id, 'album', albums.artist_id, albums.album_key, 'search', 'finished', at, batches.id,"
            " at, at, 'not_matched' from scan_albums albums join ops.musicbrainz_lookup_batches batches"
            " on batches.library_id = albums.library_id and batches.started_at = albums.at")
        self.batch_id = connection.execute(
            "select id from ops.musicbrainz_lookup_batches where dismissed_at is null order by started_at desc limit 1"
        ).fetchone()["id"]

    def _add_writes_and_listens(self, connection) -> None:
        """One recorded and undone tag write and one listen of every track; the selected write is not undone."""
        params = {"library_id": self.library_id, "account_id": self.actor.account_id, "now": NOW,
                  "track_id": self.track_id, "path": self.track_paths[0], "album_key": self.album_key}
        connection.execute("delete from library.musicbrainz_undone_writes where library_id = %(library_id)s", params)
        connection.execute("delete from library.musicbrainz_tag_writes where library_id = %(library_id)s", params)
        connection.execute(
            """
            with writes as (
              insert into library.musicbrainz_tag_writes (library_id, album_key, written_at)
              select library_id, album_key, %(now)s from library.local_albums where library_id = %(library_id)s
              returning id, library_id, album_key
            ), fields as (
              insert into library.musicbrainz_tag_write_fields (write_id, track_id, path, field, old_value, new_value)
              select writes.id, tracks.id, files.private_path, 'title', 'Old Title', 'Written Title'
              from writes join library.local_albums albums
                on albums.library_id = writes.library_id and albums.album_key = writes.album_key
              join library.local_tracks tracks on tracks.album_id = albums.id
              join library.local_track_files files on files.track_id = tracks.id
            )
            insert into library.musicbrainz_undone_writes (library_id, undo_ref, undone_at)
            select library_id, 'tags:' || id, %(now)s from writes where album_key <> %(album_key)s
            """, params)
        self.undo_ref = "tags:" + str(connection.execute(
            "select id from library.musicbrainz_tag_writes where library_id = %(library_id)s"
            " and album_key = %(album_key)s", params).fetchone()["id"])
        connection.execute(
            "insert into integration.listen_history (library_id, account_id, track_id, track_key, played_at, source_family,"
            " source_entry_id, scrobble_status) select tracks.library_id, %(account_id)s, tracks.id, files.private_path,"
            " %(now)s, 'runtime_listen_history_adapter', 'musicbrainz-scans-' || files.private_path, 'scrobbled'"
            " from library.local_tracks tracks join library.local_track_files files on files.track_id = tracks.id"
            " where tracks.library_id = %(library_id)s on conflict do nothing", params)

    def corrections(self):
        from music_app.services.musicbrainz_corrections_postgres import MusicBrainzCorrectionsPostgresRepository

        return MusicBrainzCorrectionsPostgresRepository(
            {"ALBUM_HAVEN_APP_DATABASE_URL": self.fixture.setup_url}, connect=isolatedPostgres._connect,
            on_change=lambda _keys: None)

    def _build_series_tree(self) -> None:
        from music_app.services import series_tree_projection

        with isolatedPostgres._connect(self.fixture.setup_url) as connection:
            while series_tree_projection.backfill_batch(connection, limit=500, observed_at=NOW) is not None:
                pass
            while series_tree_projection.drain(connection):
                pass

    def execute(self, sql: str, *params) -> None:
        with isolatedPostgres._connect(self.fixture.setup_url) as connection:
            connection.execute(sql, params)

    def json(self, method: str, path: str, *, expect=(200,), **options) -> dict[str, object]:
        _status, _headers, body = self.request(method, path, expect=expect, **options)
        return decode_json(body)


@pytest.fixture
def library(watcher_repair_inventory, tmp_path, monkeypatch):
    return _MusicBrainzLibrary(watcher_repair_inventory, tmp_path, monkeypatch)


# Playback ------------------------------------------------------------------------------------------------------------

def _claim(library) -> None:
    """A fresh playback claim of the selected track, whose listen the request then names by its reference. The listens
    this test's earlier requests recorded today are gone: a new listen is compared with its neighbours in time."""
    from music_app.services.playback_claims_postgres import PostgresPlaybackClaims

    library.execute("delete from integration.listen_history where account_id = %s and measurement_version is not null",
                    library.actor.account_id)
    library.execute("delete from app.playback_claims where account_id = %s", library.actor.account_id)
    # So is what they logged: each request also looks for one expired log row.
    library.execute("delete from ops.log_history_events where library_id = %s", library.actor.current_library_id)
    issued = library.json("POST", "/playback/refs", json_body={
        "protocol": 1, "prepare": False, "tracks": [{"clientKey": "1", "path": library.track_paths[0]}]})
    reference = issued["tracks"][0]["playbackRef"]
    claim = PostgresPlaybackClaims(
        {**library.app.state.config, **library.app.state.auth_policy_config}, connect=isolatedPostgres._connect).acquire(
        library.actor, client_id=CLIENT_ID, client_surface="private_web",
        track={"playbackRef": reference, "title": "01", "artist": "Selected Artist", "album": "Selected Album",
               "artworkUrl": None})
    library.state.update(reference=reference, claim=claim["claimToken"])


def _listen(library, *, finalized: bool = True) -> dict[str, object]:
    ended = datetime.now(timezone.utc)
    started = ended - timedelta(seconds=50)
    return {"playbackRef": library.state["reference"], "title": "01", "artist": "Selected Artist",
            "album": "Selected Album", "duration_seconds": 60, "started_at": started.isoformat(),
            "started_at_unix": int(started.timestamp()), "ended_at": ended.isoformat(),
            "measurement_version": "rendered-pcm-v1", "device_id": str(uuid4()), "session_id": str(uuid4()),
            "sequence": 1, "finalized": finalized, "measured_listened_seconds": 50, "max_measured_contiguous_seconds": 50,
            "total_listened_seconds": 50, "max_contiguous_seconds": 50, "completion_reason": "pagehide",
            "finished_fully": False, "skipped": True, "segments": [{"start_seconds": 0, "end_seconds": 50}]}


def _session(library, action: str, *, finalized: bool) -> None:
    answer = library.json("POST", f"/playback/session/{action}", json_body={
        **_listen(library, finalized=finalized), "clientId": CLIENT_ID, "claimToken": library.state["claim"]})
    assert answer["ok"] is True, answer


def _handoff(library) -> None:
    from music_app.services.auth_session_csrf import issue_session_csrf

    token = base64.urlsafe_b64encode(b"route-scans-handoff-token-000001").rstrip(b"=").decode()
    answer = library.json("POST", "/playback/state/handoff", headers={"origin": _ORIGIN}, json_body={
        "protocol": 1, "clientId": CLIENT_ID, "claimToken": library.state["claim"],
        "handoff": {"id": str(uuid4()), "token": token}, "completion": _listen(library),
        "csrf_token": issue_session_csrf("s" * 43, library.app.state.auth_policy_config)})
    assert answer["staged"] is True


# Data corrections ----------------------------------------------------------------------------------------------------

_EDITS = "/api/musicbrainz/corrections/edits"


def _album_row(library) -> dict[str, object]:
    detail = library.json("GET", "/api/musicbrainz/corrections", query={"album_key": library.album_key})["correction"]
    row = next(row for row in detail["corrections"] if row["field"] == "album")
    return {"album_key": library.album_key, **{name: row.get(name) or 0 for name in ("disc_number", "track_number")},
            **{name: row[name] for name in ("field", "current_value", "proposed_value")}}


def _pick_waiting_row(library) -> None:
    library.state["row"] = _album_row(library)
    library.request("POST", "/api/musicbrainz/corrections/rows/unapprove",
                    json_body={"section": "review", "rows": [library.state["row"]]})


def _approve(library) -> None:
    decided = library.json("POST", "/api/musicbrainz/corrections/rows/approve",
                           json_body={"section": "review", "rows": [library.state["row"]]})
    assert decided == {"decided": 1}


def _applied_again(library) -> None:
    """The queue as before anything was decided: the rows an earlier Clear applied took out are listed again, and the
    row an earlier request approved, at the other size too, waits again."""
    with isolatedPostgres._connect(library.fixture.setup_url) as connection, connection.transaction():
        changed = {row["album_key"] for table in ("clears", "decisions") for row in connection.execute(
            f"delete from library.local_album_musicbrainz_correction_{table} returning album_key").fetchall()}
        library.corrections()._store_derived(connection, sorted(changed))
        # As the background leaves them after a decision: one row for each of the states' totals.
        library.corrections()._fold_state_counts(connection)


def _clear(library) -> None:
    # The album in one file has an applied row too: its CUE sheet, which waits for no approval.
    assert library.json("POST", "/api/musicbrainz/corrections/clear-applied", json_body={})["cleared"] == APPLIED + 1


def _waiting_kind(library) -> None:
    kinds = library.json("GET", _EDITS, query={"section": "review"})["kinds"]
    library.state["kind"] = max(kinds, key=lambda kind: kind["albums"])["kind"]


def _queue_pages(library) -> None:
    query = {"section": "review", "limit": "50"}
    first = library.json("GET", f"{_EDITS}/{library.state['kind']}", query=query)
    second = library.json("GET", f"{_EDITS}/{library.state['kind']}", query={**query, "after": first["next_after"]})
    assert first["albums"] and second["albums"] and first["albums"] != second["albums"]


def _filter_counts(library) -> None:
    found = library.json("GET", "/api/musicbrainz/corrections/edits/filter")
    assert found["ready"] is True and found["counts"]


def _flat_pages(library) -> None:
    first = library.json("GET", "/api/musicbrainz/corrections/flat", query={"limit": "50"})
    second = library.json("GET", "/api/musicbrainz/corrections/flat", query={"limit": "50", "after": first["next_after"]})
    assert first["albums"] and second["albums"]
    assert not {album["album_key"] for album in first["albums"]} & {album["album_key"] for album in second["albums"]}


def _correction_pages(library) -> None:
    first = library.json("GET", "/api/musicbrainz/corrections/albums", query={"offset": "0", "limit": "50"})
    second = library.json("GET", "/api/musicbrainz/corrections/albums",
                          query={"offset": "50", "limit": "50", "after": first["next_after"]})
    assert len(first["items"]) == len(second["items"]) == 50
    assert not {item["key"] for item in first["items"]} & {item["key"] for item in second["items"]}


# Lookups -------------------------------------------------------------------------------------------------------------

def _lookup_cards(library) -> None:
    assert len(library.json("GET", "/api/musicbrainz/lookups")["batches"]) == 20


def _no_lookup_yet(library) -> None:
    library.execute("delete from ops.musicbrainz_lookup_requests where album_key = %s", library.album_key)
    library.execute("delete from ops.metadata_enrichment_jobs where local_artist_id = %s and state = 'queued'",
                    library.artist_id)


def _search(library) -> None:
    started = library.json("POST", "/api/musicbrainz/lookups", expect=(202,), json_body={
        "target_kind": "album", "album_key": library.album_key})
    assert started["state"] == "running"


# Album identity ------------------------------------------------------------------------------------------------------

def _undecided(library) -> None:
    from music_app.services.musicbrainz_enrichment_postgres import MusicBrainzEnrichmentPostgresRepository

    library.execute("delete from library.local_album_artist_identities where album_key = %s", library.split_key)
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        album = connection.execute("select id, artist_id from library.local_albums where album_key = %s",
                                   (library.split_key,)).fetchone()
    MusicBrainzEnrichmentPostgresRepository(
        library.app.state.config, connect=isolatedPostgres._connect).record_automatic_outcome(
        local_artist_id=album["artist_id"], state="per_album", artist=None, confidence=1, observed_at=NOW,
        evidence_summary="Your albums belong to 2 MusicBrainz artists.", identity_artists=ARTISTS, album_identities=[],
        album_suggestions=[_suggestion(album["id"])], album_suggestions_unchecked=[])


def _assign(library) -> None:
    assert library.json("PUT", "/api/musicbrainz/albums/artist", json_body={
        "album_key": library.split_key, "artist_mbid": GERMAN}) == {"assigned": True}


_INFO = "/api/musicbrainz/albums/identity"


def _unlinked(library) -> None:
    library.execute("delete from library.local_album_musicbrainz_releases where album_key = %s", library.info_key)
    library.execute("delete from library.local_album_artist_identities where album_key = %s", library.info_key)
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:  # each save moves the album to its band
        unfile_album(connection, library.library_id, library.info_key)
    library.state["revision"] = library.json("GET", _INFO, query={"album_key": library.info_key})["revision"]


def _save_identity(library) -> None:
    assert library.json("PUT", _INFO, json_body={
        "album_key": library.info_key, "revision": library.state["revision"], "reference": INFO_RELEASE}) == {"status": "saved"}


def _linked(library) -> None:
    """The album is linked, and its few identity and artist rows have statistics at both sizes: the planner's own
    index lookups for them are counted too."""
    _unlinked(library)
    _save_identity(library)
    isolatedPostgres.settle_maintenance(library.fixture.setup_url)


def _verify_identity(library) -> None:
    answer = library.json("POST", f"{_INFO}/verify", json_body={"album_key": library.info_key, "reference": INFO_RELEASE})
    assert answer["status"] == "ok" and answer["credits"][0]["artist_mbid"] == BAND


def _new_album(library) -> None:
    answer = library.json("GET", "/api/musicbrainz/albums/new-album-check",
                          query={"album_key": library.album_key, "title": "An Unheard Title"})
    assert answer["new_album"] is True and answer["checked"] in {"stored", "musicbrainz"}


# The page of an album, and the source of its tags ----------------------------------------------------------------------

_PAGE, _TAG_SOURCE = f"{_INFO}/web-page", f"{_INFO}/web-page/tag-source"
_PAGE_URL = "https://www.example.org/releases/info-album"
# The first title lacks a letter: the page proves the album, and that one change of a tag waits for approval. (A title in
# capitals alone proposes nothing.)
_PAGE_TEXT = ("Info Artist - Info Album\n1. Harbour Lghts 3:21\n2. Tidewater 3:22\n3. Cold Front 3:23\n"
              "Label: Lantern Records\n")


def _settle_albums(library) -> None:
    """``settle_maintenance`` for the tables these setups write alone: those with rows of albums, and the counts of corrections.
    A setup runs twice for each route and library size, and the whole database takes seconds each time."""
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.autocommit = True
        tables = [row["name"] for row in connection.execute(
            "select distinct tables.oid::regclass::text as name from pg_class tables"
            " join pg_namespace schemas on schemas.oid = tables.relnamespace and schemas.nspname = 'library'"
            " left join pg_attribute columns on columns.attrelid = tables.oid and columns.attname in ('album_key', 'album_id')"
            " where tables.relkind = 'r' and (columns.attname is not null or tables.relname like 'musicbrainz_correction%')"
            " order by 1").fetchall()]
        connection.execute(f"vacuum (analyze) {', '.join(tables)}")


def _no_page(library) -> None:
    """The album has no release, no page, no source of its tags and nothing decided; its page opens from a double."""
    _unlinked(library)
    for table in ("web_release_pages", "album_page_requests", "album_tag_sources", "local_album_musicbrainz_correction_decisions"):
        library.execute(f"delete from library.{table} where album_key = %s", library.info_key)
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        album = connection.execute("select id from library.local_albums where album_key = %s", (library.info_key,)).fetchone()
    library.corrections().refresh(album_ids=[album["id"]], observed_at=NOW)  # Nothing of an earlier page is left.
    library.app.state.album_web_page_reader = lambda _url: (_PAGE_TEXT, None)


def _without_page(library) -> None:
    _no_page(library)
    _settle_albums(library)


def _connect_page(library) -> None:
    assert library.json("PUT", _PAGE, json_body={"album_key": library.info_key, "url": _PAGE_URL}) == {"status": "saved"}


def _with_page(library) -> None:
    _no_page(library)
    _connect_page(library)
    _settle_albums(library)


def _read_identity(library) -> None:
    answer = library.json("GET", _INFO, query={"album_key": library.info_key})
    assert [resource["url"] for resource in answer["resources"]] == [_PAGE_URL], answer


def _read_page(library) -> None:
    answer = library.json("GET", _PAGE, query={"album_key": library.info_key})
    assert (answer["connected"]["url"], [resource["url"] for resource in answer["resources"]]) == (_PAGE_URL, [_PAGE_URL]), answer


def _verify_page(library) -> None:
    answer = library.json("POST", f"{_PAGE}/verify", json_body={"album_key": library.info_key, "url": _PAGE_URL})
    assert (answer["outcome"], answer["proves_album"]) == ("fits", True), answer


def _paste_page(library) -> None:
    answer = library.json("POST", f"{_PAGE}/paste", json_body={
        "album_key": library.info_key, "url": _PAGE_URL, "text": _PAGE_TEXT})
    assert answer == {"status": "saved", "message": None}


def _connect_and_take_off(library) -> None:
    """Both things the route does: the page is connected, and then taken off, which queues the album for a new look."""
    _connect_page(library)
    assert library.json("PUT", _PAGE, json_body={"album_key": library.info_key, "refuse": _PAGE_URL}) == {"status": "saved"}


def _read_tag_source(library) -> None:
    answer = library.json("GET", _TAG_SOURCE, query={"album_key": library.info_key, "source": "web", "reference": _PAGE_URL})
    assert answer["can"] is True and answer["fit"]["files"] == len(INFO_TRACKS), answer


def _save_tag_source(library) -> None:
    answer = library.json("PUT", _TAG_SOURCE, json_body={
        "album_key": library.info_key, "source": "web", "reference": _PAGE_URL})
    assert answer["status"] == "saved" and answer["approved"] >= 1, answer


# Files ---------------------------------------------------------------------------------------------------------------

def _history_undo(library) -> None:
    shown = library.json("GET", "/api/musicbrainz/corrections/history/undo", query={"undo_ref": library.undo_ref})
    assert shown["state"] == "ready", shown


def _undecided_one_file(library) -> None:
    library.execute("delete from library.local_album_musicbrainz_correction_decisions where album_key = %s",
                    library.one_file_key)


def _split_plan(library) -> None:
    plan = library.json("GET", "/api/musicbrainz/corrections/split-plan", query={"album_key": library.one_file_key})
    assert len(plan["parts"]) == 3


def _convert_plan(library) -> None:
    plan = library.json("GET", "/api/musicbrainz/corrections/convert-plan", query={"album_key": library.rare_key})
    assert [file["new_name"] for file in plan["files"]] == ["01.flac", "02.flac"], plan


def _written_cue(library) -> None:
    sheet, content = Path(library.one_file).with_suffix(".cue"), b'FILE "one file.flac" WAVE\r\n'
    sheet.write_bytes(content)
    library.execute(
        "insert into library.musicbrainz_written_cue_sheets (library_id, album_key, cue_path, audio_path, content,"
        " content_sha256, tracks, root_id, root_path, written_at)"
        " select %s, %s, %s, %s, %s, %s, %s, coalesce(nullif(roots.metadata ->> 'root_id', ''), roots.id::text),"
        "        roots.root_path, now()"
        " from library.local_track_files files join library.library_roots roots on roots.id = files.library_root_id"
        " where files.private_path = %s"
        " on conflict (library_id, album_key, cue_path) do nothing",
        library.library_id, library.one_file_key, str(sheet), library.one_file, content,
        hashlib.sha256(content).hexdigest(), json.dumps([
            {"disc_number": 1, "track_number": number, "title": f"Part {number}", "artist": "", "length_ms": 200_000}
            for number in (1, 2, 3)]), library.one_file)


def _undo_cue(library) -> None:
    # As the Edits Queue page sends it: with the name of the file its row shows.
    assert library.json("POST", "/api/musicbrainz/corrections/written-cue/undo",
                        json_body={"album_key": library.one_file_key, "part": 0,
                                   "file": Path(library.one_file).name}) == {"undone": True}
    assert not Path(library.one_file).with_suffix(".cue").exists()


def _combinable(library) -> None:
    from music_app.services.duplicate_copy_review import DuplicateCopyReferenceService

    paths = library.combined[library.combine_uses]
    library.combine_uses += 1
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        key = connection.execute(
            "select albums.album_key from library.local_track_files files join library.local_tracks tracks"
            " on tracks.id = files.track_id join library.local_albums albums on albums.id = tracks.album_id"
            " where files.private_path = %s", (paths[0],)).fetchone()["album_key"]
    library.state["combine"] = {"confirmed": True, "album_key": key, "keep_ref": DuplicateCopyReferenceService(
        library.app.state.auth_policy_config).issue(library_id=library.library_id, album_key=key, paths=[paths[0]])}


def _combine(library) -> None:
    assert library.json("POST", "/utilities/problematic-files/album-combine", json_body=library.state["combine"])["moved"] == 1


# Series --------------------------------------------------------------------------------------------------------------

def _series_tree(library) -> None:
    (series,) = library.json("GET", "/series-tree")["series_sidebar"]
    assert series["mbid"] == SERIES and series["count"] > library.album_count


# Artist info ---------------------------------------------------------------------------------------------------------

_BIOGRAPHY_ARTIST = "00000000-0000-4000-8000-0000000000f3"


def _biographies(library) -> None:
    """Every artist has a biography's facts: the selected one is matched, "Split Artist" is split per album, and of
    the other artists, which grow with the library, half are matched and half are split."""
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        params = {"library_id": library.library_id, "selected": _BIOGRAPHY_ARTIST, "split": GERMAN, "now": NOW}
        connection.execute(
            "insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, area_name, refreshed_at)"
            " values (%(selected)s, 'Selected Artist', 'Selected Artist', null, %(now)s),"
            " (%(split)s, 'Split Artist', 'Split Artist', 'Springfield', %(now)s) on conflict (mbid) do update"
            " set area_name = excluded.area_name", params)
        connection.execute(
            "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
            " decision_source, evidence_summary) select library_id, id,"
            " case when decided.matched then %(selected)s::uuid end,"
            " case when decided.matched then 'matched' else 'per_album' end, 'automatic', 'scan'"
            " from library.local_artists cross join lateral (select name = 'Selected Artist' or"
            " (name like 'Artist %%' and right(name, 1) in ('0', '2', '4', '6', '8')) as matched) decided"
            " where library_id = %(library_id)s and (name in ('Selected Artist', 'Split Artist') or name like 'Artist %%')"
            " on conflict (library_id, local_artist_id) do update set artist_mbid = excluded.artist_mbid,"
            " state = excluded.state", params)
        connection.execute(
            "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
            " select albums.library_id, albums.album_key, %(split)s, 5 from library.local_albums albums"
            " join library.local_artist_musicbrainz_matches matches"
            " on matches.library_id = albums.library_id and matches.local_artist_id = albums.artist_id"
            " where albums.library_id = %(library_id)s and matches.state = 'per_album' on conflict do nothing", params)
        connection.execute(
            "insert into integration.artist_biographies (subject_kind, subject_id, body, source, title, url, language,"
            " license, license_url, read_at, checked_at)"
            " select 'musicbrainz', known.mbid, known.body, 'wikipedia', 'Invented', 'https://en.wikipedia.org/wiki/Invented',"
            " 'en', 'CC BY-SA 4.0', 'https://creativecommons.org/licenses/by-sa/4.0/', %(now)s, %(now)s"
            " from (select %(selected)s::text as mbid, 'The selected one.' as body union all"
            " select %(split)s::text, 'The one from Springfield.' union all"
            " select ('00000000-0000-4000-9000-' || lpad(id::text, 12, '0')), 'Another one.' from library.local_artists"
            " where library_id = %(library_id)s and name like 'Artist %%') known"
            " on conflict (subject_kind, subject_id) do update set body = excluded.body, source = excluded.source,"
            " title = excluded.title, url = excluded.url, language = excluded.language, license = excluded.license,"
            " license_url = excluded.license_url, read_at = excluded.read_at, checked_at = excluded.checked_at", params)
    isolatedPostgres.settle_maintenance(library.fixture.setup_url)


def _read_biographies(library) -> None:
    """By the artist's name, and by the label of one of the artists that share a name."""
    for artist, body in (("Selected Artist", "The selected one."),
                         ("Split Artist (Springfield)", "The one from Springfield.")):
        answer = library.json("GET", "/api/artists/biography", query={"artist": artist})
        assert answer["biography"] and answer["biography"]["text"] == body, (artist, answer)


# Cover Look Up -------------------------------------------------------------------------------------------------------

_COVER_TASK = "/utilities/cover-lookup/task"


def _finished_cover_search(library) -> None:
    """One finished search of the selected album, the only one at both library sizes, in the store and in this process."""
    from music_app.services.cover_lookup_tasks import reset_cover_lookup_runtime_state

    reset_cover_lookup_runtime_state()
    library.execute("delete from ops.cover_lookup_tasks")
    library.state["cover_task"] = _add_remote(library)


def _finished_and_acted_on(library) -> None:
    _finished_cover_search(library)
    _mark_acted_on(library)


def _mark_acted_on(library) -> None:
    task_id = library.state["cover_task"]
    answer = library.json("POST", f"{_COVER_TASK}/{task_id}/mark-action-taken")
    assert answer["task"]["id"] == task_id and [task["id"] for task in answer["tasks"]] == [task_id], answer


def _clear_cover_task(library) -> None:
    answer = library.json("POST", f"{_COVER_TASK}/{library.state['cover_task']}/clear")
    assert (answer["removed_count"], answer["tasks"]) == (1, []), answer


def _clear_completed_cover_tasks(library) -> None:
    answer = library.json("POST", "/utilities/cover-lookup/tasks/clear-completed", json_body={})
    assert (answer["removed_count"], answer["tasks"]) == (1, []), answer


def _covers_are_checked(library) -> None:
    """The switch is on and the server has a key, an invented one: the route only puts the album first in line, and
    no worker runs in this app."""
    library.app.state.config.update(ALBUM_HAVEN_CLAUDE_API_KEY_1="invented", MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED=True)
    library.execute("insert into app.cover_check_settings (enabled, approved_at, album_limit, cost_limit_usd)"
                    " values (true, now(), 1, 1) on conflict (singleton) do update set enabled = excluded.enabled,"
                    " approved_at = excluded.approved_at, album_limit = 1, album_count = 0, cost_limit_usd = 1, used_up = null")
    library.execute("update library.album_cover_states set state = 'confirmed', priority = 1 where album_id = %s", library.album_id)


def _check_cover(library) -> None:
    assert library.json("POST", "/utilities/cover-lookup/check", json_body={"album": library.album_payload()}) == {"ok": True}


def _every_cover_was_changed(library) -> None:
    """Every album has one cover the app changed by itself: the list grows with the library, a page of it does not."""
    library.execute("delete from library.album_cover_changes where library_id = %s", library.library_id)
    library.execute("insert into library.album_cover_changes (library_id, album_id, kind, reason, kept_cover_path, new_cover_path)"
                    " select library_id, id, 'recorded_later', 'Replaced by the cover check.', 'kept', 'new'"
                    " from library.local_albums where library_id = %s", library.library_id)


def _read_cover_changes(library) -> None:
    page = library.json("GET", "/utilities/cover-lookup/changes", query={"limit": 10})
    assert len(page["changes"]) == 10 and page["next_before"] == page["changes"][-1]["id"]


def _every_artist_on_discogs(library) -> None:
    """Every artist has its Discogs identity, whose own page lists two members no local artist is. The selected
    artist lists three members and an alias, and one sibling's page names it as a member of that band."""
    params = {"library_id": library.library_id, "artist_id": library.artist_id, "now": NOW}
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.execute(
            "insert into integration.discogs_artists (id, name, aliases, relationships_read_at, refreshed_at)"
            " select 1000000 + id, name, case when id = %(artist_id)s"
            "        then '[{\"id\": 7, \"name\": \"Selected Alias\"}]'::jsonb else '[]'::jsonb end, %(now)s, %(now)s"
            " from library.local_artists where library_id = %(library_id)s on conflict (id) do nothing", params)
        connection.execute(
            "insert into library.local_artist_discogs_identities (library_id, local_artist_id, state, discogs_artist_id,"
            " source, observed_at) select library_id, id, 'found', 1000000 + id, 'musicbrainz_relationship', %(now)s"
            " from library.local_artists where library_id = %(library_id)s on conflict do nothing", params)
        connection.execute(
            "insert into integration.discogs_artist_relationships (discogs_artist_id, kind, related_discogs_artist_id,"
            " name, active, position) select 1000000 + artists.id, 'member', 100000000 + artists.id * 10 + number,"
            "        'Member ' || number, number < 3, number"
            " from library.local_artists artists cross join generate_series(1, 3) number"
            " where artists.library_id = %(library_id)s and (number < 3 or artists.id = %(artist_id)s)"
            " on conflict do nothing", params)
        connection.execute(
            "insert into integration.discogs_artist_relationships (discogs_artist_id, kind, related_discogs_artist_id,"
            " name, active, position) select 1000000 + id, 'member', 1000000 + %(artist_id)s, 'Selected Artist', true, 3"
            " from library.local_artists where library_id = %(library_id)s and name = 'Artist 0000'"
            " on conflict do nothing", params)
    isolatedPostgres.settle_maintenance(library.fixture.setup_url)


def _artist_relationships(library) -> None:
    answer = library.json("GET", "/api/discogs/artists/relationships", query={"artist": "Selected Artist"})["discogs"]
    assert {item["kind"]: item["names"] for item in answer["lists"]} == {
        "members": ["Member 1", "Member 2"], "former_members": ["Member 3"], "groups": ["Artist 0000"],
        "aliases": ["Selected Alias"]}, answer


# Album types and subsections ------------------------------------------------------------------------------------------

def _customized(library) -> None:
    """Every sibling artist has a subsection with its album. The user chose a type for the undecided album, the only
    one of its artist, whose layout starts again; the selected album's type is unknown."""
    artist = "select artist_id from library.local_albums where album_key = %s"
    library.execute("delete from library.artist_section_layouts where local_artist_id = (" + artist + ")", library.split_key)
    library.execute("delete from library.local_album_type_choices where album_id = %s",
                    library.album_id)
    library.execute(
        "insert into library.local_album_type_choices (album_id, album_type) select id, 'live'"
        " from library.local_albums where album_key = %s on conflict do nothing", library.split_key)
    library.execute(
        "insert into library.artist_section_layouts (library_id, local_artist_id, revision) select library_id, id, 1"
        " from library.local_artists where library_id = %s and name like 'Artist %%' on conflict do nothing",
        library.library_id)
    library.execute(
        "insert into library.artist_subsections (library_id, local_artist_id, parent_section, name)"
        " select library_id, local_artist_id, 'live', 'Tours' from library.artist_section_layouts"
        " where library_id = %s on conflict do nothing", library.library_id)
    library.execute(
        "insert into library.artist_subsection_albums (library_id, local_artist_id, release_key, subsection_id)"
        " select sections.library_id, sections.local_artist_id, 'album:' || albums.id, sections.id"
        " from library.artist_subsections sections join library.local_albums albums"
        " on albums.artist_id = sections.local_artist_id where sections.library_id = %s on conflict do nothing",
        library.library_id)
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        album = connection.execute("select id, artist_id from library.local_albums where album_key = %s",
                                   (library.split_key,)).fetchone()
    library.state.update(split_artist=album["artist_id"], split_release=f"album:{album['id']}")
    isolatedPostgres.settle_maintenance(library.fixture.setup_url)


def _choose_types(library) -> None:
    """One type chosen and one taken back; the album that loses its choice waits for its lookup again."""
    (chosen,) = library.json("PUT", "/api/library/album-types", json_body={
        "albums": {library.album_key: "live", library.split_key: None}})["albums"].items()
    assert chosen[0] == library.album_key and (chosen[1]["type_key"], chosen[1]["type_chosen"]) == ("live", True)


def _save_sections(library, revision, sections, albums) -> dict[str, object]:
    return library.json("PUT", "/api/library/artist-sections", json_body={
        "artist_id": library.state["split_artist"], "revision": revision, "sections": sections,
        "albums": albums})["artist_sections"]


def _sectioned(library) -> None:
    """The artist has two subsections: one holds its album and a release the library no longer has."""
    _customized(library)
    layout = _save_sections(library, 0, [{"id": "a", "parent": "live", "name": "Tours"},
                                         {"id": "b", "parent": "live", "name": "Radio"}],
                            {library.state["split_release"]: "a"})
    library.execute(
        "insert into library.artist_subsection_albums (library_id, local_artist_id, release_key, subsection_id)"
        " select library_id, local_artist_id, 'album:gone', subsection_id from library.artist_subsection_albums"
        " where local_artist_id = %s", library.state["split_artist"])
    library.state["sections"] = {section["name"]: section["id"] for section in layout["sections"]}
    isolatedPostgres.settle_maintenance(library.fixture.setup_url)


def _change_sections(library) -> None:
    """One subsection renamed, one removed, one added; one album moved to the new one, one taken out."""
    release = library.state["split_release"]
    layout = _save_sections(library, 1, [{"id": library.state["sections"]["Tours"], "parent": "live", "name": "Stages"},
                                         {"id": "c", "parent": "live", "name": "Festivals"}],
                            {release: "c", "album:gone": None})
    ids = {section["name"]: section["id"] for section in layout["sections"]}
    assert set(ids) == {"Stages", "Festivals"} and layout["albums"] == {release: ids["Festivals"]}


# Contributions -------------------------------------------------------------------------------------------------------

_CONTRIBUTIONS = "/api/contributions"
_FLAG_SQL = """
    insert into library.musicbrainz_contribution_flags (library_id, target_kind, local_artist_id, album_key, source, reason,
                                                        provider)
    select targets.library_id, targets.kind, targets.artist_id, targets.album_key, 'automatic', 'missing_from_musicbrainz',
           'musicbrainz'
    from (select library_id, 'album' as kind, null::bigint as artist_id, album_key from library.local_albums
          union all select library_id, 'artist', id, null from library.local_artists) targets
    where targets.library_id = %s and not exists (
      select 1 from library.musicbrainz_contribution_flags flags
      where flags.library_id = targets.library_id and flags.reason = 'missing_from_musicbrainz'
        and flags.album_key is not distinct from targets.album_key
        and flags.local_artist_id is not distinct from targets.artist_id)
"""


def _everything_is_missing(library) -> None:
    """Every album and every artist of the library is flagged as missing from MusicBrainz, so the list grows with the
    library; the selected album's and its artist's items are new, as before anyone opened them."""
    library.execute(_FLAG_SQL, library.library_id)
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        listed = connection.execute(
            "select count(*) as n from library.musicbrainz_contribution_items where library_id = %s and is_open",
            (library.library_id,)).fetchone()["n"]
        assert listed > library.album_count, listed
        items = connection.execute(
            "update library.musicbrainz_contribution_items set lookup_wanted = false, lookup_due_at = null"
            " where library_id = %s and (album_id = %s and kind = 'add_release'"
            " or local_artist_id = %s and kind = 'add_artist') returning id, kind",
            (library.library_id, library.album_id, library.artist_id)).fetchall()
        connection.execute("delete from library.musicbrainz_contribution_work where item_id = any(%s)",
                           ([item["id"] for item in items],))
    library.state["contributions"] = {item["kind"]: item["id"] for item in items}
    assert set(library.state["contributions"]) == {"add_release", "add_artist"}, items


def _read_contributions(library) -> None:
    """An album's draft and an artist's: the two readings of one item."""
    for kind, named in (("add_release", "Selected Album"), ("add_artist", "Selected Artist")):
        item = library.json("GET", f"{_CONTRIBUTIONS}/{library.state['contributions'][kind]}")
        assert (item["kind"], item["state"]) == (kind, "new") and named in item["title"] and item["draft"], item


def _submit_contributions(library) -> None:
    """The user's word that both were submitted: each queues its own lookup."""
    for kind in ("add_release", "add_artist"):
        item = library.json("PUT", f"{_CONTRIBUTIONS}/{library.state['contributions'][kind]}/state",
                            json_body={"state": "submitted", "fields": ["title"]})
        assert (item["kind"], item["state"], item["view"]) == (kind, "submitted", "submitted"), item


# Song pages ----------------------------------------------------------------------------------------------------------

def _songs_identified(library) -> None:
    """Every track is a recording of its own that performs a work of its own; every album has asked for tag proposals
    and holds an inferred work link with its flag. One other album has the song the selected track is corrected to,
    as a recording MusicBrainz links to no work."""
    from music_app.services.track_identity_postgres import WORK_LINK_MISSING

    if library.state.pop("song_corrected", False):
        with isolatedPostgres._connect(library.fixture.setup_url) as connection:
            inferred = connection.execute("select work_mbid::text as work from library.inferred_recording_works"
                                          " where recording_mbid = %s", (recording_id(2),)).fetchone()
        assert inferred == {"work": work_id(1)}, "the correction did not reach the song's other recording"
    mirror = SongsMirror()
    suite = work(2, "Harbour Suite")
    mirror.add("recording", recording(1, "Harbour Song", works=[
        work(1, "Harbour Song", relations=[relation("parts", "work", suite, direction="backward")])]))
    library.app.state.song_pages_client = mirror.client
    params = {"library_id": library.library_id, "now": NOW, "band": SONG_BAND, "other": recording_id(2)}
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        connection.execute(
            """
            create temporary table scan_songs on commit drop as
            select tracks.id as track_id, tracks.album_id, albums.album_key,
                   case when albums.title = 'Album 0000' then %(other)s::uuid
                        else md5('scan recording' || tracks.id)::uuid end as recording_mbid,
                   case when albums.title <> 'Album 0000' then md5('scan work' || tracks.id)::uuid end as work_mbid
            from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id
            where tracks.library_id = %(library_id)s
            """, params)
        connection.execute(
            "insert into integration.musicbrainz_recordings (mbid, title, title_key, length_ms, artist_mbid,"
            " works_checked_at, refreshed_at) select recording_mbid,"
            " case when work_mbid is null then 'Harbour Song' else 'Song ' || track_id end,"
            " case when work_mbid is null then 'harbour song' else 'song ' || track_id end, 200000,"
            " case when work_mbid is null then %(band)s::uuid else md5('scan band' || album_id)::uuid end, %(now)s, %(now)s"
            " from scan_songs on conflict (mbid) do nothing", params)
        connection.execute(
            "insert into integration.musicbrainz_works (mbid, title, refreshed_at) select work_mbid, 'Work ' || track_id,"
            " %(now)s from scan_songs where work_mbid is not null on conflict (mbid) do nothing", params)
        connection.execute(
            "insert into integration.musicbrainz_recording_works (recording_mbid, work_mbid)"
            " select recording_mbid, work_mbid from scan_songs where work_mbid is not null on conflict do nothing")
        connection.execute(
            "insert into library.local_track_identities (track_id, library_id, state, recording_mbid, matcher_version,"
            " observed_at) select track_id, %(library_id)s, 'matched', recording_mbid, 1, %(now)s from scan_songs"
            " on conflict (track_id) do nothing", params)
        connection.execute(
            "insert into library.inferred_recording_works (library_id, recording_mbid, work_mbid, basis,"
            " evidence_recording_mbid, evidence_count, inferred_at) select %(library_id)s, recording_mbid, work_mbid,"
            " array['same_artist', 'same_title'], recording_mbid, 1, %(now)s from scan_songs where work_mbid is not null"
            " on conflict do nothing", params)
        connection.execute(
            "insert into library.track_identity_tag_requests (album_id, library_id, requested_at)"
            " select distinct album_id, %(library_id)s::bigint, %(now)s::timestamptz from scan_songs on conflict do nothing",
            params)
        connection.execute(
            "insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)"
            " select distinct %(library_id)s::bigint, 'album', album_key, 'automatic', %(reason)s from scan_songs"
            " on conflict (library_id, album_key, source, reason) where target_kind = 'album' do nothing",
            {**params, "reason": WORK_LINK_MISSING})
    isolatedPostgres.settle_maintenance(library.fixture.setup_url)


def _propose_song_tags(library) -> None:
    assert library.json("POST", f"/api/songs/{library.track_id}/tag-proposals") == {"status": "requested"}


def _read_song(library) -> None:
    page = library.json("GET", f"/api/songs/{library.track_id}")
    assert page["recording"] and page["works"]


def _correct_song(library) -> None:
    """The owner names the track's recording, then takes the choice back: the route's two requests."""
    path = f"/api/songs/{library.track_id}/recording"
    assert library.json("PUT", path, json_body={"recording": recording_id(1)}) == {"status": "saved"}
    assert library.json("PUT", path, json_body={"clear": True}) == {"status": "saved"}
    library.state["song_corrected"] = True


@contextmanager
def _providers_that_never_answer(library):
    """Every provider address of the configuration names a local port that is open and says nothing. Yields the
    connections made to it: a caller that swallows a provider's failure is still seen."""
    from config import Config

    reached: list[object] = []
    with socket.create_server(("127.0.0.1", 0)) as server:
        def listen() -> None:
            while True:
                try:
                    reached.append(server.accept()[0])
                except OSError:  # closed below
                    return

        address = f"http://127.0.0.1:{server.getsockname()[1]}"
        names = [name for name in dir(Config) if name.endswith(("_BASE_URL", "_API_ROOT"))
                 and str(getattr(Config, name) or "").startswith("https://")]
        assert {"MUSICBRAINZ_BASE_URL", "DISCOGS_API_BASE_URL"} <= set(names), names
        with library.monkeypatch.context() as patch:
            for name in names:
                patch.setattr(Config, name, address)
                patch.setitem(library.app.state.config, name, address)
            thread = threading.Thread(target=listen, daemon=True)
            thread.start()
            # The port does count: one connection of the test's own.
            socket.create_connection(server.getsockname(), timeout=5).close()
            while not reached:
                time.sleep(0.01)
            reached.pop().close()
            try:
                yield reached
            finally:
                # Wakes the waiting accept, which closing alone does not do everywhere.
                seen = len(reached)
                socket.create_connection(server.getsockname(), timeout=5).close()
                while len(reached) == seen:
                    time.sleep(0.01)
                reached.pop().close()
    thread.join(timeout=5)
    for connection in reached:
        connection.close()


def test_opening_a_contribution_from_problematic_files_asks_no_outside_service(library):
    """What the click on Add or Fix waits for: the album's or the artist's rows, then the one row's draft. Neither
    reaches a provider, whatever became of the answer."""
    library.grow(SMALL)
    _everything_is_missing(library)
    with _providers_that_never_answer(library) as reached:
        for kind, query in (("add_release", {"album_key": library.album_key}),
                            ("add_artist", {"local_artist_id": str(library.artist_id)})):
            counts = OperationCounts()
            with counting_postgres(library.monkeypatch, counts):
                items = library.json("GET", f"{_CONTRIBUTIONS}/about", query=query)["items"]
            print(f"contributions_about ({kind}) at {SMALL} albums: scanned_rows={counts.scanned_rows} "
                  f"sql_statements={counts.sql_statements}; largest reads: {largest_reads(counts)}")
            assert library.state["contributions"][kind] in [item["id"] for item in items], items
        _read_contributions(library)
        settle_background_writes()
        assert reached == []


_RETURN_KEY, _MADE = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def _opened_with_a_return_address(library) -> None:
    """The selected album's item was opened on MusicBrainz with a return key, and no lookup of the library waits or
    runs."""
    _everything_is_missing(library)
    library.json("PUT", f"{_CONTRIBUTIONS}/{library.state['contributions']['add_release']}/state",
                 json_body={"state": "opened", "fields": ["title"], "return_key": _RETURN_KEY})
    library.execute("delete from ops.musicbrainz_lookup_requests where library_id = %s and state <> 'finished'",
                    library.library_id)


def _return_from_musicbrainz(library) -> None:
    """MusicBrainz sends the browser back with the release it made: kept, and asked for later."""
    item = library.state["contributions"]["add_release"]
    library.request("GET", f"{_CONTRIBUTIONS}/{item}/returned/{_RETURN_KEY}", expect=(303,),
                    query={"release_mbid": _MADE})
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        kept = connection.execute(
            "select work.state, work.returned_mbid::text as made, items.lookup_due_at > now() + interval '1 hour' as later"
            " from library.musicbrainz_contribution_items items"
            " join library.musicbrainz_contribution_work work on work.item_id = items.id where items.id = %s", (item,)).fetchone()
    assert (kept["state"], kept["made"], kept["later"]) == ("submitted", _MADE, True), dict(kept)


def _nothing(_library) -> None:
    """No setup: the request changes nothing."""


# The routes that share a read, each as (uncounted setup, counted request).
GROUPS = {
    "playback": {
        "py:routes/api_wave_b_asgi_routes.py#playback_session_now_playing": (
            _claim, lambda library: _session(library, "now-playing", finalized=False)),
        "py:routes/api_wave_b_asgi_routes.py#playback_session_scrobble": (
            _claim, lambda library: _session(library, "scrobble", finalized=False)),
        "py:routes/api_wave_b_asgi_routes.py#playback_session_complete": (
            _claim, lambda library: _session(library, "complete", finalized=True)),
        "py:routes/playback_control_asgi.py#stage_playback_handoff": (_claim, _handoff),
    },
    "corrections": {
        "py:routes/musicbrainz_corrections_asgi.py#get_edits_queue": (
            _nothing, lambda library: library.request("GET", _EDITS, query={"section": "all"})),
        "py:routes/musicbrainz_corrections_asgi.py#get_edits_queue_page": (_waiting_kind, _queue_pages),
        "py:routes/musicbrainz_corrections_asgi.py#get_edits_queue_filter": (_nothing, _filter_counts),
        "py:routes/musicbrainz_corrections_asgi.py#get_edits_queue_flat_page": (_nothing, _flat_pages),
        "py:routes/musicbrainz_corrections_asgi.py#list_correction_albums": (_nothing, _correction_pages),
        "py:routes/musicbrainz_corrections_asgi.py#get_album_correction": (_nothing, _album_row),
        "py:routes/musicbrainz_corrections_asgi.py#decide_rows": (_pick_waiting_row, _approve),
        "py:routes/musicbrainz_corrections_asgi.py#clear_applied": (_applied_again, _clear),
    },
    "lookups": {
        "py:routes/musicbrainz_enrichment_asgi.py#list_lookups": (_nothing, _lookup_cards),
        "py:routes/musicbrainz_enrichment_asgi.py#get_lookup_batch": (
            _nothing, lambda library: library.request("GET", f"/api/musicbrainz/lookups/batches/{library.batch_id}")),
        "py:routes/musicbrainz_enrichment_asgi.py#lookup_target": (
            _nothing, lambda library: library.request(
                "GET", "/api/musicbrainz/lookups/target", query={"album_key": library.album_key})),
        "py:routes/musicbrainz_enrichment_asgi.py#request_lookup": (_no_lookup_yet, _search),
    },
    "identity": {
        "py:routes/musicbrainz_album_identity_asgi.py#assign_album_artist": (_undecided, _assign),
        "py:routes/musicbrainz_album_info_asgi.py#verify_album_identity": (_linked, _verify_identity),
        "py:routes/musicbrainz_album_info_asgi.py#save_album_identity": (_unlinked, _save_identity),
        "py:routes/musicbrainz_new_album_asgi.py#check_new_album": (_nothing, _new_album),
    },
    "files": {
        "py:routes/musicbrainz_corrections_asgi.py#get_history_undo": (_nothing, _history_undo),
        "py:routes/musicbrainz_corrections_asgi.py#get_split_plan": (_undecided_one_file, _split_plan),
        "py:routes/musicbrainz_corrections_asgi.py#get_convert_plan": (_nothing, _convert_plan),
        "py:routes/musicbrainz_corrections_asgi.py#undo_written_cue": (_written_cue, _undo_cue),
        "py:routes/api_wave_a_asgi_routes.py#utilities_combine_album_folders": (_combinable, _combine),
    },
    "album_page": {
        "py:routes/musicbrainz_album_info_asgi.py#read_album_identity": (_with_page, _read_identity),
        "py:routes/musicbrainz_album_info_asgi.py#read_album_web_page": (_with_page, _read_page),
        "py:routes/musicbrainz_album_info_asgi.py#verify_album_web_page": (_without_page, _verify_page),
        "py:routes/musicbrainz_album_info_asgi.py#paste_album_web_page": (_without_page, _paste_page),
        "py:routes/musicbrainz_album_info_asgi.py#save_album_web_page": (_without_page, _connect_and_take_off),
        "py:routes/musicbrainz_album_info_asgi.py#read_album_tag_source": (_with_page, _read_tag_source),
        "py:routes/musicbrainz_album_info_asgi.py#save_album_tag_source": (_with_page, _save_tag_source),
    },
    "biography": {
        "py:routes/artist_biography_asgi.py#read_biography": (_biographies, _read_biographies),
    },
    "covers": {
        "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_task_mark_action_taken": (
            _finished_cover_search, _mark_acted_on),
        "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_task_clear": (_finished_cover_search, _clear_cover_task),
        "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_tasks_clear_completed": (
            _finished_and_acted_on, _clear_completed_cover_tasks),
        "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_check": (_covers_are_checked, _check_cover),
        "py:routes/api_wave_d_asgi_routes.py#utilities_cover_lookup_changes": (_every_cover_was_changed, _read_cover_changes),
    },
    "artist info": {
        "py:routes/discogs_artist_asgi.py#read_artist_relationships": (_every_artist_on_discogs, _artist_relationships),
    },
    "album_types": {
        "py:routes/artist_sections_asgi.py#put_album_types": (_customized, _choose_types),
        "py:routes/artist_sections_asgi.py#put_artist_sections": (_sectioned, _change_sections),
    },
    "contributions": {
        "py:routes/musicbrainz_contributions_asgi.py#read_contribution": (_everything_is_missing, _read_contributions),
        "py:routes/musicbrainz_contributions_asgi.py#set_contribution_state": (
            _everything_is_missing, _submit_contributions),
        "py:routes/musicbrainz_contributions_asgi.py#contribution_returned": (
            _opened_with_a_return_address, _return_from_musicbrainz),
    },
    "songs": {
        "py:routes/song_pages_asgi.py#read_song": (_songs_identified, _read_song),
        "py:routes/song_pages_asgi.py#propose_song_tags": (_songs_identified, _propose_song_tags),
        "py:routes/song_pages_asgi.py#set_song_recording": (_songs_identified, _correct_song),
    },
    "series": {"py:routes/api_read_asgi_routes.py#series_tree": (_nothing, _series_tree)},
}


def _measure(library, setup, request) -> OperationCounts:
    setup(library)
    request(library)  # uncounted: settles process-wide setup and caches
    settle_background_writes()
    setup(library)
    counts = OperationCounts()
    with counting_postgres(library.monkeypatch, counts):
        request(library)
    settle_background_writes()
    return counts


_GROWN = "albums.library_id = %(library_id)s and albums.title like 'Album %%'"
_CHANGE = "library_id, album_key, field, disc_number, track_number, current_value, proposed_value"


def _left_and_loose(library) -> None:
    """What grows with a library beside its listed changes. Every waiting change is approved and, in a library that
    writes its tags, still to be written; those of the grown albums are cleared too, so they left the queue and their
    groups stay. Each grown album's track has a loose change: three approved, of the others every second a certain one
    that left the queue, the rest waiting."""
    params = {"library_id": library.library_id, "now": NOW}
    waiting = (" from library.local_album_musicbrainz_correction_rows correction"
               " join library.local_albums albums on albums.library_id = correction.library_id"
               "  and albums.album_key = correction.album_key"
               " where correction.library_id = %(library_id)s and correction.mode = 'review'")
    with isolatedPostgres._connect(library.fixture.setup_url) as connection, connection.transaction():
        connection.execute(
            "insert into library.library_root_settings (library_id, settings_payload)"
            " values (%(library_id)s, jsonb_build_object('metadata_corrections', 'write_tags'))"
            " on conflict (library_id) do update set settings_payload ="
            "   library.library_root_settings.settings_payload || excluded.settings_payload", params)
        approved = {row["album_key"] for row in connection.execute(
            f"insert into library.local_album_musicbrainz_correction_decisions ({_CHANGE}, decision, decided_at)"
            f" select {', '.join('correction.' + name for name in _CHANGE.split(', '))}, 'approved', %(now)s"
            + waiting + " on conflict do nothing returning album_key", params).fetchall()}
        connection.execute(
            f"insert into library.local_album_musicbrainz_correction_clears ({_CHANGE}, cleared_at)"
            f" select {', '.join('correction.' + name for name in _CHANGE.split(', '))}, %(now)s"
            + waiting + f" and {_GROWN} on conflict do nothing", params)
        tracks = (" from (select tracks.library_id, tracks.id, artists.name as artist, albums.title as album,"
                  "              row_number() over (order by tracks.id) as place"
                  "       from library.local_tracks tracks"
                  "       join library.local_albums albums on albums.id = tracks.album_id"
                  "       join library.local_artists artists on artists.id = albums.artist_id"
                  f"       where {_GROWN}) stray")
        connection.execute(
            "insert into library.local_track_musicbrainz_matches (library_id, track_id, state, reason, compared_title,"
            " compared_artist, compared_album, compared_seconds, matcher_version, observed_at)"
            " select stray.library_id, stray.id, 'review', 'matched', 'Stray', stray.artist, stray.album, 200, 1, %(now)s"
            + tracks + " on conflict do nothing", params)
        connection.execute(
            "insert into library.local_track_musicbrainz_corrections (library_id, track_id, field, state, current_value,"
            " proposed_value, sort_title, flat_artist, flat_title, decision, decided_at, leaves_at)"
            " select stray.library_id, stray.id, 'title', case when stray.place > 3 and stray.place %% 2 = 0 then 'certain'"
            "        else 'review' end, 'Stray', 'Strays', lower(stray.artist) || ' stray', lower(stray.artist), 'stray',"
            "        case when stray.place <= 3 then 'approved' end, case when stray.place <= 3 then %(now)s::timestamptz end,"
            "        case when stray.place > 3 and stray.place %% 2 = 0 then '-infinity'::timestamptz else 'infinity' end"
            + tracks + " on conflict do nothing", params)
        library.corrections()._store_derived(connection, sorted(approved))
        library.corrections()._fold_state_counts(connection)
    isolatedPostgres.settle_maintenance(library.fixture.setup_url)


_APPROVED = {"states": "state_approved"}


def _filter_counts_with_loose(library) -> None:
    counts = library.json("GET", "/api/musicbrainz/corrections/edits/filter")["counts"]
    loose = [row for row in counts if row["kind"] == "loose_track"]
    assert {row["state"]: row["rows"] for row in loose if row["rows"]}.get("state_approved") == 3
    assert sum(row["left_rows"] for row in loose) > 0 and sum(row["left_rows"] for row in counts if row not in loose) > 0
    library.state["approved_kind"] = max((row for row in counts if row not in loose and row["state"] == "state_approved"),
                                         key=lambda row: row["rows"])["kind"]


def _filtered_kind_pages(library) -> None:
    query = {"section": "review", "limit": "50", **_APPROVED}
    albums = library.json("GET", f"{_EDITS}/{library.state['approved_kind']}", query=query)["albums"]
    tracks = library.json("GET", f"{_EDITS}/loose_track", query=query)["albums"]
    assert albums and len(tracks) == 3


def _filtered_flat_page(library) -> None:
    page = library.json("GET", "/api/musicbrainz/corrections/flat", query={"limit": "50", **_APPROVED})
    assert len(page["albums"]) > 3


# The filter's reads, each under the entry of its route and within that entry's own limits.
_FILTER_READS = {
    "py:routes/musicbrainz_corrections_asgi.py#get_edits_queue_filter": _filter_counts_with_loose,
    "py:routes/musicbrainz_corrections_asgi.py#get_edits_queue_page": _filtered_kind_pages,
    "py:routes/musicbrainz_corrections_asgi.py#get_edits_queue_flat_page": _filtered_flat_page,
}


def test_the_filters_reads_do_not_grow_with_the_loose_changes_or_with_the_groups_that_left_the_queue(library):
    """The menu's totals, a filtered page of a kind and of the loose tracks, and a filtered Flat page read the same at
    both sizes while the loose changes and the groups that left the queue grow with the library."""
    results: dict[int, dict[str, OperationCounts]] = {}
    for album_count in (SMALL, PRODUCTION):
        library.grow(album_count)
        _left_and_loose(library)
        results[album_count] = {}
        for interaction_id, request in _FILTER_READS.items():
            counts = results[album_count][interaction_id] = _measure(library, _nothing, request)
            print(f"{interaction_id} (filtered) at {album_count} albums: scanned_rows={counts.scanned_rows} "
                  f"sql_statements={counts.sql_statements}; largest reads: {largest_reads(counts)}")
    failures = []
    for interaction_id in _FILTER_READS:
        entry = _checked_in_entries()[interaction_id]
        growth = entry.get("growth") or {}
        try:
            measure_scale_pair(
                interaction_id=interaction_id, small=SMALL, large=PRODUCTION,
                run=lambda size, interaction_id=interaction_id: results[size][interaction_id],
                budgets=entry.get("budgets") or {},
                growth=(growth.get("metric"), growth.get("largeMinusSmallMax")), small_reads_by_key=True,
                # The entry's own limits, and not its proof: that is the test the entry names.
                registry={"interactions": [entry]})
        except AssertionError as error:
            failures.append(str(error))
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("group", sorted(GROUPS))
def test_musicbrainz_and_playback_routes_read_library_tables_by_key_at_production_library_size(library, group):
    """Each library size is seeded once and every route of the group measured on it, in order. Each entry's registered
    contract is this test; it budgets scanned_rows only. The small library is checked by key reads (read_by_key)."""
    results: dict[int, dict[str, OperationCounts]] = {}
    failures: list[str] = []
    for album_count in (SMALL, PRODUCTION):
        library.grow(album_count)
        results[album_count] = {}
        for interaction_id, (setup, request) in GROUPS[group].items():
            try:
                counts = _measure(library, setup, request)
            except Exception:  # the other routes of the group are still measured
                failures.append(f"{interaction_id} at {album_count} albums:\n{traceback.format_exc()}")
                print(failures[-1], flush=True)  # Also told when the run is cut short.
                continue
            results[album_count][interaction_id] = counts
            print(f"{interaction_id} at {album_count} albums: scanned_rows={counts.scanned_rows} "
                  f"sql_statements={counts.sql_statements} returned_rows={counts.returned_rows}; "
                  f"largest reads: {largest_reads(counts)}")

    for interaction_id in GROUPS[group]:
        if any(interaction_id not in measured for measured in results.values()):
            continue
        entry = _checked_in_entries()[interaction_id]
        growth = entry.get("growth") or {}
        try:
            measure_scale_pair(
                interaction_id=interaction_id, small=SMALL, large=PRODUCTION,
                run=lambda size, interaction_id=interaction_id: results[size][interaction_id],
                budgets=entry.get("budgets") or {},
                growth=(growth.get("metric"), growth.get("largeMinusSmallMax")), small_reads_by_key=True)
        except AssertionError as error:
            failures.append(str(error))
    assert not failures, "\n".join(failures)


def test_a_release_save_reads_no_more_of_the_relation_queue_when_thousands_of_albums_wait_in_it(library):
    """The save's triggers journal its album (0495, 0941, 0947): they find that album's row, never the others'."""
    queue, waiting = "library.local_relation_dirty_albums", 4000
    library.grow(SMALL)
    _unlinked(library)
    _save_identity(library)  # uncounted: settles process-wide setup and caches
    read = {}
    for rows in (0, waiting):
        settle_background_writes()
        _unlinked(library)
        settle_background_writes()
        # Albums that do not exist: the journal holds no reference to its albums.
        library.execute(f"insert into {queue} (library_id, album_id, album_keys, first_inventory_revision,"
                        " first_gallery_generation) select %s, 900000000 + n, array['waiting ' || n], 0, 1"
                        " from generate_series(1, %s::int) n", library.library_id, rows)
        counts = OperationCounts()
        # Opened before the count starts, so what it reads is not the save's.
        with isolatedPostgres._connect(library.fixture.setup_url) as uncounted:
            with counting_postgres(library.monkeypatch, counts):
                _save_identity(library)
                # Gone before the held replay is queued: it has nothing to find for them.
                uncounted.execute(f"delete from {queue} where album_id > 900000000")
                uncounted.commit()
        read[rows] = getattr(counts, "scanned_by_table", {}).get(queue, 0)
        print(f"release save, {rows} albums waiting: {read[rows]} queue rows, {counts.scanned_rows} rows in all")
    assert read[waiting] <= read[0] + 5, read


def _split_every_artist(library) -> None:
    """Every sibling artist is split per album; the first two are named and matched for the labels test."""
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        params = {"library_id": library.library_id, "mbid": GERMAN, "now": NOW}
        connection.execute(
            "insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, area_name, refreshed_at)"
            " values (%(mbid)s, 'Seimon', 'Seimon', 'Springfield', %(now)s) on conflict (mbid) do update"
            " set canonical_name = excluded.canonical_name, sort_name = excluded.sort_name,"
            " area_name = excluded.area_name", params)
        connection.execute(
            "insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,"
            " decision_source, evidence_summary) select library_id, id,"
            " case when name = 'Artist 0000' then %(mbid)s::uuid end,"
            " case when name = 'Artist 0000' then 'matched' else 'per_album' end, 'automatic', 'scan'"
            " from library.local_artists where library_id = %(library_id)s and name like 'Artist %%'"
            " on conflict (library_id, local_artist_id) do update set artist_mbid = excluded.artist_mbid,"
            " state = excluded.state", params)
        connection.execute(
            "insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, matcher_version)"
            " select albums.library_id, albums.album_key, %(mbid)s, 5 from library.local_albums albums"
            " join library.local_artists artists on artists.id = albums.artist_id"
            " where albums.library_id = %(library_id)s and artists.name like 'Artist %%' on conflict do nothing", params)
        connection.execute(
            "update library.local_artists set name = '星門', artist_key = '星門'"
            " where library_id = %(library_id)s and name = 'Artist 0000'", params)
    isolatedPostgres.settle_maintenance(library.fixture.setup_url)


def test_an_undo_sent_without_its_rows_file_name_works_the_name_out_and_removes_the_sheet(library):
    """A page loaded before the file name was sent names the album alone: the sheet still goes, and its row is
    recorded undone under the file's name, worked out from the album's files."""
    library.grow(SMALL)
    _written_cue(library)
    assert library.json("POST", "/api/musicbrainz/corrections/written-cue/undo",
                        json_body={"album_key": library.one_file_key}) == {"undone": True}
    assert not Path(library.one_file).with_suffix(".cue").exists()
    with isolatedPostgres._connect(library.fixture.setup_url) as connection:
        undone = connection.execute(
            "select current_value from library.local_album_musicbrainz_correction_decisions"
            " where album_key = %s and decision = 'undone'", (library.one_file_key,)).fetchall()
    assert [row["current_value"] for row in undone] == [Path(library.one_file).name]


def test_an_undo_reads_no_root_row_with_two_roots_stored_and_with_five(library):
    """The sheet keeps the root it was written under (0496) and the server holds its configured roots: an Undo reads
    no row of the roots table, whatever their number, and looks no root up among the configured ones."""
    from music_app.services.musicbrainz_file_steps import FileStepsPostgres

    library.grow(SMALL)
    read, looked_up, lookup = [], [], FileStepsPostgres._root_of
    library.monkeypatch.setattr(FileStepsPostgres, "_root_of",
                                lambda self, path: looked_up.append(path) or lookup(self, path))
    for more in (0, 3):
        _written_cue(library)
        library.execute(
            "insert into library.library_roots (library_id, root_path, root_kind)"
            " select %s, 'Z:/another root ' || n, 'main' from generate_series(1, %s::int) n"
            " on conflict (library_id, root_path) do nothing", library.library_id, more)
        counts = OperationCounts()
        with counting_postgres(library.monkeypatch, counts):
            _undo_cue(library)
        with isolatedPostgres._connect(library.fixture.setup_url) as connection:
            roots = connection.execute("select count(*) as roots from library.library_roots").fetchone()["roots"]
        assert getattr(counts, "scanned_by_table", {}).get("library.library_roots", 0) == 0, largest_reads(counts)
        assert looked_up == [], "the server holds the sheet's root"
        read.append((roots, counts.scanned_rows))
    print(f"written-sheet Undo, (roots stored, rows read): {read}")
    assert read[1][0] == read[0][0] + 3 and read[1][1] <= read[0][1], read


@pytest.mark.parametrize("case", ["root removed", "root's path changed"])
def test_an_undo_under_a_root_the_library_no_longer_has_leaves_the_sheet_and_the_index_alone(library, case):
    """The sheet's root was removed from the library, or moved to another folder, after the sheet was written: the
    server no longer holds it and the configured roots hold none around the sheet. The Undo answers that the sheet
    could not be removed; the sheet, its record and the index stay as they were."""
    from music_app.services.library_roots import save_library_root_settings

    library.grow(SMALL)
    _written_cue(library)
    sheet = Path(library.one_file).with_suffix(".cue")
    main, hoard = library.fixture.roots[0], library.fixture.roots[1]
    assert str(sheet).startswith(main["path"])
    elsewhere = Path(main["path"]).parent / "Elsewhere"
    elsewhere.mkdir()
    replacement = ({"id": "repair-other", "path": str(elsewhere), "layout_mode": "artist"} if case == "root removed"
                   else {**{key: value for key, value in main.items() if key != "category"}, "path": str(elsewhere)})
    save_library_root_settings(library.app.state.config, {
        "main_library_roots": [replacement],
        "hoarding_library_roots": [{key: value for key, value in hoard.items() if key != "category"}],
        "new_arrivals_roots": []})

    def stored():
        with isolatedPostgres._connect(library.fixture.setup_url) as connection:
            return connection.execute(
                "select (select count(*) from library.musicbrainz_written_cue_sheets where album_key = %(key)s) as sheets,"
                " (select count(*) from library.local_album_musicbrainz_correction_decisions"
                "  where album_key = %(key)s and decision = 'undone') as undone,"
                " (select count(*) from library.cue_programs) as programs", {"key": library.one_file_key}).fetchone()

    before = stored()
    _status, _headers, body = library.request(
        "POST", "/api/musicbrainz/corrections/written-cue/undo", expect=(409,),
        json_body={"album_key": library.one_file_key, "part": 0, "file": Path(library.one_file).name})
    assert "The CUE sheet could not be removed." in body.decode("utf-8")
    assert sheet.exists() and stored() == before and before["sheets"] == 1 and before["undone"] == 0


def test_artist_labels_read_only_the_artists_a_response_names_at_production_library_size(library):
    """The labels every gallery response carries: the same rows are read whatever else the library holds."""
    from music_app.services.artist_labels import attach_artist_labels

    scanned = {}
    for album_count in (SMALL, PRODUCTION):
        library.grow(album_count)
        _split_every_artist(library)
        counts = OperationCounts()
        with counting_postgres(library.monkeypatch, counts):
            payload = attach_artist_labels(library.app.state.config, {"artists_sidebar": [
                {"artist": "星門"}, {"artist": "Artist 0001 (Springfield)"}, {"artist": "Selected Artist"}]})
        assert payload["artist_labels"] == {
            "names": {"星門": "Seimon"}, "languages": {"星門": "zho"},
            "split_artists": {"Artist 0001 (Springfield)": "Springfield"}}
        scanned[album_count] = counts.scanned_rows
        print(f"artist labels at {album_count} albums: scanned_rows={counts.scanned_rows} "
              f"sql_statements={counts.sql_statements}; largest reads: {largest_reads(counts)}")
    assert scanned[PRODUCTION] <= scanned[SMALL]
