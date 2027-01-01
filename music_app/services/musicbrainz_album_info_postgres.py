"""PostgreSQL side of MusicBrainz Info: one album's stored identity, read without a provider, and the
a user's release choice or clear, written in one transaction.

A save writes only that album's release decision and artist identity (both manual, with who and when),
the artist it is listed under (``musicbrainz_album_filing``), the catalogue rows they name, and an audit
row. The album's journal marks follow from the identity and credit triggers (0424, 0108), as for Assign
artist; nothing here touches the gallery generation, a tag or a file.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from music_app.services.album_research_postgres import current_answer, current_artist_answer, shown_page, web_facts, web_genres
from music_app.services.discogs_album_matches_postgres import discogs_edition_sql, discogs_release_id_sql
from music_app.services.musicbrainz_album_identity_postgres import ALBUM_REVIEWER_SQL
from music_app.services.musicbrainz_album_filing import file_album
from music_app.services.musicbrainz_album_unlink import end_suggestions_only, unlink
from music_app.services.musicbrainz_unlink_rules import suggestions_only_sql
from music_app.services.musicbrainz_enrichment_postgres import (
    _ARTIST_ENRICHMENT_LOCK_SQL,
    _active_library_cte,
    _artist_projection,
    _aware_utc,
    _positive_id,
    _projection_params,
    _row_mapping,
    _transaction,
)
from music_app.services.discogs_metadata import has_discogs_key
from music_app.services.discogs_edition_display import (
    album_edition_sql, edition_info, edition_labels, edition_waits_sql, release_media)
from music_app.services.edition_placement import settled_placement
from music_app.services.loose_album_scope import out_of_scope_decision_sql
from music_app.services.musicbrainz_evidence import name_keys
from music_app.services.musicbrainz_original_year import album_years
from music_app.services.musicbrainz_release_identity import RELEASE_MATCHER_VERSION
from music_app.services.musicbrainz_release_identity_postgres import (
    _UPSERT_GROUP_WITH_CREDIT,
    _UPSERT_RELEASE,
    _group_params,
    _release_params,
    new_recordings,
)
from music_app.services.postgres_connections import pooled_connection
from music_app.services.release_suggestion_rule import songs_support_sql

SUGGESTION_LIMIT = 5


class MusicBrainzAlbumInfoPostgresRepository:
    def __init__(self, config: Mapping[str, object], *, connect: Callable[[str], Any] | None = None) -> None:
        self._database_url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        if not self._database_url:
            raise RuntimeError("Database configuration is required for MusicBrainz Info.")
        self._connect = connect or pooled_connection
        self._asks_discogs = has_discogs_key(config)

    def read(self, *, album_key: str, actor_account_id: int) -> dict[str, object] | None:
        """The album's stored identity, release, suggestions and Discogs release with a ``revision``, and what album
        research says about it and its artist, with what web pages tell and MusicBrainz lacks; and ``web_page``, the web
        page that stands for it. None for no such album or permission. Seven keyed queries, no provider."""
        params = {"album_key": album_key, "actor_account_id": _positive_id(actor_account_id)}
        with self._connect(self._database_url) as connection:
            row = _row_mapping(connection.execute(_READ_SQL, params).fetchone())
            if not row:
                return None
            suggestions = [_row_mapping(item) for item in connection.execute(
                _SUGGESTIONS_SQL, {**params, "library_id": row["library_id"]}).fetchall()]
            research = {"web_page": shown_page(connection, row["library_id"], album_key),
                        "research": current_answer(connection, row["library_id"], album_key),
                        "artist_research": current_artist_answer(connection, row["library_id"], album_key),
                        "web_facts": web_facts(connection, row["library_id"], album_key),
                        "web_genres": web_genres(connection, row["library_id"], album_key)}
        # A queued comparison that nothing will run is no wait to speak of.
        row = {**row, "discogs_edition_waits": row["discogs_edition_waits"] and self._asks_discogs}
        return {**_info(row, suggestions), **research}

    def given_discogs_release(self, *, library_id: int, album_key: str) -> dict[str, object] | None:
        """The Discogs release its owner connected the album to last, as ``read`` gives ``discogs_release``; None for none.
        One keyed query, made only for an album with a Discogs page among its resources."""
        with self._connect(self._database_url) as connection:
            row = _row_mapping(connection.execute(_GIVEN_DISCOGS_SQL, {"library_id": library_id, "album_key": album_key}).fetchone())
        return {"id": row["id"], "title": row["title"], "year": row["year"], **discogs_facts(row, ())} if row else None

    def verify_context(self, *, album_key: str, actor_account_id: int,
                       with_band: bool = True) -> dict[str, object] | None:
        """What verifying compares: the album's title, tag year and tracks; ``with_band`` also its current band."""
        params = {"album_key": album_key, "actor_account_id": _positive_id(actor_account_id)}
        with self._connect(self._database_url) as connection:
            row = _row_mapping(connection.execute(_CONTEXT_WITH_BAND_SQL if with_band else _CONTEXT_SQL, params).fetchone())
        if not row:
            return None
        current = ({"artist_mbid": str(row["artist_mbid"]), "name": row["artist_name"]}
                   if row.get("artist_mbid") else None)
        return {"album": {"title": row["title"], "year": row["year"], "tracks": row["tracks"] or []},
                "current": current, "library_id": row["library_id"], "local_artist": row["local_artist_name"]}

    def known_artist(self, artist_mbid: str) -> bool:
        with self._connect(self._database_url) as connection:
            return bool(connection.execute(_KNOWN_ARTIST_SQL, {"artist_mbid": artist_mbid}).fetchone())

    def save(self, *, album_key: str, actor_account_id: int, revision: str, verified: dict[str, object] | None,
             artist: dict[str, object] | None, observed_at: datetime, request_ref: str,
             still_wanted: Callable[[Any], bool] | None = None) -> str:
        """``verified`` (``verify_reference``'s answer) becomes the album's manual release and identity;
        None clears both through the unlink service. "saved"; "unchanged" when the album already holds
        it (nothing is written); "changed" when the album changed since ``revision``; "not_found".
        ``still_wanted`` is asked first in the transaction; where it says no, nothing is written: "withdrawn"."""
        observed = _aware_utc(observed_at)
        params = {"album_key": album_key, "actor_account_id": _positive_id(actor_account_id),
                  "observed_at": observed, "request_ref": request_ref}
        with self._connect(self._database_url) as connection:
            with _transaction(connection):
                if still_wanted is not None and not still_wanted(connection):
                    return "withdrawn"
                album = _row_mapping(connection.execute(_LOCK_SQL, params).fetchone())
                if not album:
                    return "not_found"
                # The re-check's writers take this lock too, so neither overtakes the other.
                connection.execute(_ARTIST_ENRICHMENT_LOCK_SQL, {"local_artist_id": album["local_artist_id"]})
                state = _row_mapping(connection.execute(_REVISION_SQL, album).fetchone())
                if verified is not None and _holds(state, verified):
                    return "unchanged"
                if _revision(state) != revision:
                    return "changed"
                if verified is None:
                    if not unlink(connection, album["library_id"], album_key, params["actor_account_id"], observed):
                        return "unchanged"
                    connection.execute(_AUDIT_SQL, {**params, "reason_code": "musicbrainz_album_info_cleared",
                                                    "metadata": json.dumps({"album_key": album_key})})
                    return "saved"
                _write_choice(connection, album, verified, artist, params)
        return "saved"


