"""What the album information surfaces say of an album's Discogs edition (Delivery 4). Read by the album's own
keys; every fact here is Discogs-derived and stands beside the MusicBrainz match, never in its place."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from music_app.services.discogs_album_editions_postgres import JOB_KIND
from music_app.services.discogs_album_matches_postgres import discogs_release_id_sql
from music_app.services.discogs_suggestions import edition_songs, supported
from music_app.services.musicbrainz_evidence import fold

# A release credits hundreds of people at most; the dialog names this many roles, and says how many it left out.
_ROLES_SHOWN = 20
_NAMES_PER_ROLE = 12


def album_edition_sql(album: str) -> str:
    """The album's edition answer with its release, as one json column of a statement that reads ``album`` (a
    local_albums alias); null when it was never compared. Primary-key reads only."""
    return f"""(
      select jsonb_build_object(
               'state', edition.state, 'fit', edition.fit, 'score', edition.score, 'reasons', edition.reasons,
               'disc_position', edition.disc_position, 'others', edition.others, 'bonus', edition.bonus,
               'id', release.id, 'title', release.title, 'year', release.release_year, 'country', release.country,
               'formats', release.formats, 'labels', release.labels, 'credits', release.extraartists,
               'released', release.released, 'barcodes', release.barcodes)
      from library.local_album_discogs_editions edition
      left join integration.discogs_releases release on release.id = edition.discogs_release_id
      where edition.library_id = {album}.library_id and edition.album_key = {album}.album_key)"""


def shown_release_id_sql(album: str) -> str:
    """The id of the Discogs release Album Details links and takes its facts from: the certain release the Edits Queue
    compares, else the edition that matched."""
    return f"""coalesce({discogs_release_id_sql(album)}, (
          select edition.discogs_release_id from library.local_album_discogs_editions edition
          where edition.library_id = {album}.library_id and edition.album_key = {album}.album_key
            and edition.state = 'matched'))"""


def shown_release_sql(album: str) -> str:
    """That release (``shown_release_id_sql``): {"id", "bonus"}, or null. ``bonus``: the files of the album
    that are bonus tracks from another edition than the one shown, [{"path", "discogs_release_id"}]."""
    return f"""(
      select jsonb_build_object('id', release.id, 'bonus', (
               select jsonb_agg(jsonb_build_object('path', files.private_path,
                                                   'discogs_release_id', held.value -> 'id'))
               from jsonb_array_elements(edition.bonus) held(value)
               cross join lateral jsonb_array_elements(held.value -> 'tracks') track(value)
               join library.local_tracks own
                 on own.id = (track.value ->> 'id')::bigint and own.album_id = {album}.id
               join library.local_track_files files
                 on files.track_id = own.id and files.scan_cache_stale is false
               where edition.discogs_release_id = release.id))
      from (select 1) one
      left join library.local_album_discogs_editions edition
        on edition.library_id = {album}.library_id and edition.album_key = {album}.album_key
       and edition.state = 'matched'
      join integration.discogs_releases release
        on release.id = coalesce({discogs_release_id_sql(album)}, edition.discogs_release_id))"""


def with_bonus_tracks(placed: list[dict[str, object]], bonus: object, *, section: str,
                      released: bool) -> list[dict[str, object]]:
    """Album Details' placements of leftover files (``_leftover_placement``) with the files that are bonus tracks
    from another Discogs edition under ``section``, each linking that edition. MusicBrainz comes first: a file it
    places on a release or disc keeps that place, and on an album matched to a MusicBrainz release (``released``)
    only the files that release leaves over with no place are Discogs' to name."""
    held = {str(item["path"]): item["discogs_release_id"] for item in bonus or [] if item.get("path")}
    extras = {str(item.get("path")) for item in placed if item.get("local_extra")}
    if released:
        held = {path: release_id for path, release_id in held.items() if path in extras}
    kept = [item for item in placed if not (item.get("local_extra") and str(item.get("path")) in held)]
    taken = {str(item["path"]) for item in kept if item.get("path")}
    return kept + [{"path": path, "section": section, "release_set": True, "edition_discogs_release_id": release_id}
                   for path, release_id in held.items() if path not in taken]


