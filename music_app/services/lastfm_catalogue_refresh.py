"""Keeps the Last.fm catalogue fresh in the background: which artist pages are wanted and how often, and the job that
reads one page.

A page is wanted for one or more reasons; it is read once, at the shortest interval and with the most similar
artists its reasons ask for. Similar artists get their totals only and never bring in their own similar artists.
Nothing runs unless the server has a Last.fm key, and nothing is read while Last.fm refuses it.

The worker process reads the due pages one after another. Without a worker process the web process does it gently:
nothing in its first minutes, one page a minute, and each request to Last.fm only while no one is being served."""
from __future__ import annotations

import hashlib
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from music_app.services import foreground_requests
from music_app.services import lastfm_catalogue as lastfm
from music_app.services import lastfm_catalogue_store as store
from music_app.services import lastfm_history_store as history_store
from music_app.services.lastfm import LastfmError, lastfm_api_enabled
from music_app.services.lastfm_matches import MATCH_JOB_KIND
from music_app.services.lastfm_names import album_keys, track_keys
from music_app.services.lastfm_popularity import recalculate_artist, recalculate_page, recalculate_totals

REFRESH_JOB_KIND = "lastfm.catalogue_page"
SCHEDULE_JOB_KIND = "lastfm.catalogue_schedule"
SONG_JOB_KIND = "lastfm.song_lookup"
DAY = 24 * 60 * 60
# reason: (similar artists, seconds between reads). 'played' is an artist heard or opened in Album Haven.
REASONS = {"played": (25, DAY), "recent": (50, DAY), "main": (50, DAY), "chart": (50, DAY),
           "genre": (25, 3 * DAY), "library": (25, 7 * DAY), "popular": (25, 30 * DAY),
           "guest": (25, 30 * DAY)}
# An artist heard or opened is read at once, unless that was done within the hour.
FRESH_SECONDS = 60 * 60
# A full match that waits starts after this long, and one that failed is not tried sooner.
FULL_MATCH_SECONDS = 10 * 60
RECENT_SECONDS = 30 * DAY
MAIN_SECONDS = 365 * DAY
MAIN_ARTISTS = 100
CHART_ARTISTS = 100
PREFERRED_GENRES = 10
GENRE_ARTISTS = 50
# Artists with this many listeners are kept current though the library lacks them (about 24,000 on Last.fm). Each day
# takes the most heard ones not read for 30 days, so that they spread over a month. A read stores the similar artists,
# and asks for the totals of new ones only: so the catalogue grows.
POPULAR_LISTENERS = 100_000
POPULAR_A_DAY = 1000
# A listen counts once this much of it was heard, so skipping through songs starts nothing.
HEARD_SECONDS = 10
# The schedule looks this far back for artists just played, and runs this often.
PLAYED_WINDOW_SECONDS = 15 * 60
SCHEDULE_SECONDS = 2 * 60
# Pages queued by one schedule run, and local artists given a page by one run.
DUE_BATCH = 200
# Artists whose songs were edited, counted again from the stored lists in one run: no request to Last.fm.
RECOUNT_BATCH = 20
LINK_BATCH = 500
# A name from a history is the artist's own page when this part of its matched plays are the artist's songs.
SAME_ARTIST_PART = 0.8
# An artist's other names from MusicBrainz that get a page of their own to look at.
MUSICBRAINZ_NAMES = 8
# Most of an artist's plays sit in its first pages of 200.
TRACK_PAGES = 3
ALBUM_PAGES = 2
RETRY_SECONDS = 60 * 60
# Last.fm's answers about the server's key, not about a page: authentication failed, invalid key, suspended key, Pro
# required. The pause after one starts at an hour and doubles up to a day.
REFUSED_CODES = frozenset({4, 10, 26, 33})
REFUSED_SECONDS = (60 * 60, DAY)
# "Too many requests" (29, HTTP 429): at least a minute, or what Last.fm asks for, doubling up to an hour.
LIMITED_SECONDS = (60, 60 * 60)
# In the web process: no page this soon after its start, one page at a time this far apart, and before each request
# to Last.fm this long without serving anyone. A page that waited longer than the last is left for a later run.
WEB_START_SECONDS = 10 * 60
WEB_SCHEDULE_SECONDS = 60
WEB_PAGE_GAP_SECONDS = 45
WEB_QUIET_SECONDS = 3
WEB_LONGEST_WAIT_SECONDS = 60
# Played artists wait for nothing else; the rest keep behind scrobbles and imports.
PLAYED_PRIORITY = 10
REFRESH_PRIORITY = 200
SONG_PRIORITY = 210


