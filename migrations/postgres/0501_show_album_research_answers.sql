-- depends on: 0459_add_musicbrainz_one_file_albums.sql
-- depends on: 0454_mark_editions_musicbrainz_lacks_for_problematic_index.sql
-- depends on: 0500_create_album_research.sql
-- MusicBrainz Delivery 3: where research answers show. Constraints are widened and triggers added; no stored row is
-- changed.
--
-- An album research is not sure of, found nowhere, or says is another one MusicBrainz lacks, lists its label in the
-- Problematic Files index: an answer marks its album when it is written, replaced or no longer current. A release
-- research proposes is a row of the Edits Queue (kind 'research_release', field 'release', waiting for approval): the
-- same change marks the album for the corrections refresh.

-- 0454's body with the research answers (an artist's answer names no album and marks nothing), and with the two inputs
-- 0439 added and 0450 left out: the release decision's diagnostic and the dismissed bonus disc.
create or replace function library.musicbrainz_label_input(watched text, row_value jsonb)
returns jsonb language sql immutable set search_path = pg_catalog as $$
  select case watched
    when 'musicbrainz_contribution_flags' then case when row_value ->> 'target_kind' = 'album'
      then jsonb_build_array(row_value -> 'source', row_value -> 'reason') end
    when 'local_album_musicbrainz_leftovers' then jsonb_build_array(row_value -> 'folder', row_value -> 'outcome')
    when 'local_album_musicbrainz_corrections' then jsonb_build_array(
      row_value -> 'correction_count', row_value -> 'auto_count', row_value -> 'review_count',
      row_value -> 'review_whole')
    when 'local_album_musicbrainz_correction_groups' then case when row_value ->> 'section' = 'needed'
      then jsonb_build_array(row_value -> 'grouping') end
    when 'local_album_artist_suggestions' then jsonb_build_array(
      row_value -> 'artist_mbid', row_value -> 'found_count', row_value -> 'sampled_count',
      row_value -> 'folder_album', row_value -> 'favoured')
    when 'local_album_release_unlinks' then jsonb_build_array()
    when 'local_album_musicbrainz_release_suggestions' then jsonb_build_array(
      row_value -> 'rank', row_value -> 'release_group_mbid', row_value -> 'title_agrees',
      row_value -> 'tracks_agree', row_value -> 'track_count')
    when 'local_album_musicbrainz_releases' then case when row_value ->> 'state' = 'release'
      then jsonb_build_array(row_value -> 'release_mbid', row_value -> 'disc_position',
                             row_value -> 'track_pairing', row_value -> 'unpaired_release_positions',
                             row_value -> 'no_matching_edition', row_value -> 'signals', row_value -> 'diagnostic') end
    when 'local_album_tag_exceptions' then case when row_value ->> 'field' = 'bonus_disc'
      then jsonb_build_array(row_value -> 'user_value', row_value -> 'musicbrainz_value') end
    when 'local_album_discogs_lookups' then case
      when row_value ->> 'state' = 'found' or row_value ->> 'mb_needs_update' is not null then jsonb_build_array(
        case when row_value ->> 'state' = 'found' then row_value -> 'discogs_release_id' end,
        row_value -> 'mb_needs_update') end
    when 'local_album_discogs_releases' then jsonb_build_array(row_value -> 'discogs_release_id')
    when 'research_answers' then case when row_value ->> 'is_current' = 'true'
        and (row_value ->> 'verdict' in ('not_sure', 'not_found')
             or row_value ->> 'verdict' = 'not_same' and row_value ->> 'proposed_release_mbid' is null)
      then jsonb_build_array(row_value -> 'verdict', row_value -> 'reason', row_value -> 'check_note',
                             row_value -> 'sources', row_value -> 'replacements') end
    -- 0502's facts: what the "remote info update needed" labels say a provider lacks.
    when 'web_facts' then case when row_value ->> 'musicbrainz_has_at' is null and row_value ->> 'field' <> 'note'
      then jsonb_build_array(row_value -> 'field', row_value -> 'site', row_value -> 'url') end
  end
$$;

do $$
declare operation text;
begin
  foreach operation in array array['insert', 'update', 'delete'] loop
    execute format('drop trigger if exists %I on library.research_answers', 'research_answers_problematic_' || operation);
    execute format(
      'create trigger %I after %s on library.research_answers referencing %s for each statement'
      ' execute function library.mark_musicbrainz_label_albums()',
      'research_answers_problematic_' || operation, operation,
      case operation when 'insert' then 'new table as new_rows'
                     when 'delete' then 'old table as old_rows'
                     else 'old table as old_rows new table as new_rows' end);
  end loop;
end $$;

create or replace function library.mark_research_correction_album()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  insert into library.musicbrainz_correction_refresh_marks (album_id)
  select albums.id from library.local_albums albums
  where albums.library_id = new.library_id and albums.album_key = new.album_key;
  return null;
end $$;
revoke all on function library.mark_research_correction_album() from public;

-- Only an answer that proposes a release has a row to add or take away.
drop trigger if exists research_answers_correction_insert on library.research_answers;
create trigger research_answers_correction_insert
  after insert on library.research_answers
  for each row when (new.proposed_release_mbid is not null and new.is_current)
  execute function library.mark_research_correction_album();
drop trigger if exists research_answers_correction_update on library.research_answers;
create trigger research_answers_correction_update
  after update on library.research_answers
  for each row when ((case when old.is_current then old.proposed_release_mbid end)
                     is distinct from (case when new.is_current then new.proposed_release_mbid end))
  execute function library.mark_research_correction_album();

-- Each check keeps what it already allows, whichever migrations ran before, and allows this value too.
do $$
declare wanted record; present text;
begin
  for wanted in select * from (values
      ('library.local_album_musicbrainz_correction_rows', 'local_album_musicbrainz_correction_rows_kind_check',
       'kind', 'research_release'),
      ('library.local_album_musicbrainz_correction_rows', 'local_album_musicbrainz_correction_rows_field_check',
       'field', 'release'),
      ('library.local_album_tag_exceptions', 'local_album_tag_exceptions_field_check', 'field', 'release')
    ) as checks(relation, constraint_name, column_name, added)
  loop
    select pg_get_expr(conbin, conrelid) into present from pg_constraint
    where conrelid = wanted.relation::regclass and conname = wanted.constraint_name;
    if present is null then
      raise exception '% is missing', wanted.constraint_name;
    end if;
    if position(quote_literal(wanted.added) in present) = 0 then
      execute format('alter table %s drop constraint %I, add constraint %I check ((%s) or %I = %L)',
                     wanted.relation, wanted.constraint_name, wanted.constraint_name, present, wanted.column_name, wanted.added);
    end if;
  end loop;
end $$;