def _write_choice(connection, album: Mapping[str, object], verified: dict[str, object],
                  artist: dict[str, object] | None, params: dict[str, object]) -> None:
    observed = params["observed_at"]
    decision, group, release = verified["decision"], verified["release_group"], verified.get("release")
    first = next(credit for credit in verified["credits"] if credit.get("artist_mbid"))
    if artist is not None:
        connection.execute(_INSERT_ARTIST_SQL, {**_projection_params(_artist_projection(artist, required=True)),
                                                "observed_at": observed})
    group_mbid = decision["release_group_mbid"]
    group_row = {**group, "id": group_mbid}
    connection.execute(_UPSERT_GROUP_WITH_CREDIT, {
        **_group_params(group_row, observed), "artist_credit": json.dumps(group.get("artist_credit") or [])})
    if release is not None:
        release_row = {**release, "id": decision["release_mbid"], "release_group_id": group_mbid}
        connection.execute(_UPSERT_RELEASE, _release_params(release_row, {group_mbid: group_row}, observed))
    edition = decision.get("edition") or {}
    # A tracklist that differs warns and still saves, as a pairing nobody may trust.
    quality = (edition.get("match_quality") if verified["tracklist"]["agrees"] else "ambiguous") \
        if decision["state"] == "release" else None
    original_year, edition_year, edition_kind = album_years(
        group_row, {**release, **new_recordings(connection, [group_mbid]).get(str(decision["release_mbid"]), {})}
        if release else None, album_title=album["title"])
    placement, own_tracks = None, []
    if quality and quality != "ambiguous":
        # From the group's stored releases, by key; what they do not settle stays unknown.
        listed = _row_mapping(connection.execute(_GROUP_EDITIONS_SQL, {"mbid": group_mbid}).fetchone() or {})
        placement, own_tracks = settled_placement(
            listed.get("releases") or [], release_mbid=decision["release_mbid"], disc_position=None,
            pairing=edition.get("track_pairing") or []) or (None, [])
    matches = verified["check"]["outcome"] == "match"
    write = {
        **params, "matches": matches, "library_id": album["library_id"], "state": decision["state"], "artist_mbid": first["artist_mbid"],
        "release_group_mbid": group_mbid, "release_mbid": decision.get("release_mbid"),
        "match_quality": quality,
        "track_pairing": json.dumps(edition.get("track_pairing") or [] if quality == "reordered" else []),
        "unpaired_release_positions": json.dumps(edition.get("unpaired_release_positions") or []
                                                 if quality else []),
        "track_order_cause": edition.get("track_order_cause") if quality in {"reordered", "order_exact"} else None,
        "track_order_differs": quality in {"reordered", "ambiguous"},
        "edition_placement": placement, "edition_own_tracks": json.dumps(own_tracks),
        "original_year": original_year, "edition_year": edition_year, "edition_kind": edition_kind,
        "matcher_version": RELEASE_MATCHER_VERSION,
        "tag_differs": not (name_keys(album["local_artist_name"]) & name_keys(first.get("artist_name")
                                                                              or first.get("name"))),
    }
    connection.execute(_CLEAR_MATCHER_FLAGS_SQL, write)
    connection.execute(_UPSERT_RELEASE_DECISION_SQL, write)
    connection.execute(_UPSERT_IDENTITY_SQL, write)
    # Only a release that is these files' album moves it; one that differs is stored and leaves it where its tags say.
    file_album(connection, album, first["artist_mbid"], first.get("artist_name") or first.get("name") or "",
               another_band=write["tag_differs"] and matches)
    end_suggestions_only(connection, album["library_id"], params["album_key"])
    connection.execute(_DELETE_SUGGESTIONS_SQL, write)
    connection.execute(_AUDIT_SQL, {**params, "reason_code": "musicbrainz_album_info_saved", "metadata": json.dumps({
        "album_key": params["album_key"], "release_group_mbid": group_mbid,
        "release_mbid": decision.get("release_mbid"), "artist_mbid": first["artist_mbid"]})})


