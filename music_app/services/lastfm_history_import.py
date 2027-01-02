"""The import of an account's Last.fm history and loved songs, as a background job.

The first run reads the whole history page by page and continues where it stopped; later runs read what is new.
Every play is matched to a library song once and each song's plays are stored, so screens read a count by key.
After the first full match, a run matches only the artists it touched: those newly played and those the library
gained songs of."""
from __future__ import annotations

import time
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

from music_app.services import lastfm_history_store as store
from music_app.services.lastfm import (
    LastfmError, LastfmSession, get_lastfm_loved_tracks, get_lastfm_scrobbles_between, get_lastfm_total_scrobbles,
    load_saved_lastfm_sessions,
)
from music_app.services import lastfm_matches
from music_app.services.lastfm_catalogue import get_track_length
from music_app.services.lastfm_love_sync import apply_new_loves
from music_app.services.lastfm_unmatched import missing_albums, unmatched_names
from music_app.services.scrobble_matching import LocalSong, Match, Play, PlayMatcher

IMPORT_JOB_KIND = "lastfm.history_import"
LENGTHS_JOB_KIND = "lastfm.song_lengths"
# New plays are read this often, from a little before the newest one stored.
RETRY_SECONDS = 300
# A first import gives the lane back after this many pages, so scrobbles and love changes are not kept waiting.
PAGES_PER_RUN = 20
REFRESH_SECONDS = 5 * 60
# Opening an album reads them sooner, but at most this often.
VISIT_REFRESH_SECONDS = 30
OVERLAP_SECONDS = 10 * 60
# Last.fm accepts a play up to two weeks after it happened.
LATE_PLAY_SECONDS = 15 * 24 * 60 * 60
# Only a complete read of the loved list shows a love was removed. A list of a few pages is read whole every
# time, so a removal shows at the next refresh; a longer one once a day, its newest page in between.
COMPLETE_LOVES_EVERY = timedelta(days=1)
SHORT_LOVED_LIST_PAGES = 10
# Between pages, so a long first read stays far below Last.fm's rate limit.
PAGE_PAUSE_SECONDS = 0.25
# Each run asks Last.fm for the length of this many names that wait for a match.
LENGTHS_PER_RUN = 100
# The page shows this, never Last.fm's or the database's own error text.
IMPORT_FAILED = "Album Haven could not finish reading your Last.fm history. It will try again."


def request_history_import(config: Any, account_id: int, library_id: int, username: str, *,
                           rematch: bool = False) -> None:
    """Starts the account's import, or has the next run match every play again (one keyed upsert each)."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue

    with leased_connection(database_url(config), workload=DATABASE_WORKLOAD) as connection:
        store.start_import(connection, account_id, library_id, username)
        if rematch:
            store.save_state(connection, account_id, matched_at=None)
        connection.commit()
    enqueue(config, IMPORT_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id})


def resume_after_connecting(config: Any, account_id: int) -> None:
    """Last.fm was connected again: an account that imported before is refreshed again (one read by key), and
    love changes that waited for a connection are sent."""
    from music_app.services.lastfm_love_sync import request_love_send
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url, enqueue

    with leased_connection(database_url(config)) as connection:
        known = store.load_state(connection, account_id) is not None
    if known:
        enqueue(config, IMPORT_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id})
    request_love_send(config, account_id)


def refresh_for_visit(config: Any, account_id: int) -> None:
    """An album was opened: the account's new plays and its loves are read now, or half a minute after the last read
    (one read by key, one keyed upsert). Nothing for an account that has not imported."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url, enqueue

    with leased_connection(database_url(config)) as connection:
        state = store.load_state(connection, account_id)
    if state is None or not state["history_complete"]:
        return
    read_at = state["plays_counted_at"]
    age = (datetime.now(timezone.utc) - read_at).total_seconds() if read_at else VISIT_REFRESH_SECONDS
    enqueue(config, IMPORT_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id},
            delay_seconds=max(0.0, VISIT_REFRESH_SECONDS - age))


