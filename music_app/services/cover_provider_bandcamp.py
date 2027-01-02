from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, wait
from html import unescape
from threading import Event

# Provider calls log per query, candidate and probe: application log only,
# never a log-history write (one database connection each).
from music_app.services.app_logging import log_app_message_event as log_provider_event
from music_app.services.cover_known_album import KnownAlbum
from music_app.services.cover_provider_candidates import CoverCandidate, dedupe_cover_candidates
from music_app.services.cover_provider_deadline import (
    AutomaticCoverDeadlineExceeded,
    AutomaticCoverSearchFailed,
    automatic_cover_budget_active,
)
from music_app.services import music_identity_matching
from music_app.services.runtime_shutdown import create_daemon_executor

_LOGGER = logging.getLogger(__name__)
_BANDCAMP_DISCOVERY_EXECUTOR = create_daemon_executor(
    max_workers=4,
    thread_name_prefix="albumhaven-bandcamp-discovery",
)

HttpGetText = Callable[..., str | None]
LogEvent = Callable[..., None]
MatchScore = Callable[..., float]
Similarity = Callable[[str, str], float]
Normalize = Callable[[str], str]
ParseYear = Callable[[object], int | None]
ExtractOgImage = Callable[[str], str | None]
ExtractMetaContent = Callable[..., str]
ProbeCandidates = Callable[..., list[CoverCandidate]]
DedupeCandidates = Callable[[list[CoverCandidate]], list[CoverCandidate]]
FetchMusicBrainzContext = Callable[..., dict[str, object]]

# How long Bandcamp is left alone after it asked for a browser, and when that ends.
_REST_SECONDS = 900.0
_RESTS_UNTIL = [0.0]
# The pages opened of the albums that only their listed name makes the album's; and both the most albums of one account
# that are opened and the longest list that is gone through by songs.
_NAMED_ALBUMS_OPENED, _ALBUMS_OPENED = 3, 18
_RELEASE_KIND = re.compile(r" (?:ep|lp|single)$")
_YEAR_BESIDE = re.compile(r"^\W*(?:19|20)\d\d\W+(?=\w)|\s*[(\[](?:19|20)\d\d[)\]]\s*$")
# Account address -> the albums of its ``/music`` page (address -> title and listed artist) and whether the page links a
# roster of artists.
AccountAlbums = dict[str, tuple[dict[str, tuple[str, str]], bool]]
_MAX_ACCOUNTS_KEPT = 256
_ROSTER_LINK = re.compile(r'href="(?:https?://[^"/]+)?/artists/?"', re.IGNORECASE)


def bandcamp_candidate_url(image_url: str) -> str | None:
    if not image_url:
        return None
    normalized = str(image_url).strip()
    upgraded = re.sub(
        r"_(\d+)(\.[A-Za-z0-9]+)$",
        lambda match: f"_10{match.group(2)}" if int(match.group(1) or 0) < 10 else match.group(0),
        normalized,
        flags=re.IGNORECASE,
    )
    return upgraded


def bandcamp_client_challenge_detected(html: str) -> bool:
    snippet = (html or "")[:8000]
    lowered = snippet.casefold()
    return (
        "client challenge" in lowered
        or "/_fs-ch-" in lowered
        or "javascript is disabled in your browser" in lowered
    )


def search_bandcamp_cover(
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    user_agent: str,
    *,
    http_get_text: HttpGetText,
    match_score: MatchScore,
    similarity: Similarity,
    normalize: Normalize,
    parse_year: ParseYear,
    extract_og_image: ExtractOgImage,
    extract_meta_content: ExtractMetaContent,
    probe_match_candidates: ProbeCandidates,
    select_largest_candidate: Callable[..., CoverCandidate | None],
    fetch_musicbrainz_bandcamp_context: FetchMusicBrainzContext,
    should_cancel: Callable[[], bool] | None = None,
    canonical_album_title: Normalize | None = None,
    known: KnownAlbum | None = None,
    bare_album: str | None = None,
    bare_match_score: MatchScore | None = None,
    account_albums: AccountAlbums | None = None,
    log_event: LogEvent | None = log_provider_event,
    logger=None,
) -> CoverCandidate | None:
    """``bare_album``: the title without its edition; an album page under it counts, scored by
    ``bare_match_score``, when no page has the full title.
    ``account_albums`` keeps the album list of each account page read, for the other albums of one run."""
    for query_mode, matches in _build_bandcamp_matches(
        artist,
        album,
        edition,
        year,
        user_agent,
        http_get_text=http_get_text,
        match_score=match_score,
        similarity=similarity,
        normalize=normalize,
        parse_year=parse_year,
        extract_og_image=extract_og_image,
        extract_meta_content=extract_meta_content,
        fetch_musicbrainz_bandcamp_context=fetch_musicbrainz_bandcamp_context,
        should_cancel=should_cancel,
        canonical_album_title=canonical_album_title,
        known=known,
        bare_album=bare_album,
        bare_match_score=bare_match_score,
        account_albums=account_albums,
        log_event=log_event,
        logger=logger,
    ):
        best_candidate = select_largest_candidate(
            source="bandcamp",
            matches=matches,
            user_agent=user_agent,
            query_mode=query_mode,
            artist=artist,
            album=album,
            year=year,
        )
        if best_candidate:
            return best_candidate
    return None


