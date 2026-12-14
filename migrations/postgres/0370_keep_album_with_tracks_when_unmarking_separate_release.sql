-- Owner, 2026-12-09 (item 17, ДДТ "Ремиксы"): un-marking a separate release merges
-- its albums of one artist, title, year and edition. The survivor was the lowest id,
-- so an older, empty row kept under the bare release key took the tracks of the album
-- that held them and that album's id changed. The survivor is now the oldest album
-- that holds tracks or a user decision, the rule the scoped save-time merge follows
-- (scan_cache_persistence._reconcile_semantic_local_albums_sql); with none, the oldest.
-- Everything else in 0035's function is unchanged.

create or replace function library.reconcile_removed_separate_release(
  target_library_id bigint,
  target_release_key text
)
returns void
language plpgsql
as $$
declare
  canonical record;
begin
  perform pg_advisory_xact_lock(
    hashtext('album-haven:local-inventory-publication')
  );
  perform pg_advisory_xact_lock(
    hashtextextended(
      'album_haven:semantic-local-album-reconciliation:'
        || target_library_id::text,
      0
    )
  );

  for canonical in
    select
      (array_agg(albums.id order by album_identity.holds_identity desc, albums.id))[1]
        as album_id,
      (array_agg(albums.album_key order by album_identity.holds_identity desc, albums.id))[1]
        as album_key,
      albums.artist_id,
      lower(btrim(albums.title)) as normalized_title,
      albums.release_year,
      lower(btrim(coalesce(albums.metadata ->> 'edition', '')))
        as normalized_edition
    from library.local_albums as albums
    join library.local_artists as artists
      on artists.id = albums.artist_id
     and artists.library_id = albums.library_id
    -- True when the row holds tracks or a user decision: the retirement guards of
    -- music_app/services/empty_local_album_retirement.py without the separate-release
    -- and cover-task key guards (HOLDS_ALBUM_IDENTITY_SQL).
    cross join lateral (
      select (
        exists (
          select 1 from library.local_tracks as track
          where track.album_id = albums.id)
        or coalesce(albums.metadata ->> 'cover_selection_origin', '') = 'user'
        or coalesce(albums.metadata ->> 'cover_selection_provenance', '') = 'explicit'
        or exists (
          select 1 from library.local_album_additional_artworks as artwork
          where artwork.album_id = albums.id)
        or albums.mbid is not null
        or albums.evidence_source is not null
        or albums.mbid_assertion_state not in ('unreviewed', 'missing')
        or exists (
          select 1 from library.local_mbid_assertions as assertion
          where assertion.album_id = albums.id)
        or exists (
          select 1 from app.album_ratings as rating
          where rating.library_id = albums.library_id
            and rating.album_key = albums.album_key)
        or exists (
          select 1 from app.album_disc_ratings as rating
          where rating.library_id = albums.library_id
            and rating.album_key = albums.album_key)
        or exists (
          select 1 from library.local_album_artist_identities as identity
          where identity.library_id = albums.library_id
            and identity.album_key = albums.album_key)
        or exists (
          select 1 from library.manual_versions as version
          where version.library_id = albums.library_id
            and albums.album_key in (version.child_key, version.parent_key))
        or exists (
          select 1 from library.ignored_versions as ignored
          where ignored.library_id = albums.library_id
            and ignored.version_key = albums.album_key)
      ) as holds_identity
    ) as album_identity
    where albums.library_id = target_library_id
      and target_release_key = concat_ws(
            '::',
            lower(
              btrim(
                coalesce(
                  nullif(btrim(albums.metadata ->> 'album_artist'), ''),
                  artists.name,
                  ''
                )
              )
            ),
            lower(btrim(albums.title)),
            nullif(
              lower(btrim(coalesce(albums.metadata ->> 'edition', ''))),
              ''
            )
          )
    group by
      albums.artist_id,
      lower(btrim(albums.title)),
      albums.release_year,
      lower(btrim(coalesce(albums.metadata ->> 'edition', '')))
    having count(*) > 1
  loop
    perform albums.id
    from library.local_albums as albums
    where albums.library_id = target_library_id
      and albums.artist_id = canonical.artist_id
      and lower(btrim(albums.title)) = canonical.normalized_title
      and albums.release_year is not distinct from canonical.release_year
      and lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) =
          canonical.normalized_edition
    order by albums.id
    for update;

    with semantic_album_members as (
      select albums.id as album_id
      from library.local_albums as albums
      where albums.library_id = target_library_id
        and albums.artist_id = canonical.artist_id
        and lower(btrim(albums.title)) = canonical.normalized_title
        and albums.release_year is not distinct from canonical.release_year
        and lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) =
            canonical.normalized_edition
    ),
    metadata_candidates as (
      select
        members.album_id,
        metadata_entry.key,
        metadata_entry.value,
        case
          when metadata_entry.value = 'null'::jsonb then false
          when jsonb_typeof(metadata_entry.value) = 'string'
            then nullif(btrim(metadata_entry.value #>> '{}'), '') is not null
          when jsonb_typeof(metadata_entry.value) = 'array'
            then metadata_entry.value <> '[]'::jsonb
          when jsonb_typeof(metadata_entry.value) = 'object'
            then metadata_entry.value <> '{}'::jsonb
          else true
        end as value_is_meaningful
      from semantic_album_members as members
      join library.local_albums as albums on albums.id = members.album_id
      cross join lateral jsonb_each(
        coalesce(albums.metadata, '{}'::jsonb)
      ) as metadata_entry
    ),
    metadata_values as (
      select
        metadata_candidates.key,
        metadata_candidates.value,
        row_number() over (
          partition by metadata_candidates.key
          order by
            (
              metadata_candidates.album_id = canonical.album_id
              and metadata_candidates.value_is_meaningful
            ) desc,
            metadata_candidates.value_is_meaningful desc,
            (
              metadata_candidates.album_id = canonical.album_id
            ) desc,
            metadata_candidates.album_id
        ) as preference
      from metadata_candidates
    ),
    merged_metadata as (
      select jsonb_object_agg(key, value) as metadata
      from metadata_values
      where preference = 1
    ),
    merged_projection as (
      select
        (
          array_agg(
            nullif(btrim(albums.cover_path), '')
            order by
              (
                members.album_id = canonical.album_id
                and nullif(btrim(albums.cover_path), '') is not null
              ) desc,
              (nullif(btrim(albums.cover_path), '') is not null) desc,
              members.album_id
          )
        )[1] as cover_path,
        min(albums.first_seen_at) as first_seen_at,
        max(albums.last_seen_at) as last_seen_at,
        (
          array_agg(
            members.album_id
            order by
              (albums.mbid is not null) desc,
              (albums.mbid_assertion_state <> 'unreviewed') desc,
              albums.evidence_confidence desc nulls last,
              (members.album_id = canonical.album_id) desc,
              (albums.evidence_source is not null) desc,
              members.album_id
          )
        )[1] as best_evidence_album_id
      from semantic_album_members as members
      join library.local_albums as albums on albums.id = members.album_id
    )
    update library.local_albums as survivor
    set
      cover_path = merged_projection.cover_path,
      first_seen_at = merged_projection.first_seen_at,
      last_seen_at = merged_projection.last_seen_at,
      mbid = best_evidence.mbid,
      mbid_assertion_state = best_evidence.mbid_assertion_state,
      evidence_source = best_evidence.evidence_source,
      evidence_confidence = best_evidence.evidence_confidence,
      mbid_assertion_migration_run_id =
        best_evidence.mbid_assertion_migration_run_id,
      mbid_assertion_scan_run_ref =
        best_evidence.mbid_assertion_scan_run_ref,
      metadata = coalesce(merged_metadata.metadata, survivor.metadata)
    from merged_projection
    cross join merged_metadata
    join library.local_albums as best_evidence
      on best_evidence.id = merged_projection.best_evidence_album_id
    where survivor.id = canonical.album_id;

    drop table if exists pg_temp.semantic_album_candidates;
    create temporary table semantic_album_candidates (
      redundant_album_id bigint primary key,
      canonical_album_id bigint not null,
      library_id bigint not null,
      redundant_album_key text not null,
      canonical_album_key text not null
    ) on commit drop;

    insert into semantic_album_candidates (
      redundant_album_id,
      canonical_album_id,
      library_id,
      redundant_album_key,
      canonical_album_key
    )
    select
      albums.id,
      canonical.album_id,
      albums.library_id,
      albums.album_key,
      canonical.album_key
    from library.local_albums as albums
    where albums.library_id = target_library_id
      and albums.artist_id = canonical.artist_id
      and lower(btrim(albums.title)) = canonical.normalized_title
      and albums.release_year is not distinct from canonical.release_year
      and lower(btrim(coalesce(albums.metadata ->> 'edition', ''))) =
          canonical.normalized_edition
      and albums.id <> canonical.album_id;

    insert into app.album_ratings (
      account_id,
      library_id,
      album_key,
      rating,
      provenance,
      created_at,
      updated_at,
      metadata
    )
    select distinct on (
      app.album_ratings.account_id,
      semantic_album_candidates.library_id,
      semantic_album_candidates.canonical_album_key
    )
      app.album_ratings.account_id,
      semantic_album_candidates.library_id,
      semantic_album_candidates.canonical_album_key,
      app.album_ratings.rating,
      app.album_ratings.provenance,
      app.album_ratings.created_at,
      app.album_ratings.updated_at,
      app.album_ratings.metadata
    from semantic_album_candidates
    join app.album_ratings
      on app.album_ratings.library_id = semantic_album_candidates.library_id
     and app.album_ratings.album_key =
         semantic_album_candidates.redundant_album_key
    order by
      app.album_ratings.account_id,
      semantic_album_candidates.library_id,
      semantic_album_candidates.canonical_album_key,
      (app.album_ratings.rating is not null) desc,
      app.album_ratings.updated_at desc,
      semantic_album_candidates.redundant_album_id
    on conflict (account_id, library_id, album_key) do update
    set
      rating = coalesce(app.album_ratings.rating, excluded.rating),
      provenance = case
        when app.album_ratings.rating is null and excluded.rating is not null
          then excluded.provenance
        else app.album_ratings.provenance
      end,
      created_at = least(app.album_ratings.created_at, excluded.created_at),
      updated_at = greatest(app.album_ratings.updated_at, excluded.updated_at),
      metadata = excluded.metadata || app.album_ratings.metadata;

    delete from app.album_ratings
    using semantic_album_candidates
    where app.album_ratings.library_id = semantic_album_candidates.library_id
      and app.album_ratings.album_key =
          semantic_album_candidates.redundant_album_key;

    insert into library.local_album_featured_artists (
      library_id,
      album_id,
      artist_id,
      featured_kind,
      first_seen_at,
      last_seen_at,
      metadata
    )
    select distinct on (
      library.local_album_featured_artists.library_id,
      semantic_album_candidates.canonical_album_id,
      library.local_album_featured_artists.artist_id,
      library.local_album_featured_artists.featured_kind
    )
      library.local_album_featured_artists.library_id,
      semantic_album_candidates.canonical_album_id,
      library.local_album_featured_artists.artist_id,
      library.local_album_featured_artists.featured_kind,
      library.local_album_featured_artists.first_seen_at,
      library.local_album_featured_artists.last_seen_at,
      library.local_album_featured_artists.metadata
    from semantic_album_candidates
    join library.local_album_featured_artists
      on library.local_album_featured_artists.album_id =
         semantic_album_candidates.redundant_album_id
    order by
      library.local_album_featured_artists.library_id,
      semantic_album_candidates.canonical_album_id,
      library.local_album_featured_artists.artist_id,
      library.local_album_featured_artists.featured_kind,
      library.local_album_featured_artists.last_seen_at desc,
      semantic_album_candidates.redundant_album_id
    on conflict (library_id, album_id, artist_id, featured_kind) do update
    set
      first_seen_at = least(
        library.local_album_featured_artists.first_seen_at,
        excluded.first_seen_at
      ),
      last_seen_at = greatest(
        library.local_album_featured_artists.last_seen_at,
        excluded.last_seen_at
      ),
      metadata = excluded.metadata
        || library.local_album_featured_artists.metadata;

    delete from library.local_album_featured_artists
    using semantic_album_candidates
    where library.local_album_featured_artists.album_id =
          semantic_album_candidates.redundant_album_id;

    update library.local_mbid_assertions
    set
      album_id = semantic_album_candidates.canonical_album_id,
      target_key = case
        when library.local_mbid_assertions.target_kind = 'album'
          then semantic_album_candidates.canonical_album_key
        else library.local_mbid_assertions.target_key
      end
    from semantic_album_candidates
    where library.local_mbid_assertions.album_id =
          semantic_album_candidates.redundant_album_id;

    insert into library.ignored_versions (
      library_id,
      version_key,
      created_at,
      metadata
    )
    select distinct on (
      library.ignored_versions.library_id,
      semantic_album_candidates.canonical_album_key
    )
      library.ignored_versions.library_id,
      semantic_album_candidates.canonical_album_key,
      library.ignored_versions.created_at,
      library.ignored_versions.metadata
    from semantic_album_candidates
    join library.ignored_versions
      on library.ignored_versions.library_id =
         semantic_album_candidates.library_id
     and library.ignored_versions.version_key =
         semantic_album_candidates.redundant_album_key
    order by
      library.ignored_versions.library_id,
      semantic_album_candidates.canonical_album_key,
      library.ignored_versions.created_at
    on conflict (library_id, version_key) do update
    set
      created_at = least(
        library.ignored_versions.created_at,
        excluded.created_at
      ),
      metadata = excluded.metadata || library.ignored_versions.metadata;

    delete from library.ignored_versions
    using semantic_album_candidates
    where library.ignored_versions.library_id =
          semantic_album_candidates.library_id
      and library.ignored_versions.version_key =
          semantic_album_candidates.redundant_album_key;

    insert into library.manual_versions (
      library_id,
      child_key,
      parent_key,
      created_at,
      updated_at,
      metadata
    )
    select distinct on (
      mapped_version.library_id,
      mapped_version.child_key
    )
      mapped_version.library_id,
      mapped_version.child_key,
      mapped_version.parent_key,
      mapped_version.created_at,
      mapped_version.updated_at,
      mapped_version.metadata
    from (
      select
        library.manual_versions.library_id,
        coalesce(
          child_candidate.canonical_album_key,
          library.manual_versions.child_key
        ) as child_key,
        coalesce(
          parent_candidate.canonical_album_key,
          library.manual_versions.parent_key
        ) as parent_key,
        library.manual_versions.child_key as original_child_key,
        library.manual_versions.created_at,
        library.manual_versions.updated_at,
        library.manual_versions.metadata
      from library.manual_versions
      left join semantic_album_candidates as child_candidate
        on child_candidate.library_id = library.manual_versions.library_id
       and child_candidate.redundant_album_key =
           library.manual_versions.child_key
      left join semantic_album_candidates as parent_candidate
        on parent_candidate.library_id = library.manual_versions.library_id
       and parent_candidate.redundant_album_key =
           library.manual_versions.parent_key
      where child_candidate.redundant_album_id is not null
         or parent_candidate.redundant_album_id is not null
    ) as mapped_version
    where mapped_version.child_key <> mapped_version.parent_key
    order by
      mapped_version.library_id,
      mapped_version.child_key,
      (mapped_version.original_child_key = mapped_version.child_key) desc,
      mapped_version.updated_at desc
    on conflict (library_id, child_key) do update
    set
      parent_key = excluded.parent_key,
      created_at = least(
        library.manual_versions.created_at,
        excluded.created_at
      ),
      updated_at = greatest(
        library.manual_versions.updated_at,
        excluded.updated_at
      ),
      metadata = excluded.metadata || library.manual_versions.metadata;

    delete from library.manual_versions
    using semantic_album_candidates
    where library.manual_versions.library_id =
          semantic_album_candidates.library_id
      and (
        library.manual_versions.child_key =
          semantic_album_candidates.redundant_album_key
        or library.manual_versions.parent_key =
          semantic_album_candidates.redundant_album_key
      );

    update ops.cover_lookup_tasks
    set album_key = semantic_album_candidates.canonical_album_key
    from semantic_album_candidates
    where ops.cover_lookup_tasks.library_id =
          semantic_album_candidates.library_id
      and ops.cover_lookup_tasks.album_key =
          semantic_album_candidates.redundant_album_key;

    update library.local_tracks
    set album_id = semantic_album_candidates.canonical_album_id
    from semantic_album_candidates
    where library.local_tracks.album_id =
          semantic_album_candidates.redundant_album_id;

    delete from library.local_albums
    using semantic_album_candidates
    where library.local_albums.id =
          semantic_album_candidates.redundant_album_id;

    drop table if exists pg_temp.semantic_album_candidates;
  end loop;
end;
$$;
