from __future__ import annotations

import copy
import math
import random
import re
import statistics
from collections import Counter
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any

from music_app.services.filename_evidence import is_placeholder
from music_app.services.musicbrainz_album_credit_match import (
    collaboration_credit, credited_artist, evidence_albums, is_generic_artist)
from music_app.services.musicbrainz_evidence import (
    _CERTAIN_SIGNALS,
    _LENGTHS_IN_PLACE,
    _seconds_apart,
    has_non_latin_letters,
    name_relation,
    same_collaboration,
    SPECIAL_PURPOSE_ARTISTS,
    album_folders,
    decide_by_folder,
    decide_by_recordings,
    favoured_artist,
    recording_sample,
    album_level,
    album_rank,
    fit_rank,
    alternate_version,
    search_title,
    TITLE_RANK,
    group_title_keys,
    ranked_title_matches,
    candidate_name_keys,
    collaboration_participants,
    contested_albums,
    decide,
    fold,
    name_keys,
    title_agreement,
    year_of,
    title_keys,
)
from music_app.services.musicbrainz_matching import native_name
from music_app.services.musicbrainz_release_candidates import note as note_candidate
from music_app.services.musicbrainz_track_order import pair_tracks, release_signals, same_track_title


APPROVED_TRIGGERS = frozenset(
    {
        "full_scan",
        "periodic_scan",
        "new_album",
        "startup_backfill",
        "stale_refresh",
        "authorized_retry",
    }
)
_TRANSIENT_CLASSIFICATIONS = frozenset(
    {"rate_limited", "provider_unavailable", "catch_up_pending"}
)
# The decision notes of a match its albums' release credits made (the second under the local name).
_CREDITS = "Every album matched to a MusicBrainz release credits this artist."
_COLLABORATION_CREDITS = "Every album matched to a MusicBrainz release credits each artist this name joins."
_SAME_NAME_CREDITS = "Every album matched to a MusicBrainz release credits this artist, under this name."
# Outcomes that store their candidates for an owner decision. A single name
# match without album agreement is "manual_review": not several matches.
_CANDIDATE_MATCH_STATES = {"ambiguous": "ambiguous", "unconfirmed": "manual_review"}
_COMPLETE_ARTIST_PROJECTION_FIELDS = frozenset(
    {
        "mbid",
        "canonical_name",
        "sort_name",
        "preferred_native_name",
        "artist_type",
        "disambiguation",
        "country_code",
        "source_url",
        "aliases",
        "tags",
        "genres",
        "discogs_artist_id",
    }
)


class MusicBrainzEnrichmentScheduler:
    def __init__(self, repository, *, now: Callable[[], datetime] | None = None) -> None:
        self._repository = repository
        self._now = now or (lambda: datetime.now(timezone.utc))

    def schedule(self, trigger: str, *, local_artist_id: int | None = None):
        if trigger not in APPROVED_TRIGGERS:
            raise ValueError("Unsupported MusicBrainz enrichment trigger.")
        observed_at = self._now()
        if trigger == "authorized_retry":
            if (
                isinstance(local_artist_id, bool)
                or not isinstance(local_artist_id, int)
                or local_artist_id < 1
            ):
                raise ValueError("An artist is required for authorized MusicBrainz retry.")
            return self._repository.enqueue_artist(
                local_artist_id=local_artist_id,
                reason=trigger,
                observed_at=observed_at,
            )
        return self._repository.enqueue_eligible_artists(
            reason=trigger,
            observed_at=observed_at,
        )


def retry_delay(
    classification: str,
    *,
    attempt_count: int,
    retry_after_seconds: object = None,
    jitter: Callable[[float], float] | None = None,
) -> timedelta | None:
    if classification not in _TRANSIENT_CLASSIFICATIONS:
        return None
    attempt = max(1, int(attempt_count))
    seconds = min(30 * (2 ** min(attempt - 1, 5)), 15 * 60)
    if classification == "rate_limited":
        try:
            seconds = max(seconds, float(retry_after_seconds or 0))
        except (TypeError, ValueError):
            pass
    add_jitter = jitter or (lambda upper_bound: random.uniform(0, upper_bound))
    seconds = min(15 * 60, max(30, seconds + float(add_jitter(seconds * 0.1))))
    return timedelta(seconds=seconds)


class MusicBrainzArtistEnrichmentProcessor:
    def __init__(
        self,
        *,
        repository,
        client,
        resolve_artist: Callable[..., dict[str, object]],
        now: Callable[[], datetime] | None = None,
        jitter: Callable[[float], float] | None = None,
        lease_duration: timedelta = timedelta(minutes=5),
        max_attempts: int = 6,
    ) -> None:
        self._repository = repository
        self._client = client
        self._resolve_artist = resolve_artist
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._jitter = jitter
        self._lease_duration = lease_duration
        self._max_attempts = max(1, int(max_attempts))

    def match_from_album_credits(self, *, local_artist_id: int) -> bool:
        """After the artist's albums were compared: when every album matched to a release
        credits one MusicBrainz artist, store that artist as this artist's match, with those
        albums as its evidence. False when nothing changed or MusicBrainz did not answer."""
        evidence = self._repository.load_album_credit_evidence(local_artist_id=local_artist_id)
        # "Unknown Artist" holds albums of many artists: each album takes its own release's artist
        # through Edits Queue, and the placeholder itself is never matched.
        if is_placeholder("artist", evidence.get("local_name")) or is_generic_artist(evidence.get("local_name")):
            return False
        if evidence.get("unconfirmed_mbid"):
            self._settle_same_name(local_artist_id, evidence["local_name"], str(evidence["unconfirmed_mbid"]))
            return False
        found = credited_artist(evidence["match"], evidence_albums(evidence), evidence.get("local_name"))
        if found is None:
            self._settle_collaboration(local_artist_id, evidence)
            return False
        # The library owner undid this match: it is not made again (nor asked about).
        if found["artist_mbid"] == evidence.get("undone_mbid"):
            return False
        lookup = self._client.lookup_artist(found["artist_mbid"])
        artist = lookup.get("artist") if lookup.get("classification") == "matched" else None
        # A merged artist answers under another MBID: not the credited artist.
        if not artist or str(artist.get("mbid") or "").lower() != found["artist_mbid"]:
            return False
        relation = name_relation(evidence["local_name"], artist)
        # A credit unrelated to the local name never makes its match (the
        # release stage's rule for a credit, mirrored here).
        if relation == "different":
            return False
        # A local collaboration is never matched to one of its participants: a credit naming them
        # all is split per participant (S2); MusicBrainz's own artist for it, by its name ("Varga &
        # Hollis"; a sort name "Thorne, Adam" names one artist), is it.
        if relation == "collaboration" and not same_collaboration(evidence["local_name"], artist.get("canonical_name")):
            return False
        # Credited under the local artist's own name (the matcher's name keys,
        # aliases included), the match is the matcher's alone; so is one under another spelling whose albums
        # are all that artist's releases with certainty (matcher 6). Another name stays to confirm.
        same_name = relation == "same"
        row = self._repository.record_automatic_outcome(
            local_artist_id=local_artist_id, state="matched", artist=artist, confidence=1,
            evidence_summary=_SAME_NAME_CREDITS if same_name else _CREDITS,
            observed_at=self._now(), album_evidence=found["album_evidence"],
            album_credit_status="auto" if same_name or found["whole"] else "unconfirmed")
        return not (row or {}).get("protected")

    def _settle_collaboration(self, local_artist_id: int, evidence: dict[str, object]) -> None:
        """A local collaboration whose albums credit its parts, each one, is that
        credit; nothing waits for review. Its albums show their own credit; nothing is compared again."""
        settled = collaboration_credit(evidence["local_name"], evidence["match"], evidence["albums"])
        if "credit" in settled:
            self._repository.record_automatic_outcome(
                local_artist_id=local_artist_id, state="collaboration", artist=None, confidence=1,
                evidence_summary=_COLLABORATION_CREDITS, observed_at=self._now(),
                album_evidence=settled["album_evidence"], collaboration=settled["credit"])

    def _settle_same_name(self, local_artist_id: int, local_name: object, artist_mbid: str) -> None:
        """A match the album credits made before the same-name rule leaves review once its
        artist carries the local name; the match itself is unchanged."""
        lookup = self._client.lookup_artist(artist_mbid)
        artist = lookup.get("artist") if lookup.get("classification") == "matched" else None
        if artist and str(artist.get("mbid") or "").lower() == artist_mbid and name_relation(local_name, artist) == "same":
            self._repository.settle_album_credit_match(
                local_artist_id=local_artist_id, artist_mbid=artist_mbid, evidence_summary=_SAME_NAME_CREDITS,
                observed_at=self._now())

    def process_next(self, *, worker_id: str) -> dict[str, object]:
        observed_at = self._now()
        job = self._repository.claim_due_job(
            worker_id=worker_id,
            now=observed_at,
            lease_duration=self._lease_duration,
        )
        if not job:
            return {"processed": False, "state": "idle"}

        job_id = int(job["id"])
        context = self._repository.load_artist_context(
            job_id=job_id,
            worker_id=worker_id,
        )
        if not context:
            raise RuntimeError("Claimed MusicBrainz job has no accessible artist context.")
        # A split name's folder fallback reads where each album's files sit, relative to its root.
        load_folders = getattr(self._repository, "load_album_folders", None)
        # The repository's own context brings them along; one that does not is asked for them.
        if callable(load_folders) and any("folders" not in album for album in context.get("albums") or ()):
            folders = load_folders(job_id=job_id, worker_id=worker_id)
            context["albums"] = [{**album, "folders": folders.get(int(album.get("id") or 0), [])}
                                 for album in context["albums"]]

        if context.get("manual_decision") and context.get("projection_is_fresh"):
            self._repository.complete_job(
                job_id=job_id,
                worker_id=worker_id,
                state="succeeded",
                classification="found",
                safe_error=None,
                observed_at=observed_at,
                preserve_existing=True,
            )
            return {"processed": True, "state": "succeeded", "job_id": job_id}

        outcome = self._resolve_artist(context, client=self._client)
        classification = str(outcome.get("classification") or "invalid_response")
        safe_error = str(outcome.get("safe_error") or "")[:1024] or None
        attempt_count = int(job.get("attempt_count") or 0)

        delay = retry_delay(
            classification,
            attempt_count=attempt_count,
            retry_after_seconds=outcome.get("retry_after_seconds"),
            jitter=self._jitter,
        )
        if delay is not None:
            if attempt_count >= self._max_attempts:
                self._repository.complete_job(
                    job_id=job_id,
                    worker_id=worker_id,
                    state="exhausted",
                    classification=classification,
                    safe_error=safe_error,
                    observed_at=observed_at,
                    preserve_existing=True,
                )
                return {
                    "processed": True,
                    "state": "exhausted",
                    "classification": classification,
                    "job_id": job_id,
                }
            self._repository.schedule_retry(
                job_id=job_id,
                worker_id=worker_id,
                classification=classification,
                retry_at=observed_at + delay,
                safe_error=safe_error or "MusicBrainz provider retry scheduled.",
                observed_at=observed_at,
            )
            result = {
                "processed": True,
                "state": "retry_wait",
                "classification": classification,
                "job_id": job_id,
            }
            if classification == "rate_limited":
                result["cooldown_seconds"] = delay.total_seconds()
            return result

        local_artist_id = int(context.get("local_artist_id") or job["local_artist_id"])
        evidence_summary = str(
            outcome.get("evidence_summary")
            or safe_error
            or "MusicBrainz evidence requires review."
        )
        terminal_state = "succeeded" if classification in {"found", "per_album"} else "needs_review"
        found_mbid = str((outcome.get("artist") or {}).get("mbid") or "").lower()
        stored_mbid = str(context.get("existing_artist_mbid") or "").lower()
        if (
            classification == "found"
            and not context.get("manual_decision")
            and context.get("existing_match_state") == "matched"
            and stored_mbid
            and found_mbid != stored_mbid
        ):
            # A re-check that finds another artist never replaces a match silently:
            # both go to the owner as a conflict.
            artist = outcome.get("artist") or {}
            self._repository.replace_candidates(
                local_artist_id=local_artist_id,
                candidates=[
                    {"artist_mbid": stored_mbid, "canonical_name": context.get("existing_canonical_name") or "Current match",
                     "candidate_score": 1, "evidence_summary": "Current match"},
                    {"artist_mbid": found_mbid, "canonical_name": artist.get("canonical_name"),
                     "disambiguation": artist.get("disambiguation"), "artist_kind": artist.get("artist_type"),
                     "country_code": artist.get("country_code"), "candidate_score": 1,
                     "evidence_summary": "Album evidence now agrees"},
                ],
                match_state="conflict",
                evidence_summary="Album evidence now points to another MusicBrainz artist than the current match.",
                observed_at=observed_at,
            )
            terminal_state = "needs_review"
        elif classification == "found":
            self._repository.record_automatic_outcome(
                local_artist_id=local_artist_id,
                state="matched",
                artist=outcome.get("artist"),
                confidence=outcome.get("confidence", 0),
                evidence_summary=evidence_summary,
                observed_at=observed_at,
                credit_name=outcome.get("credit_name"),
                album_evidence=outcome.get("album_evidence"),
                album_identities=outcome.get("album_identities"),
                identity_artists=outcome.get("artists"),
            )
        elif classification == "per_album":
            # Several MusicBrainz artists share this local name; each album keeps its own.
            self._repository.record_automatic_outcome(
                local_artist_id=local_artist_id,
                state="per_album",
                artist=None,
                confidence=outcome.get("confidence", 0),
                evidence_summary=evidence_summary,
                observed_at=observed_at,
                album_identities=outcome.get("album_identities"),
                # A suggested band outside the split needs its artist row, never an identity.
                identity_artists=[*(outcome.get("artists") or []), *(outcome.get("suggested_artists") or [])],
                album_suggestions=outcome.get("album_suggestions"),
                album_suggestions_unchecked=outcome.get("album_suggestions_unchecked"),
            )
        elif classification in _CANDIDATE_MATCH_STATES or (
            classification == "permanent_mismatch" and outcome.get("candidates")
        ):
            refreshed_artist = outcome.get("refreshed_artist") or {}
            preserves_stored_match = (
                classification == "unconfirmed"
                and context.get("existing_match_state") == "matched"
                and stored_mbid
                and any(
                    str(candidate.get("artist_mbid") or "").lower() == stored_mbid
                    for candidate in outcome.get("candidates") or []
                )
            )
            if (
                preserves_stored_match
                and str(refreshed_artist.get("mbid") or "").lower() == stored_mbid
                and _COMPLETE_ARTIST_PROJECTION_FIELDS <= refreshed_artist.keys()
            ):
                self._repository.refresh_artist_projection(
                    local_artist_id=local_artist_id,
                    artist=refreshed_artist,
                    observed_at=observed_at,
                )
            elif preserves_stored_match:
                # An incomplete lookup cannot invalidate accepted album identities.
                pass
            else:
                # Contradicted identities keep their candidates so the owner can
                # compare and choose instead of facing an empty conflict.
                self._repository.replace_candidates(
                    local_artist_id=local_artist_id,
                    candidates=self._with_details(list(outcome.get("candidates") or [])),
                    match_state=_CANDIDATE_MATCH_STATES.get(classification, "conflict"),
                    evidence_summary=evidence_summary,
                    observed_at=observed_at,
                )
        else:
            self._repository.record_automatic_outcome(
                local_artist_id=local_artist_id,
                state="not_found" if classification == "not_found" else "conflict",
                artist=None,
                confidence=outcome.get("confidence", 0),
                evidence_summary=evidence_summary,
                observed_at=observed_at,
            )
        self._repository.complete_job(
            job_id=job_id,
            worker_id=worker_id,
            state=terminal_state,
            classification=classification,
            safe_error=safe_error,
            observed_at=observed_at,
            preserve_existing=bool(context.get("existing_artist_mbid")),
        )
        return {"processed": True, "state": terminal_state, "job_id": job_id, "local_artist_id": local_artist_id}

    def _with_details(self, candidates: list[dict[str, object]]) -> list[dict[str, object]]:
        """A release credit carries only an id and a name: each shown candidate known only so
        is looked up once, until its details are stored. A provider failure ends the lookups;
        the next normal re-check tries again."""
        credited = [candidate for candidate in candidates[:_MAX_CANDIDATES] if candidate.get("details_missing")]
        if not credited:
            return candidates
        missing = self._repository.artist_mbids_without_details(
            [str(candidate["artist_mbid"]) for candidate in credited])
        for candidate in credited:
            mbid = str(candidate["artist_mbid"])
            if mbid not in missing:
                continue
            found = self._client.lookup_artist(mbid)
            if found.get("classification") == "not_found":
                continue
            if found.get("classification") != "matched":
                break
            artist = found["artist"]
            # A merged artist answers under another MBID: not this candidate's details.
            if str(artist.get("mbid") or "").lower() != mbid.lower():
                continue
            candidate.update({key: artist.get(key) for key in
                              ("sort_name", "disambiguation", "country_code", "area_mbid", "area_name")})
            candidate["artist_kind"] = artist.get("artist_type")
        return candidates


