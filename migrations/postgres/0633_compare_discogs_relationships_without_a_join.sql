-- depends on: 0623_follow_artist_family_in_duplicate_check.sql
-- MusicBrainz Delivery 7: the trigger that follows what a Discogs page lists joined the rows of an update before and
-- after it. A session keeps the plan of its first such update; made for one row, that plan compares every old row with
-- every new one from then on, and a page read again updates up to 600 rows. The rest of the function is 0623's.
-- Rollback: create the function again as 0623 has it.

create or replace function library.discogs_family_relationships_changed()
returns trigger language plpgsql set search_path = pg_catalog as $$
declare
  changed bigint[];
begin
  if TG_OP = 'INSERT' then
    select array_agg(distinct ends.id) into changed from new_relationships as listed
      cross join lateral (values (listed.discogs_artist_id), (listed.related_discogs_artist_id)) as ends(id);
  elsif TG_OP = 'DELETE' then
    select array_agg(distinct ends.id) into changed from old_relationships as listed
      cross join lateral (values (listed.discogs_artist_id), (listed.related_discogs_artist_id)) as ends(id);
  else
    -- Two sets compared, not joined: whatever the kept plan was made for, each table is read once.
    select array_agg(distinct ends.id) into changed from (
      select discogs_artist_id, kind, related_discogs_artist_id, active from new_relationships
      except
      select discogs_artist_id, kind, related_discogs_artist_id, active from old_relationships
    ) as listed
      cross join lateral (values (listed.discogs_artist_id), (listed.related_discogs_artist_id)) as ends(id);
  end if;
  if changed is not null then
    perform library.queue_discogs_family_links(changed);
  end if;
  return null;
end;
$$;
