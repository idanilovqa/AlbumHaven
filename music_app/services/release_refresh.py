"""The daily refresh of the release catalogue: news feeds, newsletters, ListenBrainz, MusicBrainz and shops.

Each source is one plain HTTP read. Sources are read one after another with a pause, a refusal (429) ends that
source for the day, and one failing source never stops the others. The job queues its own next run.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from datetime import date, timedelta

from music_app.services import musicbrainz_http
from music_app.services.cover_provider_discogs import background_discogs_json
from music_app.services.cover_lookup_runtime import fetch_remote_cover_bytes
from music_app.services.release_album_facts import COVER_ART_ARCHIVE, LIVE_TITLE
from music_app.services.release_announcements import Announcement
from music_app.services.release_catalog import PostgresReleaseCatalog
from music_app.services.release_feeds import FEEDS, NO_CLAUDE_SOURCES, read_posts
from music_app.services.release_member_sites import fetch_public_text, check_member_site
from music_app.services.release_genres import filter_genres, genre_for_tags, is_excluded as _is_excluded, known_genres, shown_genres
from music_app.services.release_identity import artist_identity, core_title, date_precision, release_identity_key
from music_app.services.release_calendars import CALENDARS
from music_app.services.release_mentions import Post, candidate_titles, mentioned_albums, names_artist
from music_app.services.release_newsletters import Mail, newsletter_mailbox, read_new_mail
from music_app.services.release_review_archives import read_archives
from music_app.services.release_review_banners import banner_rating, banner_addresses, page_banner_rating
from music_app.services.release_review_estimates import estimated_rating, estimates_client
from music_app.services.release_review_features import featured_albums
from music_app.services.release_review_pages import article_text, page_picture, page_verdict, verdict_score
from music_app.services.release_reviews import names_several_albums
from music_app.services.release_shops import (
    EXCHANGE_RATES_URL, JUST_FOR_KICKS, SHOPIFY_SHOPS, WOOCOMMERCE_SHOPS, exchange_rates, just_for_kicks_links, shopify_links,
    woocommerce_links,
)

RELEASE_REFRESH_JOB_KIND = "releases.refresh"
REFRESH_INTERVAL_SECONDS = 24 * 60 * 60
LISTENBRAINZ_API = "https://api.listenbrainz.org/1"
FRESH_RELEASE_DAYS = 90  # the most the ListenBrainz endpoint serves each way
# Of an artist near the library, an album no source names: at most this many, so one who re-issues a whole catalogue in a
# week does not fill the page.
UNNAMED_ALBUMS_PER_ARTIST = 2
# Titles from newsletters asked of MusicBrainz in one run; the mails left over wait for the next one.
NEWSLETTER_TITLES_PER_RUN = 120
NEWSLETTER_REFUSALS_PER_RUN = 3
ANNOUNCED_ALBUMS_PER_RUN = 80
CALENDAR_ALBUMS_PER_RUN = 300
NEW_ALBUM_DAYS = 365
# Sites that print a rating on the review's page and not in the feed.
RATED_ON_PAGE = ("feed:NME Album Reviews", "feed:Rolling Stone Album Reviews", "feed:Clash Album Reviews",
                 "feed:The Prog Mind")
REVIEW_PAGES_PER_RUN = 300
# Each costs a paid question to Claude; older reviews follow over the next days.
REVIEW_ESTIMATES_PER_RUN = 100
_RESPONSE_BYTES = 30_000_000
_READ_ATTEMPTS = 3
_SOURCE_PAUSE_SECONDS = 2.0


class SourceRefused(Exception):
    """The source answered 429 or 403: leave it alone until the next daily run."""


def http_text(
    url: str, *, user_agent: str, body: object | None = None, timeout: float = 90.0, accept: str = "*/*",
) -> str:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers={
        "User-Agent": user_agent, "Accept": accept, "Content-Type": "application/json",
    })
    for attempt in range(1, _READ_ATTEMPTS + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 (fixed https sources)
                return response.read(_RESPONSE_BYTES).decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            if error.code in {403, 429}:
                raise SourceRefused(url.split("/")[2]) from None
            if error.code < 500 or attempt == _READ_ATTEMPTS:
                raise
        except OSError:  # a dropped connection or a timeout; the source runs once a day, so ask again now
            if attempt == _READ_ATTEMPTS:
                raise
        time.sleep(attempt * 5)
    raise AssertionError("unreachable")


def http_json(url: str, *, user_agent: str, body: object | None = None, timeout: float = 90.0):
    return json.loads(http_text(url, user_agent=user_agent, body=body, timeout=timeout, accept="application/json"))


# --- ListenBrainz -----------------------------------------------------------------------------------------------

def listenbrainz_releases(
    fetch: Callable[..., object], today: date, posts: Iterable[Post] = (),
    listed: Mapping[str, str] | None = None, near: Callable[[Iterable[str]], set[str]] = lambda _names: set(),
) -> list[dict[str, object]]:
    """Albums and EPs released or announced around today, each with a genre, that are worth listing (owner, 2027-01-01):
    a post or an album calendar (``listed``: identity key to genre) names them, or their artist is near the library.
    A named album takes its source's genre when its artist has no tags.
    """
    query = urllib.parse.urlencode({
        "days": FRESH_RELEASE_DAYS, "past": "true", "future": "true", "sort": "release_date",
        "release_date": today.isoformat(),
    })
    payload = fetch(f"{LISTENBRAINZ_API}/explore/fresh-releases/?{query}") or {}
    by_group: dict[str, dict] = {}
    for release in (payload.get("payload") or {}).get("releases") or []:
        if (
            release.get("release_group_primary_type") in {"Album", "EP"}
            and not release.get("release_group_secondary_type")
            and release.get("release_group_mbid") and release.get("artist_mbids")
            and release.get("artist_credit_name") != "Various Artists"
            and not LIVE_TITLE.search(str(release.get("release_name") or ""))
        ):
            by_group.setdefault(release["release_group_mbid"], release)
    named = mentioned_albums(posts, (
        {"id": group, "artist": release["artist_credit_name"], "title": release["release_name"]}
        for group, release in by_group.items()
    ))
    for group, release in by_group.items():
        genre = (listed or {}).get(release_identity_key(release["artist_credit_name"], release["release_name"]))
        if genre is not None:
            named[group] = named.get(group) or genre
    close = near({release["artist_credit_name"] for release in by_group.values()})
    kept, unnamed = [], Counter()
    for group, release in sorted(by_group.items(), key=lambda item: str(item[1].get("release_date") or ""), reverse=True):
        if group not in named:
            artist = release["artist_credit_name"]
            unnamed[artist] += 1
            if artist not in close or unnamed[artist] > UNNAMED_ALBUMS_PER_ARTIST:
                continue
        kept.append(release)
    wanted = sorted({release["artist_mbids"][0] for release in kept})
    artist_tags: dict[str, list[str]] = {}
    for start in range(0, len(wanted), 40):
        chunk = ",".join(wanted[start:start + 40])
        for row in fetch(f"{LISTENBRAINZ_API}/metadata/artist/?inc=tag&artist_mbids={chunk}") or []:
            tags = ((row.get("tag") or {}).get("artist")) or []
            ranked = sorted(tags, key=lambda tag: int(tag.get("count") or 0), reverse=True)
            artist_tags[row["artist_mbid"]] = [str(tag.get("tag") or "") for tag in ranked]
    result = []
    for release in kept:
        dated = date_precision(str(release.get("release_date") or ""))
        tags = artist_tags.get(release["artist_mbids"][0]) or release.get("release_tags") or []
        genre = genre_for_tags(tags)
        if not genre and not _is_excluded(tags):
            genre = named.get(release["release_group_mbid"], "")
        if dated is None or not genre:
            continue
        cover = ""
        if release.get("caa_id") and release.get("caa_release_mbid"):
            cover = f"{COVER_ART_ARCHIVE}/release/{release['caa_release_mbid']}/{release['caa_id']}"
        result.append({
            "identity_key": release_identity_key(release["artist_credit_name"], release["release_name"]),
            "release_group_mbid": release["release_group_mbid"], "release_mbid": release.get("release_mbid"),
            "artist": release["artist_credit_name"], "title": release["release_name"],
            "release_date": dated[0], "date_precision": dated[1],
            "release_type": release["release_group_primary_type"], "genre": genre,
            "genre_names": shown_genres(known_genres(release.get("release_tags") or []), known_genres(tags)) or None,
            "filter_genres": filter_genres([*(release.get("release_tags") or []), *tags], genre),
            "cover_url": f"{cover}.jpg" if cover else "", "cover_thumbnail_url": f"{cover}-500.jpg" if cover else "",
        })
    return result


# --- newsletters ------------------------------------------------------------------------------------------------

def newsletter_release(
    mail: Mail, title: str, search: Callable[[str], Mapping[str, object] | None], today: date,
) -> dict[str, object] | None:
    """The new album or EP MusicBrainz knows under a mail's title, by an artist the mail names; else None.

    MusicBrainz dates an album by its first release, so a reissue in a newsletter finds nothing here.
    """
    since, wanted = today - timedelta(days=NEW_ALBUM_DAYS), core_title(title)
    phrase = wanted.replace('"', " ")
    payload = search(f'releasegroup:"{phrase}" AND firstreleasedate:[{since.isoformat()} TO {today.year + 2}]') or {}
    for group in payload.get("release-groups") or []:
        artist = "".join(
            f"{credit.get('name') or ''}{credit.get('joinphrase') or ''}" for credit in group.get("artist-credit") or []
        )
        dated = date_precision(str(group.get("first-release-date") or ""))
        if (
            group.get("primary-type") not in {"Album", "EP"} or group.get("secondary-types")
            or dated is None or dated[0] < since or core_title(str(group.get("title") or "")) != wanted
            or not names_artist(mail.post, artist)
        ):
            continue
        tags = [str(tag.get("name") or "") for tag in
                sorted(group.get("tags") or [], key=lambda tag: int(tag.get("count") or 0), reverse=True)]
        genre = genre_for_tags(tags) or ("" if _is_excluded(tags) else mail.post.genre)
        if not genre:
            continue
        releases = group.get("releases") or []
        return {
            "identity_key": release_identity_key(artist, group["title"]), "release_group_mbid": group["id"],
            "release_mbid": releases[0]["id"] if releases else None, "artist": artist, "title": group["title"],
            "release_date": dated[0], "date_precision": dated[1], "release_type": group["primary-type"],
            "genre": genre, "genre_names": shown_genres(known_genres(tags)) or None,
            "filter_genres": filter_genres(tags, genre),
            "cover_url": "", "cover_thumbnail_url": "",
        }
    return None


# --- albums only the news knows ----------------------------------------------------------------------------------

def _lucene(value: str) -> str:
    return re.sub(r'(["\\\\])', " ", value)


def _artist_name(credits: Iterable[Mapping[str, object]]) -> str:
    return "".join(f"{credit.get('name') or ''}{credit.get('joinphrase') or ''}" for credit in credits)


def _tag_names(item: Mapping[str, object]) -> list[str]:
    ranked = sorted(item.get("tags") or [], key=lambda tag: int(tag.get("count") or 0), reverse=True)
    return [str(tag.get("name") or "") for tag in ranked]


def announced_release(
    album: Announcement, musicbrainz: Callable[[str, str], Mapping[str, object] | None],
    discogs: Callable[[str, str], Mapping[str, object]] | None, today: date, *, needs_genre: bool = True,
) -> dict[str, object] | None:
    """A news post's album after asking MusicBrainz and then Discogs about it; None when it should not be shown.

    Listed: their facts win. Listed years ago, or as a concert or a compilation: the post is about a reissue, so
    nothing. Listed nowhere: the album stands on the post alone, which is how the news is ahead of the databases.
    """
    since, artist, title = today - timedelta(days=NEW_ALBUM_DAYS), artist_identity(album.artist), core_title(album.title)
    release = {
        "identity_key": album.identity_key, "release_group_mbid": None, "release_mbid": None, "artist": album.artist,
        "title": album.title, "release_date": album.release_date, "date_precision": "day",
        "release_type": album.release_type, "genre": "", "cover_url": "", "cover_thumbnail_url": "", "source": album.source.removeprefix("feed:"),
    }
    tags: list[str] = []
    asked = musicbrainz("release-group", f'releasegroup:"{_lucene(album.title)}" AND artist:"{_lucene(album.artist)}"') or {}
    for group in asked.get("release-groups") or []:
        credited = _artist_name(group.get("artist-credit") or [])
        if (
            group.get("primary-type") not in {"Album", "EP"} or artist_identity(credited) != artist
            or core_title(str(group.get("title") or "")) != title
        ):
            continue
        dated = date_precision(str(group.get("first-release-date") or ""))
        if group.get("secondary-types") or (dated is not None and dated[0] < since):
            return None
        editions = group.get("releases") or []
        release.update(
            identity_key=release_identity_key(credited, group["title"]), release_group_mbid=group["id"],
            release_mbid=editions[0]["id"] if editions else None, artist=credited, title=group["title"],
            release_type=group["primary-type"],
        )
        if dated is not None and dated[1] == "day":
            release["release_date"] = dated[0]
        tags = _tag_names(group)
        break
    if discogs is not None:
        for found in discogs(album.artist, album.title).get("results") or []:
            credited, _, name = str(found.get("title") or "").partition(" - ")
            credited = re.sub(r"\*|\s\(\d+\)", "", credited)  # Discogs numbers namesakes: "Other (3)"
            if artist_identity(credited) != artist or core_title(name) != title:
                continue
            year, formats = str(found.get("year") or ""), set(found.get("format") or ())
            if release["release_group_mbid"] is None and (
                (year.isdigit() and int(year) < since.year) or formats & {"Single", "Compilation"}
            ):
                return None
            tags = tags or [str(tag) for tag in [*(found.get("style") or []), *(found.get("genre") or [])]]
    if not tags and not album.genre:
        for known in (musicbrainz("artist", f'artist:"{_lucene(album.artist)}"') or {}).get("artists") or []:
            if artist_identity(str(known.get("name") or "")) == artist:
                tags = _tag_names(known)
                break
    release["genre_names"] = shown_genres(known_genres(tags)) or None
    release["genre"] = genre_for_tags(tags) or ("" if _is_excluded(tags) else album.genre)
    release["filter_genres"] = filter_genres(tags, release["genre"])
    # A calendar's album is listed before anybody tagged it; the lookups that follow find its genre.
    wanted = release["genre"] or not (needs_genre or _is_excluded(tags))
    return release if wanted and release["release_date"] >= since else None


# --- MusicBrainz track lists ------------------------------------------------------------------------------------

# --- the job ----------------------------------------------------------------------------------------------------

def refresh_releases(
    config: Mapping[str, object], *, logger, checkpoint: Callable[[], None] = lambda: None,
    progress: Callable[..., None] = lambda **_: None, catalog: PostgresReleaseCatalog | None = None,
    fetch: Callable[..., object] | None = None, fetch_text: Callable[[str], str] | None = None,
    fetch_site_text: Callable[[str], str] | None = None,
    read_mail: Callable[..., list[Mail]] = read_new_mail, today: date | None = None,
    pause: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    catalog = catalog or PostgresReleaseCatalog(config, connect=_job_connection(config))
    user_agent = str(config.get("MUSICBRAINZ_USER_AGENT") or "AlbumHaven")
    fetch = fetch or (lambda url, body=None: http_json(url, user_agent=user_agent, body=body))
    fetch_text = fetch_text or (lambda url: http_text(url, user_agent=user_agent))
    fetch_site_text = fetch_site_text or (lambda url: fetch_public_text(url, user_agent=user_agent))
    musicbrainz = str(config.get("MUSICBRAINZ_BASE_URL") or "https://musicbrainz.org/ws/2").rstrip("/")
    today = today or date.today()
    summary: dict[str, object] = {}

    def source(name: str, work: Callable[[], int]) -> None:
        checkpoint()
        progress(phase=name)
        try:
            count = work()
        except SourceRefused:
            catalog.record_refresh(name, status="refused", error_class="SourceRefused")
            summary[name] = "refused"
        except Exception as error:  # one source's failure must not stop the others
            logger.warning("Release refresh source %s failed: %s", name, type(error).__name__)
            catalog.record_refresh(name, status="failed", error_class=type(error).__name__)
            summary[name] = "failed"
        else:
            catalog.record_refresh(name, status="ok", item_count=count)
            summary[name] = count

    posts: list[Post] = []
    announced: dict[str, Announcement] = {}
    mails: list[Mail] = []

    def read_feed(feed: Mapping[str, str]) -> int:
        found, albums, reviews = read_posts(feed, fetch_text(feed["url"]), today)
        posts.extend(found)
        catalog.upsert_reviews(reviews)
        for album in albums:  # the newest post about an album has its latest date
            if album.identity_key not in announced or announced[album.identity_key].posted < album.posted:
                announced[album.identity_key] = album
        return len(found)

    for feed in FEEDS:
        source(f"feed:{feed['name']}", lambda feed=feed: read_feed(feed))

    def read_newsletters() -> int:
        mails.extend(read_mail(mailbox, unread_of=catalog.newsletters_to_read, today=today))
        posts.extend(mail.post for mail in mails)
        return len(mails)

    mailbox = newsletter_mailbox(config)
    if mailbox is not None:
        source("newsletters", read_newsletters)

    calendar: dict[str, Announcement] = {}

    def read_calendar(read: Callable[..., list[Announcement]]) -> int:
        found = read(fetch_text, today)
        for album in found:
            calendar.setdefault(album.identity_key, album)
        return len(found)

    for name, read in CALENDARS:
        source(f"calendar:{name}", lambda read=read: read_calendar(read))
    if config.get("LASTFM_API_KEY") and config.get("LASTFM_API_ROOT"):
        source("similar-artists", lambda: catalog.near_artists.read_similar(config, fetch, checkpoint=checkpoint, pause=pause))

    source("listenbrainz", lambda: catalog.upsert_releases(listenbrainz_releases(
        fetch, today, posts, {key: album.genre for key, album in calendar.items()}, catalog.near_artists.near)) or 0)

    def search_musicbrainz(entity: str, query: str):
        payload, metadata = musicbrainz_http.get_json(
            f"{musicbrainz}/{entity}?{urllib.parse.urlencode({'query': query, 'limit': 10, 'fmt': 'json'})}",
            user_agent, context="release-catalog",
        )
        if payload is None and metadata.get("status") not in {"not_found", "cached_miss"}:
            raise SourceRefused("musicbrainz")
        return payload

    def search_discogs(artist: str, title: str) -> Mapping[str, object]:
        payload = background_discogs_json(
            "/database/search", user_agent, {"type": "release", "artist": artist, "release_title": title, "per_page": 25}, config)
        if payload is None:
            raise SourceRefused("discogs")
        return payload

    discogs = search_discogs if config.get("DISCOGS_AUTH_ENABLED") else None

    def news_albums() -> int:
        listed = catalog.listed_by_musicbrainz(announced)
        waiting = sorted((album for key, album in announced.items() if key not in listed), key=lambda album: album.posted)
        added = 0
        for album in waiting[-ANNOUNCED_ALBUMS_PER_RUN:]:
            checkpoint()
            # A refusal ends the step: an album that could not be checked is not added until it was.
            release = announced_release(album, search_musicbrainz, discogs, today)
            if release is not None:
                added += catalog.upsert_releases([release])
        return added

    if announced:
        source("news-albums", news_albums)

    def calendar_albums() -> int:
        """A calendar's albums nothing listed yet, the ones nearest to today first."""
        known = catalog.listed_keys(calendar)
        waiting = sorted((album for key, album in calendar.items() if key not in known),
                         key=lambda album: abs((album.release_date - today).days))
        added = 0
        for album in waiting[:CALENDAR_ALBUMS_PER_RUN]:
            checkpoint()
            release = announced_release(album, search_musicbrainz, discogs, today, needs_genre=False)
            if release is not None:
                added += catalog.upsert_releases([release])
        return added

    if calendar:
        source("calendar-albums", calendar_albums)

    def newsletter_albums() -> int:
        asked = added = refused = 0
        for mail in mails:
            titles = candidate_titles(mail.post.text)
            if asked and asked + len(titles) > NEWSLETTER_TITLES_PER_RUN:
                break
            found = []
            try:
                for title in titles[:NEWSLETTER_TITLES_PER_RUN]:
                    checkpoint()
                    release = newsletter_release(mail, title, lambda query: search_musicbrainz("release-group", query), today)
                    if release is not None:
                        found.append(release)
            except SourceRefused:  # not recorded as read, so the next run asks for this mail again
                refused += 1
                if refused == NEWSLETTER_REFUSALS_PER_RUN:
                    raise
                continue
            asked += len(titles)
            added += catalog.upsert_releases(found)
            # Recorded last: a mail interrupted halfway is read again.
            catalog.record_newsletter(mail.message_id, sender=mail.sender, received_at=mail.received_at, found=len(found))
        return added

    if mails:
        source("newsletter-albums", newsletter_albums)

    for shop in SHOPIFY_SHOPS:
        pause(_SOURCE_PAUSE_SECONDS)
        source(f"shop:{shop['shop']}", lambda shop=shop: catalog.upsert_shop_links(
            shopify_links(shop, fetch(f"{shop['base']}/products.json?limit=250") or {}, today)
        ))

    for shop in WOOCOMMERCE_SHOPS:
        pause(_SOURCE_PAUSE_SECONDS)
        source(f"shop:{shop['shop']}", lambda shop=shop: catalog.upsert_shop_links(woocommerce_links(
            shop, fetch(f"{shop['base']}/wp-json/wc/store/v1/products?per_page=100&orderby=date") or [], today,
        )))

    def just_for_kicks() -> int:
        links: dict[tuple[str, str], dict[str, object]] = {}
        for index, page in enumerate(JUST_FOR_KICKS["pages"]):
            if index:
                pause(_SOURCE_PAUSE_SECONDS)
            for link in just_for_kicks_links(fetch_text(JUST_FOR_KICKS["base"] + page), today):
                links.setdefault((str(link["edition_key"]), str(link["shop"])), link)
        if not links:
            raise ValueError("The shop's pages no longer read as products.")
        return catalog.upsert_shop_links(links.values())

    source("shop:Just For Kicks", just_for_kicks)

    def shop_exchange_rates() -> int:
        read = exchange_rates(fetch_text(EXCHANGE_RATES_URL))
        return catalog.keep_exchange_rates(read["day"], read["rates"])

    source("exchange-rates", shop_exchange_rates)

    def member_sites() -> int:
        """The sites members added. One site's failure is recorded on that site and never stops the next."""
        read = 0
        for site in catalog.member_sites_to_read():
            checkpoint()
            pause(_SOURCE_PAUSE_SECONDS)
            read += check_member_site(catalog, site, fetch_site_text, today)["status"] == "ok"
        return read

    source("member-sites", member_sites)

    source("review-archives", lambda: read_archives(
        catalog, fetch_text, today, pause=lambda: pause(_SOURCE_PAUSE_SECONDS), checkpoint=checkpoint, progress=progress))

    def fetch_picture(url: str) -> bytes | None:
        return fetch_remote_cover_bytes(url, user_agent=user_agent)[0]

    def split_feature(review: Mapping[str, object], document: str) -> int:
        """One review for each album of an article that reviews several, in place of the article's own."""
        parts = []
        for album in featured_albums(f"{review['artist']} – {review['title']}", document):
            banners = banner_addresses(album.part)
            verdict = album.verdict or (banner_rating(fetch_picture(banners[0]) or b"") if len(banners) == 1 else "")
            parts.append({"artist": album.artist, "title": album.title, "verdict": verdict, "score": verdict_score(verdict),
                          "image_url": album.image_url, "url": f"{review['url']}#{album.anchor}",
                          "identity_key": release_identity_key(album.artist, album.title)})
        catalog.split_review(review["id"], parts)
        return sum(bool(part["verdict"]) for part in parts)

    def review_pages() -> int:
        """The rating a review's page prints and its feed leaves out."""
        rated = 0
        for review in catalog.reviews_to_check(RATED_ON_PAGE, REVIEW_PAGES_PER_RUN):
            checkpoint()
            pause(1.0)
            try:
                read = fetch_site_text if review["site_id"] else fetch_text
                document = read(review["url"])
                if names_several_albums(review["artist"]):
                    rated += split_feature(review, document)
                    continue
                catalog.save_review_picture(review["id"], page_picture(document))
                verdict = page_verdict(document) or page_banner_rating(document, fetch_picture)
            except SourceRefused:
                raise
            except Exception:  # a page that is gone says nothing about the next one
                verdict = ""
            catalog.save_page_verdict(review["id"], verdict, verdict_score(verdict))
            rated += bool(verdict)
        return rated

    source("review-pages", review_pages)

    def review_estimates() -> int:
        """A verdict in the review's own words, and a score, for reviews that print none."""
        client, estimated = estimates_client(estimates_key), 0
        for review in catalog.reviews_to_estimate(RATED_ON_PAGE, REVIEW_ESTIMATES_PER_RUN, NO_CLAUDE_SOURCES):
            checkpoint()
            pause(1.0)
            try:
                read = fetch_site_text if review["site_id"] else fetch_text
                document = read(review["url"])
                catalog.save_review_picture(review["id"], page_picture(document))
                text = article_text(document)
            except Exception:  # a page that is gone, or a site that refuses, says nothing about the next one
                text = ""
            estimate = estimated_rating(client, review["artist"], review["title"], text)
            catalog.save_estimate(review["id"], estimate)
            estimated += estimate is not None
        return estimated

    estimates_key = str(config.get("ALBUM_HAVEN_ANTHROPIC_API_KEY") or "").strip()
    if estimates_key:
        source("review-estimates", review_estimates)

    source("album-pages", catalog.add_page_rows)

    # What is new here is looked up by the covers job (release_met_albums).
    source("doubles", catalog.hide_doubles)
    source("near-artists", catalog.near_artists.mark_listed)
    source("finished-wants", catalog.remove_finished_wants)
    return summary