_process_started = time.monotonic()
_last_web_page: float | None = None


class RefreshPaused(Exception):
    """This run stops here with nothing lost: Last.fm refused the key or asked for a pause (stored), or the web
    process is busy. What is due stays due."""

    def __init__(self, *, refused: bool = False) -> None:
        super().__init__()
        self.refused = refused


def catalogue_refresh_enabled(config: Any) -> bool:
    return lastfm_api_enabled(config) and bool(str(config.get("LASTFM_API_KEY") or "").strip())


def start_catalogue_schedule(config: Any, *, delay_seconds: float = 0.0) -> None:
    """Queues the schedule run that keeps itself going (one keyed upsert); nothing without a Last.fm key."""
    from music_app.worker import enqueue

    if catalogue_refresh_enabled(config):
        enqueue(config, SCHEDULE_JOB_KIND, dedupe_key="all", delay_seconds=delay_seconds)


def start_web_catalogue_schedule(config: Any) -> None:
    """The web process's start of the schedule when it hosts the background work itself: a run some minutes on."""
    start_catalogue_schedule(config, delay_seconds=WEB_START_SECONDS)


def in_web_process(config: Any) -> bool:
    from music_app.worker import web_runs_background

    return web_runs_background(config)


def _credentials_hash(config: Any) -> str:
    credentials = "\n".join(str(config.get(name) or "").strip() for name in ("LASTFM_API_KEY", "LASTFM_API_SECRET"))
    return hashlib.sha256(credentials.encode("utf-8")).hexdigest()


def is_held(hold: dict[str, Any] | None, config: Any) -> bool:
    """Whether the stored pause still holds; changed credentials are tried at once."""
    return bool(hold and hold["waiting"] and hold["credentials_hash"] == _credentials_hash(config))


def _pause_for(error: LastfmError) -> tuple[str, int, int] | None:
    """The kind of pause an answer asks for, its first length and its longest; None when it is about one page."""
    if error.code in REFUSED_CODES or error.error_kind == "configuration_error":
        return ("refused", *REFUSED_SECONDS)
    if error.retry_after_seconds is not None:
        return ("limited", max(LIMITED_SECONDS[0], min(error.retry_after_seconds, LIMITED_SECONDS[1])),
                LIMITED_SECONDS[1])
    return None


class CatalogueScheduleStarter:
    """The worker process's owner of the schedule: starting it queues the first run."""

    def __init__(self, config: Any) -> None:
        self._config = config

    def start(self) -> None:
        start_catalogue_schedule(self._config)

    def stop(self) -> None:
        """Queued runs wait in Postgres for the next start; nothing to stop here."""


