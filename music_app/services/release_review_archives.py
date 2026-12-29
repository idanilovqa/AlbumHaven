"""The older reviews of the sites that still list them, read once (owner, 2026-12-29).

Each site is read page by page, the newest first, until its reviews are older than OLDEST_REVIEW. Where it stopped is
kept in the database, so a run goes on where the last one ended and a finished site is never read again.
"""
from __future__ import annotations

import urllib.error
from collections.abc import Callable
from datetime import date

from music_app.services.release_feeds import FEEDS, read_posts

OLDEST_REVIEW = date(2025, 1, 1)
PAGES_PER_RUN = 60
# A site whose pages keep holding no review at all has changed; it is left alone.
_PAGE_LIMIT = 400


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
) -> int:
    """Reads up to PAGES_PER_RUN pages, one of each unfinished site in turn. Returns the reviews found."""
    states = catalog.archive_states()
    feeds = {feed["name"]: feed for feed in FEEDS}
    open_sites = {
        name: int((states.get(name) or {}).get("next_page") or 1)
        for name in ARCHIVES if not (states.get(name) or {}).get("finished_at")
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
                    continue
                reviews = None  # past the last page
            except Exception:
                del open_sites[name]
                continue
            kept = [review for review in reviews or () if review.posted >= OLDEST_REVIEW]
            catalog.upsert_reviews(kept)
            oldest = min((review.posted for review in reviews or ()), default=None)
            finished = reviews is None or page >= _PAGE_LIMIT or (oldest is not None and oldest < OLDEST_REVIEW)
            catalog.save_archive_page(name, page=page, found=len(kept), oldest=oldest, finished=finished)
            found += len(kept)
            progress(phase="review-archives", processed=read)
            if finished:
                del open_sites[name]
            else:
                open_sites[name] = page + 1
    return found