# Bounds per artist, so one artist can never stall the queue: every mirror
# request counts, and evidence gathering stops once the budget is spent.
_MAX_REQUESTS_PER_ARTIST = 80
_MAX_CANDIDATES = 15
# Hinted MBIDs: a Last.fm identifier and the MusicBrainz artists a Discogs fallback led to.
_MAX_HINTS = 3
# Same-named artists with no album link: at most this many are scored, with
# fewer browse pages, and requests stay reserved for the album searches.
_MAX_NAME_ONLY_CANDIDATES = 5
_CROWDED_NAME = 3
_ALBUM_SEARCH_RESERVE = 30
_MAX_BROWSE_PAGES = 5
_NAME_ONLY_BROWSE_PAGES = 2
_MAX_ALBUM_SEARCHES = 6
_MAX_TRACKLISTS_PER_CANDIDATE = 8
# Other release groups whose title agrees, tried when the first one's tracks differ.
_MAX_ALTERNATIVE_GROUPS = 2
# Other releases of one group compared when the closest one's tracks differ.
_MAX_OTHER_RELEASES = 2
_RETRY_RESERVE = 30
# Releases of the same length compared by their tracks alone, for a same-named artist.
_MAX_TRACK_ONLY_PER_ALBUM = 3
_MAX_TRACK_ONLY_PER_CANDIDATE = 6
_MAX_DISCS_BY_TRACKS_PER_ALBUM = 2
# After a split, undecided albums are compared by their tracks with this extra budget.
_SPLIT_REQUESTS_PER_ALBUM = 2
_MAX_SPLIT_REQUESTS = 40
# A disc tagged as its own album under a generic name: "Bonus EP", "Disc 2".
_GENERIC_DISC_TITLE = re.compile(
    r"^\s*(?:(?:bonus|extra)(?:\s+(?:ep|disc|cd|tracks?|material))?|(?:dis[ck]|cd)\s*\d+)\s*$", re.IGNORECASE)
# A disc's format after a box-set title: "Contain Us 10"", "Title CD2".
_FORMAT_SUFFIX = re.compile(
    r"""\s*[\(\[]?\s*(?:\d{1,2}(?:"|''|”|-inch| inch)|cd\s*\d+|dis[ck]\s*\d+|bonus(?: disc| cd)?|vinyl|lp)\s*[\)\]]?\s*$""",
    re.IGNORECASE,
)
_ARTICLE_PREFIX = re.compile(r"^(?:the|a|an)\s+", re.IGNORECASE)


class _ProviderFailure(Exception):
    def __init__(self, result: dict[str, object]) -> None:
        super().__init__("MusicBrainz provider outcome")
        self.outcome = _provider_outcome(result)


class _Mirror:
    """The client behind a per-artist budget of mirror requests; a provider failure stops the artist. A request
    the job already asked is answered from the job's own copy and spends nothing (matcher 12: six editions of
    one release group ask the same questions); the copies end with the job. ``refused`` holds what the job was
    ``asking`` for (an album's index, None for all of them) wherever the budget left a request out."""

    def __init__(self, client, budget: int) -> None:
        self.remaining = budget
        self.asking: int | None = None
        self.refused: set[int | None] = set()
        # The release groups met per album id (musicbrainz_release_candidates.note).
        self.leads: dict[object, dict[str, dict[str, object]]] = {}
        self._client = copy.copy(client)
        get_json = client.get_json
        answered: dict[str, object] = {}

        def counted(*args, **kwargs):
            key = repr((args, sorted(kwargs.items())))
            if key not in answered:
                self.remaining -= 1
                answered[key] = get_json(*args, **kwargs)
            return copy.deepcopy(answered[key])

        self._client.get_json = counted

    def call(self, method: str, *args, accept=("complete", "not_found"), **kwargs):
        if self.remaining <= 0:
            self.refused.add(self.asking)
            return None
        result = getattr(self._client, method)(*args, **kwargs)
        if result.get("classification") not in accept:
            raise _ProviderFailure(result)
        return result


def _local_albums(context: dict[str, object]) -> list[dict[str, object]]:
    albums = [dict(album) for album in context.get("albums") or [] if isinstance(album, dict) and album.get("title")]
    if not albums:
        albums = [{"title": str(title)} for title in context.get("album_titles") or [] if str(title or "").strip()]
    # Albums with the most tracks carry the most evidence.
    return sorted(albums, key=lambda album: -len(album.get("tracks") or []))


def _name_queries(local_name: str) -> list[str]:
    """The local name, then its variants without a repeated value or a leading article."""
    queries = [local_name]
    parts = [part for part in re.split(r"\s*(?:/|;)\s*", local_name) if part]
    if len(parts) > 1 and len({fold(part) for part in parts}) == 1:
        queries.append(parts[0])
    for query in list(queries):
        stripped = _ARTICLE_PREFIX.sub("", query).rstrip(".")
        if stripped and stripped != query:
            queries.append(stripped)
    return list(dict.fromkeys(queries))