def run_schedule_job(context) -> None:
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url, enqueue
    from music_app.worker.runner import JobStopped

    if not catalogue_refresh_enabled(context.config):
        return
    in_web = in_web_process(context.config)
    try:
        if not in_web or time.monotonic() - _process_started >= WEB_START_SECONDS:
            with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
                edited = store.take_recounts(connection, 1 if in_web else RECOUNT_BATCH)
                connection.commit()
                for artist_id in edited:
                    # One artist that cannot be counted costs neither the others nor the pages below; its next
                    # refresh counts it.
                    try:
                        recalculate_artist(connection, artist_id)
                        connection.commit()
                    except Exception:
                        connection.rollback()
                        context.logger.exception("The Last.fm numbers of edited artist %s could not be counted.", artist_id)
                due, played = _due_now(context, connection, 1 if in_web else DUE_BATCH)
                songs_due = bool(store.due_songs(connection, 1))
                waiting = history_store.accounts_to_match(connection)
            # Its own import would do it too, but not every account has one coming.
            for account_id in waiting:
                enqueue(context.config, MATCH_JOB_KIND, dedupe_key=f"{account_id}:all", payload={"account_id": account_id},
                        delay_seconds=FULL_MATCH_SECONDS)
            if songs_due:
                enqueue(context.config, SONG_JOB_KIND, dedupe_key="all", priority=SONG_PRIORITY)
            for page_id in due:
                enqueue(context.config, REFRESH_JOB_KIND, dedupe_key=str(page_id), payload={"page_id": page_id},
                        priority=PLAYED_PRIORITY if page_id in played else REFRESH_PRIORITY)
    except JobStopped:
        raise
    except RefreshPaused:
        pass
    except Exception:
        # A failed run never ends the schedule: the next one starts from the stored rows.
        context.logger.exception("The Last.fm catalogue schedule failed.")
    enqueue(context.config, SCHEDULE_JOB_KIND, dedupe_key="all",
            delay_seconds=WEB_SCHEDULE_SECONDS if in_web else SCHEDULE_SECONDS)


def _due_now(context, connection: Any, most: int) -> tuple[list[int], set[int]]:
    """The pages to queue now, and those of artists just played here (which go first)."""
    hold = store.refresh_hold(connection)
    if is_held(hold, context.config):
        return [], set()
    if hold:
        # The pause is over or the key changed: one page shows whether Last.fm answers again.
        if probe := store.due_pages(connection, 1):
            return [probe[0]["id"]], set()
    _wait_for_quiet(context, connection)
    played = _schedule(context, connection)
    due = [page["id"] for page in store.due_pages(connection, most)]
    # A short batch may not reach an artist just played, so it is put in front.
    return list(dict.fromkeys([*sorted(played), *due]))[:most], played


def _schedule(context, connection: Any) -> set[int]:
    """Brings the reasons up to date and returns the pages of artists just played here."""
    played = store.not_fully_read_since(connection, list(store.page_ids(connection, store.played_here_names(
        connection, PLAYED_WINDOW_SECONDS, HEARD_SECONDS)).values()), FRESH_SECONDS)
    store.set_reason(connection, "played", played, *REASONS["played"], replace=False)
    _link_new_artists(connection)
    connection.commit()
    now = datetime.now(timezone.utc)
    for reason, read in (("recent", _recent_names), ("main", _main_names), ("chart", _chart_names),
                         ("genre", _genre_names), ("popular", _popular_names)):
        read_at = store.list_read_at(connection, reason)
        if read_at is not None and now - read_at < timedelta(seconds=min(DAY, REASONS[reason][1])):
            continue
        context.checkpoint()
        try:
            names = read(context, connection)
        except RefreshPaused as pause:
            # A key may be refused a list and still read pages: the list waits a day, so that it does not stop the
            # pages again right after the pause.
            if pause.refused:
                store.mark_list_read(connection, reason)
                connection.commit()
            raise
        except LastfmError as error:
            # The stored list stays. Last.fm being down is tried again at the next run; a refusal, a day later.
            context.logger.warning("Last.fm did not give the %s list.", reason, exc_info=True)
            connection.rollback()
            if not error.retryable:
                store.mark_list_read(connection, reason)
                connection.commit()
            continue
        store.set_reason(connection, reason, list(store.page_ids(connection, names).values()), *REASONS[reason],
                         replace=True)
        store.mark_list_read(connection, reason)
        connection.commit()
    return set(played)