def _holds(state: Mapping[str, object], verified: dict[str, object]) -> bool:
    decision = verified["decision"]
    first = next((credit["artist_mbid"] for credit in verified["credits"] if credit.get("artist_mbid")), None)
    return (state.get("release_source") == "manual" and state.get("identity_source") == "manual"
            and str(state.get("release_group_mbid") or "") == decision["release_group_mbid"]
            and str(state.get("release_mbid") or "") == str(decision.get("release_mbid") or "")
            and str(state.get("artist_mbid") or "") == str(first or ""))


def _revision(state: Mapping[str, object]) -> str:
    """The album, its tracks' ids and its identity, release, unlink and Discogs rows; never titles,
    numbers, lengths or file signatures, so a library update of tags never refuses a save."""
    return hashlib.sha256(str(state.get("facts") or "").encode("utf-8")).hexdigest()[:32]


# What the comparison of the album's tracks with a Discogs release found to agree, in a reader's words.
_AGREED = {"track_list": "Track titles", "track_count": "Number of tracks", "durations": "Track lengths", "year": "Year"}


def discogs_facts(release: Mapping[str, object], signals: Sequence[str]) -> dict[str, object]:
    """``{labels, formats, country, matches_on}`` of a stored Discogs release. ``matches_on`` names only what was
    compared (``signals``): never the format, the label or the country, which files do not tell."""
    # Lengths alone proved the tracks, or a title differs or is translated: then the titles do not agree.
    apart = {"lengths_only", "renamed_track", "translated_titles"} & set(signals)
    return {
        "labels": [{"name": label["name"], "catno": label["catno"]} for label in edition_labels(release)],
        "formats": release_media(release.get("formats")),
        "country": release.get("country"),
        "matches_on": [label for signal, label in _AGREED.items() if signal in signals and not (apart and signal == "track_list")],
    }