def history_import_status(config: Any, account_id: int) -> dict[str, object]:
    """Where the account's import stands, from its state row (one read by key)."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    with leased_connection(database_url(config)) as connection:
        state = store.load_state(connection, account_id)
        # Asked for while a finished import is shown, not at every step of a running one.
        unscrobbled = store.unscrobbled_seconds(connection, account_id, state["library_id"]) \
            if state and state["history_complete"] and state["matched_at"] else None
    if state is None:
        return {"phase": "not_started", "plays_stored": 0, "plays_expected": 0, "loves_listed": None, "error": "",
                "listened_seconds": None, "unscrobbled_seconds": None, "unlove_removed": False, "unlove_sends": True}
    phase = "reading" if not state["history_complete"] else "matching" if state["matched_at"] is None else "ready"
    return {"phase": phase, "plays_stored": state["plays_stored"],
            "plays_expected": max(state["plays_expected"], state["plays_stored"]),
            "loves_listed": state["loves_listed"], "listened_seconds": state["listened_seconds"],
            "unscrobbled_seconds": unscrobbled,
            "error": IMPORT_FAILED if state["last_error"] else "", "unlove_removed": state["unlove_removed"],
            "unlove_sends": state["unlove_sends"]}


def save_love_choices(config: Any, account_id: int, choices: dict[str, bool]) -> None:
    """Saves whether a love removed on Last.fm is removed here too (`unlove_removed`) and one removed here is
    removed there too (`unlove_sends`), for an account that has imported."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    with leased_connection(database_url(config)) as connection:
        store.save_state(connection, account_id, **choices)
        connection.commit()


def imported_track_plays(config: Any, account_id: int, library_id: int,
                         track_refs: Sequence[str]) -> dict[str, tuple[int, bool, Any]]:
    """The listed songs' plays for an account with an imported history (one read by the songs' keys)."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    with leased_connection(database_url(config)) as connection:
        return store.read_track_plays(connection, account_id, library_id, track_refs)


def track_numbers(config: Any, account_id: int, library_id: int,
                  track_refs: Sequence[str]) -> dict[str, dict[str, Any]]:
    """The listed songs' Last.fm numbers for a track list: the account's plays once its history is imported, and
    everyone's plays (one read by the songs' keys)."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import database_url

    with leased_connection(database_url(config)) as connection:
        return store.read_track_numbers(connection, account_id, library_id, track_refs)


def run_import_job(context) -> None:
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue
    from music_app.worker.runner import JobStopped

    account_id, lengths = int(context.payload["account_id"]), False
    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        state = store.load_state(connection, account_id)
        session = load_saved_lastfm_sessions(context.config, connection, [account_id]).get(account_id)
        # A disconnected account, or one connected to another Last.fm user, imports nothing until it asks again.
        if state is None or session is None or session.username != state["provider_username"]:
            return
        try:
            read_at = _read_history(context, connection, state, session)
            if read_at is None:
                delay = 0.0
            else:
                _read_loves(context, connection, state, session)
                _match(context, connection, account_id)
                store.save_state(connection, account_id, last_error=None, plays_counted_at=read_at)
                connection.commit()
                lengths = bool(lastfm_matches.names_without_length(connection, account_id, 1))
                delay = REFRESH_SECONDS
        except JobStopped:
            raise
        except Exception as error:
            # Recorded and tried again from the page it reached; a failed run never ends the account's refreshes.
            connection.rollback()
            store.save_state(connection, account_id, last_error=str(error)[:500])
            connection.commit()
            context.logger.exception("The Last.fm history import of account %s failed.", account_id)
            if isinstance(error, LastfmError) and not error.retryable:
                # Last.fm refuses this account (a withdrawn connection, for one): connecting again resumes it.
                return
            delay = RETRY_SECONDS
    if lengths:
        enqueue(context.config, LENGTHS_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id})
    enqueue(context.config, IMPORT_JOB_KIND, dedupe_key=str(account_id), payload={"account_id": account_id},
            delay_seconds=delay)


def run_match_job(context) -> None:
    """Matches the plays of a name that was chosen for, or all of an account that waits for a full match, without asking
    Last.fm for anything. An account whose history is still read gets it with its import."""
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url

    account_id = int(context.payload["account_id"])
    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        # A run that read the choices before this one was made has to finish first, or it would undo it.
        store.lock_matching(connection, account_id)
        state = store.load_state(connection, account_id)
        if state is not None and state["history_complete"]:
            if name_id := context.payload.get("name_id"):
                lastfm_matches.forget_answer(connection, int(name_id))
            _match(context, connection, account_id)