def search_bandcamp_cover_candidates(
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    user_agent: str,
    *,
    http_get_text: HttpGetText,
    match_score: MatchScore,
    similarity: Similarity,
    normalize: Normalize,
    parse_year: ParseYear,
    extract_og_image: ExtractOgImage,
    extract_meta_content: ExtractMetaContent,
    probe_match_candidates: ProbeCandidates,
    fetch_musicbrainz_bandcamp_context: FetchMusicBrainzContext,
    should_cancel: Callable[[], bool] | None = None,
    canonical_album_title: Normalize | None = None,
    known: KnownAlbum | None = None,
    bare_album: str | None = None,
    bare_match_score: MatchScore | None = None,
    dedupe_candidates: DedupeCandidates = dedupe_cover_candidates,
    log_event: LogEvent | None = log_provider_event,
    logger=None,
) -> list[CoverCandidate]:
    candidates: list[CoverCandidate] = []
    for query_mode, matches in _build_bandcamp_matches(
        artist,
        album,
        edition,
        year,
        user_agent,
        http_get_text=http_get_text,
        match_score=match_score,
        similarity=similarity,
        normalize=normalize,
        parse_year=parse_year,
        extract_og_image=extract_og_image,
        extract_meta_content=extract_meta_content,
        fetch_musicbrainz_bandcamp_context=fetch_musicbrainz_bandcamp_context,
        should_cancel=should_cancel,
        canonical_album_title=canonical_album_title,
        known=known,
        bare_album=bare_album,
        bare_match_score=bare_match_score,
        log_debug=True,
        log_event=log_event,
        logger=logger,
    ):
        candidates.extend(
            probe_match_candidates(
                source="bandcamp",
                matches=matches,
                user_agent=user_agent,
                query_mode=query_mode,
                artist=artist,
                album=album,
                year=year,
                probe_limit=None,
                use_score_cutoff=False,
            )
        )
    return dedupe_candidates(candidates)


def expand_bandcamp_album_url_candidates(
    normalized_url: str,
    *,
    target_artist: str,
    target_album: str,
    target_edition: str | None,
    target_year: int | None,
    user_agent: str,
    http_get_text: HttpGetText,
    match_score: MatchScore,
    parse_year: ParseYear,
    extract_og_image: ExtractOgImage,
    extract_meta_content: ExtractMetaContent,
    probe_match_candidates: ProbeCandidates,
) -> list[CoverCandidate]:
    html = http_get_text(normalized_url, user_agent, service="bandcamp", context=f"manual-album:{normalized_url}")
    if not html or bandcamp_client_challenge_detected(html):
        return []
    page_title = extract_meta_content(html, "og:title")
    page_title = re.sub(r"\s*\|\s*Bandcamp\s*$", "", page_title or "", flags=re.IGNORECASE).strip()
    description = extract_meta_content(html, "og:description", "description")
    by_match = re.search(r"\bby\s+(.+?)(?:\s*[.|]\s*|\s*$)", description, flags=re.IGNORECASE)
    page_artist = by_match.group(1).strip() if by_match else description.strip()
    page_year = parse_year(html[:6000])
    image_url = bandcamp_candidate_url(extract_og_image(html) or "")
    if not image_url:
        return []
    return probe_match_candidates(
        source="bandcamp",
        matches=[
            (
                match_score(
                    target_artist=target_artist,
                    target_album=target_album,
                    target_edition=target_edition,
                    target_year=target_year,
                    candidate_artist=page_artist,
                    candidate_album=page_title,
                    candidate_year=page_year,
                    enforce_year=False,
                )
                or 1.0,
                image_url,
                {
                    "album": page_title,
                    "artist": page_artist,
                    "year": page_year,
                    "album_url": normalized_url,
                    "variant": "manual-url",
                },
            )
        ],
        user_agent=user_agent,
        query_mode="manual-url",
        artist=target_artist,
        album=target_album,
        year=target_year,
        probe_limit=1,
        use_score_cutoff=False,
    )


def _build_bandcamp_matches(
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    user_agent: str,
    *,
    http_get_text: HttpGetText,
    match_score: MatchScore,
    similarity: Similarity,
    normalize: Normalize,
    parse_year: ParseYear,
    extract_og_image: ExtractOgImage,
    extract_meta_content: ExtractMetaContent,
    fetch_musicbrainz_bandcamp_context: FetchMusicBrainzContext,
    should_cancel: Callable[[], bool] | None = None,
    canonical_album_title: Normalize | None = None,
    known: KnownAlbum | None = None,
    bare_album: str | None = None,
    bare_match_score: MatchScore | None = None,
    account_albums: AccountAlbums | None = None,
    log_debug: bool = False,
    log_event: LogEvent | None = log_provider_event,
    logger=None,
) -> list[tuple[str, list[tuple[float, str, dict]]]]:
    catalog_matches = _build_bandcamp_label_catalog_matches(
        artist,
        album,
        edition,
        year,
        user_agent,
        http_get_text=http_get_text,
        match_score=match_score,
        similarity=similarity,
        normalize=normalize,
        parse_year=parse_year,
        extract_og_image=extract_og_image,
        extract_meta_content=extract_meta_content,
        fetch_musicbrainz_bandcamp_context=fetch_musicbrainz_bandcamp_context,
        should_cancel=should_cancel,
        canonical_album_title=canonical_album_title,
        known=known,
        bare_album=bare_album,
        bare_match_score=bare_match_score,
        account_albums=account_albums,
        log_event=log_event,
        logger=logger,
    )
    if log_debug:
        _emit(
            log_event,
            logger,
            "Bandcamp label catalog matches",
            artist=artist,
            album=album,
            match_groups=len(catalog_matches),
            groups=[group_name for group_name, _matches in catalog_matches[:8]],
        )
    if catalog_matches:
        return catalog_matches
    return []