def _info(row: Mapping[str, object], suggestions: list[dict[str, object]]) -> dict[str, object]:
    def text(value: object) -> str | None:
        return str(value) if value is not None else None

    return {
        "album": {"album_key": row["album_key"], "title": row["title"], "artist": row["local_artist_name"]},
        "identity": {"artist_mbid": text(row["artist_mbid"]), "name": row["artist_name"],
                     "disambiguation": row["artist_disambiguation"], "decision_source": row["identity_source"]}
        if row.get("artist_mbid") else None,
        # Whom the album's release credits, for an album the application knows no artist of: every credited
        # MusicBrainz artist in credit order, as a verified reference's credits read.
        "credits": [] if row.get("artist_mbid") else [
            {"name": part.get("name"), "artist_mbid": part["artist_mbid"], "artist_name": part.get("artist_name"),
             "join_phrase": part.get("join_phrase") or ""}
            for part in row.get("release_credit") or [] if isinstance(part, dict) and part.get("artist_mbid")],
        "release": {"state": row["release_state"], "release_group_mbid": text(row["release_group_mbid"]),
                    "release_mbid": text(row["release_mbid"]), "title": row["release_title"] or row["group_title"],
                    "year": row["group_year"], "decision_source": row["release_source"]}
        if row.get("release_group_mbid") else None,
        "unlinked": bool(row.get("unlinked")),
        "discogs_release": {"id": row["discogs_release_id"], "title": row["discogs_title"], "year": row["discogs_year"],
                            **discogs_facts(row.get("discogs_facts") or {}, row.get("discogs_signals") or ())}
        if row.get("discogs_release_id") else None,
        "discogs_edition": edition_info(row.get("discogs_edition"), waits=bool(row.get("discogs_edition_waits")),
                                        decision={"state": row["release_state"], "source": row["release_source"],
                                                  "exact": row.get("release_fits"),
                                                  "release": {"date": row.get("release_date"),
                                                              "barcode": row.get("release_barcode")}}),
        "suggestions": [{"release_group_mbid": text(item["release_group_mbid"]), "title": item["title"],
                         "year": item["year"], "title_agrees": item["title_agrees"],
                         "tracks_agree": item["tracks_agree"], "track_count": item["track_count"]}
                        for item in suggestions],
        # What the look-up by the songs' sound came to (0955); None where none was made or it is not finished.
        "sound": row.get("sound_result") if row.get("sound_result") != "waiting" else None,
        "revision": _revision(row),
    }