def run_lengths_job(context) -> None:
    """Asks Last.fm how long the songs are whose names wait for a match, some at a time. While it refuses or fails, the
    job of the next import run goes on."""
    from music_app.services.lastfm_catalogue_refresh import is_held
    from music_app.services.lastfm_catalogue_store import refresh_hold
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url

    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        if not is_held(refresh_hold(connection), context.config):
            _read_lengths(context, connection, int(context.payload["account_id"]))


def _read_lengths(context, connection: Any, account_id: int) -> None:
    from music_app.services.lastfm_catalogue_refresh import RefreshPaused, request

    for row in lastfm_matches.names_without_length(connection, account_id, LENGTHS_PER_RUN):
        try:
            seconds = request(context, connection, get_track_length, row["artist"], row["title"])
        except RefreshPaused:
            return
        except LastfmError as error:
            context.logger.warning("Last.fm's song lengths could not be read: %s", error.error_kind or "error")
            if error.retryable:
                return
            # An answer about this name only: it has none.
            seconds = 0
        lastfm_matches.save_length(connection, row["name_id"], seconds)
        if seconds and row["section"] == "need":
            # The next run matches the name again: a similar song as long as this is the played one.
            lastfm_matches.forget_answer(connection, row["name_id"])
        connection.commit()


def _read_history(context, connection: Any, state: dict[str, Any], session: LastfmSession) -> datetime | None:
    """Reads the plays not stored yet and says when it asked Last.fm for the newest ones; None when a first
    import has more pages to read in its next run."""
    account_id = state["account_id"]
    newest = state["newest_played_at"]
    if not state["history_complete"]:
        expected = state["plays_expected"] or get_lastfm_total_scrobbles(context.config, session=session)
        before = state["history_before"] or int(time.time()) + 1
        for page_of_run in range(PAGES_PER_RUN + 1):
            if page_of_run == PAGES_PER_RUN:
                return None
            context.checkpoint()
            page, _pages = get_lastfm_scrobbles_between(context.config, session=session, after=0, before=before)
            if not page:
                break
            stored = state["plays_stored"] = state["plays_stored"] + store.add_plays(connection, account_id, page)
            oldest = min(scrobble.timestamp for scrobble in page)
            # The next page starts at the oldest second read, so plays sharing that second are not lost.
            before = oldest + 1 if oldest + 1 < before else oldest
            newest = max(newest, max(scrobble.timestamp for scrobble in page))
            store.save_state(connection, account_id, history_before=before, newest_played_at=newest,
                             plays_expected=expected)
            connection.commit()
            context.progress(phase="history", plays_done=stored, plays_total=expected)
            context.wait(PAGE_PAUSE_SECONDS)
        store.save_state(connection, account_id, history_complete=True)
        connection.commit()
    # Last.fm's own total is read first: when it grew by more plays than this run finds after the newest one,
    # some arrived late with an older time, and the whole span Last.fm accepts late plays for is read again.
    total, read_at = get_lastfm_total_scrobbles(context.config, session=session), datetime.now(timezone.utc)
    before = int(time.time()) + 1
    added, newest = _read_span(context, connection, account_id, session, newest - OVERLAP_SECONDS, before, newest)
    if state["history_complete"] and total - state["plays_expected"] > added:
        _read_span(context, connection, account_id, session, newest - LATE_PLAY_SECONDS, before, newest)
    store.save_state(connection, account_id, newest_played_at=newest, plays_expected=total)
    connection.commit()
    return read_at


def _read_span(context, connection: Any, account_id: int, session: LastfmSession, after: int, before: int,
               newest: int) -> tuple[int, int]:
    """Stores the plays between two moments and says how many were new, and the newest play's time."""
    page_number, pages, added = 1, 1, 0
    while page_number <= pages:
        context.checkpoint()
        page, pages = get_lastfm_scrobbles_between(
            context.config, session=session, after=max(0, after), before=before, page=page_number)
        added += store.add_plays(connection, account_id, page)
        newest = max([newest, *(scrobble.timestamp for scrobble in page)])
        page_number += 1
    return added, newest