def resolve_artist(context: dict[str, object], *, client) -> dict[str, object]:
    """Find the artist on album evidence; names only retrieve candidates."""
    try:
        return _resolve_artist(context, _Mirror(client, _MAX_REQUESTS_PER_ARTIST))
    except _ProviderFailure as failure:
        return failure.outcome


def _resolve_artist(context: dict[str, object], mirror: _Mirror) -> dict[str, object]:
    local_name = str(context.get("local_name") or "").strip()
    local_keys = name_keys(local_name)
    albums = _local_albums(context)
    pool: dict[str, dict[str, object]] = {}
    name_only_scored = [0]
    split_budget = [0]

    def add(candidate: dict[str, object], origin: str) -> dict[str, object] | None:
        mbid = str(candidate.get("mbid") or "").lower()
        if not mbid or mbid in SPECIAL_PURPOSE_ARTISTS:
            return None
        entry = pool.setdefault(mbid, {**candidate, "mbid": mbid, "credits": {}, "releases": {}})
        entry[origin] = True
        return entry

    def proven(candidate: dict[str, object]) -> bool:
        # Found through one of the albums, or already matched for this name.
        return bool(candidate["credits"]) or bool(candidate.get("sibling"))

    def evaluate(reserve: int = 0, name_pages: int = _MAX_BROWSE_PAGES,
                 score_namesakes: bool = True) -> dict[str, object]:
        ranked = sorted(pool.values(), key=lambda entry: (
            not proven(entry), -len(entry["credits"]), not entry.get("named"), -int(entry.get("score") or 0)))
        for candidate in ranked[:_MAX_CANDIDATES]:
            if "albums" in candidate or candidate.get("skipped"):
                continue
            if not proven(candidate):
                # Same-named artists with no album link are scored last and few, so
                # the budget reaches the album searches.
                if (not score_namesakes or name_only_scored[0] >= _MAX_NAME_ONLY_CANDIDATES
                        or mirror.remaining <= reserve):
                    continue
                name_only_scored[0] += 1
            if not candidate.get("canonical_name"):
                lookup = mirror.call("lookup_artist", candidate["mbid"], accept=("matched", "not_found"))
                if not lookup or lookup.get("classification") != "matched":
                    candidate["skipped"] = lookup is not None
                    continue
                current = str(lookup["artist"].get("mbid") or "").lower()
                if current and current != candidate["mbid"]:
                    # A merged MusicBrainz artist answers under its current MBID
                    # (Shamaani Duo's Last.fm MBID is Korpiklaani's): one candidate, not two.
                    if current in pool:
                        candidate["skipped"] = True
                        continue
                    pool[current] = pool.pop(candidate["mbid"])
                candidate.update(lookup["artist"])
            candidate["name_agrees"] = bool(candidate_name_keys(candidate) & local_keys)
            _gather_album_evidence(candidate, albums, local_name, mirror,
                                   pages=_MAX_BROWSE_PAGES if proven(candidate) else name_pages)
            if candidate.get("albums") is None:
                continue
            evidence = candidate["albums"]
            agreeing = [index for index, album in enumerate(evidence) if album["level"] in {"strong", "agree"}]
            candidate["credit_agrees"] = bool(agreeing) and all(
                any(name_keys(name) & local_keys for name in candidate["credits"].get(index, ()))
                for index in agreeing
            ) and any(evidence[index]["signals"] & {"track_list", "durations"} for index in agreeing)
            # An agreeing album whose release credits several artists makes the
            # local artist a collaboration, whatever separators its name has.
            # A split release ("Amestigon / Angizia") of the artist named like the tag is not.
            candidate["joint_credit"] = not candidate["name_agrees"] and any(
                len({credit["artist_mbid"] for credit in (candidate["releases"].get(index) or {}).get("credits") or []}) > 1
                for index in agreeing)
        scored = [candidate for candidate in pool.values() if candidate.get("albums") is not None]
        _settle_shared_albums(scored, albums, mirror)
        decision = decide(scored, local_name)
        # Albums with no same-titled release group may be discs of a box set: checked
        # for every possible owner while undecided, and for a winner so its disc
        # evidence is kept.
        if decision["classification"] != "matched" or decision.get("sibling_only"):
            owners = [candidate for candidate in scored if candidate.get("name_agrees") or proven(candidate)]
        else:
            owners = [decision["selected"]]
        checked = [candidate for candidate in owners if not candidate.get("discs_checked")
                   and any(map(_improvable, candidate["albums"]))]
        for candidate in checked:
            candidate["discs_checked"] = True
            # Undecided: every release's own title, then the tracks alone for the artist
            # named like the tag, then the discs of box sets. The deeper comparisons
            # wait until every artist an album pointed to is scored, and keep a reserve.
            if mirror.remaining > _RETRY_RESERVE and not any(
                    proven(entry) and entry.get("albums") is None and not entry.get("skipped")
                    for entry in pool.values()):
                names = tuple(name for name in (local_name, candidate.get("canonical_name")) if name)
                _match_release_titles(candidate, albums, names, mirror)
                _compare_tracks(candidate, albums, mirror)
                if candidate.get("name_agrees"):
                    _match_tracks_alone(candidate, albums, mirror)
            _match_box_set_discs(candidate, albums, local_name, mirror)
        if checked:
            _settle_shared_albums(scored, albums, mirror)
            decision = decide(scored, local_name)
        if decision["classification"] == "per_album" and not split_budget[0] and not reserve:
            # Each undecided album of a split artist gets its tracks compared (Alice
            # Cooper's solo albums were left on their year alone), once the album
            # searches no longer need their reserve.
            undecided = len(albums) - len(decision.get("certain") or {})
            split_budget[0] = min(_MAX_SPLIT_REQUESTS, _SPLIT_REQUESTS_PER_ALBUM * undecided)
            mirror.remaining += split_budget[0]
        leading = decision["candidates"] if decision["classification"] == "per_album" else decision["candidates"][:2]
        if decision["classification"] in {"ambiguous", "per_album"} and _compare_capped_albums(
                leading, albums, mirror, keep=max(len(decision["candidates"]) + 1, reserve)):
            # Tracklists were capped: albums compared on the year alone may still be
            # certain, for a split artist's identities as for the margin.
            decision = decide(scored, local_name)
        unscored =[candidate for candidate in pool.values() if proven(candidate) and candidate.get("albums") is None]
        if decision["classification"] in {"matched", "per_album"} and unscored:
            # The budget ran out before a candidate found through an album was scored:
            # it could hold the same albums, so never decide early. Same-named
            # artists without an album link cannot outweigh album evidence.
            return {"classification": "ambiguous", "candidates": [*decision["candidates"], *unscored]}
        if decision["classification"] == "not_found":
            # Candidates the budget never reached are not evidence of absence.
            unreached = [candidate for candidate in pool.values()
                         if candidate.get("albums") is None and not candidate.get("skipped")]
            if unreached:
                return {"classification": "ambiguous" if len(unreached) > 1 else "unconfirmed",
                        "candidates": unreached[:_MAX_CANDIDATES]}
        return decision

    # 1. Names: exact phrases for the local name and its variants, then one plain page.
    queries = [(name, {}) for name in _name_queries(local_name)]
    queries.append((local_name, {"phrase": False, "max_pages": 1}))
    for query, options in queries:
        search = mirror.call("search_artists", query, **options)
        if search is None:
            break
        for candidate in search.get("candidates") or []:
            if candidate_name_keys(candidate) & local_keys:
                add(candidate, "named")
        if pool:
            break
    # The stored Last.fm artist MBID and the artists Discogs led to are only hint candidates.
    hints = list(dict.fromkeys(str(mbid).strip().lower() for mbid in context.get("hinted_artist_mbids") or []
                               if str(mbid or "").strip()))
    for hint in hints[:_MAX_HINTS]:
        if hint not in pool:
            add({"mbid": hint, "canonical_name": "", "score": 0}, "hinted")
    # A local artist already matched under another spelling of this name.
    for sibling in context.get("sibling_matches") or []:
        if isinstance(sibling, dict) and name_keys(sibling.get("name")) & local_keys:
            add({"mbid": sibling.get("mbid"), "canonical_name": sibling.get("canonical_name") or "", "score": 0},
                "sibling")
    # A local album's Last.fm release identifier, once the release's title agrees with
    # it; as few lookups as album searches, so a large discography keeps its budget.
    identified = [(index, album) for index, album in enumerate(albums) if album.get("lastfm_release_mbid")]
    for index, album in identified[:_MAX_ALBUM_SEARCHES]:
        found = mirror.call("lookup_release", album["lastfm_release_mbid"])
        if found is None:
            break
        release = found.get("release") or {}
        if title_agreement(album["title"], release.get("release_group_title") or release.get("title"), (local_name,)):
            _add_release_credits(add, index, release)
    crowded = sum(1 for entry in pool.values() if entry.get("named")) > _CROWDED_NAME
    decision = None if crowded else evaluate(reserve=_ALBUM_SEARCH_RESERVE)

    # 2. Albums: releases titled like a local album, walked back to their credited
    # artists. First when the name is shared by many artists, else when names did not decide.
    # A sibling no album confirms waits for the album searches: one may point elsewhere.
    if decision is None or decision["classification"] != "matched" or decision.get("sibling_only"):
        for index, album in enumerate(albums[:_MAX_ALBUM_SEARCHES]):
            hits, loose = [], []
            for credit_name, phrase in ((local_name, True), (local_name, False), (None, True), (None, False)):
                found = mirror.call("search_releases", album["title"], credit_name=credit_name, phrase=phrase)
                if found is None:
                    break
                agreements = [(release, title_agreement(album["title"], release.get("title"), (local_name,)))
                              for release in found.get("releases") or []]
                hits = [release for release, agreement in agreements if agreement in {"exact", "fuzzy"}]
                if hits:
                    break
                # A typo or partial title keeps the search going: an exact one may follow
                # ("It's a Murder Scene" before Chris Buck's "It's a Murder").
                loose = loose or [release for release, agreement in agreements if agreement]
            for release in hits or loose:
                _add_release_credits(add, index, release)
        # Among many namesakes, the ones the album searches credited decide; the
        # rest are scored only when no album found anyone.
        decision = evaluate(name_pages=_NAME_ONLY_BROWSE_PAGES if crowded else _MAX_BROWSE_PAGES,
                            score_namesakes=not crowded or not any(proven(entry) for entry in pool.values()))

    classification = decision["classification"]
    if classification == "matched":
        selected = decision["selected"]
        lookup = mirror.call("lookup_artist", selected["mbid"], accept=("matched",))
        if lookup is None:
            return {"classification": "provider_unavailable",
                    "safe_error": "The MusicBrainz request budget ran out before the match was confirmed."}
        artist = dict(lookup["artist"])
        artist["preferred_native_name"] = native_name({**context, "name": local_name}, artist)
        outcome = {
            "classification": "found",
            "artist": artist,
            "confidence": 1,
            "evidence_summary": "MusicBrainz {} evidence agreed.".format(
                "search" if selected.get("name_agrees") else
                "release credit" if selected.get("credit_agrees") else
                "album" if (selected.get("evidence") or (0,))[0] else "matched artist"),
        }
        if not selected.get("name_agrees"):
            # Shown as "credited as <local name>".
            outcome["credit_name"] = local_name
        # The albums a data-correction list can propose fixing, so it needs no new match.
        evidence = _album_evidence(selected, albums, credited=not selected.get("name_agrees"))
        if evidence:
            outcome["album_evidence"] = evidence
        identities = _album_identities(decision.get("certain") or {}, albums)
        if identities:
            outcome["album_identities"] = identities
        return outcome
    if classification == "per_album":
        # The local name covers several MusicBrainz artists; each certain album keeps its own.
        # Naming them and checking a person's bands never fails for lack of budget.
        mirror.remaining = max(mirror.remaining, len(decision["candidates"]) + 1)
        artists = []
        for owner in decision["candidates"]:
            lookup = mirror.call("lookup_artist", owner["mbid"], accept=("matched",))
            # With the budget spent, the name the albums' credits gave is enough to list it.
            artists.append(dict(lookup["artist"]) if lookup else {
                key: owner.get(key) for key in ("mbid", "canonical_name", "disambiguation", "artist_type")})
        # Owner 2026-11-14 (reversing 2026-11-09): a person and the same-named band they are a
        # member of are separate artists with their own MBIDs (Alice Cooper and his 1969-73
        # band), split per album like any other same-named artists.
        namesakes = _namesakes_outside(decision["candidates"], pool.values())
        decided, suggestions, unchecked = _resolve_undecided_albums(decision, albums, mirror, namesakes)
        suggested = {item["artist_mbid"] for suggestion in suggestions for item in suggestion["artists"]}
        return {"classification": "per_album", "artists": artists, "confidence": 1,
                "album_identities": _album_identities(decision["certain"], albums) + decided,
                "album_suggestions": suggestions, "album_suggestions_unchecked": unchecked,
                "suggested_artists": [
                    {key: band.get(key) for key in _NAMESAKE_FIELDS}
                    for band in namesakes if band["mbid"] in suggested],
                "evidence_summary": f"Your albums belong to {len(artists)} MusicBrainz artists."}
    if classification == "not_found":
        return {"classification": "not_found",
                "evidence_summary": "No MusicBrainz artist has this name or one of your albums."}
    candidates = decision["candidates"]
    if classification == "unconfirmed" and candidates and candidates[0].get("release_group_count") == 0:
        # An empty discography is not a disagreement: there is nothing to compare yet.
        summary = (f"MusicBrainz lists no releases for {candidates[0].get('canonical_name') or 'this artist'}, "
                   "so your albums cannot confirm it yet.")
    elif classification == "unconfirmed" and candidates and not candidates[0].get("name_agrees"):
        summary = "Your albums point to a MusicBrainz artist with another name."
    elif classification == "unconfirmed":
        summary = "One MusicBrainz artist has this name, but none of your albums confirm it."
    else:
        summary = "MusicBrainz candidates require manual review."
    outcome = {
        "classification": classification,
        "candidates": [_candidate_for_storage(candidate) for candidate in candidates],
        "evidence_summary": summary,
    }
    if classification == "unconfirmed" and context.get("existing_match_state") == "matched":
        existing_mbid = str(context.get("existing_artist_mbid") or "").lower()
        refreshed_artist = next(
            (candidate for candidate in candidates
             if str(candidate.get("mbid") or "").lower() == existing_mbid),
            None,
        )
        if refreshed_artist is not None:
            lookup = mirror.call("lookup_artist", existing_mbid, accept=("matched", "not_found"))
            if lookup and lookup.get("classification") == "matched":
                outcome["refreshed_artist"] = lookup["artist"]
    return outcome