# Every fact a revision covers, read by the album's keys.
def _facts_sql(release_facts: str) -> str:
    """``release_facts``: the album's release decision as text. ``identities`` is its joined identity row."""
    return f"""
    concat_ws('|', albums.id,
      (select string_agg(tracks.id::text, ',' order by tracks.id) from library.local_tracks tracks
       where tracks.album_id = albums.id),
      case when identities.album_key is not null
           then row(identities.artist_mbid, identities.decision_source, identities.updated_at)::text end,
      {release_facts},
      (select row(unlinks.unlinked_at)::text from library.local_album_release_unlinks unlinks
       where unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key),
      (select row(discogs.discogs_release_id, discogs.updated_at)::text
       from library.local_album_discogs_releases discogs
       where discogs.library_id = albums.library_id and discogs.album_key = albums.album_key),
      (select row(lookups.discogs_release_id, lookups.observed_at)::text
       from library.local_album_discogs_lookups lookups
       where lookups.library_id = albums.library_id and lookups.album_key = albums.album_key
         and lookups.state = 'found')) as facts
"""


_RELEASE_FACTS = ("row(releases.state, releases.release_group_mbid, releases.release_mbid, releases.decision_source,"
                  " releases.updated_at)::text")

_READ_SQL = _active_library_cte(owner=True) + """
    select albums.library_id, albums.album_key, albums.title, artists.name as local_artist_name,
           -- The artist the album belongs to: its own identity, else its artist's match, else its release's.
           coalesce(identities.artist_mbid, matched.artist_mbid, releases.artist_mbid) as artist_mbid,
           identities.decision_source as identity_source,
           remote.canonical_name as artist_name, remote.disambiguation as artist_disambiguation,
           releases.state as release_state, releases.release_group_mbid, releases.release_mbid,
           releases.decision_source as release_source, groups.title as group_title,
           editions.artist_credit as release_credit,
           left(groups.first_release_date, 4)::integer as group_year, editions.title as release_title,
           editions.release_date, editions.barcode as release_barcode,
           exists (select 1 from library.local_album_release_unlinks unlinks
                   where unlinks.library_id = albums.library_id and unlinks.album_key = albums.album_key
                     and """ + suggestions_only_sql("unlinks") + """) as unlinked,
           discogs.discogs_release_id, discogs_release.title as discogs_title,
           discogs_release.release_year as discogs_year,
           jsonb_build_object('labels', discogs_release.labels, 'formats', discogs_release.formats,
                              'country', discogs_release.country) as discogs_facts,
           """ + discogs_edition_sql("albums", "signals") + """ as discogs_signals,
           sound.result as sound_result,
           (releases.match_quality = 'order_exact' and releases.unpaired_release_positions = '[]'::jsonb
            and not releases.no_matching_edition and not releases.track_order_differs) as release_fits,
           """ + album_edition_sql("albums") + """ as discogs_edition,
           """ + edition_waits_sql("albums") + """ as discogs_edition_waits,
""" + _facts_sql(f"""(select {_RELEASE_FACTS} from library.local_album_musicbrainz_releases releases
       where releases.library_id = albums.library_id and releases.album_key = albums.album_key)""") + """
    from active_library
    join library.local_albums albums
      on albums.library_id = active_library.library_id and albums.album_key = %(album_key)s
    left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
    left join library.local_album_artist_identities identities
      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
    left join library.local_artist_musicbrainz_matches matched
      on matched.library_id = albums.library_id and matched.local_artist_id = albums.artist_id
     and matched.state = 'matched'
    left join library.local_album_musicbrainz_releases releases
      on releases.library_id = albums.library_id and releases.album_key = albums.album_key
     and not """ + out_of_scope_decision_sql("releases", "albums") + """
    left join integration.musicbrainz_artists remote
      on remote.mbid = coalesce(identities.artist_mbid, matched.artist_mbid, releases.artist_mbid)
    left join integration.musicbrainz_release_groups groups on groups.mbid = releases.release_group_mbid
    left join integration.musicbrainz_releases editions on editions.mbid = releases.release_mbid
    -- The release whichever Discogs job found it, as Album Details shows it.
    cross join lateral (select """ + discogs_release_id_sql("albums") + """ as discogs_release_id) discogs
    left join library.sound_lookups sound
      on sound.library_id = albums.library_id and sound.album_key = albums.album_key
    left join integration.discogs_releases discogs_release on discogs_release.id = discogs.discogs_release_id
""" + ALBUM_REVIEWER_SQL + ";"