def _read_loves(context, connection: Any, state: dict[str, Any], session: LastfmSession) -> None:
    account_id = state["account_id"]
    started = datetime.now(timezone.utc)
    due = state["loves_read_at"] is None or started - state["loves_read_at"] >= COMPLETE_LOVES_EVERY
    page_number, pages, complete, listed = 1, 1, due, 0
    while page_number <= (pages if complete else 1):
        context.checkpoint()
        page, pages = get_lastfm_loved_tracks(context.config, username=session.username, page=page_number)
        store.announce_loves(connection, account_id, store.add_loves(connection, account_id, page))
        listed += len(page)
        complete = due or pages <= SHORT_LOVED_LIST_PAGES
        page_number += 1
        context.progress(phase="loves", pages_done=page_number - 1, pages_total=pages)
    if complete:
        # One transaction: a read that fails part way marks nothing removed.
        removed = store.mark_loves_removed(connection, account_id, started)
        if removed and state["unlove_removed"]:
            store.unlove_removed(connection, account_id, removed)
        # Love turned on or off announces itself; a heart that only differs from Last.fm now does not.
        store.announce_loves(connection, account_id, removed)
        store.save_state(connection, account_id, loves_read_at=started, loves_listed=listed)
    connection.commit()


def _match(context, connection: Any, account_id: int) -> None:
    store.lock_matching(connection, account_id)
    state = store.load_state(connection, account_id)
    library_id, started = state["library_id"], datetime.now(timezone.utc)
    if state["matched_at"] is None or state["matched_rules"] < store.MATCHING_RULES:
        context.progress(phase="matching")
        songs, song_artists = store.read_songs(connection, library_id)
        plays = store.read_plays(connection, account_id)
        # Every library artist answers to its own name, so a later play of it finds its songs.
        own_names = [(store.sent_artist_key(song.artists[0]), song_artists[song.id])
                     for song in songs if song.artists and song_artists[song.id]]
        _match_and_store(connection, account_id, songs, song_artists, plays,
                         store.read_loves(connection, account_id), own_names, library_id=library_id, every_song=True)
        store.save_state(connection, account_id, matched_at=started, library_seen_at=started,
                         matched_rules=store.MATCHING_RULES)
        store.count_listened(connection, account_id)
    else:
        added = store.artists_added_since(connection, library_id, state["library_seen_at"])
        store.add_artist_links(connection, account_id, [(store.sent_artist_key(name), artist_id)
                                                        for artist_id, name in added])
        added_ids = [artist_id for artist_id, _name in added]
        names, artist_ids = store.credited_elsewhere(connection, account_id, library_id, added_ids)
        rematch_artists(connection, account_id, library_id,
                        [*store.unmatched_artist_keys(connection, account_id), *names], [*added_ids, *artist_ids])
        store.save_state(connection, account_id, library_seen_at=started)
        if state["listened_seconds"] is None:
            store.count_listened(connection, account_id)
    apply_new_loves(connection, account_id, library_id)
    connection.commit()


def rematch_artists(connection: Any, account_id: int, library_id: int, artist_keys: Sequence[str],
                    artist_ids: Sequence[int] = ()) -> None:
    """Matches again the plays of these artists, and of every name and artist tied to them, and counts their
    songs' plays anew. Also for another source that settled some of their plays (see plays_settled_by_foobar).
    The caller holds the account's matching lock (store.lock_matching) and commits."""
    keys, artist_ids = store.linked_artists(connection, account_id, artist_keys, artist_ids)
    if keys:
        songs, song_artists = store.read_songs(connection, library_id, artist_ids)
        _match_and_store(connection, account_id, songs, song_artists,
                         store.read_plays(connection, account_id, keys),
                         store.read_loves(connection, account_id, keys), [], library_id=library_id, every_song=False)