def edition_waits_sql(album: str) -> str:
    """Whether the album's comparison is queued: its artist's job, or its own without an artist."""
    return f"""exists (
      select 1 from ops.metadata_enrichment_jobs jobs
      where jobs.library_id = {album}.library_id and jobs.job_kind = '{JOB_KIND}'
        and jobs.state in ('queued', 'leased', 'retry_wait')
        and (jobs.local_artist_id = {album}.artist_id or jobs.local_album_id = {album}.id))"""


def edition_info(edition: object, *, waits: bool = False,
                 decision: Mapping[str, object] | None = None) -> dict[str, object] | None:
    """The dialog's Discogs block, or None when there is nothing to say. ``decision`` is the album's
    MusicBrainz release decision (``state``, ``source``, ``exact``: whether that release's tracks are the
    files', None when not known, and ``release``: what MusicBrainz says of the chosen release, ``date``,
    ``barcode``).

    ``matches_on``: what of the files was compared and agrees; ``differs`` and ``notes``: what does not, and what else
    there is to know of the comparison. Where MusicBrainz names the album's one release the edition is settled: what
    differs and the other editions that fit are left out."""
    stored = json.loads(edition) if isinstance(edition, str) else edition
    if not stored:
        return {"state": "waiting"} if waits else None
    if stored["state"] == "not_found":
        # Why nothing can be said yet (the comparison goes on, one file, a search Discogs refused), if so.
        return {"state": "not_found", "reasons": stored.get("reasons") or []}
    if stored["fit"] == "partial" and not supported(edition_songs(stored.get("reasons") or [])):
        # The closest edition is no suggestion: only that others are still to be compared is said.
        return {"state": "not_found", "reasons": [
            reason for reason in stored.get("reasons") or [] if reason["key"] == "not_compared" and reason["text"].endswith(" yet")]}
    decision = decision or {}
    settled = decision.get("state") == "release"
    return {
        "state": stored["state"], "fit": stored["fit"], "score": stored["score"],
        "note": _note(stored, decision), **_comparison(stored.get("reasons") or [], settled=settled),
        "disc_position": stored.get("disc_position"), "others": [] if settled else [
            other for other in stored.get("others") or [] if other.get("fit") != "partial" or supported(other.get("songs"))],
        # Files the edition lacks that another edition holds: [{"id", "title", "year", "tracks": [title]}].
        "bonus": [{"id": item["id"], "title": item["title"], "year": item.get("year"),
                   "tracks": [track["title"] for track in item["tracks"]]} for item in stored.get("bonus") or []],
        "release": {"id": stored["id"], "title": stored["title"], "year": stored.get("year"),
                    **_facts(stored, decision.get("release") or {} if settled else {})},
        **_credits(stored.get("credits") or [])}


def _comparison(reasons: list[dict[str, object]], *, settled: bool) -> dict[str, list[str]]:
    """The reasons an edition was ranked by, as far as they are about the files. The barcode, year, country and format
    rank it too, but are MusicBrainz's, which files do not tell: they are never named here."""
    told = {reason["key"]: reason["agrees"] for reason in reasons}
    tracks = told.get("tracks") is True
    # The tracks agree by their lengths alone ("titles"), or only some of the files or of its tracks were counted.
    agreed = {"Track titles": tracks and "titles" not in told,
              "Number of tracks": tracks and not {"missing", "copies", "bonus"} & set(told),
              "Track lengths": told.get("lengths") is True, "Catalogue number": told.get("catno") is True,
              "Label": told.get("label") is True}

    shown = [] if settled else reasons
    return {"matches_on": [name for name, agrees in agreed.items() if agrees],
            "differs": [reason["text"] for reason in shown
                        if reason["agrees"] is False and reason["key"] in {"tracks", "missing", "lengths", "order"}],
            # The bonus tracks have a row of their own.
            "notes": [reason["text"] for reason in shown
                      if reason["key"] == "joined" or reason["agrees"] is None and reason["key"] != "bonus"]}


def _note(edition: Mapping[str, object], decision: Mapping[str, object]) -> str | None:
    """How a certain Discogs edition stands to the MusicBrainz match: "discogs_only", the album has no
    MusicBrainz match; "names_edition", MusicBrainz names the album but no one edition; "fits_better", the matched
    MusicBrainz release differs from the files where this one does not. A person's own choice is never judged."""
    if edition["state"] != "matched" or decision.get("source") == "manual":
        return None
    if decision.get("state") not in {"release", "release_group"}:
        return "discogs_only"
    # An edition that needs another one's bonus tracks does not hold the files either.
    if edition["fit"] != "exact" or edition.get("bonus"):
        return None
    if decision["state"] == "release_group":
        return "names_edition"
    return "fits_better" if decision.get("exact") is False else None