# A page connected before its release was stored with it still names the release by its own title.
_GIVEN_DISCOGS_SQL = """
    select given.id, coalesce(release.title, given.title) as title, release.release_year as year,
           release.labels, release.formats, release.country
    from (select substring(pages.url from '/release/([0-9]{1,12})$')::bigint as id, pages.title, pages.added_at, pages.id as page_id
          from library.web_release_pages pages
          where pages.library_id = %(library_id)s and pages.album_key = %(album_key)s and pages.site = 'discogs.com'
            and pages.added_by is not null and pages.rejected_at is null) given
    left join integration.discogs_releases release on release.id = given.id
    where given.id is not null
    order by given.added_at desc, given.page_id desc
    limit 1;
"""

_SUGGESTIONS_SQL = f"""
    select suggestions.release_group_mbid, groups.title, left(groups.first_release_date, 4)::integer as year,
           suggestions.title_agrees, suggestions.tracks_agree, suggestions.track_count
    from library.local_album_musicbrainz_release_suggestions suggestions
    join integration.musicbrainz_release_groups groups on groups.mbid = suggestions.release_group_mbid
    where suggestions.library_id = %(library_id)s and suggestions.album_key = %(album_key)s
      and {songs_support_sql("suggestions.tracks_agree", "suggestions.track_count")}
    order by suggestions.rank
    limit {SUGGESTION_LIMIT};
"""


def _context_sql(band_columns: str = "", band_joins: str = "") -> str:
    return _active_library_cte(owner=True) + f"""
    select albums.library_id, coalesce(artists.name, albums.metadata ->> 'album_artist') as local_artist_name,
           albums.title, albums.release_year as year, {band_columns}
           (select jsonb_agg(jsonb_build_object(
                     'title', tracks.title, 'duration_seconds', tracks.duration_seconds,
                     'disc_number', nullif(tracks.disc_number, 0), 'track_number', tracks.track_number)
                   order by nullif(tracks.disc_number, 0) nulls last, tracks.track_number, tracks.title)
            from library.local_tracks tracks where tracks.album_id = albums.id) as tracks
    from active_library
    join library.local_albums albums
      on albums.library_id = active_library.library_id and albums.album_key = %(album_key)s
    left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
    {band_joins}
""" + ALBUM_REVIEWER_SQL + ";"


_CONTEXT_SQL = _context_sql()
_CONTEXT_WITH_BAND_SQL = _context_sql("identities.artist_mbid, remote.canonical_name as artist_name,", """
    left join library.local_album_artist_identities identities
      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
    left join integration.musicbrainz_artists remote on remote.mbid = identities.artist_mbid""")

_KNOWN_ARTIST_SQL = "select 1 from integration.musicbrainz_artists where mbid = %(artist_mbid)s::uuid limit 1;"

_LOCK_SQL = _active_library_cte(owner=True) + """
    select albums.id as album_id, albums.library_id, albums.album_key, albums.artist_id as local_artist_id,
           albums.title, albums.release_year as year, artists.name as local_artist_name
    from active_library
    join library.local_albums albums
      on albums.library_id = active_library.library_id and albums.album_key = %(album_key)s
    left join library.local_artists artists on artists.library_id = albums.library_id and artists.id = albums.artist_id
""" + ALBUM_REVIEWER_SQL + """
    for update of albums;
"""