def _store_unmatched(connection: Any, account_id: int, library_id: int, songs: dict[int, LocalSong],
                     song_artists: dict[int, int | None], matched: Sequence[tuple[int, Play, Match]],
                     every_artist: bool) -> dict[tuple[str, str, str], int]:
    """Keeps the lists of the matches screens for these plays' artists, from the matcher's own answers: a name
    that has a choice stays listed, so taking the choice back finds it. Returns the names (artist, title, album)
    placed on the one similar song that is as long as Last.fm says, with that song."""
    key_of = {artist: store.sent_artist_key(artist) for artist in {play.artist for _name_id, play, _match in matched}}
    keys = {name_id: key_of[play.artist] for name_id, play, _match in matched}
    linked = lastfm_matches.linked_library_artists(connection, account_id, keys.values())
    family = lastfm_matches.family_songs(connection, library_id, (
        (keys[name_id], play.title, artist_id) for name_id, play, match in matched
        if match.evidence in ("not_in_library", "other_album") for artist_id in linked.get(keys[name_id], ())))
    artist_keys = None if every_artist else sorted(set(keys.values()))
    names = unmatched_names(matched, songs, keys, linked, song_artists, family,
                            lastfm_matches.read_lengths(connection, account_id, artist_keys))
    lastfm_matches.store_unmatched(connection, account_id, artist_keys, names, missing_albums(matched, songs, keys))
    return {(row.artist, row.title, row.album): row.track_id for row in names
            if row.section == "length" and row.track_id in songs}


def _match_and_store(connection: Any, account_id: int, songs: Sequence[LocalSong],
                     song_artists: dict[int, int | None], plays: Sequence[tuple[int | None, Play]],
                     loves: Sequence[dict[str, Any]], links: list[tuple[str, int]], *, library_id: int,
                     every_song: bool) -> None:
    """Matches these plays and loves against these songs and stores the answers, the songs' plays and the names
    each artist was found under."""
    matcher = PlayMatcher(songs)
    store.want_fingerprints(connection, matcher.songs_to_compare())
    heard = [play for _name_id, play in plays]
    matcher.learn_names(heard)
    # From here on only the plays asked for, not the nameless ones beside them (read_plays).
    matched = [(name_id, play, match) for (name_id, play), match in zip(plays, matcher.match_plays(heard))
               if name_id is not None]
    settled, by_id = store.plays_settled_by_foobar(connection, account_id), {song.id: song for song in songs}

    def add_links(answers: Sequence[Match]) -> None:
        store.add_artist_links(connection, account_id, sorted({*links, *(
            (store.sent_artist_key(play.artist), song_artists[match.song_id])
            for (_name_id, play, _match), match in zip(matched, answers)
            if match.song_id is not None and song_artists[match.song_id])}))

    # The lists read which library artists a name belongs to, so the matcher's own answers are known first.
    add_links([match for _name_id, _play, match in matched])
    as_long = _store_unmatched(connection, account_id, library_id, by_id, song_artists, matched, every_song)
    matches = [Match("foobar", song.id, song.album_id, match.candidates)
               if (song := by_id.get(settled.get((play.timestamp, name_id)))) else
               Match("title_length", song_id, by_id[song_id].album_id)
               if match.song_id is None and (song_id := as_long.get((play.artist, play.title, play.album))) else match
               for name_id, play, match in matched]
    # The listener's own choice precedes every rule and every other source.
    choices = lastfm_matches.read_choices(connection, account_id)
    chosen = [choices.get((play.artist, play.title, play.album), 0) for _name_id, play, _match in matched]
    matches = [match if song_id == 0 or song_id is not None and song_id not in by_id else
               Match("chosen", song_id, song_id and by_id[song_id].album_id)
               for match, song_id in zip(matches, chosen)]
    store.write_matches(connection, account_id, [
        (play.timestamp, name_id, match.song_id, match.evidence)
        for (name_id, play, _match), match in zip(matched, matches)])
    store.replace_track_plays(connection, account_id, matcher.count_plays(matches),
                              None if every_song else [song.id for song in songs])
    add_links(matches)
    # A love marks the songs its title was matched to by hand, before those of the same title.
    chosen_songs: dict[tuple[str, str], list[int]] = {}
    for (artist, title, _album), song_id in choices.items():
        if song_id in by_id:
            chosen_songs.setdefault((artist, title), []).append(song_id)
    # A love set in Album Haven marks the song it was set on, also when Last.fm lists it under another spelling.
    loved_here = {track_id for love in loves if love["loved_here"] for track_id in love["track_ids"]}
    store.add_love_tracks(connection, sorted({
        # Copies of one recording are one song: only other recordings of the title share the love.
        (love["id"], song_id, len({matcher.recording(marked) for marked in song_ids}) > 1)
        for love in loves if not love["loved_here"]
        for song_ids in [chosen_songs.get((love["artist"], love["title"]))
                         or matcher.loved_songs(love["artist"], love["title"])] if loved_here.isdisjoint(song_ids)
        for song_id in song_ids}))