def _link_new_artists(connection: Any) -> None:
    """Gives local artists without a page their own name's page and the other names histories know them by."""
    artists = store.unlinked_artists(connection, LINK_BATCH)
    if not artists:
        return
    names = [(artist["id"], artist["name"]) for artist in artists]
    names += store.history_spellings(connection, [artist["id"] for artist in artists], SAME_ARTIST_PART)
    pages = store.page_ids(connection, [name for _artist_id, name in names])
    store.link_pages(connection, sorted({(artist_id, pages[name]) for artist_id, name in names if name in pages}))
    store.set_reason(connection, "library", sorted(set(pages.values())), *REASONS["library"], replace=False)


def _recent_names(_context, connection: Any) -> list[str]:
    return store.recently_heard_names(connection, RECENT_SECONDS)


def _main_names(_context, connection: Any) -> list[str]:
    return store.recently_heard_names(connection, MAIN_SECONDS, MAIN_ARTISTS)


def _popular_names(_context, connection: Any) -> list[str]:
    return store.most_heard_names(connection, POPULAR_LISTENERS, REASONS["popular"][1], POPULAR_A_DAY)


def _wait_for_quiet(context, connection: Any) -> None:
    """In the web process, waits until it has served no one for a moment; under steady use the run ends instead."""
    if not in_web_process(context.config):
        return
    connection.commit()  # no transaction stays open while it waits
    until = time.monotonic() + WEB_LONGEST_WAIT_SECONDS
    while (idle := foreground_requests.idle_seconds()) < WEB_QUIET_SECONDS:
        if time.monotonic() >= until:
            raise RefreshPaused
        context.wait(WEB_QUIET_SECONDS - idle)
        context.checkpoint()


def request(context, connection: Any, read, *arguments):
    """One request to Last.fm, started when the shared limit allows. An answer about the key or the pace, not the
    page, is stored as a pause and ends the run."""
    context.checkpoint()
    _wait_for_quiet(context, connection)
    context.wait(store.take_request_slot(connection))
    context.checkpoint()
    try:
        return read(context.config, *arguments)
    except LastfmError as error:
        pause = _pause_for(error)
        if pause is None:
            raise
        kind, seconds, most_seconds = pause
        connection.rollback()
        hold = store.hold_refresh(connection, kind, error.code, str(error), _credentials_hash(context.config),
                                  seconds, most_seconds)
        connection.commit()
        context.logger.warning("The Last.fm catalogue pauses until %s: %s", hold["retry_at"], error)
        raise RefreshPaused(refused=kind == "refused") from error


def _chart_names(context, connection: Any) -> list[str]:
    chart = request(context, connection, lastfm.get_chart_artists, CHART_ARTISTS)
    pages = store.page_ids(connection, [artist.name for artist in chart])
    for artist in chart:
        if artist.name in pages and artist.plays is not None:
            store.save_totals(connection, pages[artist.name], artist)
    return [artist.name for artist in chart]


def _genre_names(context, connection: Any) -> list[str]:
    names: list[str] = []
    for tag in store.preferred_tags(connection, "main", PREFERRED_GENRES):
        names += request(context, connection, lastfm.get_tag_artists, tag, GENRE_ARTISTS)
    return names


def _web_page_may_run() -> bool:
    """Whether the web process may read a page now: not soon after its start, nor soon after its last one. Pages
    left queued by an earlier process are passed over the same way and stay due."""
    global _last_web_page
    now = time.monotonic()
    if now - _process_started < WEB_START_SECONDS:
        return False
    if _last_web_page is not None and now - _last_web_page < WEB_PAGE_GAP_SECONDS:
        return False
    _last_web_page = now
    return True


