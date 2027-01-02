"""The reviews of an older year, found when a member asks for them (owner, 2027-01-01).

A request is one row. The job reads the sites' older pages a batch at a time and queues itself again until every site
is read back to the oldest year asked for; what it found stays saved, so a year is read once for everyone.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import date

from music_app.services.release_review_archives import (
    ARCHIVES, OLDEST_REVIEW, complete_from, read_archives, site_is_read, year_progress,
)

REVIEW_YEARS_JOB_KIND = "releases.review-years"
# Reviews on the web start about here; an older year would only read every page of every site.
FIRST_YEAR = 2000
_NEXT_BATCH_SECONDS = 5.0


def year_can_be_asked(year: int, today: date) -> bool:
    return FIRST_YEAR <= year < min(OLDEST_REVIEW.year, today.year)


def oldest_day_asked(catalog) -> date:
    years = catalog.review_years_asked()
    return min(OLDEST_REVIEW, date(min(years), 1, 1)) if years else OLDEST_REVIEW


def years_of(catalog, account_id: int) -> dict[str, object]:
    """A member's years with how far each has come, the newest first, and the years that can be asked for:
    from FIRST_YEAR up to the one before `complete_from`."""
    states = catalog.archive_states()
    return {
        "years": [year_progress(states, year) for year in catalog.review_years_asked(account_id)],
        "first": FIRST_YEAR, "complete_from": max(FIRST_YEAR, complete_from(states)),
    }


def ask_for_year(config: Mapping[str, object], catalog, year: int, account_id: int) -> dict[str, object]:
    """Keeps the request and, unless the year is already read, makes sure its job waits."""
    from music_app.worker import enqueue

    catalog.ask_review_year(year, account_id)
    state = year_progress(catalog.archive_states(), year)
    if not state["ready"]:
        enqueue(config, REVIEW_YEARS_JOB_KIND, dedupe_key="years", delay_seconds=0.0)
    return state


def run_review_years_job(context) -> None:
    """One batch of pages; another run is queued while a site is still short of the oldest year asked for."""
    import time

    from music_app.services.release_catalog import PostgresReleaseCatalog
    from music_app.services.release_refresh import _SOURCE_PAUSE_SECONDS, _job_connection, http_text
    from music_app.worker import enqueue

    config = context.config
    catalog = PostgresReleaseCatalog(config, connect=_job_connection(config))
    oldest = oldest_day_asked(catalog)
    if oldest >= OLDEST_REVIEW:
        return
    user_agent = str(config.get("MUSICBRAINZ_USER_AGENT") or "AlbumHaven")
    read_archives(
        catalog, lambda url: http_text(url, user_agent=user_agent), date.today(),
        pause=lambda: time.sleep(_SOURCE_PAUSE_SECONDS), checkpoint=context.checkpoint, progress=context.progress,
        oldest=oldest,
    )
    states = catalog.archive_states()
    if not all(site_is_read(states.get(name), oldest) for name in ARCHIVES):
        enqueue(config, REVIEW_YEARS_JOB_KIND, dedupe_key="years", delay_seconds=_NEXT_BATCH_SECONDS)
