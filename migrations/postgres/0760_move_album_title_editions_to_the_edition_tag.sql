-- depends on: 0493_recheck_albums_for_version_part_and_capital_rules.sql
-- MusicBrainz Delivery 2: compare rules version 14. An edition an album's title names ("Deluxe Edition", "2011
-- Remaster") moves to its edition tag, as a correction row of its own beside the title's.
--
-- 1. A correction row, a kept change and a recorded tag write may name the edition; local_albums.corrected_edition holds
--    the shown one until it is written, as corrected_title does. A row that is shown_only is never written to files: a
--    CUE sheet has no field for an edition.
-- 2. An album whose edition tag changes is compared again, as one whose title does (0260, 0404).
-- 3. Only an album whose title, release title or stored title correction may name an edition is marked to be compared
--    again, as one run per library (0456). The comparison itself decides; the words here only find the albums.
-- No tag, decision or correction row is changed here.
-- Rollback: remove the rows whose field is 'edition' from the three tables, drop the two triggers and the two columns.

alter table library.local_albums add column if not exists corrected_edition text;
alter table library.local_album_musicbrainz_correction_rows
  add column if not exists shown_only boolean not null default false;

-- Each check keeps what it already allows, whichever migrations ran before, and allows this field too.
do $$
declare wanted record; present text;
begin
  for wanted in select * from (values
      ('library.local_album_musicbrainz_correction_rows', 'local_album_musicbrainz_correction_rows_field_check'),
      ('library.local_album_tag_exceptions', 'local_album_tag_exceptions_field_check'),
      ('library.musicbrainz_tag_write_fields', 'musicbrainz_tag_write_fields_field_check')
    ) as checks(relation, constraint_name)
  loop
    select pg_get_expr(conbin, conrelid) into present from pg_constraint
    where conrelid = wanted.relation::regclass and conname = wanted.constraint_name;
    if present is null then
      raise exception '% is missing', wanted.constraint_name;
    end if;
    if position(quote_literal('edition') in present) = 0 then
      execute format('alter table %s drop constraint %I, add constraint %I check ((%s) or field = %L)',
                     wanted.relation, wanted.constraint_name, wanted.constraint_name, present, 'edition');
    end if;
  end loop;
end $$;

drop trigger if exists musicbrainz_correction_album_edition_update on library.local_albums;
create trigger musicbrainz_correction_album_edition_update
  after update of metadata on library.local_albums
  for each row when ((old.metadata ->> 'edition') is distinct from (new.metadata ->> 'edition'))
  execute function library.mark_musicbrainz_correction_album();

drop trigger if exists discogs_correction_album_edition_update on library.local_albums;
create trigger discogs_correction_album_edition_update
  after update of metadata on library.local_albums
  for each row when ((old.metadata ->> 'edition') is distinct from (new.metadata ->> 'edition'))
  execute function library.mark_discogs_correction_album();

do $runs$
declare
  words constant text := '\m(re-?master(s|ed)?|deluxe|limited|anniversary|expanded|re-?issued?|editions?|ремастер\w*|юбилейн\w*|(пере)?издани\w*)\M';
  library bigint;
  run bigint;
  marked bigint;
begin
  for library in select id from library.libraries order by id loop
    insert into library.musicbrainz_correction_refresh_runs (library_id, reason)
    values (library, 'rules-14') returning id into run;
    insert into library.musicbrainz_correction_refresh_marks (album_id, run_id)
    select albums.id, run
    from library.local_album_musicbrainz_corrections stored
    join library.local_albums albums
      on albums.library_id = stored.library_id and albums.album_key = stored.album_key
    left join integration.musicbrainz_releases releases on releases.mbid = stored.release_mbid
    where stored.library_id = library
      and (concat_ws(' ', albums.title, releases.title) collate "und-x-icu" ~* words
           or exists (select 1 from library.local_album_musicbrainz_correction_rows correction
                      where correction.library_id = stored.library_id and correction.album_key = stored.album_key
                        and correction.field = 'album' and correction.proposed_value collate "und-x-icu" ~* words));
    get diagnostics marked = row_count;
    update library.musicbrainz_correction_refresh_runs
    set total_albums = marked, completed_at = case when marked = 0 then now() end
    where id = run;
  end loop;
end
$runs$;