def names_no_label(name: object) -> bool:
    """Discogs's words for a release without a label: "Not On Label", "Not On Label (Artist Self-released)"."""
    return str(name or "").strip().casefold().startswith("not on label")


# The number Discogs tells labels of one name apart by: "Pier Records (5)".
_LABEL_NUMBER = re.compile(r"\s*\(\d{1,4}\)$")
# What a company adds to the name of its label, at the end: "Pier", "Pier Records" and "Pier Records Ltd." are one label.
_COMPANY_WORDS = frozenset("""record records recording recordings rec recs ltd limited inc incorporated llc corp corporation
                              co company gmbh ag kg ab as oy bv nv sa srl spa plc""".split())


def label_key(name: object) -> str:
    """What the names one label is written under share: no case, accents, punctuation, Discogs's number or company words.
    A name made of nothing else keeps its words."""
    words = fold(_LABEL_NUMBER.sub("", str(name or "").strip())).split()
    kept = words[words[:1] == ["the"] and len(words) > 1:]
    while len(kept) > 1 and kept[-1] in _COMPANY_WORDS:
        kept.pop()
    return " ".join(kept)


def edition_labels(edition: Mapping[str, object]) -> list[dict[str, object]]:
    """[{"id", "name", "catno"}]: each label once (``label_key``), under its first name without Discogs's number, and with
    the first catalogue number one of its names has."""
    labels: dict[str, dict[str, object]] = {}
    for item in edition.get("labels") or []:
        name = _LABEL_NUMBER.sub("", str(item.get("name") or "").strip())
        catno = str(item.get("catno") or "").strip()
        if not name or names_no_label(name):
            continue
        label = labels.setdefault(label_key(name) or name, {"id": item.get("id"), "name": name, "catno": None})
        if label["catno"] is None and catno.casefold() not in {"", "none"}:
            label["catno"] = catno
    return list(labels.values())


def _facts(stored: Mapping[str, object], known: Mapping[str, object]) -> dict[str, object]:
    """The facts of a Discogs release worth showing: its labels, media and country always, its barcode and release date
    where MusicBrainz's release (``known``) has none, also where the two differ; the date is kept too where MusicBrainz
    has only its year. A year alone is not a date: the release's link names it."""
    released, date = str(stored.get("released") or ""), str(known.get("date") or "")
    barcodes = [code for code in (str(code).strip() for code in stored.get("barcodes") or []) if code]
    return {
        "labels": edition_labels(stored),
        "barcode": barcodes[0] if barcodes and not known.get("barcode") else None,
        "released": released if len(released) > 4 and (not date or len(date) == 4 and released.startswith(date))
        else None,
        "country": stored.get("country"),
        "formats": release_media(stored.get("formats")),
    }


def release_media(formats: object) -> list[str]:
    """"2 × CD": the medium and how many. What Discogs says of a pressing (a reissue, a colour, a limited run) is
    never shown."""
    shown = []
    for item in formats or []:
        quantity, name = str(item.get("qty") or "1"), str(item.get("name") or "").strip()
        if name:
            shown.append(f"{quantity} × {name}" if quantity not in {"0", "1"} else name)
    return list(dict.fromkeys(shown))


def _credits(extraartists: list[dict[str, object]]) -> dict[str, object]:
    """``credits``: [{"role", "names", "more"}] in Discogs' order; ``credits_more``: the roles left out."""
    roles: dict[str, list[str]] = {}
    for item in extraartists:
        role, name = str(item.get("role") or "").strip(), str(item.get("name") or "").strip()
        if role and name and name not in roles.setdefault(role, []):
            roles[role].append(name)
    named = [(role, names) for role, names in roles.items() if names]
    return {"credits": [{"role": role, "names": names[:_NAMES_PER_ROLE], "more": max(0, len(names) - _NAMES_PER_ROLE)}
                        for role, names in named[:_ROLES_SHOWN]],
            "credits_more": max(0, len(named) - _ROLES_SHOWN)}