def _build_bandcamp_label_catalog_matches(
    artist: str,
    album: str,
    edition: str | None,
    year: int | None,
    user_agent: str,
    *,
    http_get_text: HttpGetText,
    match_score: MatchScore,
    similarity: Similarity,
    normalize: Normalize,
    parse_year: ParseYear,
    extract_og_image: ExtractOgImage,
    extract_meta_content: ExtractMetaContent,
    fetch_musicbrainz_bandcamp_context: FetchMusicBrainzContext,
    should_cancel: Callable[[], bool] | None = None,
    canonical_album_title: Normalize | None = None,
    known: KnownAlbum | None = None,
    bare_album: str | None = None,
    bare_match_score: MatchScore | None = None,
    account_albums: AccountAlbums | None = None,
    log_event: LogEvent | None = log_provider_event,
    logger=None,
) -> list[tuple[str, list[tuple[float, str, dict]]]]:
    local_stop_event = Event()
    automatic = automatic_cover_budget_active()
    probed_catalog_accounts: set[str] = set()
    account_albums = {} if account_albums is None else account_albums
    # What the automatic lookup has found so far: time that ends, or a later page that fails, does not lose it.
    found: list[tuple[str, list[tuple[float, str, dict]]]] = []

    def stopped() -> bool:
        return local_stop_event.is_set() or (callable(should_cancel) and should_cancel())

    def read(url: str, context: str) -> str | None:
        """A page of Bandcamp. Once it asks for a browser instead of answering it is left alone for a while."""
        if time.monotonic() < _RESTS_UNTIL[0]:
            html = None
        else:
            html = http_get_text(url, user_agent, service="bandcamp", context=context)
            if not html or not bandcamp_client_challenge_detected(html):
                return html or None
            _RESTS_UNTIL[0] = time.monotonic() + _REST_SECONDS
        if automatic:
            raise AutomaticCoverSearchFailed()
        return None

    slug_variants = _bandcamp_album_slug_variants(album, edition, normalize=normalize)
    # The automatic lookup uses only Bandcamp addresses MusicBrainz links (owner,
    # 2026-12-02): addresses guessed from names were nearly always wrong (about 4%
    # of guessed album pages existed) and the misses got the app rate limited.
    # Albums are then found by their titles in the linked account's own list.
    direct_artist_accounts = [] if automatic else _build_bandcamp_guessed_account_urls(
        artist,
        [],
        [],
        normalize=normalize,
    )

    def artist_is_the_albums(listed_artist: str) -> bool:
        return music_identity_matching.automatic_artist_identity_match_allowed(artist, listed_artist) \
            and similarity(artist, listed_artist) >= 0.7

    def title_is_the_albums(title: str, listed_artist: str) -> bool:
        # The list has no years, without which ``match_score`` takes no album named like its artist; nor does it take an
        # "EP" for the album. The page that is opened then has to prove it.
        listed, wanted = (_RELEASE_KIND.sub("", _canonical_album(
            name, normalize=normalize, canonical_album_title=canonical_album_title)) for name in (title, album))
        return listed == wanted and (not listed_artist or artist_is_the_albums(listed_artist)) or match_score(
            target_artist=artist, target_album=album, target_edition=edition, target_year=year,
            candidate_artist=listed_artist or artist, candidate_album=title, candidate_year=None, enforce_year=False) > 0

    full_titles = {normalize(album), normalize(f"{album} {edition or ''}")} - {""}

    def can_be(album_url: str, title: str, wanted: str, wanted_edition: str | None, score: MatchScore) -> bool:
        if title and not _bandcamp_slugify(wanted, normalize=normalize):
            # A title without Latin letters or digits leaves no trace in the address: the listed title decides.
            return score(
                target_artist=artist, target_album=wanted, target_edition=wanted_edition, target_year=year,
                candidate_artist=artist, candidate_album=title, candidate_year=None, enforce_year=False,
            ) > 0
        return normalize(title) == normalize(wanted) or _bandcamp_album_url_matches_title(
            album_url, wanted, wanted_edition, normalize=normalize,
        )

    def title_fit(album_url: str, title: str = "") -> int | None:
        """How the address and the listed title fit: 0 the album itself, 1 its title within the address or, from
        ``fitting_albums``, its listed name, 2 the bare title, None another album."""
        address = urllib.parse.urlsplit(album_url).path.rstrip("/").rsplit("/", 1)[-1]
        if normalize(title) in full_titles or address in slug_variants:
            return 0
        if can_be(album_url, title, album, edition, match_score):
            return 1
        return 2 if bare_album and can_be(album_url, title, bare_album, None, bare_match_score) else None

    def fitting_albums(base_url: str, albums: dict[str, tuple[str, str]]) -> list[tuple[str, int]]:
        """The listed albums that can be the wanted one, best fit first; no other page is opened.
        ``albums``: address -> the title and the artist its list shows ("" where it shows none)."""
        fits: dict[str, int] = {}
        named_only = 0
        for album_url, (title, listed_artist) in albums.items():
            named = bool(title) and title_is_the_albums(title, listed_artist)
            other_artist = bool(listed_artist) and not named and not artist_is_the_albums(listed_artist)
            fit = None if other_artist else title_fit(album_url, title)
            if named and fit is None and (named_only := named_only + 1) <= _NAMED_ALBUMS_OPENED:
                fit = 1  # Words beside the title, or a title the address does not show: the page opened has to prove it.
            if fit is None:
                _emit(
                    log_event,
                    logger,
                    "Bandcamp account album rejected",
                    account_url=base_url,
                    album_url=album_url,
                    reason="listed_artist_mismatch" if other_artist else "album_slug_mismatch",
                )
            else:
                fits[album_url] = fit
        return sorted(fits.items(), key=lambda item: item[1])

    def album_matches(
        base_url: str,
        albums: list[tuple[str, int]],
        *,
        roster: list[str] | None = None,
        roster_match: bool = False,
        variant: str,
        by_songs: bool = False,
    ) -> list[tuple[float, str, dict]]:
        """``by_songs``: these pages are named otherwise, so only their songs can prove one, and the first one ends it."""
        matches: list[tuple[float, str, dict]] = []
        only_bare_matches = True
        for album_url, fit in albums:
            if stopped() or (matches and fit == 2):
                break
            album_html = read(album_url, f"account-album:{album_url}")
            if not album_html:
                continue
            candidate_album, candidate_artist, candidate_year = _extract_bandcamp_album_page_metadata(
                album_html,
                parse_year=parse_year,
                extract_meta_content=extract_meta_content,
            )
            direct_slug_match = any(album_url.rstrip("/").endswith(f"/album/{slug}") for slug in slug_variants)

            def page_score(score_match: MatchScore, title: str, title_edition: str | None) -> float:
                return score_match(
                    target_artist=artist,
                    target_album=title,
                    target_edition=title_edition,
                    target_year=year,
                    candidate_artist=candidate_artist,
                    candidate_album=candidate_album,
                    candidate_year=candidate_year,
                    enforce_year=False,
                )

            score = page_score(match_score, album, edition) if fit < 2 else 0.0
            full_title = score > 0 or not bare_album
            if not full_title:
                score = page_score(bare_match_score, bare_album, None)
            candidate_similarity = similarity(artist, candidate_artist)
            same_songs = known.has_songs_of(album, _page_songs(album_html)) if known is not None else None
            if roster and not roster_match and not same_songs and candidate_artist and not artist_is_the_albums(
                candidate_artist,
            ):
                _emit(
                    log_event,
                    logger,
                    "Bandcamp account album rejected",
                    account_url=base_url,
                    album_url=album_url,
                    candidate_album=candidate_album,
                    candidate_artist=candidate_artist,
                    candidate_year=candidate_year,
                    score=round(float(score), 4),
                    reason="roster_mismatch",
                )
                continue
            image_url = bandcamp_candidate_url(extract_og_image(album_html) or "")
            if direct_slug_match and image_url:
                album_core_score = similarity(
                    _canonical_album(album, normalize=normalize, canonical_album_title=canonical_album_title),
                    _canonical_album(candidate_album, normalize=normalize, canonical_album_title=canonical_album_title),
                )
                plural_artist_variant = _guarded_plural_artist_variant(
                    artist,
                    candidate_artist,
                )
                if album_core_score >= 0.9 and (
                    score > 0
                    or not candidate_artist
                    or plural_artist_variant
                ):
                    score = max(score, 1.05 if candidate_similarity >= 0.6 or not candidate_artist else 0.95)
            if same_songs:
                # The songs are the album's, whatever the page calls it: a title is often translated or left out there.
                score = max(score, 1.0)
                full_title = True
            elif same_songs is False and automatic:
                score = 0.0
            if by_songs and not same_songs:
                continue
            if score <= 0:
                _emit(
                    log_event,
                    logger,
                    "Bandcamp account album rejected",
                    account_url=base_url,
                    album_url=album_url,
                    candidate_album=candidate_album,
                    candidate_artist=candidate_artist,
                    candidate_year=candidate_year,
                    score=round(float(score), 4),
                    reason="other_songs" if same_songs is False else "match_score_non_positive",
                )
                continue
            if not image_url:
                _emit(
                    log_event,
                    logger,
                    "Bandcamp account album rejected",
                    account_url=base_url,
                    album_url=album_url,
                    candidate_album=candidate_album,
                    candidate_artist=candidate_artist,
                    candidate_year=candidate_year,
                    score=round(float(score), 4),
                    reason="missing_image",
                )
                continue
            _emit(
                log_event,
                logger,
                "Bandcamp account album matched",
                account_url=base_url,
                album_url=album_url,
                candidate_album=candidate_album,
                candidate_artist=candidate_artist,
                candidate_year=candidate_year,
                score=round(float(score), 4),
            )
            match = (
                score,
                image_url,
                {
                    "album": candidate_album,
                    "artist": candidate_artist,
                    "year": candidate_year,
                    "album_url": album_url,
                    "variant": variant,
                    "account_url": base_url,
                },
            )
            if full_title and only_bare_matches:
                matches[:] = [match]  # A page of the wanted edition replaces those of the plain album.
                only_bare_matches = False
            else:
                matches.append(match)
            if automatic and all(kept is not matches for _mode, kept in found):
                found.append((_account_query_mode(base_url), matches))
            if automatic and (full_title or fit == 2):
                exact_title = normalize(candidate_album) in (full_titles if full_title else {normalize(bare_album)})
                if exact_title and (not year or not candidate_year or abs(year - candidate_year) <= 1):
                    break
            if by_songs:
                break
        matches.sort(key=lambda entry: entry[0], reverse=True)
        return matches

    def account_details(account_url: str) -> tuple[str, list[str]]:
        split = urllib.parse.urlsplit(account_url)
        base_url = urllib.parse.urlunsplit((split.scheme or "https", split.netloc, "", "", "")).rstrip("/")
        urls: list[str] = []
        if "/album/" in split.path.casefold():
            urls.append(urllib.parse.urlunsplit((split.scheme or "https", split.netloc, split.path, "", "")))
        for slug in () if automatic else slug_variants:
            candidate = f"{base_url}/album/{slug}"
            if slug and candidate not in urls:
                urls.append(candidate)
        return base_url, urls

    def probe_direct_account_urls(
        account_urls: list[str],
        *,
        variant: str,
    ) -> list[tuple[str, list[tuple[float, str, dict]]]]:
        for account_url in account_urls[:8]:
            if stopped():
                break
            base_url, direct_album_urls = account_details(account_url)
            albums = fitting_albums(base_url, dict.fromkeys(direct_album_urls, ("", "")))
            matches = album_matches(base_url, albums, variant=variant)
            if matches:
                return [(_account_query_mode(base_url), matches)]
        return []

    def probe_account_catalogs(account_urls: list[str]) -> list[tuple[str, list[tuple[float, str, dict]]]]:
        probed_matches: list[tuple[str, list[tuple[float, str, dict]]]] = []
        own_accounts = {account_details(url)[0] for url in context["artist_account_urls"]}
        for account_url in account_urls[:8]:
            if stopped():
                break
            base_url, _direct_album_urls = account_details(account_url)
            if base_url in probed_catalog_accounts:
                continue
            probed_catalog_accounts.add(base_url)
            if base_url not in account_albums:
                list_html = read(f"{base_url}/music", f"account-home:{base_url}") or ""
                if len(account_albums) >= _MAX_ACCOUNTS_KEPT:
                    account_albums.pop(next(iter(account_albums)), None)
                account_albums[base_url] = (
                    _account_albums(list_html, base_url),
                    _ROSTER_LINK.search(list_html) is not None,
                )
            listed_albums, links_roster = account_albums[base_url]
            albums = fitting_albums(base_url, listed_albums)[:_ALBUMS_OPENED]
            # Only a label's page has a roster, and it matters only once an album of the wanted title is there.
            artist_page_html = (
                read(f"{base_url}/artists", f"account-artists:{base_url}") or ""
                if albums and (links_roster or base_url not in own_accounts)
                else ""
            )
            roster = _extract_bandcamp_artist_names(artist_page_html) if artist_page_html else []
            roster_match = _bandcamp_artist_roster_matches(artist, roster, similarity=similarity) if roster else False
            _emit(
                log_event,
                logger,
                "Bandcamp account catalog probed",
                account_url=base_url,
                roster_count=len(roster),
                roster_match=roster_match,
                listed_album_count=len(listed_albums),
                fitting_album_count=len(albums),
                slug_variants=slug_variants,
            )
            matches = album_matches(base_url, albums, roster=roster, roster_match=roster_match, variant="label-catalog")
            if not matches and known is not None and known.songs_tell and len(listed_albums) <= _ALBUMS_OPENED:
                # Listed under another title: the songs tell.
                opened = {album_url for album_url, _fit in albums}
                matches = album_matches(base_url, [
                    (album_url, 1) for album_url, (_title, listed_artist) in listed_albums.items()
                    if album_url not in opened and (not listed_artist or artist_is_the_albums(listed_artist))
                ], variant="label-catalog", by_songs=True)
            if matches:
                probed_matches.append((_account_query_mode(base_url), matches))
                break
        return probed_matches

    def probe_known_accounts():
        matches = probe_direct_account_urls(direct_artist_accounts, variant="direct-account")
        if matches or not automatic or stopped():
            return matches
        # Catalog links do not depend on MusicBrainz and may use different slugs.
        return probe_account_catalogs(direct_artist_accounts)

    musicbrainz_future = _BANDCAMP_DISCOVERY_EXECUTOR.submit(
        lambda: fetch_musicbrainz_bandcamp_context(
            artist,
            album,
            edition,
            year,
            user_agent,
            should_cancel=stopped,
        )
    )
    direct_future = None if automatic else _BANDCAMP_DISCOVERY_EXECUTOR.submit(
        probe_known_accounts
    )
    context: dict[str, object] = {
        "artists": [],
        "labels": [],
        "artist_account_urls": [],
        "label_account_urls": [],
    }
    linked_future = None
    discovery_failure: Exception | None = None
    pending = {future for future in (musicbrainz_future, direct_future) if future is not None}
    while pending and not stopped():
        completed, pending = wait(
            pending,
            timeout=0.05,
            return_when=FIRST_COMPLETED,
        )
        ordered = sorted(
            completed,
            key=lambda future: (
                0
                if future is direct_future
                else 1
                if future is musicbrainz_future
                else 2
            ),
        )
        for future in ordered:
            if future is musicbrainz_future:
                try:
                    context_result = future.result()
                except Exception as exc:
                    discovery_failure = exc
                    _emit(
                        log_event,
                        logger,
                        "Bandcamp MusicBrainz discovery failed",
                        artist=artist,
                        album=album,
                        error=repr(exc),
                    )
                    continue
                if isinstance(context_result, dict):
                    context = {
                        key: list(context_result.get(key) or [])
                        for key in context
                    }
                    if context_result.get("unanswered"):
                        # Finding nothing then proves nothing, so an automatic search asks again later.
                        discovery_failure = AutomaticCoverSearchFailed()
                linked_accounts = [
                    *context["artist_account_urls"],
                    *context["label_account_urls"],
                ]
                if linked_accounts:
                    linked_accounts_snapshot = tuple(linked_accounts)
                    def probe_linked_accounts(accounts=linked_accounts_snapshot):
                        matches = probe_direct_account_urls(list(accounts), variant="musicbrainz-url")
                        if matches or not automatic or stopped():
                            return matches
                        # No guessed album address: read the linked account's own album links.
                        return probe_account_catalogs(list(accounts))

                    linked_future = _BANDCAMP_DISCOVERY_EXECUTOR.submit(probe_linked_accounts)
                    pending.add(linked_future)
            else:
                try:
                    discovery_matches = future.result()
                except Exception as exc:
                    discovery_failure = exc
                    _emit(
                        log_event,
                        logger,
                        (
                            "Bandcamp MusicBrainz-linked discovery failed"
                            if future is linked_future
                            else "Bandcamp direct discovery failed"
                        ),
                        artist=artist,
                        album=album,
                        error=repr(exc),
                    )
                    continue
                if discovery_matches:
                    local_stop_event.set()
                    for unfinished_future in pending:
                        unfinished_future.cancel()
                    return discovery_matches

    if stopped() or found:
        return [(query_mode, sorted(matches, key=lambda entry: entry[0], reverse=True)) for query_mode, matches in found]
    context_artists = context["artists"]
    context_labels = context["labels"]
    linked_accounts = [*context["artist_account_urls"], *context["label_account_urls"]]
    guessed_account_urls = [] if automatic else _build_bandcamp_guessed_account_urls(
        artist,
        context_artists,
        context_labels,
        normalize=normalize,
    )
    already_probed = set(direct_artist_accounts) | set(linked_accounts)
    fallback_accounts = [url for url in guessed_account_urls if url not in already_probed]
    _emit(
        log_event,
        logger,
        "Bandcamp discovery context",
        artist=artist,
        album=album,
        context_artists=context_artists[:12],
        context_labels=context_labels[:18],
        musicbrainz_accounts=linked_accounts[:12],
        discovered_account_count=len(guessed_account_urls),
        discovered_accounts=guessed_account_urls[:18],
    )
    fallback_direct_matches = probe_direct_account_urls(fallback_accounts, variant="inferred-account")
    if fallback_direct_matches:
        return fallback_direct_matches
    catalog_accounts = [*linked_accounts, *guessed_account_urls]
    deduped_catalog_accounts = list(dict.fromkeys(catalog_accounts))
    catalog_matches = probe_account_catalogs(deduped_catalog_accounts)
    if catalog_matches:
        return catalog_matches
    _emit(
        log_event,
        logger,
        "Bandcamp direct account guesses exhausted",
        artist=artist,
        album=album,
        guessed_account_count=len(guessed_account_urls),
        guessed_accounts=guessed_account_urls[:12],
        used_bing_search=False,
    )
    if discovery_failure is not None and automatic_cover_budget_active():
        if isinstance(discovery_failure, TimeoutError):
            raise AutomaticCoverDeadlineExceeded() from discovery_failure
        raise AutomaticCoverSearchFailed() from discovery_failure
    return []


