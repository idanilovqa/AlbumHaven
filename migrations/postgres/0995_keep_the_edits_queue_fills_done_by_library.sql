-- depends on: 0961_store_edits_queue_states.sql
-- MusicBrainz Delivery 2: whether a library's two one-time fills of the Edits Queue are complete, read by its key.
--
-- The queue's reads asked this of library.musicbrainz_correction_refresh_runs, which holds one row for every
-- refresh of all compared albums and only grows: the reads looked through it for the one finished run. Here a library
-- has one row with both answers, set in the transaction that completes a fill and read by the primary key.
-- The runs stay as they are: they still say how far a fill is.

create table if not exists library.musicbrainz_edits_queue_fills (
  library_id bigint primary key references library.libraries(id) on delete cascade,
  states_ready boolean not null default false,
  flat_ready boolean not null default false
);

comment on table library.musicbrainz_edits_queue_fills is
  'Whether a library''s Edits Queue states (0961) and Flat order are filled, one row a library.';

-- The libraries whose fills are complete already: one row a library, from its finished runs of the two fills.
insert into library.musicbrainz_edits_queue_fills (library_id, states_ready, flat_ready)
select run.library_id, bool_or(run.reason = 'queue-states'), bool_or(run.reason = 'flat-order')
from library.musicbrainz_correction_refresh_runs run
where run.reason in ('queue-states', 'flat-order') and run.completed_at is not null
group by run.library_id
on conflict (library_id) do update
set states_ready = library.musicbrainz_edits_queue_fills.states_ready or excluded.states_ready,
    flat_ready = library.musicbrainz_edits_queue_fills.flat_ready or excluded.flat_ready;

revoke all on table library.musicbrainz_edits_queue_fills from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.musicbrainz_edits_queue_fills to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.musicbrainz_edits_queue_fills to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant select, insert, update, delete on table library.musicbrainz_edits_queue_fills to album_haven_migrator;
  end if;
end
$privileges$;