def run_refresh_page_job(context) -> None:
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url
    from music_app.worker.runner import JobStopped

    if not catalogue_refresh_enabled(context.config):
        return
    if in_web_process(context.config) and not _web_page_may_run():
        return
    page_id = int(context.payload["page_id"])
    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        hold = store.refresh_hold(connection)
        if is_held(hold, context.config):
            return
        page = store.load_page(connection, page_id)
        wanted = store.page_reasons(connection, page_id) if page else None
        if wanted is None:
            return
        try:
            _refresh_page(context, connection, page, wanted["similar_count"], wanted["interval_seconds"],
                          announce=wanted["played"], new_only=wanted["only_popular"])
            if hold:
                store.release_hold(connection)
                connection.commit()
        except JobStopped:
            raise
        except RefreshPaused:
            connection.rollback()
        except Exception as error:
            # Recorded on the page and tried again later; the schedule queues it, never this job itself.
            connection.rollback()
            store.finish_page(connection, page_id, full=False, error=str(error)[:500], retry_seconds=RETRY_SECONDS)
            connection.commit()
            context.logger.warning("Last.fm page %s could not be refreshed.", page_id, exc_info=True)


def _refresh_page(context, connection: Any, page: dict[str, Any], similar_count: int, interval_seconds: int,
                  *, announce: bool, new_only: bool) -> None:
    """`announce`: someone just played or opened the artist here, so an open page shows the new numbers when they
    arrive. `new_only`: of the similar artists, only those without numbers are asked for."""
    page_id, name = page["id"], page["name"]
    totals = request(context, connection, lastfm.get_artist_totals, name)
    if totals is not None:
        tracks = _all_pages(context, connection, lastfm.get_artist_tracks, name, TRACK_PAGES)
        albums = _all_pages(context, connection, lastfm.get_artist_albums, name, ALBUM_PAGES)
        similar = request(context, connection, lastfm.get_similar_artists, name, similar_count)
        tags = request(context, connection, lastfm.get_artist_tags, name)
    _wait_for_quiet(context, connection)
    # Everything read: the page changes in one transaction, so a stop part way leaves the old numbers whole.
    store.save_totals(connection, page_id, totals)
    similar_pages: dict[str, int] = {}
    if totals is not None:
        album_names = album_keys(name, {item.name: item.plays or 0 for item in albums})
        store.replace_items(connection, page_id, "album", albums, album_names)
        store.replace_items(connection, page_id, "track", tracks, track_keys(
            name, {item.name: item.plays or 0 for item in tracks}, album_names.values()))
        similar_pages = store.page_ids(connection, [artist.name for artist in similar])
        store.replace_similar(connection, page_id, [
            (similar_pages[artist.name], artist.score) for artist in similar if artist.name in similar_pages])
        store.replace_tags(connection, page_id, tags)
        # One artist under several spellings: the page joins every local artist MusicBrainz knows by the id
        # Last.fm gives it, and the artists' other MusicBrainz names get pages of their own, which join the same
        # way once read. A name alone never joins a page to an artist here.
        store.link_artists_of(connection, page_id, totals.mbid)
        other_names = store.page_ids(connection, store.musicbrainz_names(connection, page_id, MUSICBRAINZ_NAMES))
        if other_pages := sorted(set(other_names.values()) - {page_id}):
            store.set_reason(connection, "library", other_pages, *REASONS["library"], replace=False)
    # A play or visit asks for one read; the next one asks again.
    store.drop_reason(connection, page_id, "played")
    store.finish_page(connection, page_id, full=True)
    recalculate_page(connection, page_id, store.join_same_artists(connection, page_id))
    if guest_pages := store.guest_pages(connection, page_id):
        store.set_reason(connection, "guest", guest_pages, *REASONS["guest"], replace=False)
    if announce:
        store.announce_numbers(connection, page_id)
    connection.commit()
    # Similar artists: their totals only, and only those not read within this page's own interval.
    for other in store.stale_pages(connection, sorted(similar_pages.values()), None if new_only else interval_seconds):
        store.save_totals(connection, other["id"], request(context, connection, lastfm.get_artist_totals, other["name"]))
        recalculate_totals(connection, other["id"])
        connection.commit()


def _all_pages(context, connection: Any, read, name: str, most: int) -> list[lastfm.PageItem]:
    items, page_number, pages = [], 1, 1
    while page_number <= min(pages, most):
        listed, pages = request(context, connection, read, name, page_number)
        items += listed
        page_number += 1
    return items