def _album_identities(certain: dict[int, dict[str, object]], albums: list[dict[str, object]]) -> list[dict[str, object]]:
    """Each album a MusicBrainz artist certainly holds, with the release it matched. An
    artist named unlike the local tag marks the album for a tag correction (display only)."""
    identities = []
    for index, owner in sorted(certain.items()):
        evidence = owner["albums"][index]
        identities.append({
            "local_album_id": albums[index].get("id"), "local_title": albums[index].get("title"),
            "artist_mbid": owner["mbid"], "release_group_mbid": (evidence.get("group") or {}).get("id"),
            "release_mbid": evidence.get("release_id"), "disc_position": evidence.get("disc"),
            "signals": sorted(evidence.get("signals") or ()), "tag_differs": not owner.get("name_agrees"),
        })
    return identities


# A split name's undecided albums looked up by recordings, at most this many per artist and run.
_UNDECIDED_ALBUM_LIMIT = 20
# What the name search already gave about a band outside the split, for its suggestion row.
_NAMESAKE_FIELDS = ("mbid", "canonical_name", "sort_name", "disambiguation", "artist_type", "country_code",
                    "area_mbid", "area_name")


def _namesakes_outside(split: list[dict[str, object]], pool) -> list[dict[str, object]]:
    """Bands the name search found that no local album has, the best few.
    They cost no search of their own."""
    owners = {str(owner["mbid"]) for owner in split}
    others = [band for band in pool if band.get("named") and band["mbid"] not in owners]
    return sorted(others, key=lambda band: (-int(band.get("score") or 0), band["mbid"]))[:_MAX_NAME_ONLY_CANDIDATES]


def _resolve_undecided_albums(
    decision: dict[str, object], albums: list[dict[str, object]], mirror: _Mirror,
    namesakes: list[dict[str, object]],
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[object]]:
    """An album no candidate certainly holds goes to the candidate a sample
    of its recordings leads to; only an album with no recordings evidence falls back to the
    folder it shares with one candidate's decided albums. Recordings and folder that disagree,
    or several candidates holding the sample, leave it undecided. A library owner's choice is kept.
    An album the recordings leave undecided is also searched among ``namesakes``: such a band
    can only be suggested, and its recordings keep the folder from deciding.

    Returns the decided albums' identities; what Problematic Files proposes for those left
    undecided with some evidence ("MusicBrainz: artist undecided"), which never decides; and
    the albums not checked this run, whose stored proposal still holds."""
    owners = {str(owner["mbid"]): owner for owner in decision.get("candidates") or []}
    candidates = list(owners)
    certain = decision.get("certain") or {}
    decided_folders: dict[str, set[str]] = {mbid: set() for mbid in candidates}
    # A decided album's title names the folder it shares; a path never leaves the matcher.
    folder_albums: dict[tuple[str, str], object] = {}

    def note_decided(index: int, mbid: str) -> None:
        folders = album_folders(albums[index].get("folders") or [])
        if folders and mbid in decided_folders:
            decided_folders[mbid].add(folders[1].casefold())
            folder_albums.setdefault((mbid, folders[1].casefold()), albums[index].get("title"))

    kept = set(certain)
    for index, owner in certain.items():
        note_decided(index, str(owner["mbid"]))
    for index, album in enumerate(albums):
        identity = album.get("identity") or {}
        if identity.get("source") == "manual":
            kept.add(index)
            note_decided(index, str(identity.get("mbid") or ""))
    left = [index for index in range(len(albums)) if index not in kept]
    undecided = left[:_UNDECIDED_ALBUM_LIMIT]
    unchecked = set(left[_UNDECIDED_ALBUM_LIMIT:])
    # One search per sampled title, and one more where namesakes are searched too.
    mirror.remaining = max(mirror.remaining, (6 if namesakes else 3) * len(undecided))

    def identity_for(index: int, mbid: str, evidence: dict[str, object]) -> dict[str, object]:
        return {"local_album_id": albums[index].get("id"), "local_title": albums[index].get("title"),
                "artist_mbid": mbid, "tag_differs": not owners[mbid].get("name_agrees"), **evidence}

    identities, fallback, evidence = [], [], {}
    for index in undecided:
        sample = recording_sample(albums[index].get("tracks") or [])
        results = _sampled_recordings(sample, candidates, mirror)
        if results is None:  # budget spent or the mirror failed: this album stays unchecked
            unchecked.add(index)
            continue
        outcome = decide_by_recordings(sample, results, candidates) if sample else {"outcome": "none", "found": {}}
        if outcome["outcome"] == "decided":
            mbid = str(outcome["artist_mbid"])
            identities.append(identity_for(index, mbid, {
                "method": outcome["method"], "sampled_titles": sample, "found": outcome["found"],
                "release_mbid": outcome.get("release_mbid")}))
            note_decided(index, mbid)
            continue
        found = dict(outcome["found"])
        others = [band["mbid"] for band in namesakes]
        if sample and others:
            theirs = _sampled_recordings(sample, others, mirror)
            if theirs is None:
                unchecked.add(index)
            else:
                counts = decide_by_recordings(sample, theirs, others)["found"]
                found.update((mbid, count) for mbid, count in counts.items() if count)
        if index not in unchecked and any(found.values()):
            evidence[index] = (len(sample), found)
        if outcome["outcome"] not in {"tie", "mixed"}:
            fallback.append((index, {mbid for mbid, count in found.items() if count}))
    for index, weak_artists in fallback:
        folders = album_folders(albums[index].get("folders") or [])
        owner = decide_by_folder(folders[1].casefold(), decided_folders) if folders else None
        if owner is None or (weak_artists and weak_artists != {owner}):
            continue
        # The artist folder relative to its library root; never an absolute path.
        identities.append(identity_for(index, owner, {"method": "folder", "folder": folders[1].partition(":")[2]}))
        evidence.pop(index, None)
        unchecked.discard(index)

    suggestions = []
    for index, (sampled, found) in evidence.items():
        folders = album_folders(albums[index].get("folders") or [])
        folder = folders[1].casefold() if folders else None
        suggestions.append({
            "local_album_id": albums[index].get("id"), "favoured_mbid": favoured_artist(found),
            "artists": [{"artist_mbid": mbid, "found": found[mbid], "sampled": sampled,
                         "folder_album": folder_albums.get((mbid, folder))} for mbid in found],
        })
    return identities, suggestions, [albums[index].get("id") for index in sorted(unchecked)]


def _sampled_recordings(sample: list[str], artists: list[str],
                        mirror: _Mirror) -> dict[str, list[dict[str, object]]] | None:
    """Each sampled title's recordings among ``artists``, or None when one could not be asked."""
    results = {}
    for title in sample:
        try:
            found = mirror.call("search_recordings", title, artists,
                                accept=("complete", "not_found", "invalid_request"))
        except _ProviderFailure:
            return None
        if found is None:
            return None
        results[title] = found.get("recordings") or []
    return results


