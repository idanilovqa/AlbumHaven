"""The daily refresh of the release catalogue: news feeds, newsletters, ListenBrainz, MusicBrainz and shops.

Each source is one plain HTTP read. Sources are read one after another with a pause, a refusal (429) ends that
source for the day, and one failing source never stops the others. The job queues its own next run.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from datetime import date, timedelta

from music_app.services import musicbrainz_http
from music_app.services.release_catalog import PostgresReleaseCatalog
from music_app.services.release_feeds import FEEDS, feed_posts
from music_app.services.release_identity import core_title, normalize_text, release_identity_key
from music_app.services.release_mentions import Post, candidate_titles, mentioned_albums, names_artist
from music_app.services.release_newsletters import Mail, newsletter_mailbox, read_new_mail

RELEASE_REFRESH_JOB_KIND = "releases.refresh"
REFRESH_INTERVAL_SECONDS = 24 * 60 * 60
LISTENBRAINZ_API = "https://api.listenbrainz.org/1"
COVER_ART_ARCHIVE = "https://coverartarchive.org"
FRESH_RELEASE_DAYS = 90  # the most the ListenBrainz endpoint serves each way
# A released album needs this many ListenBrainz listeners of its artist; an announced one is always kept.
PAST_RELEASE_MIN_LISTENERS = 3500
DETAILS_PER_RUN = 150
# Titles from newsletters asked of MusicBrainz in one run; the mails left over wait for the next one.
NEWSLETTER_TITLES_PER_RUN = 120
NEWSLETTER_REFUSALS_PER_RUN = 3
NEW_ALBUM_DAYS = 365
_RESPONSE_BYTES = 30_000_000
_READ_ATTEMPTS = 3
_SOURCE_PAUSE_SECONDS = 2.0

# First match wins, in this order.
_GENRE_RULES = tuple((name, re.compile(pattern, re.I)) for name, pattern in (
    ("Prog", r"prog|krautrock|canterbury"),
    ("Metal", r"metal|doom|djent|sludge"),
    ("World", r"^world|afrobeat|afro-?|latin|cumbia|mbalax|desert blues|flamenco|fado|african|balkan|turkish|raga|persian"),
    ("Folk", r"folk|singer.songwriter|celtic|americana"),
    ("Jazz", r"jazz|fusion|bossa"),
    ("Electronic", r"electro|techno|house|ambient|synth|idm|trance|drum and bass|downtempo|trip hop|experimental|drone"),
    ("Rock", r"rock|punk|grunge|shoegaze|blues|hardcore|emo|indie"),
    ("Pop", r"pop|soul|r&b|funk|disco"),
))
_EXCLUDED_TAGS = re.compile(r"hip.?hop|rap|trap|k-?pop|j-?pop|idol|vocaloid|classical|country|children|anime|visual kei|comedy", re.I)
_LIVE_TITLE = re.compile(r"\blive\b|\bin concert\b|\bunplugged\b|\bbootleg\b", re.I)

# Shopify shops serve their catalogue as JSON at /products.json. genre is the shop's default for an album the
# catalogue does not know; world_tags limits a general shop to its world music.
SHOPIFY_SHOPS = (
    {"shop": "Band Wagon USA", "base": "https://www.thebandwagonusa.com"},
    {"shop": "InsideOut", "base": "https://www.insideoutshop.de"},
    {"shop": "GEP", "base": "https://gep.co.uk"},
    {"shop": "Karisma Records", "base": "https://shop.karismarecords.no"},
    {"shop": "Nuclear Blast", "base": "https://www.nuclearblast.com"},
    {"shop": "Mascot", "base": "https://www.mascotlabelgroup.com"},
    {"shop": "Mr Bongo", "base": "https://mrbongo.com", "artist_is_vendor": True,
     "tags": {"Latin", "African", "Brazilian", "Afrobeat", "World", "Brazil", "Africa", "Cumbia", "Highlife", "Samba"}},
)
SHOP_LISTED_WITHIN_DAYS = 90
JUST_FOR_KICKS = {"shop": "Just For Kicks", "base": "https://www.justforkicks.de",
                  "pages": ("/neuerscheinungen/", "/coming-soon/")}
_MUSIC_FORMAT = (
    r"\b(?:\d*\s?x?\s?LPs?|\d*CDs?|vinyl|blu-?ray|dvd|digipa[ck]|mediabook|artbook|cassette|box ?set|digisleeve)\b"
)
_MUSIC = re.compile(_MUSIC_FORMAT, re.I)
_NOT_MUSIC = re.compile(r"\bused (?:cds?|dvds?|lps?|vinyl)\b|shirt|hood|patch|mug|test ?pressing|funko|bundle|\b7\"|\b7 ?inch|\(7|reissue collection|digital", re.I)
_MONTHS = {name: index + 1 for index, name in enumerate(
    "january february march april may june july august september october november december".split()
)}
_MONTH_NAMES = "|".join(_MONTHS)
_DATE_MONTH_FIRST = re.compile(
    r"(?i)(?:out|release[ds]?(?: date)?|available|ships?|shipping|erscheint|on)[^.]{0,30}?\b(" + _MONTH_NAMES
    + r")\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(20\d\d)"
)
_DATE_DAY_FIRST = re.compile(
    r"(?i)(?:out|release[ds]?|available|on)[^.]{0,30}?\b(\d{1,2})(?:st|nd|rd|th)?\s+(" + _MONTH_NAMES + r"),?\s+(20\d\d)"
)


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

def genre_for_tags(tags: Iterable[str]) -> str:
    names = [str(tag) for tag in tags][:4]
    if not names or _EXCLUDED_TAGS.search(" ".join(names[:3])):
        return ""
    for name in names:
        for genre, rule in _GENRE_RULES:
            if rule.search(name):
                return genre
    return ""


def _date_precision(value: str) -> tuple[date, str] | None:
    parts = value.split("-")
    try:
        numbers = [int(part) for part in parts]
        if len(numbers) == 3:
            return date(*numbers), "day"
        if len(numbers) == 2:
            return date(numbers[0], numbers[1], 1), "month"
        if len(numbers) == 1:
            return date(numbers[0], 1, 1), "year"
    except ValueError:
        return None
    return None


def _is_excluded(tags: Iterable[str]) -> bool:
    return bool(_EXCLUDED_TAGS.search(" ".join([str(tag) for tag in tags][:3])))


def listenbrainz_releases(
    fetch: Callable[..., object], today: date, posts: Iterable[Post] = (),
) -> list[dict[str, object]]:
    """Albums and EPs released or announced around today, each with a genre; everything else is left out.

    An album a post names is kept however few listeners its artist has, and takes the post's genre when its
    artist has no tags.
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
            and not _LIVE_TITLE.search(str(release.get("release_name") or ""))
        ):
            by_group.setdefault(release["release_group_mbid"], release)
    named = mentioned_albums(posts, (
        {"id": group, "artist": release["artist_credit_name"], "title": release["release_name"]}
        for group, release in by_group.items()
    ))
    artists = sorted({release["artist_mbids"][0] for release in by_group.values()})
    listeners: dict[str, int] = {}
    for start in range(0, len(artists), 1000):
        for row in fetch(f"{LISTENBRAINZ_API}/popularity/artist", body={"artist_mbids": artists[start:start + 1000]}) or []:
            listeners[row["artist_mbid"]] = int(row.get("total_user_count") or 0)
    today_text = today.isoformat()
    kept = [
        release for release in by_group.values()
        if release["release_date"] >= today_text or release["release_group_mbid"] in named
        or listeners.get(release["artist_mbids"][0], 0) >= PAST_RELEASE_MIN_LISTENERS
    ]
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
        dated = _date_precision(str(release.get("release_date") or ""))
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
        dated = _date_precision(str(group.get("first-release-date") or ""))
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
            "genre": genre, "cover_url": "", "cover_thumbnail_url": "",
        }
    return None


