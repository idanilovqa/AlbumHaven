"""An artist's biography for the Artist info panel (Delivery 7): somebody else's text, always shown with its source.

First the introduction of the artist's Wikipedia article, from its MusicBrainz link or its Wikidata item: in the
app's language, else English, else the language of the artist's own country. Otherwise the artist's Discogs profile.
Never written or changed by an AI. Read one artist at a time in the enrichment worker's idle time; a page load only
reads what is stored.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone

from music_app.services.discogs_metadata import discogs_rests
from music_app.services.musicbrainz_series_wikipedia import (
    NOT_FOUND,
    _article_from_url,
    plain_extract,
    read_introduction,
    sitelink_articles,
    wikidata_url,
    wikimedia_get_json,
)

JOB_KIND = "artist_biography"
REFRESH_AFTER = timedelta(days=90)
DISCOGS_REST_WAIT = timedelta(hours=1)
# After a provider did not answer, nobody is asked for this long: each later artist would only fail too.
OUTAGE_REST = timedelta(minutes=15)
# The app speaks English only; its language comes first once it has another.
APP_LANGUAGE = "en"
WIKIPEDIA_LICENSE = ("CC BY-SA 4.0", "https://creativecommons.org/licenses/by-sa/4.0/")
DISCOGS_LICENSE = ("CC0 1.0", "https://creativecommons.org/publicdomain/zero/1.0/")
# The Wikipedia languages of the countries artists' own articles are looked for in, most spoken first.
COUNTRY_LANGUAGES = {
    "AR": ("es",), "AT": ("de",), "BE": ("nl", "fr"), "BG": ("bg",), "BR": ("pt",), "BY": ("be", "ru"),
    "CH": ("de", "fr", "it"), "CL": ("es",), "CN": ("zh",), "CO": ("es",), "CZ": ("cs",), "DE": ("de",),
    "DK": ("da",), "EE": ("et",), "ES": ("es", "ca"), "FI": ("fi", "sv"), "FR": ("fr",), "GE": ("ka",),
    "GR": ("el",), "HR": ("hr",), "HU": ("hu",), "IL": ("he",), "IR": ("fa",), "IS": ("is",), "IT": ("it",),
    "JP": ("ja",), "KR": ("ko",), "KZ": ("kk", "ru"), "LT": ("lt",), "LV": ("lv",), "MX": ("es",), "NL": ("nl",),
    "NO": ("no", "nn"), "PL": ("pl",), "PT": ("pt",), "RO": ("ro",), "RS": ("sr",), "RU": ("ru",), "SE": ("sv",),
    "SI": ("sl",), "SK": ("sk",), "SU": ("ru",), "TR": ("tr",), "TW": ("zh",), "UA": ("uk", "ru"), "XG": ("de",),
}

_LINK_TEXT = re.compile(r"\[url=[^\]]*\](.*?)\[/url\]", re.IGNORECASE | re.DOTALL)
_NAMED = re.compile(r"\[([a-z]+)=([^\]]*)\]", re.IGNORECASE)
_NUMBERED = re.compile(r"\[([almr])\d+\]", re.IGNORECASE)
_STYLE = re.compile(r"\[/?(?:b|i|u|s|quote|url)(?:=[^\]]*)?\]", re.IGNORECASE)


def _named(match: re.Match) -> str:
    """ "[a=Ada Birk (2)]" names an artist, "[l=Quiet]" a label; "[r=123]" and "[m=123]" are links by number, and
    anything else ("[img=...]") is no text."""
    tag, value = match.group(1).casefold(), match.group(2).strip()
    if tag in ("a", "l", "m", "r") and value.isdigit():
        return f"[{tag}{value}]"
    return re.sub(r" \(\d+\)$", "", value) if len(tag) == 1 else ""


def plain_profile(profile: object) -> str:
    """A Discogs profile as plain text. A link by number alone names nobody, so its sentence is left out rather than
    shown with a hole."""
    text = _STYLE.sub("", _NAMED.sub(_named, _LINK_TEXT.sub(r"\1", str(profile or "").replace("\x00", ""))))
    if _NUMBERED.search(text):
        text = " ".join(sentence for sentence in re.split(r"(?<=[.!?])\s+|\n+", text)
                        if not _NUMBERED.search(sentence))
    return plain_extract(text)


class ArtistBiographyProcessor:
    """Looks up one due artist's biography per call."""

    def __init__(self, *, repository, discogs=None, get_json: Callable[[str], object] = wikimedia_get_json,
                 now: Callable[[], datetime] | None = None, rests: Callable[[], bool] = discogs_rests) -> None:
        self._repository = repository
        self._discogs = discogs
        self._get_json = get_json
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._discogs_rests = rests
        self._rests_until: datetime | None = None

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        observed_at = self._now()
        if self._rests_until is not None and observed_at < self._rests_until:
            return {"processed": False, "state": "idle"}
        # Without a key, or while Discogs rests, an artist only Discogs knows waits.
        subject = self._repository.claim_due(
            now=observed_at, discogs=self._discogs is not None and not self._discogs_rests())
        if subject is None:
            return {"processed": False, "state": "idle"}
        if not subject:
            # Only artists that left the library were due so far: the next call goes on.
            return {"processed": True, "state": "succeeded", "job_kind": JOB_KIND}
        found = self._from_wikipedia(subject)
        wait = None
        if found is False and subject.get("discogs_artist_id"):
            if self._discogs is None:
                # No key: nobody can say what Discogs has. A text stored from it stays until the next look; one
                # from Wikipedia, which has none any more, goes.
                wait = REFRESH_AFTER
            elif self._discogs_rests():
                # Discogs resting is no failure of this artist: it is asked again after the rest.
                wait = DISCOGS_REST_WAIT
            else:
                found = self._from_discogs(subject["discogs_artist_id"])
        if wait is not None:
            found = None
        self._repository.store(subject=subject, found=found, observed_at=observed_at,
                               due_at=observed_at + (wait or REFRESH_AFTER), waits=wait is not None)
        if found is None and wait != REFRESH_AFTER:
            if wait is None:
                # A provider did not answer: nobody is asked for a while, or each next artist would fail the same
                # way while the worker's other steps go on.
                self._rests_until = observed_at + OUTAGE_REST
            return {"processed": False, "state": "retry_wait", "job_kind": JOB_KIND}
        return {"processed": True, "state": "succeeded", "job_kind": JOB_KIND}

    def _from_wikipedia(self, subject: Mapping[str, object]) -> dict[str, object] | bool | None:
        linked = {link["language"]: link for link in map(_article_from_url, reversed(
            subject.get("wikipedia_urls") or [])) if link}
        item = subject.get("wikidata_item")
        languages = tuple(dict.fromkeys((APP_LANGUAGE, "en", *COUNTRY_LANGUAGES.get(
            str(subject.get("country_code") or ""), tuple(linked) if len(linked) == 1 else ()))))
        asked_wikidata = False
        for language in languages:
            if language not in linked and item and not asked_wikidata:
                asked_wikidata = True
                entity = self._get_json(wikidata_url(str(item)))
                if entity is None:
                    return None
                if entity != NOT_FOUND:
                    articles = sitelink_articles(entity, str(item)).values()
                    # MusicBrainz's own link wins over Wikidata's.
                    linked = {**{link["language"]: link for link in articles}, **linked}
            if language not in linked:
                continue
            found = read_introduction(linked[language], self._get_json)
            if found is None:
                return None
            if found:
                return {"source": "wikipedia", "body": found["extract"].replace("\x00", ""),
                        "license": WIKIPEDIA_LICENSE[0],
                        "license_url": WIKIPEDIA_LICENSE[1],
                        **{key: found[key] for key in ("title", "url", "language")}}
        return False

    def _from_discogs(self, artist_id: object) -> dict[str, object] | bool | None:
        found = self._discogs.artist(int(artist_id))
        if found["classification"] == "not_found":
            return False
        if found["classification"] != "complete":
            return None
        body = plain_profile(found["artist"]["profile"])
        title = str(found["artist"]["name"] or "").replace("\x00", "").strip()[:512]
        # A text never stands without the name of its page.
        if not body or not title:
            return False
        return {"source": "discogs", "body": body, "title": title,
                "url": f"https://www.discogs.com/artist/{int(artist_id)}", "language": None,
                "license": DISCOGS_LICENSE[0], "license_url": DISCOGS_LICENSE[1]}