def _extract_bandcamp_album_links_from_search_html(html: str) -> list[str]:
    links: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r'href="([^"]+)"', html or "", flags=re.IGNORECASE):
        raw_href = unescape(match.group(1) or "").strip()
        if not raw_href:
            continue
        candidate = _unwrap_search_href(raw_href)
        if "/album/" not in candidate:
            continue
        split = urllib.parse.urlsplit(candidate)
        if "bandcamp.com" not in split.netloc.casefold():
            continue
        normalized = urllib.parse.urlunsplit((split.scheme or "https", split.netloc, split.path, "", ""))
        if normalized in seen:
            continue
        seen.add(normalized)
        links.append(normalized)
    return links


def _extract_bandcamp_account_links_from_search_html(html: str) -> list[str]:
    links: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r'href="([^"]+)"', html or "", flags=re.IGNORECASE):
        raw_href = unescape(match.group(1) or "").strip()
        if not raw_href:
            continue
        candidate = _unwrap_search_href(raw_href)
        split = urllib.parse.urlsplit(candidate)
        if "bandcamp.com" not in split.netloc.casefold():
            continue
        path = (split.path or "/").strip() or "/"
        if any(segment in path.casefold() for segment in ("/album/", "/track/", "/merch/", "/subscribe")):
            continue
        normalized = urllib.parse.urlunsplit((split.scheme or "https", split.netloc, "/" if path == "/" else path.rstrip("/"), "", ""))
        if normalized in seen:
            continue
        seen.add(normalized)
        links.append(normalized)
    return links


