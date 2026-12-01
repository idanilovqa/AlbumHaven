-- depends on: 0203_create_track_references.sql
-- Names every track file of the inventory once, so the first pages after deploy need no inserts.
-- It only reads track file paths and writes no other row. Idempotent; files scanned later are
-- named on first use by the application.
insert into library.track_references (library_id, private_path)
select distinct t.library_id, f.private_path
from library.local_track_files f
join library.local_tracks t on t.id = f.track_id
where nullif(btrim(f.private_path), '') is not null
on conflict (library_id, private_path) do nothing;