def _add_release_credits(add, index: int, release: dict[str, object]) -> None:
    for credit in release.get("credits") or []:
        entry = add({"mbid": credit["artist_mbid"], "canonical_name": credit["artist_name"], "score": 0},
                    "album_found")
        if entry is None:
            continue
        entry["credits"].setdefault(index, set()).add(credit["name"])
        entry["releases"].setdefault(index, release)
        # New credit evidence for an artist already scored: score it again, discs included.
        entry.pop("albums", None)
        entry.pop("discs_checked", None)


def _gather_album_evidence(candidate, albums, local_name, mirror, *, pages: int = _MAX_BROWSE_PAGES,
                           every_group: bool = False) -> None:
    """Score each local album against the candidate's release groups, then box-set
    discs, and, when that leaves it short of strong, against the closest release's tracks.
    With ``every_group`` the browse reads every page (up to ``pages``), not stopping once each
    album's own title is seen: a longer same-titled group ("X: The Motion Picture") may follow;
    and every same-titled group stays in line, the request budget the only bound."""
    candidate["alternative_groups"] = None if every_group else _MAX_ALTERNATIVE_GROUPS
    browse = mirror.call("browse_release_group_titles", candidate["mbid"],
                         wanted_titles=() if every_group else [album["title"] for album in albums], max_pages=pages)
    if browse is None:
        return
    names = tuple(name for name in (local_name, candidate.get("canonical_name")) if name)
    groups = [(group, group_title_keys(group, names)) for group in browse.get("groups") or []]
    candidate["release_group_count"] = len(groups)
    candidate["albums"] = []
    # The groups titled like each album, whichever later pass finds its release.
    candidate["titled"] = [ranked_title_matches(album["title"], groups, names) for album in albums]
    for index, (album, ranked) in enumerate(zip(albums, candidate["titled"])):
        best, best_title = ranked[0] if ranked else (None, None)
        # A release found by title counts only for its own group. When browsing
        # stopped before that group, the release's own titles still count.
        release = candidate["releases"].get(index) or {}
        release_title = title_agreement(album["title"], release.get("release_group_title") or release.get("title"),
                                        names) if release.get("release_group_id") else None
        if release_title and (not best or TITLE_RANK[release_title] < TITLE_RANK[best_title]):
            # The searched release agrees better than any group title (an English
            # pseudo-release of a soundtrack beside a single "from" it).
            best, best_title = {"id": release["release_group_id"],
                                "title": release.get("release_group_title") or release.get("title"),
                                "first_release_date": release.get("date")}, release_title
        if not best or release.get("release_group_id") != best.get("id"):
            release = {}
        remote = {"first_release_date": (best or {}).get("first_release_date") or release.get("date"),
                  "track_count": release.get("track_count")}
        signals = release_signals(album, remote) if best_title else set()
        candidate["albums"].append({"title": best_title, "group": best, "remote": remote, "signals": signals,
                                    "level": album_level(best_title, signals), "release_id": release.get("id"),
                                    "disc": None, "alternatives": [
                                        match for match in ranked if match[0].get("id") != (best or {}).get("id")
                                    ][:candidate["alternative_groups"]]})
    _compare_tracks(candidate, albums, mirror)


def _compare_tracks(candidate, albums, mirror) -> None:
    fetched = 0
    for index, evidence in enumerate(candidate["albums"]):
        if fetched >= _MAX_TRACKLISTS_PER_CANDIDATE:
            break
        # Tracks raise an album to strong, and a credit-name match needs them as well.
        credited_without_tracks = index in candidate["credits"] and not evidence["signals"] & {"track_list", "durations"}
        # A typo or partial title has no level until its tracks are compared.
        if not evidence["title"] or (evidence["level"] == "strong" and not credited_without_tracks):
            continue
        if _fetch_tracks(evidence, albums[index], mirror) is None:
            break
        fetched += 1


def _alternate(trial: dict[str, object], album: dict[str, object]) -> bool:
    """A release of another version of the album's songs ("X (instrumental)"), see ``alternate_version``."""
    return alternate_version(trial["group"].get("title"),
                             [track.get("title") for track in trial["remote"].get("tracks") or ()], album.get("title"),
                             local_titles=[track.get("title") for track in album.get("tracks") or ()])


def _titles_in_full(trial: dict[str, object], album: dict[str, object]) -> int:
    """How many of the album's files carry a release track's title in full, not only a looser form of it
    ("Lantern Road" of "Lantern Road Beyond")."""
    remote = [track.get("title") for track in trial["remote"].get("tracks") or ()]
    return sum(any(same_track_title(track.get("title"), title) for title in remote)
               for track in album.get("tracks") or ())


_FULL_TITLE_SHARE = 0.6


def _loose_fit(trial: dict[str, object], album: dict[str, object]) -> bool:
    """A release whose track list rests on looser title forms, fewer than 60% of the album's titles in full
    ("Lantern Road" of "Lantern Road Beyond"): another edition or group may carry them (matcher 12)."""
    return _titles_in_full(trial, album) < _FULL_TITLE_SHARE * len(album.get("tracks") or ())


def _preference(trial: dict[str, object], album: dict[str, object]) -> tuple:
    """``fit_rank`` with a regular release holding the album's songs (not an incomplete copy of it) before
    another version as certain (matcher 12): an album folder holding its songs and their instrumentals is the
    regular release, the instrumentals a bonus part; a folder of the instrumentals alone is their release.
    First, a release sure by its tracks or by every length in place under the album's title, before one that
    only shares titles."""
    rank, signals = fit_rank(trial), trial["signals"]
    sure = _CERTAIN_SIGNALS <= signals or bool(signals & _EDITION_IN_ORDER) \
        or (trial["title"] == "exact" and {"lengths_proven", "track_count"} <= signals)
    return (sure, *rank[:2], "incomplete" not in trial["signals"] and not _alternate(trial, album), *rank[2:])


def _preferred(trial: dict[str, object], other: dict[str, object], album: dict[str, object]) -> bool:
    """Whether ``trial`` leads ``other``: by ``_preference``; at equal rank, the release carrying more of the
    album's titles in full (every title against every title, so counted only then), then the group first
    released earliest."""
    ranks = [_preference(each, album) for each in (trial, other)]
    if ranks[0] == ranks[1]:
        ranks = [(_titles_in_full(each, album), -_date_order(each["group"].get("first_release_date")))
                 for each in (trial, other)]
    return ranks[0] > ranks[1]


def _open_to_other_releases(evidence: dict[str, object]) -> bool:
    """No evidence yet, or a same-titled release whose tracks differ."""
    return not evidence["level"] or (evidence["level"] != "strong" and "tracks_differ" in evidence["signals"])


def _improvable(evidence: dict[str, object]) -> bool:
    """Open to other releases, or held only by a partial title another release may beat
    ("Contain Us 10"" is a disc, not the whole "Contain Us")."""
    return _open_to_other_releases(evidence) or evidence["title"] == "partial"


def _better_than(entry: dict[str, object], evidence: dict[str, object]) -> bool:
    """Another release replaces an album's evidence only at the same level or above, with
    a better title or stronger signals: a title-only disc never replaces an agreeing album."""
    if not evidence["level"]:
        return True
    if album_rank(entry)[0] < album_rank(evidence)[0]:
        return False
    if entry["title"] != "exact" and album_rank(entry)[:3] < album_rank(evidence)[:3]:
        # Matching tracks are given up only for an exact title (a box set's disc named like the
        # album), never for a near one (disc 1 of a set whose disc 2 has this album's tracks).
        return False
    return TITLE_RANK[entry["title"]] < TITLE_RANK[evidence["title"]] or album_rank(entry) > album_rank(evidence)


def _as_group(release: dict[str, object]) -> dict[str, object]:
    """The group of a release found by its own title, dated by the group's first release (the release
    may be a reissue of another decade), else by the release's date."""
    return {"id": release.get("release_group_id"), "title": release.get("title"),
            "first_release_date": release.get("release_group_first_release_date") or release.get("date")}


def _artist_releases(candidate, mirror) -> list[dict[str, object]] | None:
    """The candidate's releases with their discs, fetched once for release titles,
    tracklist comparisons and box sets. None when the budget is spent."""
    if "release_browse" not in candidate:
        found = mirror.call("browse_release_discs", candidate["mbid"], max_pages=2)
        if found is None:
            return None
        candidate["release_browse"] = found.get("releases") or []
    return candidate["release_browse"]


def _release_evidence(album, release, title) -> dict[str, object]:
    group = _as_group(release)
    remote = {"first_release_date": group["first_release_date"],
              "track_count": sum(int(disc.get("track_count") or 0) for disc in release.get("discs") or []) or None}
    signals = release_signals(album, remote)
    return {"title": title, "group": group, "remote": remote, "signals": signals, "level": album_level(title, signals),
            "release_id": release.get("id"), "disc": None, "alternatives": []}


def _match_release_titles(candidate, albums, names, mirror) -> None:
    """Albums no release group's title agrees with, against every release's own title:
    localized, original-script and re-release titles of the group ("Ẁurdah Ïtah"
    released under Christian Vander's name inside Magma's group)."""
    releases = _artist_releases(candidate, mirror)
    if not releases:
        return
    keyed = [(release, title_keys(release.get("title"), names)) for release in releases
             if release.get("release_group_id")]
    for index, evidence in enumerate(candidate["albums"]):
        if not _improvable(evidence):
            continue
        ranked = ranked_title_matches(albums[index]["title"], keyed, names)
        if not ranked:
            continue
        # A release titled exactly like the album (an English pseudo-release of a
        # soundtrack) wins over a group that only contains its title; of the releases titled
        # best, the one whose count and year agree best (matcher 12: a debut filed in a group
        # named after its single, whose first listed release has no discs).
        best_title = TITLE_RANK[ranked[0][1]]
        entry = max((_release_evidence(albums[index], *match) for match in ranked
                     if TITLE_RANK[match[1]] == best_title), key=album_rank)
        if _better_than(entry, evidence):
            # The groups it replaces stay next in line: a release whose tracks differ falls
            # back to them, not to nothing.
            replaced = ([(evidence["group"], evidence["title"])] if evidence.get("group") else []) \
                + list(evidence.get("alternatives") or [])
            alternatives, seen = [], {entry["group"].get("id")}
            for group, agreement in replaced + [(_as_group(other), agreement)
                                                for other, agreement in
                                                ranked[1:][:candidate.get("alternative_groups", _MAX_ALTERNATIVE_GROUPS)]]:
                if group.get("id") not in seen:
                    seen.add(group.get("id"))
                    alternatives.append((group, agreement))
            candidate["albums"][index] = {**entry, "alternatives": alternatives}


# Lengths alone name an album only this close, in seconds: a song sung again in another language is mostly further off.
_TRANSLATED_SECONDS = 2