def _build_bandcamp_guessed_account_urls(
    primary_artist: str,
    artists: list[str],
    labels: list[str],
    *,
    normalize: Normalize | None = None,
) -> list[str]:
    account_urls: list[str] = []
    seen: set[str] = set()
    for account_name in [str(primary_artist or "").strip(), *(artists or []), *(labels or [])]:
        slug = _bandcamp_slugify(str(account_name or ""), normalize=normalize).replace("-", "")
        if not slug:
            continue
        slug_variants = [slug]
        if len(slug) > 1 and slug.endswith("s"):
            slug_variants.append(slug[:-1])
        for slug_variant in slug_variants:
            guessed = f"https://{slug_variant}.bandcamp.com"
            if guessed in seen:
                continue
            seen.add(guessed)
            account_urls.append(guessed)
    return account_urls


def _bandcamp_slugify(value: str, *, normalize: Normalize | None = None) -> str:
    normalized = normalize(value) if normalize is not None else _default_normalize(value)
    slug = re.sub(r"[^a-z0-9]+", "-", normalized).strip("-")
    return re.sub(r"-{2,}", "-", slug)


def _bandcamp_album_slug_variants(
    album: str,
    edition: str | None,
    *,
    normalize: Normalize | None = None,
) -> list[str]:
    base = " ".join(part for part in [album, edition or ""] if str(part).strip()).strip() or str(album or "").strip()
    article_variant = base[4:].strip() if base.casefold().startswith("the ") else f"The {base}"
    variants = [base, article_variant]
    for variant in list(variants):
        swapped_digit = re.sub(r"\b2\b", "to", variant, flags=re.IGNORECASE)
        swapped_word = re.sub(r"\bto\b", "2", variant, flags=re.IGNORECASE)
        if swapped_digit != variant:
            variants.append(swapped_digit)
        if swapped_word != variant:
            variants.append(swapped_word)
    slug_variants: list[str] = []
    seen: set[str] = set()
    for variant in variants:
        slug = _bandcamp_slugify(variant, normalize=normalize)
        if slug and slug not in seen:
            seen.add(slug)
            slug_variants.append(slug)
    return slug_variants


