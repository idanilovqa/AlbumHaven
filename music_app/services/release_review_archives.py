"""The older reviews of the sites that still list them, read once (owner, 2026-12-29).

Each site is read page by page, the newest first, until its reviews are older than the day asked for: OLDEST_REVIEW,
or the first day of an older year a member asked for (owner, 2027-01-01). Where it stopped is kept in the database, so
a run goes on where the last one ended and a page is never read twice.
"""
from __future__ import annotations

import urllib.error
from collections.abc import Callable
from datetime import date

from music_app.services.release_feeds import FEEDS, read_posts

OLDEST_REVIEW = date(2025, 1, 1)
PAGES_PER_RUN = 60
# A site that answers far more pages than its years can hold has changed; it is left alone.
_PAGE_LIMIT = 400
_PAGES_A_YEAR = 250
# Reads in a row without an answer after which a site is left alone.
_FAILED_READS = 5


def page_limit(oldest: date) -> int:
    return _PAGE_LIMIT + _PAGES_A_YEAR * max(0, OLDEST_REVIEW.year - oldest.year)


def site_is_read(state: dict[str, object] | None, oldest: date) -> bool:
    """Whether a site's pages have been read back to a day, or it has no older page."""
    state = state or {}
    reached = state.get("oldest")
    return bool(
        state.get("last_page_reached") or int(state.get("failed_reads") or 0) >= _FAILED_READS
        or (reached is not None and reached < oldest)
        or int(state.get("next_page") or 1) > page_limit(oldest)
    )


def complete_from(states: dict[str, dict[str, object]]) -> int:
    """The first year every site is read back to; the years before it are read only when asked for."""
    def site(state: dict[str, object] | None) -> int:
        state = state or {}
        if state.get("last_page_reached") or int(state.get("failed_reads") or 0) >= _FAILED_READS:
            return 0
        reached = state.get("oldest")
        return OLDEST_REVIEW.year if reached is None else reached.year + 1
    return min(OLDEST_REVIEW.year, max(site(states.get(name)) for name in ARCHIVES))


def year_progress(states: dict[str, dict[str, object]], year: int) -> dict[str, object]:
    """How far the read for one year has come: the sites read back to it, of all of them."""
    read = sum(site_is_read(states.get(name), date(year, 1, 1)) for name in ARCHIVES)
    return {"year": year, "sites": len(ARCHIVES), "sites_read": read, "ready": read == len(ARCHIVES)}


def _blogger(page: int) -> str:
    return f"https://soundvoyager.blogspot.com/feeds/posts/default?max-results=100&start-index={(page - 1) * 100 + 1}"


ARCHIVES: dict[str, Callable[[int], str]] = {
    "Pitchfork Album Reviews": lambda page: f"https://pitchfork.com/reviews/albums/?page={page}",
    "NME Album Reviews": lambda page: f"https://www.nme.com/reviews/album/feed?paged={page}",
    "Rolling Stone Album Reviews": lambda page: f"https://www.rollingstone.com/music/music-album-reviews/feed/?paged={page}",
    "Clash Album Reviews": lambda page: f"https://www.clashmusic.com/reviews/feed/?paged={page}",
    "Angry Metal Guy": lambda page: f"https://www.angrymetalguy.com/category/reviews/feed/?paged={page}",
    "The Prog Mind": lambda page: f"https://theprogmind.com/category/album-reviews/feed/?paged={page}",
    "The Prog Report": lambda page: f"https://progreport.com/?s=album+review&feed=rss2&paged={page}",
    "Sound Voyager": _blogger,
}


def read_archives(
    catalog, fetch_text: Callable[[str], str], today: date, *, pause: Callable[[], None],
    checkpoint: Callable[[], None] = lambda: None, progress: Callable[..., None] = lambda **_: None,
    oldest: date = OLDEST_REVIEW,
) -> int:
    """Reads up to PAGES_PER_RUN pages, one of each unfinished site in turn. Returns the reviews found."""
    states = catalog.archive_states()
    feeds = {feed["name"]: feed for feed in FEEDS}
    open_sites = {
        name: int((states.get(name) or {}).get("next_page") or 1)
        for name in ARCHIVES if not site_is_read(states.get(name), oldest)
    }
    found = read = 0
    while open_sites and read < PAGES_PER_RUN:
        for name, page in list(open_sites.items()):
            if read == PAGES_PER_RUN:
                break
            checkpoint()
            pause()
            read += 1
            try:
                posts, _albums, reviews = read_posts(feeds[name], fetch_text(ARCHIVES[name](page)), today)
                if not posts and not reviews:
                    reviews = None
            except urllib.error.HTTPError as error:
                if error.code not in {400, 404, 410}:
                    del open_sites[name]  # not answering now: the next run asks for this page again
                    catalog.note_archive_failure(name)
                    continue
                reviews = None  # past the last page
            except Exception:
                del open_sites[name]
                catalog.note_archive_failure(name)
                continue
            kept = [review for review in reviews or () if review.posted >= oldest]
            catalog.upsert_reviews(kept)
            reached = min((review.posted for review in reviews or ()), default=None)
            finished = reviews is None or page >= page_limit(oldest) or (reached is not None and reached < oldest)
            catalog.save_archive_page(
                name, page=page, found=len(kept), oldest=reached, finished=finished, last_page=reviews is None)
            found += len(kept)
            progress(phase="review-archives", processed=read)
            if finished:
                del open_sites[name]
            else:
                open_sites[name] = page + 1
    return found
