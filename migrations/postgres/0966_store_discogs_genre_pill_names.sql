-- depends on: 0412_create_musicbrainz_genre_catalog.sql
-- 0966_store_discogs_genre_pill_names.sql
-- An album's card shows its Discogs release's genres before its artist's genre. The names a card shows for a Discogs
-- release are stored on the release's row, so a card reads them by key and maps nothing itself: written when the
-- release is stored or read again, and by the explicit genre list refresh.
--
-- integration.discogs_genre_pill_names is the one place that says which names show and how they are spelled:
--   styles first, in Discogs' order, then the broad genres;
--   a broad genre that names several at once (it holds a comma) is left out when the release has styles, and shows
--   as one name, never split, when it has none;
--   a name the stored MusicBrainz genre list or its aliases know takes that genre's name; any other is lowered, as
--   MusicBrainz spells its genres, so one card never mixes capitals;
--   each name once, at most 20.
--
-- Additive: one column and one function. The fill below writes each stored release once (a release per matched
-- album at most), from its own row. Records no user choice. Rollback: drop the column and the function.

create or replace function integration.discogs_genre_pill_names(genres text[], styles text[])
returns text[] language sql stable parallel safe as $$
  select coalesce(array(
    select min(mapped.name)
    from (
      select coalesce(
               integration.musicbrainz_official_genre(named.name),
               (select known.name
                from integration.musicbrainz_genre_aliases aliases
                join integration.musicbrainz_genres known on known.mbid = aliases.genre_mbid
                where aliases.normal_form = integration.musicbrainz_tag_normal_form(named.name)
                order by known.name limit 1),
               lower(btrim(named.name))) as name,
             named.source, named.position
      from (
        select style.name, 0 as source, style.position
        from unnest(coalesce(styles, '{}'::text[])) with ordinality as style(name, position)
        union all
        select broad.name, 1, broad.position
        from unnest(coalesce(genres, '{}'::text[])) with ordinality as broad(name, position)
        where broad.name not like '%,%'
           or not exists (select 1 from unnest(coalesce(styles, '{}'::text[])) as style(name)
                          where btrim(style.name) <> '')
      ) named
      where btrim(named.name) <> ''
    ) mapped
    group by lower(mapped.name)
    order by min(mapped.source), min(mapped.position)
    limit 20
  ), '{}'::text[])
$$;

alter table integration.discogs_releases
  add column if not exists genre_pill_names text[] not null default '{}'::text[];

update integration.discogs_releases
set genre_pill_names = integration.discogs_genre_pill_names(genres, styles)
where cardinality(genres || styles) > 0
  and genre_pill_names is distinct from integration.discogs_genre_pill_names(genres, styles);