# The locked album's own values; its row is not read again.
_REVISION_SQL = """
    select identities.artist_mbid, identities.decision_source as identity_source,
           releases.release_group_mbid, releases.release_mbid, releases.decision_source as release_source,
""" + _facts_sql(f"case when releases.album_key is not null then {_RELEASE_FACTS} end") + """
    from (values (%(album_id)s::bigint, %(library_id)s::bigint, %(album_key)s::text)) albums(id, library_id, album_key)
    left join library.local_album_artist_identities identities
      on identities.library_id = albums.library_id and identities.album_key = albums.album_key
    left join library.local_album_musicbrainz_releases releases
      on releases.library_id = albums.library_id and releases.album_key = albums.album_key;
"""

# A credited artist the catalogue has not seen yet; a stored one is kept as its re-check left it.
_INSERT_ARTIST_SQL = """
    insert into integration.musicbrainz_artists (
      mbid, canonical_name, sort_name, preferred_native_name, artist_kind, disambiguation, discogs_artist_id,
      area_mbid, area_name, refreshed_at, created_at, updated_at)
    values (%(artist_mbid)s::uuid, %(canonical_name)s, %(sort_name)s, %(preferred_native_name)s, %(artist_kind)s,
            %(disambiguation)s, %(discogs_artist_id)s::bigint, %(area_mbid)s::uuid, %(area_name)s,
            %(observed_at)s, %(observed_at)s, %(observed_at)s)
    on conflict (mbid) do nothing;
"""

_GROUP_EDITIONS_SQL = """
    select releases from integration.musicbrainz_release_group_editions where release_group_mbid = %(mbid)s::uuid;
"""

_UPSERT_RELEASE_DECISION_SQL = """
    insert into library.local_album_musicbrainz_releases (
      library_id, album_key, state, artist_mbid, release_group_mbid, release_mbid, match_quality, track_pairing,
      unpaired_release_positions, track_order_cause, track_order_differs, original_year, edition_year,
      edition_kind, edition_placement, edition_own_tracks, decision_source, decided_by_account_id, decided_at,
      matcher_version, observed_at, created_at, updated_at)
    values (%(library_id)s, %(album_key)s, %(state)s, %(artist_mbid)s::uuid, %(release_group_mbid)s::uuid,
            %(release_mbid)s::uuid, %(match_quality)s, %(track_pairing)s::jsonb,
            %(unpaired_release_positions)s::jsonb, %(track_order_cause)s, %(track_order_differs)s,
            %(original_year)s, %(edition_year)s, %(edition_kind)s, %(edition_placement)s,
            %(edition_own_tracks)s::jsonb, 'manual', %(actor_account_id)s, %(observed_at)s, %(matcher_version)s,
            %(observed_at)s, %(observed_at)s, %(observed_at)s)
    on conflict (library_id, album_key) do update
    set state = excluded.state, artist_mbid = excluded.artist_mbid, release_group_mbid = excluded.release_group_mbid,
        release_mbid = excluded.release_mbid, original_release_mbid = null, disc_position = null, diagnostic = null,
        main_disc_count = null, main_disc_source = null, track_artists = '[]'::jsonb,
        track_sections = case when library.local_album_musicbrainz_releases.release_mbid = excluded.release_mbid
                              then library.local_album_musicbrainz_releases.track_sections else '[]'::jsonb end,
        disc_names = case when library.local_album_musicbrainz_releases.release_mbid = excluded.release_mbid
                          then library.local_album_musicbrainz_releases.disc_names else '[]'::jsonb end,
        artist_names = case when library.local_album_musicbrainz_releases.release_mbid = excluded.release_mbid
                            then library.local_album_musicbrainz_releases.artist_names else '[]'::jsonb end,
        signals = '{}'::text[], match_quality = excluded.match_quality, track_pairing = excluded.track_pairing,
        unpaired_release_positions = excluded.unpaired_release_positions,
        track_order_cause = excluded.track_order_cause, file_runs = '[]'::jsonb, no_matching_edition = false,
        track_order_differs = excluded.track_order_differs, original_year = excluded.original_year,
        edition_year = excluded.edition_year, edition_kind = excluded.edition_kind,
        edition_placement = excluded.edition_placement, edition_own_tracks = excluded.edition_own_tracks,
        -- A placement the stored releases alone do not give is read again; another release marks the album by itself.
        edition_read_due = excluded.edition_placement is null
          and library.local_album_musicbrainz_releases.edition_placement is not null,
        decision_source = 'manual',
        -- A saved release that is the album leaves no doubt of the matcher's about an earlier one.
        certainty_tier = case when not %(matches)s then library.local_album_musicbrainz_releases.certainty_tier end,
        uncertain_evidence = case when not %(matches)s
                                  then library.local_album_musicbrainz_releases.uncertain_evidence end,
        decided_by_account_id = excluded.decided_by_account_id, decided_at = excluded.decided_at,
        matcher_version = excluded.matcher_version, observed_at = excluded.observed_at,
        updated_at = excluded.updated_at;
"""