# --- MusicBrainz track lists ------------------------------------------------------------------------------------

def release_details(payload: Mapping[str, object]) -> tuple[list[dict[str, object]], str]:
    tracks = []
    for medium in payload.get("media") or []:
        for track in medium.get("tracks") or []:
            length = track.get("length") or (track.get("recording") or {}).get("length")
            tracks.append({
                "disc": int(medium.get("position") or 1), "position": int(track.get("position") or len(tracks) + 1),
                "title": str(track.get("title") or ""), "length_seconds": round(length / 1000) if length else None,
            })
    labels = [((info.get("label") or {}).get("name") or "") for info in payload.get("label-info") or []]
    return tracks, next((label for label in labels if label), "")


def is_live_release(tracks: list[dict[str, object]]) -> bool:
    """Live when at least half of the tracks say so: a studio album with a few live bonus tracks is not."""
    marked = sum(1 for track in tracks if _LIVE_TITLE.search(str(track.get("title") or "")))
    return bool(tracks) and marked * 2 >= len(tracks)


# --- shops ------------------------------------------------------------------------------------------------------

def _stated_release_date(body: str) -> date | None:
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.unescape(body or "")))
    try:
        match = _DATE_MONTH_FIRST.search(text)
        if match:
            return date(int(match[3]), _MONTHS[match[1].lower()], int(match[2]))
        match = _DATE_DAY_FIRST.search(text)
        if match:
            return date(int(match[3]), _MONTHS[match[2].lower()], int(match[1]))
    except ValueError:
        return None
    return None


