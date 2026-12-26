"""Keeps the Last.fm catalogue fresh in the background: which artist pages are wanted and how often, and the job that
reads one page.

A page is wanted for one or more reasons; it is read once, at the shortest interval and with the most similar
artists its reasons ask for. Similar artists get their totals only and never bring in their own similar artists.
Nothing runs unless the server has a Last.fm key."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from music_app.services import lastfm_catalogue as lastfm
from music_app.services import lastfm_catalogue_store as store
from music_app.services.lastfm import LastfmError, lastfm_api_enabled
from music_app.services.lastfm_popularity import recalculate_page

REFRESH_JOB_KIND = "lastfm.catalogue_page"
SCHEDULE_JOB_KIND = "lastfm.catalogue_schedule"
DAY = 24 * 60 * 60
# reason: (similar artists, seconds between reads). 'played' is an artist heard in Album Haven.
REASONS = {"played": (25, DAY), "recent": (50, DAY), "main": (50, DAY), "chart": (50, DAY),
           "genre": (25, 3 * DAY), "library": (25, 7 * DAY)}
RECENT_SECONDS = 30 * DAY
MAIN_SECONDS = 365 * DAY
MAIN_ARTISTS = 100
CHART_ARTISTS = 100
PREFERRED_GENRES = 10
GENRE_ARTISTS = 50
# A listen counts once this much of it was heard, so skipping through songs starts nothing.
HEARD_SECONDS = 10
# The schedule looks this far back for artists just played, and runs this often.
PLAYED_WINDOW_SECONDS = 15 * 60
SCHEDULE_SECONDS = 2 * 60
# Pages queued by one schedule run, and local artists given a page by one run.
DUE_BATCH = 200
LINK_BATCH = 500
# A name from a history is the artist's own page when this part of its matched plays are the artist's songs.
SAME_ARTIST_PART = 0.8
# An artist's other names from MusicBrainz that get a page of their own to look at.
MUSICBRAINZ_NAMES = 8
# Most of an artist's plays sit in its first pages of 200.
TRACK_PAGES = 3
ALBUM_PAGES = 2
RETRY_SECONDS = 60 * 60
# Played artists wait for nothing else; the rest keep behind scrobbles and imports.
PLAYED_PRIORITY = 10
REFRESH_PRIORITY = 200


def catalogue_refresh_enabled(config: Any) -> bool:
    return lastfm_api_enabled(config) and bool(str(config.get("LASTFM_API_KEY") or "").strip())


def start_catalogue_schedule(config: Any) -> None:
    """Queues the schedule run that keeps itself going (one keyed upsert); nothing without a Last.fm key."""
    from music_app.worker import enqueue

    if catalogue_refresh_enabled(config):
        enqueue(config, SCHEDULE_JOB_KIND, dedupe_key="all")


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
    try:
        with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
            played = _schedule(context, connection)
            due = store.due_pages(connection, DUE_BATCH)
        for page in due:
            enqueue(context.config, REFRESH_JOB_KIND, dedupe_key=str(page["id"]), payload={"page_id": page["id"]},
                    priority=PLAYED_PRIORITY if page["id"] in played else REFRESH_PRIORITY)
    except JobStopped:
        raise
    except Exception:
        # A failed run never ends the schedule: the next one starts from the stored rows.
        context.logger.exception("The Last.fm catalogue schedule failed.")
    enqueue(context.config, SCHEDULE_JOB_KIND, dedupe_key="all", delay_seconds=SCHEDULE_SECONDS)


def _schedule(context, connection: Any) -> set[int]:
    """Brings the reasons up to date and returns the pages of artists just played here."""
    # A play asks for a read only when the last one is a day old, so the reason never outlives its one read.
    played = store.not_fully_read_since(connection, list(store.page_ids(connection, store.played_here_names(
        connection, PLAYED_WINDOW_SECONDS, HEARD_SECONDS)).values()), REASONS["played"][1])
    store.set_reason(connection, "played", played, *REASONS["played"], replace=False)
    _link_new_artists(connection)
    connection.commit()
    now = datetime.now(timezone.utc)
    for reason, read in (("recent", _recent_names), ("main", _main_names), ("chart", _chart_names),
                         ("genre", _genre_names)):
        read_at = store.list_read_at(connection, reason)
        if read_at is not None and now - read_at < timedelta(seconds=min(DAY, REASONS[reason][1])):
            continue
        context.checkpoint()
        try:
            names = read(context, connection)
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


def _request(context, connection: Any, read, *arguments):
    """One request to Last.fm, started when the shared limit allows."""
    context.checkpoint()
    context.wait(store.take_request_slot(connection))
    context.checkpoint()
    return read(context.config, *arguments)


def _chart_names(context, connection: Any) -> list[str]:
    chart = _request(context, connection, lastfm.get_chart_artists, CHART_ARTISTS)
    pages = store.page_ids(connection, [artist.name for artist in chart])
    for artist in chart:
        if artist.name in pages and artist.plays is not None:
            store.save_totals(connection, pages[artist.name], artist)
    return [artist.name for artist in chart]


def _genre_names(context, connection: Any) -> list[str]:
    names: list[str] = []
    for tag in store.preferred_tags(connection, "main", PREFERRED_GENRES):
        names += _request(context, connection, lastfm.get_tag_artists, tag, GENRE_ARTISTS)
    return names


def run_refresh_page_job(context) -> None:
    from music_app.services.postgres_connections import leased_connection
    from music_app.worker import DATABASE_WORKLOAD, database_url
    from music_app.worker.runner import JobStopped

    if not catalogue_refresh_enabled(context.config):
        return
    page_id = int(context.payload["page_id"])
    with leased_connection(database_url(context.config), workload=DATABASE_WORKLOAD) as connection:
        page = store.load_page(connection, page_id)
        wanted = store.page_reasons(connection, page_id) if page else None
        if wanted is None:
            return
        try:
            _refresh_page(context, connection, page, wanted["similar_count"], wanted["interval_seconds"])
        except JobStopped:
            raise
        except Exception as error:
            # Recorded on the page and tried again later; the schedule queues it, never this job itself.
            connection.rollback()
            store.finish_page(connection, page_id, full=False, error=str(error)[:500], retry_seconds=RETRY_SECONDS)
            connection.commit()
            context.logger.warning("Last.fm page %s could not be refreshed.", page_id, exc_info=True)


def _refresh_page(context, connection: Any, page: dict[str, Any], similar_count: int, interval_seconds: int) -> None:
    page_id, name = page["id"], page["name"]
    totals = _request(context, connection, lastfm.get_artist_totals, name)
    if totals is not None:
        tracks = _all_pages(context, connection, lastfm.get_artist_tracks, name, TRACK_PAGES)
        albums = _all_pages(context, connection, lastfm.get_artist_albums, name, ALBUM_PAGES)
        similar = _request(context, connection, lastfm.get_similar_artists, name, similar_count)
        tags = _request(context, connection, lastfm.get_artist_tags, name)
    # Everything read: the page changes in one transaction, so a stop part way leaves the old numbers whole.
    store.save_totals(connection, page_id, totals)
    similar_pages: dict[str, int] = {}
    if totals is not None:
        store.replace_items(connection, page_id, "track", tracks)
        store.replace_items(connection, page_id, "album", albums)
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
    # A play asks for one read; the next play asks again, a day later at the earliest.
    store.drop_reason(connection, page_id, "played")
    store.finish_page(connection, page_id, full=True)
    recalculate_page(connection, page_id)
    connection.commit()
    # Similar artists: their totals only, and only those not read within this page's own interval.
    for other in store.stale_pages(connection, sorted(similar_pages.values()), interval_seconds):
        store.save_totals(connection, other["id"], _request(context, connection, lastfm.get_artist_totals, other["name"]))
        recalculate_page(connection, other["id"])
        connection.commit()


def _all_pages(context, connection: Any, read, name: str, most: int) -> list[lastfm.PageItem]:
    items, page_number, pages = [], 1, 1
    while page_number <= min(pages, most):
        listed, pages = _request(context, connection, read, name, page_number)
        items += listed
        page_number += 1
    return items
