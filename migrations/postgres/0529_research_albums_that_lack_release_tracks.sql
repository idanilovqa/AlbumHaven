-- depends on: 0526_ask_about_each_album_once.sql
-- MusicBrainz Delivery 3: an album matched to a release that lists tracks none of its files is, is asked about with the
-- matches in doubt: is there an edition whose track list is the files'. No answer changes a decision or a label here.

-- The release's tracks the stored pairing leaves without a file, on a disc the album holds files of, as the "Missing
-- tracks" label reads them: a disc it holds none of is a missing CD, which no shorter edition explains.
create or replace function library.lacks_release_tracks(decision library.local_album_musicbrainz_releases)
returns boolean language sql stable set search_path = pg_catalog as $$
  select decision.state = 'release' and exists (
    select 1 from jsonb_array_elements(coalesce(decision.unpaired_release_positions, '[]'::jsonb)) unpaired(pair)
    where not (pair ? 'track_number')
      and ((pair ->> 'release_disc')::integer is not distinct from decision.disc_position
           or exists (select 1 from jsonb_array_elements(coalesce(decision.track_pairing, '[]'::jsonb)
                                                         || coalesce(decision.unpaired_release_positions, '[]'::jsonb)) held(entry)
                      where entry ? 'track_number' and entry ->> 'release_disc' = pair ->> 'release_disc')))
$$;
revoke all on function library.lacks_release_tracks(library.local_album_musicbrainz_releases) from public;

-- 0506's function with that case among the matches in doubt, after the extra tracks: an album with both is asked about those.
create or replace function library.research_priority(decision library.local_album_musicbrainz_releases)
returns smallint language sql stable set search_path = pg_catalog as $$
  select case
    when decision.decision_source <> 'automatic' then null
    when decision.state = 'unresolved' then case
      when decision.diagnostic in ('duplicate', 'budget_exhausted') then null
      else library.unmatched_research_priority(decision.library_id, decision.album_key) end
    when decision.state = 'release_group' or decision.certainty_tier is not null or decision.no_matching_edition
      or decision.match_quality = 'ambiguous' then 2
    when exists (select 1 from library.local_album_musicbrainz_leftovers leftovers
                 where leftovers.library_id = decision.library_id and leftovers.album_key = decision.album_key
                   and leftovers.outcome = 'none') then 3
    when library.lacks_release_tracks(decision) then 2
  end::smallint
$$;

-- 0503's function, which names that doubt.
create or replace function library.research_doubt(decision library.local_album_musicbrainz_releases)
returns text language sql stable set search_path = pg_catalog as $$
  select case when library.research_priority(decision) = 2 then
    case when decision.state = 'release_group' then 'no_edition_known'
         when decision.no_matching_edition then 'no_matching_edition'
         when decision.match_quality = 'ambiguous' then 'tracks_not_placed'
         -- Only where nothing else is in doubt: the release itself then stands.
         when decision.certainty_tier is null and library.lacks_release_tracks(decision) then 'missing_tracks'
         else 'incomplete_evidence' end end
$$;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    grant execute on function library.lacks_release_tracks(library.local_album_musicbrainz_releases) to album_haven_app;
  end if;
end $$;

-- Once: the albums that were in no group for this reason alone. As many rows as such albums, each by its key.
select library.sort_album_for_research(decision.library_id, decision.album_key)
from library.local_album_musicbrainz_releases decision
where decision.decision_source = 'automatic' and library.lacks_release_tracks(decision)
  and not exists (select 1 from library.album_research_states states
                  where states.library_id = decision.library_id and states.album_key = decision.album_key
                    and states.research_group is not null);