def _translated(album: dict[str, object], trial: dict[str, object]) -> bool:
    """Whether an artist's release of the album's year, give or take one, is it titled in another language: eight
    tracks or more, as many as the files, every length in place."""
    local, remote = album.get("tracks") or [], trial["remote"].get("tracks") or []
    apart = [_seconds_apart(track, listed) for track, listed in zip(local, remote)]
    return len(remote) == len(local) >= _LENGTHS_IN_PLACE and "year" in trial["signals"] \
        and all(seconds is not None and seconds <= _TRANSLATED_SECONDS for seconds in apart) \
        and not _alternate(trial, album)


# From this many songs, every title at its place names a release titled otherwise.
_SONGS_NAME_A_RELEASE = 4


def _songs_in_place(album: dict[str, object], trial: dict[str, object]) -> int:
    """How many lengths fit (within a title pair's tolerance) of an artist's release that lists every one of the
    album's songs at its own place, no more and no fewer; 0 when fewer than half do, or a title is another, is
    repeated or names no song ("Track 1")."""
    local, remote = album.get("tracks") or [], trial["remote"].get("tracks") or []
    titles = {fold(track.get("title")) for track in local if not is_placeholder("title", track.get("title"))}
    if len(local) != len(remote) or len(titles) != len(local) or len(local) < _SONGS_NAME_A_RELEASE \
            or _alternate(trial, album) \
            or not all(same_track_title(track.get("title"), listed.get("title")) for track, listed in zip(local, remote)):
        return 0
    apart = [(_seconds_apart(track, listed), float(listed.get("length") or 0) / 1000) for track, listed in zip(local, remote)]
    near = sum(seconds is not None and seconds <= max(3, 0.03 * length) for seconds, length in apart)
    return near if 2 * near >= len(local) else 0


def _match_tracks_alone(candidate, albums, mirror) -> None:
    """For the artist named like the tag, albums still without evidence against its
    releases of the same length, by their tracks alone (Тампль's "finrod-song"). A release titled otherwise that
    lists every song at its place, but not every length, is only the closest one: it waits for approval."""
    releases = _artist_releases(candidate, mirror)
    if not releases:
        return
    compared = 0
    for index, evidence in enumerate(candidate["albums"]):
        album = albums[index]
        count = len(album.get("tracks") or [])
        # Also an album whose same-titled release has other tracks (Amestigon's split
        # release, not its "Mysterious Realms").
        if not _open_to_other_releases(evidence) or not count:
            continue
        # Nearest the album's year first: an untitled bootleg is a release of its own year.
        year = year_of(album.get("year"))
        same_length = sorted((release for release in releases if release.get("release_group_id")
                              and _audio_track_count_may_be(release, count)),
                             key=lambda release: abs((year_of(release.get("date")) or 0) - year) if year else 0)
        seen: set[str] = set()
        closest, fitting = None, 0
        for release in same_length:
            if release["release_group_id"] in seen or len(seen) >= _MAX_TRACK_ONLY_PER_ALBUM:
                continue
            if compared >= _MAX_TRACK_ONLY_PER_CANDIDATE or mirror.remaining <= _RETRY_RESERVE:
                return
            seen.add(release["release_group_id"])
            trial = _release_evidence(album, release, "tracks")
            fetched = _fetch_tracks(trial, album, mirror)
            if fetched is None:
                return
            compared += 1
            if not trial["level"] and _translated(album, trial):
                # Its group alone (``_decision``): which language the files' titles belong to is not known.
                trial.update(level="strong", signals=trial["signals"] | {"translated_titles"})
            if trial["level"] and _better_than(trial, evidence):
                candidate["albums"][index] = trial
                break
            if not trial["level"] and "tracks_differ" not in trial["signals"] and (near := _songs_in_place(album, trial)) > fitting:
                closest, fitting = trial, near
        evidence = candidate["albums"][index]
        if closest and _open_to_other_releases(evidence):
            closest.update(level="strong", signals=closest["signals"] | {"closest_edition"})
            candidate["albums"][index] = closest
            continue
        if not _open_to_other_releases(evidence):
            continue
        # One disc of a larger release (a bonus disc, a second CD) with as many tracks, compared
        # with that disc's own tracks; a release titled like the album first.
        discs = sorted(((release, disc) for release in releases if release.get("release_group_id")
                        and len(release.get("discs") or []) > 1 for disc in release["discs"]
                        if int(disc.get("track_count") or 0) == count and disc.get("position")),
                       key=lambda item: title_agreement(album["title"], item[0].get("title")) is None)
        for release, disc in discs[:_MAX_DISCS_BY_TRACKS_PER_ALBUM]:
            if compared >= _MAX_TRACK_ONLY_PER_CANDIDATE or mirror.remaining <= _RETRY_RESERVE:
                return
            trial = {**_release_evidence(album, release, title_agreement(album["title"], release.get("title"))
                                         or "tracks"),
                     "disc": int(disc["position"])}
            trial["remote"]["track_count"] = count
            fetched = _fetch_disc_tracks(trial, album, mirror)
            if fetched is None:
                return
            compared += 1
            if trial["level"] and _better_than(trial, evidence):
                candidate["albums"][index] = trial
                break


# Searching a few track titles (an untitled bootleg of a discography longer than the browsed
# pages): albums a job, titles an album and releases fetched an album, so at most five requests.
_MAX_TITLE_SEARCH_ALBUMS = 2
_TITLES_SEARCHED = 3
_RELEASES_FETCHED_BY_TITLES = 2
_CLOSING_CREDIT = re.compile(r"\s*[\(\[]([^\)\]]*)[\)\]]\s*$")


# A file's own track number leading its title: "07. ", "07 - ", "7) ".
_OWN_TRACK_NUMBER = re.compile(r"^\s*(\d{1,3})\s*(?:[.)]|\s-)\s+")


def _searched_titles(album, names) -> list[str]:
    """The track titles to search, longest first, without their bracketed additions or their own
    leading track number; a title whose closing bracket credits another name ("Badge (Cream)") last."""
    own = {fold(name) for name in names if name}
    titles: dict[str, tuple[bool, int, str]] = {}
    for track in album.get("tracks") or []:
        raw = str(track.get("title") or "")
        number = _OWN_TRACK_NUMBER.match(raw)
        if number and str(track.get("track_number") or "").isdigit() \
                and int(number.group(1)) == int(track["track_number"]):
            raw = raw[number.end():]
        credit = _CLOSING_CREDIT.search(raw)
        title = search_title(raw)
        if title:
            titles.setdefault(fold(title), (bool(credit) and fold(credit.group(1)) not in own, -len(title), title))
    return [title for *_rank, title in sorted(titles.values())[:_TITLES_SEARCHED]]


def _match_by_track_titles(candidate, albums, mirror, names) -> None:
    """Single-disc albums no release title decides (none matches, or the same or a partly
    titled release has other tracks), by searching a few of their track titles among the
    artist's recordings on a medium of their length: a release two titles find is compared
    track by track, and decides only when every track fits. Where the artist's own recordings
    find none, an artist whose name holds the local one whole ("Acoustic Ada North" for "Ada
    North": the local credit is a mistake, corrected through the edits queue), then one whose name
    the local one holds whole ("Ada North" for "Ada North Quartet"), may, on its titles, count and
    lengths all agreeing; the decision is flagged ``artist_differs``."""
    searched = 0
    for index, evidence in enumerate(candidate["albums"]):
        album = albums[index]
        tracks = album.get("tracks") or []
        if evidence["level"] or not tracks \
                or len({int(track.get("disc_number") or 1) for track in tracks}) > 1:
            continue
        if searched >= _MAX_TITLE_SEARCH_ALBUMS or mirror.remaining <= _RETRY_RESERVE:
            return
        searched += 1
        for credit in (None, *((names[0], holds) for holds in (_holds_name, _held_in_name) if names)):
            decided = _release_by_track_titles(album, evidence, candidate["mbid"], credit, names, mirror)
            if decided is None:
                return
            if decided:
                candidate["albums"][index] = decided
                break


# What a release of an artist only containing the local name needs: every kind of track evidence.
_CONTAINED_NAME_SIGNALS = frozenset({"track_list", "track_count", "durations"})


def _release_by_track_titles(album, evidence, artist_mbid, credit, names, mirror):
    """The release a few of the album's track titles find (False when none fits, None when the
    mirror stops): among the artist's recordings, or, with ``credit`` (the local name and
    ``_holds_name`` or ``_held_in_name``), those of an artist whose name holds it or it holds."""
    tracks = album.get("tracks") or []
    credit_name, related = credit or (None, None)
    within = held_names(credit_name) if credit and related is _held_in_name else ()
    if credit and related is _held_in_name and not within:
        return False
    by_name = {"credit_name": credit_name, **({"credit_within": within} if within else {})} if credit else {}
    hits: Counter[str] = Counter()
    for title in _searched_titles(album, names):
        found = mirror.call("search_recordings", title, [] if credit else [artist_mbid],
                            track_count=len(tracks), **by_name)
        if found is None:
            return None
        # Once per title, in MusicBrainz's order: releases found alike keep that order (never a set's).
        hits.update(dict.fromkeys(
            mbid for recording in found.get("recordings") or []
            if not credit or any(related(name, credit_name) for name in recording.get("artist_names") or [])
            for mbid in recording.get("release_mbids") or []).keys())
    for release_id, count in hits.most_common(_RELEASES_FETCHED_BY_TITLES):
        if count < 2:
            break
        found = mirror.call("lookup_release_tracklist", release_id)
        if found is None:
            return None
        release = found.get("release") or {}
        media = release.get("media") or []
        trial = _release_evidence(album, {**release, "discs": media}, "tracks")
        remote = {**trial["remote"], "tracks": [track for medium in media for track in medium.get("tracks") or []]}
        signals = release_signals(album, remote)
        if credit_name and not _CONTAINED_NAME_SIGNALS <= signals:
            continue
        trial.update(remote=remote, signals=signals | ({"artist_differs"} if credit_name else set()),
                     level=album_level("tracks", signals))
        if trial["level"] and _better_than(trial, evidence):
            return trial
    return False


def _holds_name(name: object, local: object) -> bool:
    """A longer name holding the local one whole, at word boundaries: "Acoustic Ada North" holds
    "Ada North"; "Ada Northwind" does not."""
    words, inner = fold(name).split(), fold(local).split()
    return bool(inner) and len(words) > len(inner) and any(
        words[start:start + len(inner)] == inner for start in range(len(words) - len(inner) + 1))


def held_names(local: object) -> tuple[str, ...]:
    """The names a local name can hold whole, searched as phrases (a search by its loose words is too
    broad for MusicBrainz to answer): a collaboration's participants, else each run of two words or
    more shorter than the name ("Ada North" and "North Quartet" in "Ada North Quartet")."""
    participants = collaboration_participants(local)
    if participants:
        return tuple(participants)
    words = re.findall(r"\w+(?:['’.-]\w+)*", str(local or ""))
    return tuple(" ".join(words[start:start + size]) for size in range(2, len(words))
                 for start in range(len(words) - size + 1))


def _held_in_name(name: object, local: object) -> bool:
    """A shorter name the local one holds whole: "Ada North" in "Ada North Quartet"."""
    return _holds_name(local, name)


