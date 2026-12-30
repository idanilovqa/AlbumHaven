"""PostgreSQL storage of what Album Details says below the tracks (0725): a release's facts, written with the track
identity reader's own read of it, and one album's stored facts of every source, read by its keys."""
from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from music_app.services.album_details_facts import FACTS_VERSION
from music_app.services.discogs_edition_display import shown_release_id_sql
from music_app.services.musicbrainz_release_identity_postgres import COMPARED_TRACK_SQL

_KEPT = ("labels", "rights", "places", "credits", "media_tracks")


def store_release_facts(connection: Any, *, release: str, facts: Mapping[str, object], now: datetime) -> None:
    connection.execute("""
        insert into integration.musicbrainz_release_facts
          (release_mbid, read_at, facts_version, labels, rights, places, credits, media_tracks)
        values (%(release)s::uuid, %(now)s, %(version)s, %(labels)s::jsonb, %(rights)s::jsonb, %(places)s::jsonb,
                %(credits)s::jsonb, %(media_tracks)s::jsonb)
        on conflict (release_mbid) do update
        set read_at = excluded.read_at, facts_version = excluded.facts_version, labels = excluded.labels,
            rights = excluded.rights, places = excluded.places, credits = excluded.credits,
            media_tracks = excluded.media_tracks""",
                       {"release": release, "now": now, "version": FACTS_VERSION,
                        **{name: json.dumps(facts[name]) for name in _KEPT}})


# ``album_details_facts.album_facts``'s input for ``album`` (library.local_albums), as one json column of Album Details'
# statement, whose one read of the album's decision (``album_decision``) it uses: every other part by the album's key,
# its release's or its Discogs release's; null when none of them has anything.
ALBUM_FACTS_COLUMN = f"""(
      select case when coalesce(given.musicbrainz, given.discogs, given.web) is not null then to_jsonb(given)
                  || jsonb_build_object('tracks', (
                       select jsonb_agg(jsonb_build_array(coalesce(tracks.disc_number, 1), tracks.track_number)
                                        order by tracks.disc_number nulls first, tracks.track_number, tracks.id)
                       from library.local_tracks tracks where tracks.album_id = album.id and {COMPARED_TRACK_SQL})) end
      from (select (
          -- When the album first came out, where that is known; one pressing's date else.
          select jsonb_build_object('release_date', coalesce((
                     select first.first_release_date from integration.musicbrainz_release_groups first
                     where first.mbid = decision.release_group_mbid), release.release_date),
                   'track_pairing', decision.track_pairing, 'disc_position', decision.disc_position, 'labels', facts.labels,
                   'rights', facts.rights, 'places', facts.places, 'credits', facts.credits, 'media_tracks', facts.media_tracks)
          from album_decision decision
          join integration.musicbrainz_releases release on release.mbid = decision.release_mbid
          left join integration.musicbrainz_release_facts facts on facts.release_mbid = decision.release_mbid
          -- A release the app chose and is less than certain of may be another edition: its label and people are not stated
          -- as the album's. One the library owner chose is theirs, whatever was thought of it before.
          where decision.state = 'release' and (decision.decision_source <> 'automatic' or decision.certainty_tier is null)
            and not decision.out_of_scope) as musicbrainz, (
          select jsonb_build_object('labels', release.labels, 'released', release.released,
                   'extraartists', release.extraartists, 'tracks', release.tracks)
          from integration.discogs_releases release where release.id = {shown_release_id_sql("album")}) as discogs, (
          select jsonb_agg(jsonb_build_object('field', facts.field, 'value', facts.value, 'role', facts.role, 'written', facts.written, 'url', facts.url,
                   'site', facts.site, 'confidence', facts.confidence, 'disc_number', facts.disc_number,
                   'track_number', facts.track_number) order by facts.id)
          from library.web_facts facts
          where facts.library_id = album.library_id and facts.album_key = album.album_key
            and facts.field in ('date', 'label', 'catalogue_number', 'person', 'note')
            and not exists (select 1 from library.web_release_pages refused
                            where refused.library_id = facts.library_id and refused.album_key = facts.album_key
                              and md5(refused.url) = md5(facts.url) and refused.rejected_at is not null)) as web, (
          select jsonb_agg(jsonb_build_object('mbid', present.artist_mbid::text, 'name', member.name))
          from library.album_member_presence present
          join integration.musicbrainz_family_artists member on member.mbid = present.artist_mbid
          where present.library_id = album.library_id and present.album_key = album.album_key
            and present.state = 'on') as members) given)"""