def _bandcamp_album_url_matches_title(
    album_url: str,
    album: str,
    edition: str | None,
    *,
    normalize: Normalize | None = None,
) -> bool:
    split = urllib.parse.urlsplit(str(album_url or "").strip())
    path = split.path.casefold().rstrip("/")
    if "/album/" not in path:
        return False
    slug_part = path.rsplit("/album/", 1)[-1]
    if not slug_part:
        return False
    slug_variants = _bandcamp_album_slug_variants(album, edition, normalize=normalize)
    if not slug_variants:
        return True
    return any(slug and slug in slug_part for slug in slug_variants)


def _extract_bandcamp_artist_names(html: str) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for match in re.finditer(r'<a[^>]+href="/[^"]+"[^>]*>\s*<div[^>]*>\s*([^<]+?)\s*</div>', html or "", flags=re.IGNORECASE | re.DOTALL):
        candidate = unescape(re.sub(r"\s+", " ", match.group(1) or "")).strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            names.append(candidate)
    for match in re.finditer(r'<li[^>]*>\s*<a[^>]+href="/[^"]+"[^>]*>\s*([^<]+?)\s*</a>', html or "", flags=re.IGNORECASE | re.DOTALL):
        candidate = unescape(re.sub(r"\s+", " ", match.group(1) or "")).strip()
        if candidate and candidate not in seen:
            seen.add(candidate)
            names.append(candidate)
    return names