# A mixed-mode or enhanced CD may list a data track that a local rip never has.
_DATA_TRACK_FORMAT = re.compile(r"mixed mode|enhanced", re.IGNORECASE)


def _audio_track_count_may_be(release: dict[str, object], count: int) -> bool:
    discs = release.get("discs") or []
    total = sum(int(disc.get("track_count") or 0) for disc in discs)
    data_tracks = sum(bool(_DATA_TRACK_FORMAT.search(str(disc.get("format") or ""))) for disc in discs)
    return total - data_tracks <= count <= total


def _fetch_disc_tracks(evidence: dict[str, object], album: dict[str, object], mirror) -> bool | None:
    """A disc matched by its title, count and year alone ("Rümplugged", disc 2 of "Sunset on
    the Golden Age") is compared with that disc's own tracks, as a whole album is."""
    if not evidence.get("release_id") or not album.get("tracks") or evidence["remote"].get("tracks"):
        return False
    found = mirror.call("lookup_release_tracklist", evidence["release_id"])
    if found is None:
        return None
    medium = next((part for part in (found.get("release") or {}).get("media") or []
                   if int(part.get("position") or 0) == int(evidence["disc"])), None)
    if not (medium or {}).get("tracks"):
        return False
    remote = {**evidence["remote"], "tracks": medium["tracks"]}
    signals = release_signals(album, remote)
    evidence.update(remote=remote, signals=signals, level=album_level(evidence["title"], signals))
    return True


# Medians this many seconds apart fit alike: rounding and another rip move them by tenths.
_MEDIAN_ALIKE = 1.0


def _length_fit(pairing: list[dict[str, object]]) -> tuple[int, float]:
    """How closely an edition's lengths fit the files: how many are within 3 s of their paired track, and the
    median gap over the lengths both know. A track listing no length counts neither way; an edition listing
    none fits worst."""
    gaps = [abs(item["length_delta_s"]) for item in pairing if item.get("length_delta_s") is not None]
    return sum(gap <= 3 for gap in gaps), statistics.median(gaps) if gaps else math.inf


def _certain_editions(album: dict[str, object], trial: dict[str, object], mirror, *, discs: bool = False) -> list[tuple]:
    """(files paired, files within 3 s, median gap, trial) of each edition of the trial's group certain on its
    tracks; with ``discs``, of each single disc of its larger editions too."""
    listing = mirror.call("release_group_editions", trial["group"]["id"])
    editions = (listing or {}).get("releases") or []
    if discs:
        editions = editions + [{**edition, "media": [medium]} for edition in editions
                               if len(edition.get("media") or []) > 1 for medium in edition["media"]]
    fits = []
    for edition in editions:
        remote = {**trial["remote"], "tracks": [track for medium in edition.get("media") or []
                                                for track in medium.get("tracks") or []]}
        signals = release_signals(album, remote)
        found = {**trial, "remote": remote, "signals": signals, "level": album_level(trial["title"], signals),
                 "release_id": edition["id"]}
        if _CERTAIN_SIGNALS <= signals and "tracks_differ" not in signals and not _alternate(found, album):
            pairing = pair_tracks(album.get("tracks") or [], edition)["pairing"]
            fits.append((len(pairing), *_length_fit(pairing), {**found, "edition_date": edition.get("date")}))
    return fits


# Same-titled release groups whose lengths are compared with the chosen one's.
_MAX_RIVAL_GROUPS = 3


_NAMED_YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d(?!\d)")


def named_years(album: Mapping[str, object]) -> set[int]:
    """The years an album says it is from: its year tag's and those in its files' own folder names, but for the
    years its title holds ("1984" in the folder "1984" is no year; "1998 - 1984" is from 1998)."""
    titled = Counter(_NAMED_YEAR.findall(str(album.get("title") or "")))
    folders = {str(track.get("folder") or "").rpartition("/")[2] for track in album.get("tracks") or ()}
    return {int(year) for folder in folders for year in Counter(_NAMED_YEAR.findall(folder)) - titled} | (
        {year_of(album.get("year"))} - {None})


def other_recordings(album: Mapping[str, object], other: Mapping[str, object]) -> bool:
    """Whether two local albums are clearly different recordings: no year in common, and the songs they hold at the
    same places under the same titles (three or more) mostly more than 3 s apart."""
    years = named_years(album), named_years(other)
    if not all(years) or years[0] & years[1]:
        return False
    at = {(int(track.get("disc_number") or 1), int(track.get("track_number") or 0)): track for track in other.get("tracks") or ()}
    gaps = [abs(float(track["duration_seconds"]) - float(song["duration_seconds"])) for track in album.get("tracks") or ()
            if (song := at.get((int(track.get("disc_number") or 1), int(track.get("track_number") or 0))))
            and track.get("duration_seconds") and song.get("duration_seconds")
            and same_track_title(track.get("title"), song.get("title"))]
    return len(gaps) >= 3 and statistics.median(gaps) > 3


def _better_fitting_group(album: dict[str, object], best: dict[str, object], others: list[tuple], mirror, *,
                          contested: bool = False) -> dict[str, object] | None:
    """Another of the artist's release groups titled as near the album whose lengths fit the files better: more
    of them within 3 s, or as many and a median more than ``_MEDIAN_ALIKE`` closer. Between equal fits the
    album's year decides (``named_years``): a group first released in it wins over one that neither began nor has a
    certain edition then; that edition must fit the files as well as the group does, or list no lengths.
    A release lacking a file ``best`` holds never wins. Each group speaks by its best edition, the chosen one's by a
    disc of a larger edition too. Nothing is asked when every length of ``best`` fits already, unless a rival is of
    the album's year or another recording of the album holds the same group (``contested``)."""
    tracks = album.get("tracks") or []
    release = {"media": [{"position": 1, "tracks": [{**track, "position": n} for n, track in enumerate(
        best["remote"].get("tracks") or [], start=1)]}]}
    pairing = pair_tracks(tracks, release)["pairing"]
    held, (near, median) = len(pairing), _length_fit(pairing)
    rivals = list({group["id"]: (group, title) for group, title in others
                   if title == best["title"] and group.get("id") and group["id"] != best["group"].get("id")}.values())
    years = named_years(album)

    def of_its_year(date: object) -> bool:
        return year_of(date) in years

    by_year = [group["id"] for group, _title in rivals if of_its_year(group.get("first_release_date"))] \
        if not of_its_year(best["group"].get("first_release_date")) else []
    if near == len(tracks) and not by_year and not contested or not rivals or mirror.remaining <= _RETRY_RESERVE:
        return None
    reissues = []  # The fits of the chosen group's editions of the album's year.
    for _held, own_near, own_median, trial in _certain_editions(album, best, mirror, discs=True):
        if of_its_year(trial["edition_date"]):
            reissues.append((own_near, own_median))
        if (own_near, -own_median) > (near, -median):
            near, median = own_near, own_median
    chosen, alike = None, None
    for group, title in sorted(rivals, key=lambda rival: rival[0]["id"] not in by_year)[:_MAX_RIVAL_GROUPS]:
        trial = {**best, "title": title, "group": group, "remote": {"first_release_date": group.get("first_release_date")}}
        for its_held, its_near, its_median, found in _certain_editions(album, trial, mirror):
            if its_held >= held and (its_near > near or (its_near == near and its_median < median - _MEDIAN_ALIKE)):
                near, median, chosen = its_near, its_median, found
            elif alike is None and group["id"] in by_year and its_held >= held and its_near == near \
                    and its_median <= median + _MEDIAN_ALIKE \
                    and not any(gap == math.inf or fitting >= its_near and gap <= its_median + _MEDIAN_ALIKE
                                for fitting, gap in reissues):
                alike = found
    return chosen or alike


def _fetch_tracks(evidence: dict[str, object], album: dict[str, object], mirror) -> bool | None:
    """Compare one album with the tracks of its release group's closest release, or of its
    own disc of a larger release. None when the budget is spent; False when there is
    nothing to compare."""
    if evidence.get("disc"):
        return _fetch_disc_tracks(evidence, album, mirror)
    if not evidence.get("group") or not evidence["group"].get("id") \
            or not album.get("tracks") or evidence["remote"].get("tracks"):
        return False
    current, best, tried = evidence, None, []
    # Every group whose closest release is compared below: each one's editions are searched after,
    # whichever of them agreed best.
    compared = [evidence]
    non_latin = has_non_latin_letters(album.get("title"), *(track.get("title") for track in album["tracks"]))
    while True:
        tracks = mirror.call("release_group_tracks", current["group"]["id"], track_count=len(album["tracks"]),
                             exclude=tuple(tried), non_latin=non_latin)
        if tracks is None:
            break
        if tracks.get("tracks"):
            remote = {**current["remote"], "tracks": tracks["tracks"]}
            note_candidate(mirror, album, current["group"], current["title"], tracks=tracks["tracks"])
            signals = release_signals(album, remote)
            trial = {**current, "remote": remote, "signals": signals, "level": album_level(current["title"], signals),
                     "release_id": tracks.get("release_id") or current.get("release_id")}
            # Every attempt is kept only if it agrees better: a later release whose tracks
            # differ never replaces an earlier one's evidence.
            if best is None or _preferred(trial, best, album):
                best = trial
            if signals & {"track_list", "durations"} and not _alternate(trial, album) and not _loose_fit(trial, album):
                break
        if mirror.remaining <= _RETRY_RESERVE:
            # Retries never spend the budget other candidates and the final lookups need.
            break
        fitting_alternate = best is not None and best["signals"] & {"track_list", "durations"} \
            and _alternate(best, album)
        if tracks.get("release_id") and not fitting_alternate and len(tried) < _MAX_OTHER_RELEASES \
                and tracks.get("other_releases"):
            # The closest release may be another arrangement (Dessiderium's 9-track
            # edition, a remaster with swapped parts): the next ones are compared.
            tried.append(tracks["release_id"])
            continue
        alternatives = evidence.get("alternatives") or []
        if not alternatives:
            break
        # Its tracks differ: the next group whose title agrees may be the album (a
        # compilation's group came first).
        group, title = alternatives.pop(0)
        current, tried = {**evidence, "title": title, "group": group, "release_id": None,
                          "remote": {"first_release_date": group.get("first_release_date")}}, []
        compared.append(current)
    if best is not None and not (best["level"] and _CERTAIN_SIGNALS <= best["signals"]):
        # Also an album found by its tracks alone whose closest release has its titles but other lengths.
        # Every edition of the group, then of each other same-titled group ("X" and "X: Original
        # Motion Picture Soundtrack"), until one is certain in the album's year: a later cast or a
        # revival holding the same songs gives way to the album's own (the best certain one).
        groups = [best] + [trial for trial in compared if trial["group"].get("id") != best["group"].get("id")] \
            + [{**best, "title": title, "group": group, "release_id": None,
                "remote": {"first_release_date": group.get("first_release_date")}}
               for group, title in evidence.get("alternatives") or []]
        chosen = None
        for trial in groups:
            if mirror.remaining <= _RETRY_RESERVE:
                if chosen and "year" not in chosen["signals"] and year_of(album.get("year")):
                    # Spent before the album's year was reached: a group of another year is
                    # no choice while the album's own may follow.
                    chosen = None
                break
            found = _every_edition(album, trial, mirror)
            if found and _JOINED_TITLES.search(str(trial["group"].get("title") or "")) \
                    and found["signals"] & {"incomplete", "superset"}:
                # Several albums in one ("X / Y"): the files being one of them among its other
                # songs shows nothing about which release is the album's own.
                found = None
            if found and (chosen is None or _preferred(found, chosen, album)):
                chosen = found
            if chosen and ("year" in chosen["signals"] or not year_of(album.get("year"))):
                break
        best = chosen or best
    if best is None:
        return None if tracks is None else True
    evidence.update({key: best[key] for key in ("title", "group", "remote", "signals", "level", "release_id")})
    if best.get("disc"):
        evidence["disc"] = best["disc"]
    return True


