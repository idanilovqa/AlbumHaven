-- depends on: 0293_create_cover_provider_cache.sql
-- Additive: when each cover provider answer stops being used, so expired rows can be pruned in
-- small batches. Null means kept until replaced (found covers, MusicBrainz release lists).
-- Cover Art Archive results expire 6 hours after they were fetched and "not found" answers after
-- 30 days, the longest any reader trusts them; readers still apply their own limits. The partial
-- index holds only rows that can expire, so the prune never reads live rows. Rows are derived
-- provider data and hold no user choice. Rollback leaves the column and index unused.
alter table library.cover_provider_cache_entries add column if not exists expires_at timestamptz;

create index if not exists cover_provider_cache_entries_expires_at_idx
  on library.cover_provider_cache_entries (expires_at)
  where expires_at is not null;

-- Backfill from the time stored in each payload, walking the primary key in batches so no
-- statement reads more than one batch. Only rows that can expire and have no expiry yet are
-- written. A payload without a numeric time is never trusted by readers, so it expires at once;
-- the time is clamped so a malformed value cannot fail the migration.
do $$
declare
  last_key text := '';
  batch_last_key text;
begin
  loop
    select max(batch.cache_key) into batch_last_key
    from (
      select cache_key from library.cover_provider_cache_entries
      where cache_key > last_key
      order by cache_key
      limit 5000
    ) as batch;
    exit when batch_last_key is null;

    update library.cover_provider_cache_entries
    set expires_at = to_timestamp(
          case when jsonb_typeof(payload -> 'updated_at') = 'number'
            then least(greatest((payload ->> 'updated_at')::double precision, 0), 32503680000)
            else 0
          end
        ) + case when cache_key like 'caa-results::%' then interval '6 hours' else interval '30 days' end
    where cache_key > last_key
      and cache_key <= batch_last_key
      and expires_at is null
      and (cache_key like 'caa-results::%' or payload -> 'missing' = 'true'::jsonb);

    last_key := batch_last_key;
  end loop;
end $$;