def _text_of(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _listed_albums(html: str, base_url: str) -> list[tuple[str, str, str]]:
    """The albums on an account's ``/music`` page: title without a year beside it, artist where the account shows several,
    and address. An account with one album has that album's own page there."""
    found: list[tuple[str, str, str]] = []
    for item in re.findall(r'<li\b[^>]*\bclass="[^"]*\bmusic-grid-item\b.*?</li>', html, flags=re.IGNORECASE | re.DOTALL):
        address = re.search(r'href="([^"]+)"', item)
        title = re.search(r'<p\b[^>]*\bclass="title"[^>]*>(.*?)</p>', item, flags=re.IGNORECASE | re.DOTALL)
        if address and title:
            words, *artist = re.split(r'<span\b[^>]*\bclass="artist-override"[^>]*>', title[1], maxsplit=1, flags=re.IGNORECASE)
            found.append((_text_of(words), _text_of("".join(artist)), unescape(address[1])))
    # The rest of a long list, which the page adds as one scrolls.
    if later := re.search(r'data-client-items="([^"]*)"', html):
        try:
            items = json.loads(unescape(later[1]))
        except ValueError:
            items = []
        found += [(str(item.get("title") or ""), str(item.get("artist") or ""), str(item.get("page_url") or ""))
                  for item in items if isinstance(item, dict)]
    if not found and (page := _album_data(html)):
        found.append((str(page.get("name") or ""), "", str(page.get("@id") or "")))
    albums: dict[str, tuple[str, str, str]] = {}
    for title, artist, address in found:
        split = urllib.parse.urlsplit(urllib.parse.urljoin(f"{base_url}/", address))
        if title and split.path.startswith("/album/") and str(split.hostname or "").endswith(".bandcamp.com"):
            url = urllib.parse.urlunsplit(("https", split.netloc, split.path, "", ""))
            albums.setdefault(url, (_YEAR_BESIDE.sub("", title), artist, url))
    return list(albums.values())


def _account_query_mode(base_url: str) -> str:
    return f"label-catalog:{urllib.parse.urlsplit(base_url).netloc}"


def _extract_bandcamp_albums_from_account_html(html: str, base_url: str) -> dict[str, str]:
    """Each album address an account's page links, with the title shown in the link ("" when it shows none)."""
    albums: dict[str, str] = {}
    for match in re.finditer(
        r'href="([^"]*?/album/[^"]+)"(?:[^>]*>((?:(?!href=).)*?)</a>)?', html or "", flags=re.IGNORECASE | re.DOTALL,
    ):
        candidate = unescape(match.group(1) or "").strip()
        if not candidate:
            continue
        if candidate.startswith("/"):
            candidate = f"{base_url}{candidate}"
        split = urllib.parse.urlsplit(candidate)
        normalized = urllib.parse.urlunsplit((split.scheme or "https", split.netloc, split.path, "", ""))
        # On a label's page the album's artist follows the title in the same link.
        title = re.split(r'<br|<span[^>]+class="artist-override', match.group(2) or "", maxsplit=1, flags=re.IGNORECASE)[0]
        title = " ".join(unescape(re.sub(r"<[^>]+>", " ", title)).split())
        albums[normalized] = albums.get(normalized) or title
    return albums


def _account_albums(html: str, base_url: str) -> dict[str, tuple[str, str]]:
    """An account's ``/music`` page as the run keeps it: address -> the title and the artist shown with it. The albums
    of its list, then every other album address the page links, with the title its link shows."""
    albums = {url: (title, artist) for title, artist, url in _listed_albums(html, base_url)}
    for url, title in _extract_bandcamp_albums_from_account_html(html, base_url).items():
        if url not in albums and url.replace("http://", "https://", 1) not in albums:
            albums[url] = (title, "")
    return albums


def _album_data(html: str) -> dict[str, object]:
    """What an album's page says of itself for programs."""
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, flags=re.IGNORECASE | re.DOTALL):
        try:
            data = json.loads(block)
        except ValueError:
            continue
        if isinstance(data, dict) and data.get("@type") == "MusicAlbum":
            return data
    return {}


