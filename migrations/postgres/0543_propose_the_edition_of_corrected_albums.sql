-- depends on: 0542_compare_discogs_albums_by_the_shared_title_rules.sql
-- MusicBrainz Delivery 4: the edition words that leave an album's title ("Deluxe Edition") are proposed for the
-- files' edition tag.
--
-- An 'edition' row of the Edits Queue holds the proposed value, writes the existing tag and is undone like the album's
-- other own fields. No column and no table is added, and no stored row changes here.

-- Each check keeps what it already allows, whichever migrations ran before, and allows this field too (as 0501).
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

-- What the comparison newly reads marks its albums, through 0404's function: how much Discogs knows of a release
-- (its date, country and formats), and an album's own edition.
drop trigger if exists discogs_correction_release_update on integration.discogs_releases;
create trigger discogs_correction_release_update
  after update of title, tracks, artists, released, country, formats on integration.discogs_releases
  for each row when ((old.title, old.tracks, old.artists, old.released, old.country, old.formats)
    is distinct from (new.title, new.tracks, new.artists, new.released, new.country, new.formats))
  execute function library.mark_discogs_correction_album();

drop trigger if exists discogs_correction_album_edition_update on library.local_albums;
create trigger discogs_correction_album_edition_update
  after update of metadata on library.local_albums
  for each row when ((old.metadata ->> 'edition') is distinct from (new.metadata ->> 'edition'))
  execute function library.mark_discogs_correction_album();