def _split_edition(rest: str, product_type: str) -> tuple[str, str]:
    """('title', 'edition wording') from a product title's part after the artist."""
    match = re.search(r"\s*\(((?:[^()]|\([^()]*\))*" + _MUSIC_FORMAT + r"(?:[^()]|\([^()]*\))*)\)?\s*$", rest, re.I)
    match = match or re.search(r"\s+[-–]\s+([^–]*?" + _MUSIC_FORMAT + r".*)$", rest, re.I)
    if match:
        return rest[:match.start()], match[1]
    return rest, product_type


def _format_of(edition: str) -> str:
    text = edition.lower()
    count = re.search(r"\b(\d)\s?x?\s?(lp|cd)", text)
    if re.search(r"\bblu-?ray", text) and not count:
        return "Blu-ray"
    for word, label in (("box", "Box set"), ("dvd", "DVD"), ("cassette", "Cassette"),
                        ("lp", "LP"), ("vinyl", "LP"), ("cd", "CD"), ("digi", "CD"), ("mediabook", "CD")):
        if word in text:
            return f"{count[1]}{label}" if count and label in {"LP", "CD"} and count[2] == label.lower() else label
    return ""


def shopify_links(shop: Mapping[str, object], payload: Mapping[str, object], today: date) -> list[dict[str, object]]:
    links = []
    for product in payload.get("products") or []:
        title, product_type = str(product.get("title") or ""), str(product.get("product_type") or "")
        listed = _date_precision(str(product.get("published_at") or "")[:10])
        tags = product.get("tags") or []
        if (
            listed is None or (today - listed[0]).days > SHOP_LISTED_WITHIN_DAYS
            or not _MUSIC.search(f"{title} {product_type}") or _NOT_MUSIC.search(f"{title} {product_type}")
            or (shop.get("tags") and not set(tags) & set(shop["tags"]))
        ):
            continue
        title = re.sub(r"^SHOP\s+", "", html.unescape(title))
        quoted = re.match(r"([^\"“”]+?)\s+[\"“]([^\"“”]+)[\"”]\s*(.*)$", title)  # Artist "Title" 2LP (PRE-ORDER)
        split = re.match(r"(.+?)\s+[-–]\s+(.+)", title)
        if quoted and not shop.get("artist_is_vendor"):
            artist, rest = quoted[1], quoted[2]
        elif shop.get("artist_is_vendor") or not split:
            artist, rest = str(product.get("vendor") or ""), title
        else:
            artist, rest = split[1], split[2]
        album, edition = _split_edition(rest, product_type)
        if quoted and not shop.get("artist_is_vendor"):
            album, edition = rest, re.sub(r"\([^()]*\b(?:NEW|STOCK)\b[^()]*\)", "", quoted[3]) or product_type
        album = re.sub(r"\s+", " ", album).strip(" -,\"“”")
        album = album + ")" if album.count("(") > album.count(")") else album
        edition = re.sub(r"\(?pre-?order\)?", "", re.sub(r"\s+", " ", edition), flags=re.I).strip(" -,()")
        if not artist.strip() or not album:
            continue
        identity = release_identity_key(artist, album)
        images = product.get("images") or []
        links.append({
            "edition_key": f"{identity}|{normalize_text(edition)}", "shop": shop["shop"],
            "url": f"{shop['base']}/products/{product.get('handle')}", "identity_key": identity,
            "artist": artist.strip(), "title": album, "format": _format_of(f"{edition} {product_type}"),
            "edition_name": edition, "release_date": _stated_release_date(str(product.get("body_html") or "")),
            "listed_date": listed[0], "image_url": str(images[0].get("src") or "") if images else "",
            "preorder": any("preorder" in str(tag).lower().replace("-", "") for tag in tags)
                        or "pre-order" in str(product.get("title") or "").lower(),
        })
    return links


_PERSON = re.compile(r"^([^,]+), ([^,]+)$")


def _shop_artist(name: str) -> str:
    """'URE, MIDGE' as 'Midge Ure'; short all-capital names (RPWL, UFO) stay as they are."""
    person = _PERSON.match(name)
    ordered = f"{person[2]} {person[1]}" if person else name
    return " ".join(
        word if len(name) <= 4 or not word.isupper() else word.capitalize() for word in ordered.split()
    )


