-- Gives the named album the state sandbox1 had (owner, 2026-12-09, ДДТ "Ремиксы"): its release is kept
-- separate (source runtime_scan_cache, as a year save writes it), the album with its tracks, featured
-- artists and ratings lives under "<release>::year::<year>", and the older row keeps the bare release key
-- with no tracks and no decision. Run with the app stopped; it prints the two album ids, oldest first.
begin;

select albums.id as bare_album_id,
       albums.library_id,
       albums.album_key as release_key,
       albums.album_key || '::year::' || albums.release_year as year_album_key
from library.local_albums as albums
join library.local_artists as artists
  on artists.id = albums.artist_id
 and artists.library_id = albums.library_id
where artists.name = convert_from(decode(:'artist_b64', 'base64'), 'UTF8')
  and albums.title = convert_from(decode(:'album_b64', 'base64'), 'UTF8')
  and albums.release_year is not null
  and albums.album_key = concat_ws(
        '::',
        lower(btrim(coalesce(nullif(btrim(albums.metadata ->> 'album_artist'), ''), artists.name, ''))),
        lower(btrim(albums.title)),
        nullif(lower(btrim(coalesce(albums.metadata ->> 'edition', ''))), '')
      )
\gset

insert into library.separate_releases (library_id, release_key, metadata)
values (:library_id, :'release_key', jsonb_build_object('source', 'runtime_scan_cache'));

-- The year album: a copy of the bare row under the year key.
select string_agg(quote_ident(column_name), ', ' order by ordinal_position) as album_columns
from information_schema.columns
where table_schema = 'library' and table_name = 'local_albums'
  and column_name not in ('id', 'album_key', 'semantic_identity_discriminator')
  and is_generated = 'NEVER' and is_identity = 'NO'
\gset
insert into library.local_albums (album_key, :album_columns)
select :'year_album_key', :album_columns
from library.local_albums
where id = :bare_album_id
returning id as year_album_id
\gset

select string_agg(quote_ident(column_name), ', ' order by ordinal_position) as featured_columns
from information_schema.columns
where table_schema = 'library' and table_name = 'local_album_featured_artists'
  and column_name not in ('id', 'album_id')
  and is_generated = 'NEVER' and is_identity = 'NO'
\gset
insert into library.local_album_featured_artists (album_id, :featured_columns)
select :year_album_id, :featured_columns
from library.local_album_featured_artists
where album_id = :bare_album_id;

update library.local_tracks set album_id = :year_album_id where album_id = :bare_album_id;
update app.album_ratings set album_key = :'year_album_key'
where library_id = :library_id and album_key = :'release_key';
update app.album_disc_ratings set album_key = :'year_album_key'
where library_id = :library_id and album_key = :'release_key';

select json_build_object('album_ids', json_build_array(:bare_album_id, :year_album_id))::text;
commit;