# Before the choice is stored: what the matcher said of the album ends with its decision, since it never decides an
# album chosen by hand again. What it said of the release itself stays while that very release is chosen.
_CLEAR_MATCHER_FLAGS_SQL = """
    delete from library.musicbrainz_contribution_flags flags
    where flags.library_id = %(library_id)s and flags.album_key = %(album_key)s
      and flags.target_kind = 'album' and flags.source = 'automatic'
      and (flags.reason in ('missing_from_musicbrainz', 'musicbrainz_no_matching_edition', 'musicbrainz_incomplete')
           or (flags.reason in ('musicbrainz_tracklist_malformed', 'musicbrainz_track_length_missing')
               and not exists (select 1 from library.local_album_musicbrainz_releases decided
                               where decided.library_id = flags.library_id and decided.album_key = flags.album_key
                                 and decided.release_mbid = %(release_mbid)s::uuid)));
"""

_UPSERT_IDENTITY_SQL = """
    insert into library.local_album_artist_identities (
      library_id, album_key, artist_mbid, decision_source, evidence, tag_differs, matcher_version,
      decided_by_account_id, decided_at, created_at, updated_at)
    values (%(library_id)s, %(album_key)s, %(artist_mbid)s::uuid, 'manual',
            jsonb_build_object('method', 'manual_release'), %(tag_differs)s, %(matcher_version)s,
            %(actor_account_id)s, %(observed_at)s, %(observed_at)s, %(observed_at)s)
    on conflict (library_id, album_key) do update
    set artist_mbid = excluded.artist_mbid, decision_source = 'manual', evidence = excluded.evidence,
        tag_differs = excluded.tag_differs, matcher_version = excluded.matcher_version,
        decided_by_account_id = excluded.decided_by_account_id, decided_at = excluded.decided_at,
        updated_at = excluded.updated_at;
"""

_DELETE_SUGGESTIONS_SQL = """
    with artists as (
      delete from library.local_album_artist_suggestions
      where library_id = %(library_id)s and album_key = %(album_key)s
    )
    delete from library.local_album_musicbrainz_release_suggestions
    where library_id = %(library_id)s and album_key = %(album_key)s;
"""

_AUDIT_SQL = """
    insert into app.security_audit_events (
      actor_account_id, target_account_id, event_category, outcome, reason_code, request_ref, occurred_at, metadata)
    values (%(actor_account_id)s, %(actor_account_id)s, 'library_metadata_match', 'success', %(reason_code)s,
            %(request_ref)s, %(observed_at)s, %(metadata)s::jsonb);
"""
