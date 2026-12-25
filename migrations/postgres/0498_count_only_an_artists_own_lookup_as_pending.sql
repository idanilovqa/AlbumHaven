-- depends on: 0369_count_musicbrainz_artist_present_albums.sql
-- An artist is "pending" while its own MusicBrainz lookup waits or runs. 0369 counted every job of the artist, so a
-- matched artist was listed as needing attention while only its albums were compared or Discogs was asked. Both
-- functions are 0369's with the job kind named; a job of another kind no longer recounts its artist.
-- The artist's albums and their tracks are also read by the artist's and the album's own keys: on a database without
-- statistics the planner could take the index on the library instead ("+ 0" leaves it none) and read every album.
-- Rollback: re-run 0369's two functions.

create or replace function library.refresh_musicbrainz_artist_attention(p_library_id bigint, p_artist_id bigint)
returns void language plpgsql security definer set search_path = pg_catalog as $$
declare
  v_name text;
  v_album_count integer;
  v_present_album_count integer;
  v_problem_id bigint;
  v_problem_reason text;
  v_pending boolean;
begin
  if p_library_id is null or p_artist_id is null then
    return;
  end if;
  select artists.name into v_name
  from library.local_artists artists
  where artists.id = p_artist_id and artists.library_id = p_library_id;
  if not found then
    delete from library.musicbrainz_artist_attention attention
    where attention.library_id = p_library_id and attention.local_artist_id = p_artist_id;
    return;
  end if;
  insert into library.musicbrainz_artist_attention (library_id, local_artist_id, artist_name)
  values (p_library_id, p_artist_id, v_name)
  on conflict (library_id, local_artist_id) do nothing;
  perform 1 from library.musicbrainz_artist_attention attention
  where attention.library_id = p_library_id and attention.local_artist_id = p_artist_id
  for update;

  select artists.name into v_name
  from library.local_artists artists
  where artists.id = p_artist_id and artists.library_id = p_library_id;
  select count(*)::integer,
         (count(*) filter (where exists (
           select 1 from library.local_tracks tracks
           where tracks.library_id + 0 = albums.library_id and tracks.album_id = albums.id)))::integer
    into v_album_count, v_present_album_count
  from library.local_albums albums
  where albums.library_id + 0 = p_library_id and albums.artist_id = p_artist_id;
  select problems.id, problems.reason_code into v_problem_id, v_problem_reason
  from library.metadata_enrichment_problems problems
  where problems.library_id = p_library_id
    and problems.local_artist_id = p_artist_id
    and problems.target_kind = 'artist'
    and problems.lifecycle_state = 'active'
  order by problems.last_observed_at desc, problems.id desc
  limit 1;
  v_pending := v_problem_id is null and exists (
    select 1 from ops.metadata_enrichment_jobs jobs
    where jobs.library_id = p_library_id
      and jobs.local_artist_id = p_artist_id
      and jobs.target_kind = 'artist'
      and jobs.job_kind = 'musicbrainz_artist_enrichment'
      and jobs.state in ('queued', 'leased', 'retry_wait'));

  update library.musicbrainz_artist_attention attention
  set artist_name = v_name,
      album_count = v_album_count,
      present_album_count = v_present_album_count,
      problem_occurrence_id = v_problem_id,
      problem_reason_code = v_problem_reason,
      pending = v_pending,
      changed_xid = case
        when (attention.artist_name, attention.present_album_count > 0, attention.problem_occurrence_id,
              attention.problem_reason_code, attention.pending)
          is distinct from (v_name, v_present_album_count > 0, v_problem_id, v_problem_reason, v_pending)
        then pg_current_xact_id()
        else attention.changed_xid
      end
  where attention.library_id = p_library_id
    and attention.local_artist_id = p_artist_id
    and (attention.artist_name, attention.album_count, attention.present_album_count, attention.problem_occurrence_id,
         attention.problem_reason_code, attention.pending)
      is distinct from (v_name, v_album_count, v_present_album_count, v_problem_id, v_problem_reason, v_pending);
end $$;

create or replace function library.capture_musicbrainz_attention_job_changes()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
declare selected record;
begin
  if tg_op = 'INSERT' then
    for selected in
      select distinct library_id, local_artist_id from attention_new_jobs
      where local_artist_id is not null and job_kind = 'musicbrainz_artist_enrichment' order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.local_artist_id); end loop;
  elsif tg_op = 'DELETE' then
    for selected in
      select distinct library_id, local_artist_id from attention_old_jobs
      where local_artist_id is not null and job_kind = 'musicbrainz_artist_enrichment' order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.local_artist_id); end loop;
  else
    for selected in
      with changed as (
        select o.library_id as old_library_id, o.local_artist_id as old_artist_id,
               n.library_id as new_library_id, n.local_artist_id as new_artist_id
        from attention_old_jobs o full join attention_new_jobs n using (id)
        where 'musicbrainz_artist_enrichment' in (o.job_kind, n.job_kind)
          and (o.library_id, o.local_artist_id, o.target_kind, o.job_kind, o.state)
            is distinct from (n.library_id, n.local_artist_id, n.target_kind, n.job_kind, n.state)
      )
      select distinct library_id, artist_id from (
        select old_library_id as library_id, old_artist_id as artist_id from changed
        union all
        select new_library_id, new_artist_id from changed
      ) sides
      where library_id is not null and artist_id is not null
      order by 1, 2
    loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.artist_id); end loop;
  end if;
  return null;
end $$;

-- The artists another kind of job left pending are counted again once, each by key: at most one row per artist with an
-- unfinished job of another kind, and none in a library that never queued one.
do $$
declare selected record;
begin
  for selected in
    select attention.library_id, attention.local_artist_id
    from library.musicbrainz_artist_attention attention
    where attention.pending and not exists (
      select 1 from ops.metadata_enrichment_jobs jobs
      where jobs.library_id = attention.library_id and jobs.local_artist_id = attention.local_artist_id
        and jobs.target_kind = 'artist' and jobs.job_kind = 'musicbrainz_artist_enrichment'
        and jobs.state in ('queued', 'leased', 'retry_wait'))
    order by 1, 2
  loop perform library.refresh_musicbrainz_artist_attention(selected.library_id, selected.local_artist_id); end loop;
end $$;