def _every_edition(album: dict[str, object], best: dict[str, object], mirror) -> dict[str, object] | None:
    """The closest release left the album uncertain (other titles, another edition's count): every
    edition of the group, from its one browse, and each disc of a multi-disc edition against one
    local disc. The most certain fit, or None when none is certain."""
    listing = mirror.call("release_group_editions", best["group"]["id"])
    found, found_rank = None, None
    for edition in (listing or {}).get("releases") or []:
        media = [medium for medium in edition.get("media") or [] if medium.get("tracks")]
        trials = [(None, [track for medium in media for track in medium["tracks"]])]
        if len(media) > 1:
            trials += [(int(medium.get("position") or index), medium["tracks"])
                       for index, medium in enumerate(media, start=1)]
        for disc, tracks in trials:
            remote = {**best["remote"], "tracks": tracks}
            signals = release_signals(album, remote)
            if not (_CERTAIN_SIGNALS <= signals or signals & _EDITION_IN_ORDER) or "tracks_differ" in signals:
                continue
            trial = {**best, "remote": remote, "signals": signals, "level": album_level(best["title"], signals),
                     "release_id": edition["id"], "disc": disc}
            rank = _edition_rank(trial, album, edition.get("date"), kept=edition["id"] == best.get("release_id"))
            if found is None or rank > found_rank:
                found, found_rank = trial, rank
    return found


# A group titled as several albums in one: "X / Y".
_JOINED_TITLES = re.compile(r"\s/\s")
# An edition of another count whose tracks pair with the files in order (a partial copy, or bonus
# files): certain too, the closest count among them first.
_EDITION_IN_ORDER = frozenset({"incomplete", "bonus_extras"})


def _date_order(date: object) -> int:
    """A release date's order, earliest lowest: "1998" after "1998-07-09"; an unknown part ("1998-??-09") as if
    missing; an undated release last."""
    parts = (str(date or "").split("-") + ["", ""])[:3]
    return int("".join(part.zfill(width) if part.isdigit() else "9" * width for part, width in zip(parts, (4, 2, 2))))


class _Earliness:
    """A release date in a rank, earlier higher: a year-only date ("2007") is as early as any date of its year, so
    the next rule decides; dates of other years, or two dated within a year, by ``_date_order``."""

    __slots__ = ("year", "order", "dated")

    def __init__(self, date: object) -> None:
        self.year, self.order = year_of(date), _date_order(date)
        self.dated = len(str(date or "")) > 4

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Earliness) and self.year == other.year and (
            not (self.dated and other.dated) or self.order == other.order)

    def __lt__(self, other: _Earliness) -> bool:
        return self != other and self.order > other.order

    def __gt__(self, other: _Earliness) -> bool:
        return self != other and self.order < other.order

    __hash__ = None


def _edition_rank(trial: dict[str, object], album: dict[str, object], date: object, *, kept: bool = False) -> tuple:
    """``fit_rank``, then among editions of another count the one pairing the most files (matcher 12: one whose
    second disc is the album's own second disc before one leaving that disc as extras), then the one closest to
    the files' count, then the earliest (``_Earliness``): with nothing else to tell equally fitting editions
    apart, the earliest is the album's; the closest release (``kept``) keeps a tie, else the dated one."""
    if _CERTAIN_SIGNALS <= trial["signals"]:
        return (*fit_rank(trial), 0, 0, _Earliness(None), False, 0)
    paired = len(pair_tracks(album.get("tracks") or [],
                             {"media": [{"position": 1, "tracks": trial["remote"]["tracks"]}]})["pairing"])
    return (*fit_rank(trial), paired, -abs(len(trial["remote"]["tracks"]) - len(album.get("tracks") or [])),
            _Earliness(date), kept, -_date_order(date))


def _match_box_set_discs(candidate, albums, local_name, mirror) -> None:
    """Albums without a same-titled release group, against the discs of the
    candidate's multi-disc releases: by the disc's title ("Stuff That Was Almost
    Stuff" in "Contain Us"), by the release title and the disc's format ("Contain
    Us 10""), or, for a disc tagged only "Bonus EP", by a release titled like
    another local album ("Silent Running", disc 2)."""
    releases = _artist_releases(candidate, mirror)
    if releases is None:
        return
    names = tuple(name for name in (local_name, candidate.get("canonical_name")) if name)
    for index, evidence in enumerate(candidate["albums"]):
        if not _improvable(evidence):
            continue
        album = albums[index]
        local_count = len(album.get("tracks") or [])
        # "Contain Us 10"" is the release title plus the disc's format.
        without_format = _FORMAT_SUFFIX.sub("", album["title"]).strip()
        format_words = fold(album["title"][len(without_format):])
        generic = bool(_GENERIC_DISC_TITLE.match(album["title"]))
        other_titles = [other["title"] for position, other in enumerate(albums) if position != index]
        best, best_rank = None, None
        for release in releases:
            discs = release.get("discs") or []
            for disc in discs:
                title = title_agreement(album["title"], disc.get("title"), names) if len(discs) > 1 else None
                same_count = bool(local_count) and abs(int(disc.get("track_count") or 0) - local_count) <= 1
                if not title and without_format != album["title"] and same_count:
                    title = title_agreement(without_format, release.get("title"), names)
                if not title and generic and same_count and len(discs) > 1 and any(
                        title_agreement(other, release.get("title"), names) for other in other_titles):
                    title = "exact"
                if not title:
                    continue
                remote = {"first_release_date": release.get("date"), "track_count": disc.get("track_count")}
                signals = release_signals(album, remote)
                entry = {"title": title, "group": {"id": release.get("release_group_id"), "title": release.get("title"),
                                                   "first_release_date": release.get("date")},
                         "remote": remote, "signals": signals, "level": album_level(title, signals),
                         "release_id": release.get("id"), "disc": disc.get("position") or None}
                rank = (album_rank(entry), bool(format_words) and format_words in fold(disc.get("format")),
                        generic and int(disc.get("position") or 0) > 1)
                if best is None or rank > best_rank:
                    best, best_rank = entry, rank
        if best and _better_than(best, evidence):
            candidate["albums"][index] = best


def _compare_capped_albums(candidates, albums, mirror, *, keep: int) -> bool:
    """Compare the leading candidates' remaining agreeing albums (strong ones included,
    since only tracks make an album certain) with their tracks,
    keeping ``keep`` requests (the album searches, the final artist lookup). True
    when any album was compared."""
    compared = False
    for candidate in candidates:
        for index, evidence in enumerate(candidate["albums"]):
            if evidence["level"] not in {"strong", "agree"} or evidence["remote"].get("tracks"):
                continue
            if mirror.remaining <= keep:
                return compared
            fetched = _fetch_tracks(evidence, albums[index], mirror)
            if fetched is None:
                return compared
            compared = compared or fetched
    return compared


def _settle_shared_albums(candidates, albums, mirror) -> None:
    """Where several candidates agree on one album, compare each with its tracks
    (beyond the per-candidate cap) so the album goes to the one it really is."""
    for index in sorted(contested_albums(candidates)):
        for candidate in candidates:
            evidence = candidate["albums"][index]
            if evidence["level"] in {"strong", "agree"} and _fetch_tracks(evidence, albums[index], mirror) is None:
                return


def _album_evidence(candidate: dict[str, object], albums: list[dict[str, object]], *,
                    credited: bool) -> list[dict[str, object]]:
    """Every agreeing album of a match under another credited name; otherwise only
    albums that matched one disc of a release (a bonus EP tagged as its own album)."""
    return [{"local_album_id": albums[index].get("id"), "local_title": albums[index].get("title"),
             "release_group_mbid": (evidence.get("group") or {}).get("id"),
             "release_mbid": evidence.get("release_id"), "disc_position": evidence.get("disc"),
             "signals": sorted(evidence.get("signals") or ())}
            for index, evidence in enumerate(candidate.get("albums") or [])
            if evidence.get("assigned", True) and evidence.get("level") in {"strong", "agree"}
            and (credited or evidence.get("disc"))]


def _provider_outcome(result: dict[str, object]) -> dict[str, object]:
    transport = (
        result.get("transport")
        if isinstance(result.get("transport"), dict)
        else {}
    )
    return {
        "classification": result.get("classification", "invalid_response"),
        "retry_after_seconds": transport.get("retry_after_seconds"),
        "safe_error": "MusicBrainz mirror is catching up."
        if result.get("classification") == "catch_up_pending"
        else "MusicBrainz provider is temporarily unavailable" + (
            f" ({transport['status']})." if transport.get("status") else "."),
    }


def _candidate_for_storage(candidate: dict[str, Any]) -> dict[str, object]:
    try:
        score = float(candidate.get("score") or 0)
    except (TypeError, ValueError):
        score = 0
    if score > 1:
        score /= 100
    albums = candidate.get("albums") or []
    agreeing = sum(album.get("level") in {"strong", "agree"} for album in albums)
    summary = f"{agreeing} of {len(albums)} album{'' if len(albums) == 1 else 's'} agree" if albums else "Name only"
    if candidate.get("release_group_count") == 0:
        summary = "No releases on MusicBrainz"
    # Releases credited under another name: Problematic Files says "credited as …".
    credited = sorted({name for names in (candidate.get("credits") or {}).values() for name in names}
                      - {candidate.get("canonical_name")})
    if credited:
        summary += " · credited as " + ", ".join(credited)
    return {
        "artist_mbid": candidate.get("mbid"),
        "canonical_name": candidate.get("canonical_name"),
        "disambiguation": candidate.get("disambiguation"),
        "artist_kind": candidate.get("artist_type"),
        "country_code": candidate.get("country_code"),
        "sort_name": candidate.get("sort_name"),
        "area_mbid": candidate.get("area_mbid"),
        "area_name": candidate.get("area_name"),
        # A search or a lookup gives a sort name; a release credit does not.
        "details_missing": not candidate.get("sort_name"),
        "candidate_score": max(0, min(score, 1)),
        "evidence_summary": summary,
    }