def _page_songs(html: str) -> list[dict[str, object]]:
    """The songs of an album's page as a release's tracks: ``title`` and ``length`` in milliseconds."""
    listed = _album_data(html).get("track")
    songs = []
    for place, entry in enumerate(listed.get("itemListElement") or [] if isinstance(listed, dict) else [], 1):
        song = entry.get("item") if isinstance(entry, dict) else None
        if not isinstance(song, dict) or not song.get("name"):
            continue
        length = re.fullmatch(r"P(?:\d+D)?T?(\d+)H(\d+)M(\d+)S", str(song.get("duration") or ""))
        hours, minutes, seconds = map(int, length.groups()) if length else (0, 0, 0)
        songs.append({"title": str(song["name"]), "position": place, "length": ((hours * 60 + minutes) * 60 + seconds) * 1000 or None})
    return songs


def _bandcamp_artist_roster_matches(
    target_artist: str,
    roster: list[str],
    *,
    similarity: Similarity,
) -> bool:
    target = str(target_artist or "").strip()
    if not target or not roster:
        return False
    if any(music_identity_matching.same_artist_identity(target, candidate) for candidate in roster):
        return True
    compatible_candidates = [
        candidate
        for candidate in roster
        if music_identity_matching.automatic_artist_identity_match_allowed(target, candidate)
    ]
    best = max((similarity(target, candidate) for candidate in compatible_candidates), default=0.0)
    return best >= 0.72


def _guarded_plural_artist_variant(target_artist: str, candidate_artist: str) -> bool:
    if not music_identity_matching.automatic_artist_identity_match_allowed(
        target_artist,
        candidate_artist,
    ):
        return False
    target_tokens = music_identity_matching.normalize_search_text(target_artist).split()
    candidate_tokens = music_identity_matching.normalize_search_text(candidate_artist).split()
    if not target_tokens or len(target_tokens) != len(candidate_tokens):
        return False
    if target_tokens[0] == "the" or candidate_tokens[0] == "the":
        return False
    if target_tokens[:-1] != candidate_tokens[:-1]:
        return False
    target_tail = target_tokens[-1]
    candidate_tail = candidate_tokens[-1]
    return bool(
        len(target_tail) > 1
        and len(candidate_tail) > 1
        and (
            (target_tail.endswith("s") and target_tail[:-1] == candidate_tail)
            or (candidate_tail.endswith("s") and candidate_tail[:-1] == target_tail)
        )
    )


def _extract_bandcamp_album_page_metadata(
    html: str,
    *,
    parse_year: ParseYear,
    extract_meta_content: ExtractMetaContent,
) -> tuple[str, str, int | None]:
    raw_title = extract_meta_content(html, "og:title", "title").strip()
    raw_description = extract_meta_content(html, "og:description", "description").strip()
    candidate_album = raw_title
    candidate_artist = ""
    if raw_title:
        title_parts = [part.strip() for part in raw_title.split("|") if part.strip()]
        if title_parts:
            candidate_album = title_parts[0]
        if len(title_parts) >= 2:
            candidate_artist = title_parts[1]
        if not candidate_artist:
            by_title_match = re.match(r"^(.*?),\s*by\s+(.+?)\s*$", raw_title, flags=re.IGNORECASE)
            if by_title_match:
                candidate_album = by_title_match.group(1).strip()
                candidate_artist = by_title_match.group(2).strip()
    if not candidate_artist:
        by_match = re.search(r"\bby\s+(.+?)(?:\s*[.|]\s*|\s*$)", raw_description, flags=re.IGNORECASE)
        if by_match:
            candidate_artist = by_match.group(1).strip()
    if not candidate_artist:
        article_match = re.search(r'"byArtist":{"name":"([^"]+)"}', html or "", flags=re.IGNORECASE)
        if article_match:
            candidate_artist = unescape(article_match.group(1)).strip()
    release_date_match = re.search(r"\breleased\s+[A-Za-z]+\s+\d{1,2},\s+((?:19|20)\d{2})", html or "", flags=re.IGNORECASE)
    candidate_year = int(release_date_match.group(1)) if release_date_match else parse_year(raw_description)
    if candidate_year is None:
        candidate_year = parse_year(html[:5000])
    return candidate_album.strip(), candidate_artist.strip(), candidate_year


def _unwrap_search_href(raw_href: str) -> str:
    candidate = raw_href
    if "uddg=" in raw_href:
        parsed = urllib.parse.urlsplit(raw_href)
        params = urllib.parse.parse_qs(parsed.query)
        uddg_values = params.get("uddg") or []
        if uddg_values:
            candidate = urllib.parse.unquote(uddg_values[0])
    return candidate


def _canonical_album(
    value: str,
    *,
    normalize: Normalize,
    canonical_album_title: Normalize | None,
) -> str:
    if canonical_album_title is not None:
        return canonical_album_title(value)
    return normalize(value)


def _default_normalize(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value or "").casefold()).strip()


def _emit(log_event: LogEvent | None, logger, action: str, **fields) -> None:
    if log_event is None:
        return
    log_event(
        {},
        logger or _LOGGER,
        action,
        level="info",
        **fields,
    )