def _job_connection(config: Mapping[str, object]):
    """Job writes use the background workload's leased connections, never a request's pool."""
    from music_app.worker import connection_factory

    connect = connection_factory(config)
    return lambda _url: connect()


def run_release_refresh_job(context) -> None:
    """The daily job: refresh, then queue tomorrow's run (the dedupe key keeps one waiting job)."""
    from music_app.worker import enqueue

    try:
        refresh_releases(context.config, logger=context.logger, checkpoint=context.checkpoint, progress=context.progress)
    finally:
        if context.config.get("ALBUM_HAVEN_RELEASE_REFRESH_ENABLED") is True:
            enqueue(context.config, RELEASE_REFRESH_JOB_KIND, dedupe_key="daily", delay_seconds=REFRESH_INTERVAL_SECONDS)


def ensure_release_refresh_queued(config: Mapping[str, object]) -> None:
    """Called once at startup: one waiting job exists from then on. A first run starts within a minute."""
    from music_app.worker import enqueue

    if config.get("ALBUM_HAVEN_RELEASE_REFRESH_ENABLED") is not True:
        return
    last = PostgresReleaseCatalog(config).last_refresh()
    delay = 60.0
    if last is not None:
        from datetime import datetime, timezone

        delay = max(60.0, REFRESH_INTERVAL_SECONDS - (datetime.now(timezone.utc) - last).total_seconds())
    enqueue(config, RELEASE_REFRESH_JOB_KIND, dedupe_key="daily", delay_seconds=delay)