def just_for_kicks_links(document: str, today: date) -> list[dict[str, object]]:
    links = []
    for box in re.split(r'<div class="card product-box', document)[1:]:
        def field(name: str) -> str:
            found = re.search(rf'class="{name}[^"]*"[^>]*>(.*?)</', box, re.S)
            return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", found[1])).split()) if found else ""

        name = re.search(r'class="product-name"[^>]*>(.*?)</', box, re.S)
        # The shop sets the edition off with several spaces: "Title   3CD Expanded Edition".
        parts = re.split(r"\s{2,}", html.unescape(name[1]).strip(), maxsplit=1) if name else []
        stated = re.search(r"(\d\d)\.(\d\d)\.(20\d\d)", field("jfk-coming-soon-release-date"))
        address = re.search(r'href="(https://www\.justforkicks\.de/shop/[^"?]+)"', box)
        artist = _shop_artist(field("jfk-card-album-interpret"))
        if not parts or not stated or not address or not artist:
            continue
        album, edition = (parts[0], parts[1]) if len(parts) == 2 else _split_edition(parts[0], "")
        edition = " ".join(edition.split())
        if not album or _NOT_MUSIC.search(f"{album} {edition}") or not _MUSIC.search(edition):
            continue
        try:
            released = date(int(stated[3]), int(stated[2]), int(stated[1]))
        except ValueError:
            continue
        identity, image = release_identity_key(artist, album), re.search(r'<img src="([^"]+)"', box)
        links.append({
            "edition_key": f"{identity}|{normalize_text(edition)}", "shop": JUST_FOR_KICKS["shop"], "url": address[1],
            "identity_key": identity, "artist": artist, "title": album, "format": _format_of(edition),
            "edition_name": edition, "release_date": released, "listed_date": None,
            "image_url": html.unescape(image[1]) if image else "", "preorder": released > today,
        })
    return links


# --- the job ----------------------------------------------------------------------------------------------------

def refresh_releases(
    config: Mapping[str, object], *, logger, checkpoint: Callable[[], None] = lambda: None,
    progress: Callable[..., None] = lambda **_: None, catalog: PostgresReleaseCatalog | None = None,
    fetch: Callable[..., object] | None = None, fetch_text: Callable[[str], str] | None = None,
    read_mail: Callable[..., list[Mail]] = read_new_mail, today: date | None = None,
    pause: Callable[[float], None] = time.sleep,
) -> dict[str, object]:
    catalog = catalog or PostgresReleaseCatalog(config, connect=_job_connection(config))
    user_agent = str(config.get("MUSICBRAINZ_USER_AGENT") or "AlbumHaven")
    fetch = fetch or (lambda url, body=None: http_json(url, user_agent=user_agent, body=body))
    fetch_text = fetch_text or (lambda url: http_text(url, user_agent=user_agent))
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
    mails: list[Mail] = []

    def read_feed(feed: Mapping[str, str]) -> int:
        found = feed_posts(feed, fetch_text(feed["url"]))
        posts.extend(found)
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

    source("listenbrainz", lambda: catalog.upsert_releases(listenbrainz_releases(fetch, today, posts)) or 0)

    def search_release_groups(query: str):
        payload, metadata = musicbrainz_http.get_json(
            f"{musicbrainz}/release-group?{urllib.parse.urlencode({'query': query, 'limit': 10, 'fmt': 'json'})}",
            user_agent, context="release-catalog",
        )
        if payload is None and metadata.get("status") not in {"not_found", "cached_miss"}:
            raise SourceRefused("musicbrainz")
        return payload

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
                    release = newsletter_release(mail, title, search_release_groups, today)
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

    def details() -> int:
        done = 0
        for release in catalog.releases_needing_details(DETAILS_PER_RUN):
            checkpoint()
            payload, metadata = musicbrainz_http.get_json(
                f"{musicbrainz}/release/{release['release_mbid']}?inc=recordings+labels&fmt=json", user_agent,
                context="release-catalog",
            )
            if payload is None and metadata.get("status") not in {"not_found", "cached_miss"}:
                break  # blocked or unreachable: the rest waits for the next run
            tracks, label = release_details(payload or {})
            catalog.save_details(
                int(release["id"]), tracks=tracks, label=label, hidden_reason="live" if is_live_release(tracks) else "",
            )
            done += 1
            progress(phase="details", processed=done)
        return done

    source("musicbrainz-details", details)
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
