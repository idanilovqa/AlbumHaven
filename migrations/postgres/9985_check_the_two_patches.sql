-- depends on: 0985_write_only_the_gallery_rows_that_differ.sql
-- A check of a throwaway branch, never merged: every patch is given to the former function first, in a block that is
-- rolled back, and then to the new one. When anything they store or answer differs, the patch raises.
create or replace function library.zz_patch_former(
  target_library_id bigint, target_scope_key text, expected_generation bigint,
  target_generation bigint, projection_builder_version text, content_revision text,
  scope_state jsonb, affected_album_keys text[], membership_rows jsonb
) returns boolean language plpgsql security definer set search_path = pg_catalog set enable_seqscan = off as $$
declare
  current_generation bigint;
  source_xid xid8;
  baseline library.gallery_membership_headers%rowtype;
  affected_artists text[];
  old_albums bigint;
  old_occurrences bigint;
  new_albums bigint;
  new_occurrences bigint;
  old_artists bigint;
  new_artists bigint;
  changed boolean;
  tree_ready boolean;
  left_blocks bigint[];
  joined_blocks bigint[];
  unbalanced bigint[];
  lowest_sort text[] collate "C";
  lowest_id text collate "C";
  split_blocks bigint[] := '{}';
begin
  if target_library_id is null or expected_generation is null or expected_generation < 0
     or target_generation is null or target_generation < expected_generation
     or target_scope_key is null or target_scope_key !~ '^[0-9a-f]{64}$'
     or content_revision is null or content_revision !~ '^[0-9a-f]{64}$'
     or btrim(coalesce(projection_builder_version,'')) = ''
     or octet_length(projection_builder_version) > 128
     or jsonb_typeof(scope_state) is distinct from 'object'
     or jsonb_typeof(membership_rows) is distinct from 'array'
     or (affected_album_keys is not null and (
       cardinality(affected_album_keys) not between 0 and 65536
       or exists(select 1 from unnest(affected_album_keys) key where key is null or btrim(key)='')))
     or jsonb_array_length(membership_rows) > 2000000
     or pg_column_size(membership_rows) > 268435456 then
    raise exception 'Invalid incremental gallery publication';
  end if;
  if exists (select 1 from jsonb_array_elements(membership_rows) item
      where jsonb_typeof(item) is distinct from 'object'
        or jsonb_typeof(item->'payload') is distinct from 'object'
        or jsonb_typeof(item->'artist_sort') is distinct from 'array'
        or coalesce(item->>'artist_id','') = '' or coalesce(item->>'album_key','') = ''
        or item->>'artist_id' is distinct from item#>>'{payload,artist_id}'
        or item->>'album_key' is distinct from item#>>'{payload,album_key}'
        or (affected_album_keys is not null and not (item->>'album_key' = any(affected_album_keys))))
     or exists (select 1 from jsonb_array_elements(membership_rows) item,
         lateral jsonb_object_keys(item->'payload') field
       where field not in ('artist_id','artist_name','artist_sort_name','album_id','album_key',
         'album_title','album_release_year','featured_kind','missing_album_key',
         'track_count','total_duration_seconds')) then
    raise exception 'Invalid gallery membership item';
  end if;
  if not exists (select 1 from library.libraries l join app.bootstrap_owners b
      on b.account_id=l.owner_account_id where b.owner_key='local-bootstrap-owner'
      and l.id=target_library_id and l.name='Local Library' and l.library_kind='local') then
    raise exception 'Gallery publication is outside bootstrap scope';
  end if;
  select generation, last_invalidation_xid into current_generation, source_xid
    from library.gallery_projection_state where library_id=target_library_id for update;
  if current_generation is distinct from target_generation then return false; end if;
  select * into baseline from library.gallery_membership_headers
    where library_id=target_library_id and scope_key=target_scope_key for update;
  if affected_album_keys is null then
    -- Full seed must represent committed source data, never a partial writer.
    if source_xid=pg_current_xact_id() then return false; end if;
    delete from library.gallery_membership_headers
      where library_id=target_library_id and scope_key=target_scope_key;
    insert into library.gallery_membership_headers
      (library_id,scope_key,source_generation,builder_version,revision,view_state,album_count,occurrence_count,
       artist_count)
      values (target_library_id,target_scope_key,target_generation,projection_builder_version,
       content_revision,scope_state,0,0,0);
    old_albums := 0; old_occurrences := 0;
    changed := true;
  else
    if baseline.library_id is null or baseline.source_generation<>expected_generation
       or baseline.builder_version<>projection_builder_version
       or baseline.view_state<>scope_state then return false; end if;
    -- Detached-track edits can invalidate only the generation marker. Never
    -- acknowledge an empty scope while actual album work remains journaled.
    if cardinality(affected_album_keys)=0 and exists (
      select 1 from library.local_relation_dirty_albums where library_id=target_library_id
    ) then return false; end if;
    select count(distinct album_key),count(*) into old_albums,old_occurrences
      from library.gallery_membership_entries
      where library_id=target_library_id and scope_key=target_scope_key
        and album_key=any(affected_album_keys);
    select exists (
      (select artist_id,album_key,payload from library.gallery_membership_entries
        where library_id=target_library_id and scope_key=target_scope_key
          and album_key=any(affected_album_keys)
       except select item->>'artist_id',item->>'album_key',item->'payload'
         from jsonb_array_elements(membership_rows) item)
      union all
      (select item->>'artist_id',item->>'album_key',item->'payload'
         from jsonb_array_elements(membership_rows) item
       except select artist_id,album_key,payload from library.gallery_membership_entries
         where library_id=target_library_id and scope_key=target_scope_key
           and album_key=any(affected_album_keys))
    ) into changed;
    if not changed then
      update library.gallery_membership_headers set source_generation=target_generation
        where library_id=target_library_id and scope_key=target_scope_key;
      return true;
    end if;
  end if;
  select array_agg(distinct artist_id) into affected_artists from (
    select artist_id from library.gallery_membership_entries
      where library_id=target_library_id and scope_key=target_scope_key
        and album_key=any(affected_album_keys)
    union all select item->>'artist_id' from jsonb_array_elements(membership_rows) item
  ) affected;
  delete from library.gallery_membership_entries
    where library_id=target_library_id and scope_key=target_scope_key
      and album_key=any(affected_album_keys);
  insert into library.gallery_membership_entries
    (library_id,scope_key,artist_id,album_key,artist_sort,artist_display,album_year,album_sort,payload)
    select target_library_id,target_scope_key,item->>'artist_id',item->>'album_key',
      array(select jsonb_array_elements_text(item->'artist_sort')),
      item->>'artist_display',(item->>'album_year')::integer,item->>'album_sort',item->'payload'
    from jsonb_array_elements(membership_rows) item;
  select count(distinct item->>'album_key'),count(*) into new_albums,new_occurrences
    from jsonb_array_elements(membership_rows) item;
  -- One row per artist, as the primary key requires. A patch rewrites only the
  -- affected albums, so after a rename or re-normalization the artist's other
  -- albums can still carry the previous sort; grouping by sort as well emitted
  -- two rows for one artist. The patch's own identity is the current one.
  -- 0374: the affected artists are upserted in place, not deleted and inserted again, and keep their tree block
  -- while their sort is unchanged; only an added or re-sorted artist is placed, by one keyed block lookup, in the
  -- same write. Artists left without entries are deleted. The tree's counts change only for those.
  tree_ready := affected_album_keys is not null and baseline.artist_tree_ready;
  -- A tree emptied by earlier patches starts again with one empty block keyed below every artist ('{}' sorts first).
  if tree_ready and jsonb_array_length(membership_rows) > 0 and not exists (
      select 1 from library.gallery_artist_tree_blocks
      where library_id=target_library_id and scope_key=target_scope_key) then
    insert into library.gallery_artist_tree_upper_blocks
      (library_id,scope_key,upper_block,first_sort,first_artist_id,block_count,artist_count)
      values (target_library_id,target_scope_key,0,'{}','',1,0);
    insert into library.gallery_artist_tree_blocks
      (library_id,scope_key,block_id,upper_block,first_sort,first_artist_id,artist_count)
      values (target_library_id,target_scope_key,0,0,'{}','',0);
  end if;
  -- Split before writing (owner choice 2026-12-11): a block that the arriving artists (added or re-sorted) would
  -- take past 256 is cut first into key ranges of at most 128, counting its staying artists and its arrivals, and
  -- each later range becomes a block whose first key is its first artist. Only its staying artists the patch does
  -- not touch move now, each written once; the write below then places every arrival, by its one keyed lookup,
  -- straight into its range, and re-places the touched artists of a cut block the same way. No new row is written
  -- twice, so a large batch leaves no dead row versions behind.
  if tree_ready then
    with incoming as (
      select distinct on (item->>'artist_id') item->>'artist_id' as artist_id,
        array(select jsonb_array_elements_text(item->'artist_sort')) collate "C" as artist_sort,
        item->>'artist_display' as artist_display
      from jsonb_array_elements(membership_rows) item
      order by item->>'artist_id', item->>'album_key'
    ), fresh as materialized (
      select entry.artist_id,
        coalesce(incoming.artist_sort,min(entry.artist_sort)) as artist_sort,
        min(entry.payload->>'artist_name') as artist_name,
        coalesce(incoming.artist_display,min(entry.artist_display)) as artist_display,count(*) as occurrence_count
      from library.gallery_membership_entries entry
      left join incoming on incoming.artist_id=entry.artist_id
      where entry.library_id=target_library_id and entry.scope_key=target_scope_key
        and entry.artist_id=any(affected_artists)
      group by entry.artist_id,incoming.artist_sort,incoming.artist_display
    ), current as materialized (
      select artist_id, artist_sort, tree_block from library.gallery_membership_artists
      where library_id=target_library_id and scope_key=target_scope_key and artist_id=any(affected_artists)
    ), arriving as materialized (
      select fresh.artist_id, fresh.artist_sort, coalesce(
          (select block.block_id from library.gallery_artist_tree_blocks block
            where block.library_id=target_library_id and block.scope_key=target_scope_key
              and (block.first_sort, block.first_artist_id) <= (fresh.artist_sort, fresh.artist_id collate "C")
            order by block.first_sort desc, block.first_artist_id desc limit 1),
          (select block.block_id from library.gallery_artist_tree_blocks block
            where block.library_id=target_library_id and block.scope_key=target_scope_key
            order by block.first_sort, block.first_artist_id limit 1)) as block_id
      from fresh left join current on current.artist_id=fresh.artist_id
      where current.artist_id is null or current.artist_sort is distinct from fresh.artist_sort
    ), crowded as materialized (
      -- Each arrival's block by key, from the arrivals: as a join a small scope read its blocks with none arriving.
      select block.block_id, block.upper_block
      from (select block_id, count(*) as arrivals from arriving group by block_id) arrived
      cross join lateral (select keyed.block_id, keyed.upper_block, keyed.artist_count
        from library.gallery_artist_tree_blocks keyed
        where keyed.library_id=target_library_id and keyed.scope_key=target_scope_key
          and keyed.block_id=arrived.block_id offset 0) block
      where block.artist_count+arrived.arrivals > 256
    ), members as materialized (
      select artist.tree_block as block_id, artist.artist_id, artist.artist_sort,
        exists (select 1 from current where current.artist_id=artist.artist_id) as touched
      from crowded join library.gallery_membership_artists artist
        on artist.library_id=target_library_id and artist.scope_key=target_scope_key
       and artist.tree_block=crowded.block_id
      where not exists (select 1 from current where current.artist_id=artist.artist_id)
         or exists (select 1 from fresh where fresh.artist_id=artist.artist_id
                      and fresh.artist_sort=artist.artist_sort)
      union all
      select arriving.block_id, arriving.artist_id, arriving.artist_sort, true
      from arriving join crowded on crowded.block_id=arriving.block_id
    ), cut as materialized (
      select members.*, ((row_number() over (partition by block_id order by artist_sort, artist_id collate "C") - 1)
          * ceil(count(*) over (partition by block_id) / 128.0)
          / count(*) over (partition by block_id))::integer as part
      from members
    ), numbered as materialized (
      select parts.block_id, parts.part,
        (select coalesce(max(block_id), -1) from library.gallery_artist_tree_blocks
          where library_id=target_library_id and scope_key=target_scope_key)
          + row_number() over (order by parts.block_id, parts.part) as new_id
      from (select distinct block_id, part from cut where part > 0) parts
    ), created as (
      insert into library.gallery_artist_tree_blocks
        (library_id,scope_key,block_id,upper_block,first_sort,first_artist_id,artist_count)
        select distinct on (cut.block_id, cut.part) target_library_id,target_scope_key,numbered.new_id,
          crowded.upper_block,cut.artist_sort,cut.artist_id,
          count(*) filter (where not cut.touched) over (partition by cut.block_id, cut.part)
        from cut join numbered on numbered.block_id=cut.block_id and numbered.part=cut.part
        join crowded on crowded.block_id=cut.block_id
        order by cut.block_id, cut.part, cut.artist_sort, cut.artist_id collate "C"
    ), moved_out as (
      update library.gallery_membership_artists artist set tree_block=numbered.new_id
        from cut join numbered on numbered.block_id=cut.block_id and numbered.part=cut.part
        where artist.library_id=target_library_id and artist.scope_key=target_scope_key
          and artist.artist_id=cut.artist_id and not cut.touched
    ), shrunk as (
      update library.gallery_artist_tree_blocks block set artist_count=block.artist_count-left_count.artists
        from (select block_id, count(*) as artists from cut where part > 0 and not touched group by block_id) left_count
        where block.library_id=target_library_id and block.scope_key=target_scope_key
          and block.block_id=left_count.block_id
    ), grown as (
      update library.gallery_artist_tree_upper_blocks upper set block_count=upper.block_count+added_count.blocks
        from (select crowded.upper_block, count(*) as blocks from numbered
              join crowded on crowded.block_id=numbered.block_id group by crowded.upper_block) added_count
        where upper.library_id=target_library_id and upper.scope_key=target_scope_key
          and upper.upper_block=added_count.upper_block
    )
    select coalesce(array_agg(block_id), '{}') into split_blocks from crowded;
  end if;
  with incoming as (
    select distinct on (item->>'artist_id') item->>'artist_id' as artist_id,
      array(select jsonb_array_elements_text(item->'artist_sort')) collate "C" as artist_sort,
      item->>'artist_display' as artist_display
    from jsonb_array_elements(membership_rows) item
    order by item->>'artist_id', item->>'album_key'
  ), fresh as materialized (
    select entry.artist_id,
      coalesce(incoming.artist_sort,min(entry.artist_sort)) as artist_sort,
      min(entry.payload->>'artist_name') as artist_name,
      coalesce(incoming.artist_display,min(entry.artist_display)) as artist_display,count(*) as occurrence_count
    from library.gallery_membership_entries entry
    left join incoming on incoming.artist_id=entry.artist_id
    where entry.library_id=target_library_id and entry.scope_key=target_scope_key
      and entry.artist_id=any(affected_artists)
    group by entry.artist_id,incoming.artist_sort,incoming.artist_display
  ), current as materialized (
    select artist_id, artist_sort, tree_block from library.gallery_membership_artists
    where library_id=target_library_id and scope_key=target_scope_key and artist_id=any(affected_artists)
  ), placed as materialized (
    select fresh.*, current.artist_id is null as added,
      current.artist_id is not null and (current.artist_sort is distinct from fresh.artist_sort
        or current.tree_block=any(split_blocks)) as moved,
      current.tree_block as old_block,
      case when not tree_ready then null
        when current.artist_id is not null and current.artist_sort = fresh.artist_sort
          and not current.tree_block=any(split_blocks) then current.tree_block
        else coalesce(
          (select block.block_id from library.gallery_artist_tree_blocks block
            where block.library_id=target_library_id and block.scope_key=target_scope_key
              and (block.first_sort, block.first_artist_id) <= (fresh.artist_sort, fresh.artist_id collate "C")
            order by block.first_sort desc, block.first_artist_id desc limit 1),
          (select block.block_id from library.gallery_artist_tree_blocks block
            where block.library_id=target_library_id and block.scope_key=target_scope_key
            order by block.first_sort, block.first_artist_id limit 1))
      end as tree_block
    from fresh left join current on current.artist_id=fresh.artist_id
  ), removed as (
    -- By key: as `in (select ...)` a small scope plans a semi join over all of the scope's artists.
    delete from library.gallery_membership_artists artist
      where artist.library_id=target_library_id and artist.scope_key=target_scope_key
        and artist.artist_id = any(array(select artist_id from current
          where not exists (select 1 from fresh where fresh.artist_id=current.artist_id)))
      returning artist.tree_block
  ), written as (
    insert into library.gallery_membership_artists
      (library_id,scope_key,artist_id,artist_sort,artist_name,artist_display,occurrence_count,tree_block)
      select target_library_id,target_scope_key,artist_id,artist_sort,artist_name,artist_display,
        occurrence_count,tree_block
      from placed
    on conflict (library_id,scope_key,artist_id) do update set artist_sort=excluded.artist_sort,
      artist_name=excluded.artist_name, artist_display=excluded.artist_display,
      occurrence_count=excluded.occurrence_count, tree_block=excluded.tree_block
  )
  select (select count(*) from removed), (select count(*) from placed where added),
    coalesce((select array_agg(tree_block) from removed where tree_block is not null), '{}')
      || coalesce((select array_agg(old_block) from placed where moved and old_block is not null), '{}'),
    coalesce((select array_agg(tree_block) from placed where (added or moved) and tree_block is not null), '{}'),
    (select artist_sort from placed where (added or moved) and tree_block is not null
      order by artist_sort, artist_id collate "C" limit 1),
    (select artist_id from placed where (added or moved) and tree_block is not null
      order by artist_sort, artist_id collate "C" limit 1)
    into old_artists, new_artists, left_blocks, joined_blocks, lowest_sort, lowest_id;
  if tree_ready and lowest_id is not null then
    -- Placed below every block: the scope's first block (and its upper block) starts at the artist now.
    with first_block as (
      update library.gallery_artist_tree_blocks set first_sort=lowest_sort, first_artist_id=lowest_id
        where library_id=target_library_id and scope_key=target_scope_key
          and block_id=(select block_id from library.gallery_artist_tree_blocks
            where library_id=target_library_id and scope_key=target_scope_key
            order by first_sort, first_artist_id limit 1)
          and (lowest_sort, lowest_id) < (first_sort, first_artist_id)
        returning upper_block
    )
    update library.gallery_artist_tree_upper_blocks set first_sort=lowest_sort, first_artist_id=lowest_id
      where library_id=target_library_id and scope_key=target_scope_key
        and upper_block in (select upper_block from first_block)
        and (lowest_sort, lowest_id) < (first_sort, first_artist_id);
  end if;
  if tree_ready and cardinality(left_blocks) + cardinality(joined_blocks) + cardinality(split_blocks) > 0 then
    with delta as (
      select block, sum(change) as change from (
        select unnest(left_blocks) as block, -1 as change
        union all select unnest(joined_blocks), 1) changes
      group by block having sum(change) <> 0
    ), blocks as (
      update library.gallery_artist_tree_blocks block set artist_count=block.artist_count+delta.change
        from delta
        where block.library_id=target_library_id and block.scope_key=target_scope_key
          and block.block_id=delta.block
        returning block.block_id, block.upper_block, block.artist_count, delta.change
    ), uppers as (
      update library.gallery_artist_tree_upper_blocks upper set artist_count=upper.artist_count+moved.change
        from (select upper_block, sum(change) as change from blocks group by upper_block) moved
        where upper.library_id=target_library_id and upper.scope_key=target_scope_key
          and upper.upper_block=moved.upper_block
    )
    select coalesce(array_agg(block_id) filter (where artist_count > 256 or artist_count < 32), '{}')
      into unbalanced from blocks;
    unbalanced := unbalanced || split_blocks;
    if cardinality(unbalanced) > 0 then
      perform library.rebalance_gallery_artist_tree(target_library_id,target_scope_key,unbalanced);
    end if;
  end if;
  update library.gallery_membership_headers
    set source_generation=target_generation, revision=content_revision,
      album_count=album_count-old_albums+new_albums,
      occurrence_count=occurrence_count-old_occurrences+new_occurrences,
      artist_count=artist_count-old_artists+new_artists
    where library_id=target_library_id and scope_key=target_scope_key;
  if affected_album_keys is null then
    perform library.build_gallery_artist_tree(target_library_id,target_scope_key);
    perform library.bridge_gallery_membership(target_library_id,target_scope_key);
    -- The scope was rewritten whole: refresh the statistics the keyed patches after it plan with.
    analyze library.gallery_membership_headers, library.gallery_membership_entries,
      library.gallery_membership_artists, library.gallery_artist_tree_blocks,
      library.gallery_artist_tree_upper_blocks;
  end if;
  return true;
end;
$$;

create or replace function library.zz_patch_current(
  target_library_id bigint, target_scope_key text, expected_generation bigint,
  target_generation bigint, projection_builder_version text, content_revision text,
  scope_state jsonb, affected_album_keys text[], membership_rows jsonb
) returns boolean language plpgsql security definer set search_path = pg_catalog set enable_seqscan = off as $$
declare
  current_generation bigint;
  source_xid xid8;
  baseline library.gallery_membership_headers%rowtype;
  affected_artists text[];
  old_albums bigint;
  old_occurrences bigint;
  new_albums bigint;
  new_occurrences bigint;
  old_artists bigint;
  new_artists bigint;
  changed boolean;
  tree_ready boolean;
  left_blocks bigint[];
  joined_blocks bigint[];
  unbalanced bigint[];
  lowest_sort text[] collate "C";
  lowest_id text collate "C";
  split_blocks bigint[] := '{}';
  outdated_entries tid[];
  written_rows jsonb;
begin
  if target_library_id is null or expected_generation is null or expected_generation < 0
     or target_generation is null or target_generation < expected_generation
     or target_scope_key is null or target_scope_key !~ '^[0-9a-f]{64}$'
     or content_revision is null or content_revision !~ '^[0-9a-f]{64}$'
     or btrim(coalesce(projection_builder_version,'')) = ''
     or octet_length(projection_builder_version) > 128
     or jsonb_typeof(scope_state) is distinct from 'object'
     or jsonb_typeof(membership_rows) is distinct from 'array'
     or (affected_album_keys is not null and (
       cardinality(affected_album_keys) not between 0 and 65536
       or exists(select 1 from unnest(affected_album_keys) key where key is null or btrim(key)='')))
     or jsonb_array_length(membership_rows) > 2000000
     or pg_column_size(membership_rows) > 268435456 then
    raise exception 'Invalid incremental gallery publication';
  end if;
  if exists (select 1 from jsonb_array_elements(membership_rows) item
      where jsonb_typeof(item) is distinct from 'object'
        or jsonb_typeof(item->'payload') is distinct from 'object'
        or jsonb_typeof(item->'artist_sort') is distinct from 'array'
        or coalesce(item->>'artist_id','') = '' or coalesce(item->>'album_key','') = ''
        or item->>'artist_id' is distinct from item#>>'{payload,artist_id}'
        or item->>'album_key' is distinct from item#>>'{payload,album_key}')
     -- As a set: `= any(affected_album_keys)` compared every row with every key.
     or (affected_album_keys is not null and exists (
       select item->>'album_key' from jsonb_array_elements(membership_rows) item
       except select unnest(affected_album_keys)))
     or exists (select 1 from jsonb_array_elements(membership_rows) item,
         lateral jsonb_object_keys(item->'payload') field
       where field not in ('artist_id','artist_name','artist_sort_name','album_id','album_key',
         'album_title','album_release_year','featured_kind','missing_album_key',
         'track_count','total_duration_seconds')) then
    raise exception 'Invalid gallery membership item';
  end if;
  if not exists (select 1 from library.libraries l join app.bootstrap_owners b
      on b.account_id=l.owner_account_id where b.owner_key='local-bootstrap-owner'
      and l.id=target_library_id and l.name='Local Library' and l.library_kind='local') then
    raise exception 'Gallery publication is outside bootstrap scope';
  end if;
  select generation, last_invalidation_xid into current_generation, source_xid
    from library.gallery_projection_state where library_id=target_library_id for update;
  if current_generation is distinct from target_generation then return false; end if;
  select * into baseline from library.gallery_membership_headers
    where library_id=target_library_id and scope_key=target_scope_key for update;
  if affected_album_keys is null then
    -- Full seed must represent committed source data, never a partial writer.
    if source_xid=pg_current_xact_id() then return false; end if;
    delete from library.gallery_membership_headers
      where library_id=target_library_id and scope_key=target_scope_key;
    insert into library.gallery_membership_headers
      (library_id,scope_key,source_generation,builder_version,revision,view_state,album_count,occurrence_count,
       artist_count)
      values (target_library_id,target_scope_key,target_generation,projection_builder_version,
       content_revision,scope_state,0,0,0);
    old_albums := 0; old_occurrences := 0;
    written_rows := membership_rows;
    select array_agg(distinct item->>'artist_id'),count(distinct item->>'album_key'),count(*)
      into affected_artists,new_albums,new_occurrences
      from jsonb_array_elements(membership_rows) item;
  else
    if baseline.library_id is null or baseline.source_generation<>expected_generation
       or baseline.builder_version<>projection_builder_version
       or baseline.view_state<>scope_state then return false; end if;
    -- Detached-track edits can invalidate only the generation marker. Never
    -- acknowledge an empty scope while actual album work remains journaled.
    if cardinality(affected_album_keys)=0 and exists (
      select 1 from library.local_relation_dirty_albums where library_id=target_library_id
    ) then return false; end if;
    -- 0985: the stored rows of the affected albums and the patch's rows are compared once, and only the rows that
    -- differ are written below. The scope changes when a row is gone, added or has another payload; a row that
    -- differs in its order or display columns alone is written with such a change, never without one.
    with incoming as materialized (
      select item, item->>'artist_id' as artist_id, item->>'album_key' as album_key,
        array(select jsonb_array_elements_text(item->'artist_sort')) collate "C" as artist_sort,
        item->>'artist_display' as artist_display, (item->>'album_year')::integer as album_year,
        item->>'album_sort' as album_sort, item->'payload' as payload
      from jsonb_array_elements(membership_rows) item
    ), held as materialized (
      select ctid as place, artist_id, album_key, artist_sort, artist_display, album_year, album_sort, payload
      from library.gallery_membership_entries
      where library_id=target_library_id and scope_key=target_scope_key
        and album_key=any(affected_album_keys)
    ), compared as materialized (
      select held.place, incoming.item, coalesce(held.artist_id,incoming.artist_id) as artist_id,
        held.place is null or incoming.item is null
          or held.payload is distinct from incoming.payload as payload_differs,
        held.artist_sort is distinct from incoming.artist_sort
          or held.artist_display is distinct from incoming.artist_display
          or held.album_year is distinct from incoming.album_year
          or held.album_sort is distinct from incoming.album_sort as order_differs
      from held full join incoming on incoming.artist_id=held.artist_id and incoming.album_key=held.album_key
    ), artists as materialized (
      select artist_id from compared where payload_differs or order_differs
      union
      -- An artist takes its sort and display from the patch even when none of its rows differ.
      select named.artist_id from (
        select distinct on (artist_id) artist_id, artist_sort, artist_display
        from incoming order by artist_id, album_key) named
      left join lateral (
        select artist.artist_sort, artist.artist_display from library.gallery_membership_artists artist
        where artist.library_id=target_library_id and artist.scope_key=target_scope_key
          and artist.artist_id=named.artist_id offset 0) stored on true
      where stored.artist_sort is distinct from named.artist_sort
         or stored.artist_display is distinct from named.artist_display
    )
    select (select count(distinct album_key) from held),(select count(*) from held),
      (select count(distinct album_key) from incoming),(select count(*) from incoming),
      (select coalesce(bool_or(payload_differs),false) from compared),
      array(select place from compared where place is not null and (payload_differs or order_differs)),
      (select coalesce(jsonb_agg(item),'[]') from compared
        where item is not null and (payload_differs or order_differs)),
      array(select artist_id from artists),
      (select coalesce(jsonb_agg(item),'[]') from incoming where artist_id in (select artist_id from artists))
      into old_albums,old_occurrences,new_albums,new_occurrences,changed,outdated_entries,written_rows,
        affected_artists,membership_rows;
    if not changed then
      update library.gallery_membership_headers set source_generation=target_generation
        where library_id=target_library_id and scope_key=target_scope_key;
      return true;
    end if;
    -- The scope's header is locked: no other patch has moved these rows since they were read.
    delete from library.gallery_membership_entries where ctid=any(outdated_entries);
  end if;
  insert into library.gallery_membership_entries
    (library_id,scope_key,artist_id,album_key,artist_sort,artist_display,album_year,album_sort,payload)
    select target_library_id,target_scope_key,item->>'artist_id',item->>'album_key',
      array(select jsonb_array_elements_text(item->'artist_sort')),
      item->>'artist_display',(item->>'album_year')::integer,item->>'album_sort',item->'payload'
    from jsonb_array_elements(written_rows) item;
  -- From here membership_rows holds only the rows of the affected artists: each one's first names its sort.
  -- One row per artist, as the primary key requires. A patch rewrites only the
  -- affected albums, so after a rename or re-normalization the artist's other
  -- albums can still carry the previous sort; grouping by sort as well emitted
  -- two rows for one artist. The patch's own identity is the current one.
  -- 0374: the affected artists are upserted in place, not deleted and inserted again, and keep their tree block
  -- while their sort is unchanged; only an added or re-sorted artist is placed, by one keyed block lookup, in the
  -- same write. Artists left without entries are deleted. The tree's counts change only for those.
  tree_ready := affected_album_keys is not null and baseline.artist_tree_ready;
  -- A tree emptied by earlier patches starts again with one empty block keyed below every artist ('{}' sorts first).
  if tree_ready and jsonb_array_length(membership_rows) > 0 and not exists (
      select 1 from library.gallery_artist_tree_blocks
      where library_id=target_library_id and scope_key=target_scope_key) then
    insert into library.gallery_artist_tree_upper_blocks
      (library_id,scope_key,upper_block,first_sort,first_artist_id,block_count,artist_count)
      values (target_library_id,target_scope_key,0,'{}','',1,0);
    insert into library.gallery_artist_tree_blocks
      (library_id,scope_key,block_id,upper_block,first_sort,first_artist_id,artist_count)
      values (target_library_id,target_scope_key,0,0,'{}','',0);
  end if;
  -- Split before writing (owner choice 2026-12-11): a block that the arriving artists (added or re-sorted) would
  -- take past 256 is cut first into key ranges of at most 128, counting its staying artists and its arrivals, and
  -- each later range becomes a block whose first key is its first artist. Only its staying artists the patch does
  -- not touch move now, each written once; the write below then places every arrival, by its one keyed lookup,
  -- straight into its range, and re-places the touched artists of a cut block the same way. No new row is written
  -- twice, so a large batch leaves no dead row versions behind.
  if tree_ready then
    with incoming as (
      select distinct on (item->>'artist_id') item->>'artist_id' as artist_id,
        array(select jsonb_array_elements_text(item->'artist_sort')) collate "C" as artist_sort,
        item->>'artist_display' as artist_display
      from jsonb_array_elements(membership_rows) item
      order by item->>'artist_id', item->>'album_key'
    ), fresh as materialized (
      select entry.artist_id,
        coalesce(incoming.artist_sort,min(entry.artist_sort)) as artist_sort,
        min(entry.payload->>'artist_name') as artist_name,
        coalesce(incoming.artist_display,min(entry.artist_display)) as artist_display,count(*) as occurrence_count
      from library.gallery_membership_entries entry
      left join incoming on incoming.artist_id=entry.artist_id
      where entry.library_id=target_library_id and entry.scope_key=target_scope_key
        and entry.artist_id=any(affected_artists)
      group by entry.artist_id,incoming.artist_sort,incoming.artist_display
    ), current as materialized (
      select artist_id, artist_sort, tree_block from library.gallery_membership_artists
      where library_id=target_library_id and scope_key=target_scope_key and artist_id=any(affected_artists)
    ), arriving as materialized (
      select fresh.artist_id, fresh.artist_sort, coalesce(
          (select block.block_id from library.gallery_artist_tree_blocks block
            where block.library_id=target_library_id and block.scope_key=target_scope_key
              and (block.first_sort, block.first_artist_id) <= (fresh.artist_sort, fresh.artist_id collate "C")
            order by block.first_sort desc, block.first_artist_id desc limit 1),
          (select block.block_id from library.gallery_artist_tree_blocks block
            where block.library_id=target_library_id and block.scope_key=target_scope_key
            order by block.first_sort, block.first_artist_id limit 1)) as block_id
      from fresh left join current on current.artist_id=fresh.artist_id
      where current.artist_id is null or current.artist_sort is distinct from fresh.artist_sort
    ), crowded as materialized (
      -- Each arrival's block by key, from the arrivals: as a join a small scope read its blocks with none arriving.
      select block.block_id, block.upper_block
      from (select block_id, count(*) as arrivals from arriving group by block_id) arrived
      cross join lateral (select keyed.block_id, keyed.upper_block, keyed.artist_count
        from library.gallery_artist_tree_blocks keyed
        where keyed.library_id=target_library_id and keyed.scope_key=target_scope_key
          and keyed.block_id=arrived.block_id offset 0) block
      where block.artist_count+arrived.arrivals > 256
    ), members as materialized (
      select artist.tree_block as block_id, artist.artist_id, artist.artist_sort,
        exists (select 1 from current where current.artist_id=artist.artist_id) as touched
      from crowded join library.gallery_membership_artists artist
        on artist.library_id=target_library_id and artist.scope_key=target_scope_key
       and artist.tree_block=crowded.block_id
      where not exists (select 1 from current where current.artist_id=artist.artist_id)
         or exists (select 1 from fresh where fresh.artist_id=artist.artist_id
                      and fresh.artist_sort=artist.artist_sort)
      union all
      select arriving.block_id, arriving.artist_id, arriving.artist_sort, true
      from arriving join crowded on crowded.block_id=arriving.block_id
    ), cut as materialized (
      select members.*, ((row_number() over (partition by block_id order by artist_sort, artist_id collate "C") - 1)
          * ceil(count(*) over (partition by block_id) / 128.0)
          / count(*) over (partition by block_id))::integer as part
      from members
    ), numbered as materialized (
      select parts.block_id, parts.part,
        (select coalesce(max(block_id), -1) from library.gallery_artist_tree_blocks
          where library_id=target_library_id and scope_key=target_scope_key)
          + row_number() over (order by parts.block_id, parts.part) as new_id
      from (select distinct block_id, part from cut where part > 0) parts
    ), created as (
      insert into library.gallery_artist_tree_blocks
        (library_id,scope_key,block_id,upper_block,first_sort,first_artist_id,artist_count)
        select distinct on (cut.block_id, cut.part) target_library_id,target_scope_key,numbered.new_id,
          crowded.upper_block,cut.artist_sort,cut.artist_id,
          count(*) filter (where not cut.touched) over (partition by cut.block_id, cut.part)
        from cut join numbered on numbered.block_id=cut.block_id and numbered.part=cut.part
        join crowded on crowded.block_id=cut.block_id
        order by cut.block_id, cut.part, cut.artist_sort, cut.artist_id collate "C"
    ), moved_out as (
      update library.gallery_membership_artists artist set tree_block=numbered.new_id
        from cut join numbered on numbered.block_id=cut.block_id and numbered.part=cut.part
        where artist.library_id=target_library_id and artist.scope_key=target_scope_key
          and artist.artist_id=cut.artist_id and not cut.touched
    ), shrunk as (
      update library.gallery_artist_tree_blocks block set artist_count=block.artist_count-left_count.artists
        from (select block_id, count(*) as artists from cut where part > 0 and not touched group by block_id) left_count
        where block.library_id=target_library_id and block.scope_key=target_scope_key
          and block.block_id=left_count.block_id
    ), grown as (
      update library.gallery_artist_tree_upper_blocks upper set block_count=upper.block_count+added_count.blocks
        from (select crowded.upper_block, count(*) as blocks from numbered
              join crowded on crowded.block_id=numbered.block_id group by crowded.upper_block) added_count
        where upper.library_id=target_library_id and upper.scope_key=target_scope_key
          and upper.upper_block=added_count.upper_block
    )
    select coalesce(array_agg(block_id), '{}') into split_blocks from crowded;
  end if;
  with incoming as (
    select distinct on (item->>'artist_id') item->>'artist_id' as artist_id,
      array(select jsonb_array_elements_text(item->'artist_sort')) collate "C" as artist_sort,
      item->>'artist_display' as artist_display
    from jsonb_array_elements(membership_rows) item
    order by item->>'artist_id', item->>'album_key'
  ), fresh as materialized (
    select entry.artist_id,
      coalesce(incoming.artist_sort,min(entry.artist_sort)) as artist_sort,
      min(entry.payload->>'artist_name') as artist_name,
      coalesce(incoming.artist_display,min(entry.artist_display)) as artist_display,count(*) as occurrence_count
    from library.gallery_membership_entries entry
    left join incoming on incoming.artist_id=entry.artist_id
    where entry.library_id=target_library_id and entry.scope_key=target_scope_key
      and entry.artist_id=any(affected_artists)
    group by entry.artist_id,incoming.artist_sort,incoming.artist_display
  ), current as materialized (
    select artist_id, artist_sort, tree_block from library.gallery_membership_artists
    where library_id=target_library_id and scope_key=target_scope_key and artist_id=any(affected_artists)
  ), placed as materialized (
    select fresh.*, current.artist_id is null as added,
      current.artist_id is not null and (current.artist_sort is distinct from fresh.artist_sort
        or current.tree_block=any(split_blocks)) as moved,
      current.tree_block as old_block,
      case when not tree_ready then null
        when current.artist_id is not null and current.artist_sort = fresh.artist_sort
          and not current.tree_block=any(split_blocks) then current.tree_block
        else coalesce(
          (select block.block_id from library.gallery_artist_tree_blocks block
            where block.library_id=target_library_id and block.scope_key=target_scope_key
              and (block.first_sort, block.first_artist_id) <= (fresh.artist_sort, fresh.artist_id collate "C")
            order by block.first_sort desc, block.first_artist_id desc limit 1),
          (select block.block_id from library.gallery_artist_tree_blocks block
            where block.library_id=target_library_id and block.scope_key=target_scope_key
            order by block.first_sort, block.first_artist_id limit 1))
      end as tree_block
    from fresh left join current on current.artist_id=fresh.artist_id
  ), removed as (
    -- By key: as `in (select ...)` a small scope plans a semi join over all of the scope's artists.
    delete from library.gallery_membership_artists artist
      where artist.library_id=target_library_id and artist.scope_key=target_scope_key
        and artist.artist_id = any(array(select artist_id from current
          where not exists (select 1 from fresh where fresh.artist_id=current.artist_id)))
      returning artist.tree_block
  ), written as (
    insert into library.gallery_membership_artists
      (library_id,scope_key,artist_id,artist_sort,artist_name,artist_display,occurrence_count,tree_block)
      select target_library_id,target_scope_key,artist_id,artist_sort,artist_name,artist_display,
        occurrence_count,tree_block
      from placed
    on conflict (library_id,scope_key,artist_id) do update set artist_sort=excluded.artist_sort,
      artist_name=excluded.artist_name, artist_display=excluded.artist_display,
      occurrence_count=excluded.occurrence_count, tree_block=excluded.tree_block
  )
  select (select count(*) from removed), (select count(*) from placed where added),
    coalesce((select array_agg(tree_block) from removed where tree_block is not null), '{}')
      || coalesce((select array_agg(old_block) from placed where moved and old_block is not null), '{}'),
    coalesce((select array_agg(tree_block) from placed where (added or moved) and tree_block is not null), '{}'),
    (select artist_sort from placed where (added or moved) and tree_block is not null
      order by artist_sort, artist_id collate "C" limit 1),
    (select artist_id from placed where (added or moved) and tree_block is not null
      order by artist_sort, artist_id collate "C" limit 1)
    into old_artists, new_artists, left_blocks, joined_blocks, lowest_sort, lowest_id;
  if tree_ready and lowest_id is not null then
    -- Placed below every block: the scope's first block (and its upper block) starts at the artist now.
    with first_block as (
      update library.gallery_artist_tree_blocks set first_sort=lowest_sort, first_artist_id=lowest_id
        where library_id=target_library_id and scope_key=target_scope_key
          and block_id=(select block_id from library.gallery_artist_tree_blocks
            where library_id=target_library_id and scope_key=target_scope_key
            order by first_sort, first_artist_id limit 1)
          and (lowest_sort, lowest_id) < (first_sort, first_artist_id)
        returning upper_block
    )
    update library.gallery_artist_tree_upper_blocks set first_sort=lowest_sort, first_artist_id=lowest_id
      where library_id=target_library_id and scope_key=target_scope_key
        and upper_block in (select upper_block from first_block)
        and (lowest_sort, lowest_id) < (first_sort, first_artist_id);
  end if;
  if tree_ready and cardinality(left_blocks) + cardinality(joined_blocks) + cardinality(split_blocks) > 0 then
    with delta as (
      select block, sum(change) as change from (
        select unnest(left_blocks) as block, -1 as change
        union all select unnest(joined_blocks), 1) changes
      group by block having sum(change) <> 0
    ), blocks as (
      update library.gallery_artist_tree_blocks block set artist_count=block.artist_count+delta.change
        from delta
        where block.library_id=target_library_id and block.scope_key=target_scope_key
          and block.block_id=delta.block
        returning block.block_id, block.upper_block, block.artist_count, delta.change
    ), uppers as (
      update library.gallery_artist_tree_upper_blocks upper set artist_count=upper.artist_count+moved.change
        from (select upper_block, sum(change) as change from blocks group by upper_block) moved
        where upper.library_id=target_library_id and upper.scope_key=target_scope_key
          and upper.upper_block=moved.upper_block
    )
    select coalesce(array_agg(block_id) filter (where artist_count > 256 or artist_count < 32), '{}')
      into unbalanced from blocks;
    unbalanced := unbalanced || split_blocks;
    if cardinality(unbalanced) > 0 then
      perform library.rebalance_gallery_artist_tree(target_library_id,target_scope_key,unbalanced);
    end if;
  end if;
  update library.gallery_membership_headers
    set source_generation=target_generation, revision=content_revision,
      album_count=album_count-old_albums+new_albums,
      occurrence_count=occurrence_count-old_occurrences+new_occurrences,
      artist_count=artist_count-old_artists+new_artists
    where library_id=target_library_id and scope_key=target_scope_key;
  if affected_album_keys is null then
    perform library.build_gallery_artist_tree(target_library_id,target_scope_key);
    perform library.bridge_gallery_membership(target_library_id,target_scope_key);
    -- The scope was rewritten whole: refresh the statistics the keyed patches after it plan with.
    analyze library.gallery_membership_headers, library.gallery_membership_entries,
      library.gallery_membership_artists, library.gallery_artist_tree_blocks,
      library.gallery_artist_tree_upper_blocks;
  end if;
  return true;
end;
$$;

create or replace function library.zz_view(library_ bigint, scope_ text) returns text language sql volatile
security definer set search_path = pg_catalog as $$
  select (select 'membership_entries ' || count(*) || ' ' || coalesce(md5(string_agg(stored::text, chr(10) order by stored.artist_id collate "C", stored.album_key collate "C")),'')
      from library.gallery_membership_entries stored where stored.library_id=library_ and stored.scope_key=scope_)
    || ' ' || (select 'membership_artists ' || count(*) || ' ' || coalesce(md5(string_agg(stored::text, chr(10) order by stored.artist_id collate "C")),'')
      from library.gallery_membership_artists stored where stored.library_id=library_ and stored.scope_key=scope_)
    || ' ' || (select 'artist_tree_blocks ' || count(*) || ' ' || coalesce(md5(string_agg(stored::text, chr(10) order by stored.block_id)),'')
      from library.gallery_artist_tree_blocks stored where stored.library_id=library_ and stored.scope_key=scope_)
    || ' ' || (select 'artist_tree_upper_blocks ' || count(*) || ' ' || coalesce(md5(string_agg(stored::text, chr(10) order by stored.upper_block)),'')
      from library.gallery_artist_tree_upper_blocks stored where stored.library_id=library_ and stored.scope_key=scope_)
    || ' ' || (select 'membership_headers ' || count(*) || ' ' || coalesce(md5(string_agg(stored::text, chr(10) order by stored.scope_key)),'')
      from library.gallery_membership_headers stored where stored.library_id=library_ and stored.scope_key=scope_)
$$;
create or replace function library.patch_gallery_membership(
  target_library_id bigint, target_scope_key text, expected_generation bigint,
  target_generation bigint, projection_builder_version text, content_revision text,
  scope_state jsonb, affected_album_keys text[], membership_rows jsonb
) returns boolean language plpgsql security definer set search_path = pg_catalog set enable_seqscan = off as $$
declare
  former boolean; latest boolean; former_view text; current_view text;
begin
  if affected_album_keys is null then
    return library.zz_patch_current(target_library_id,target_scope_key,expected_generation,target_generation,
      projection_builder_version,content_revision,scope_state,affected_album_keys,membership_rows);
  end if;
  begin
    former := library.zz_patch_former(target_library_id,target_scope_key,expected_generation,target_generation,
      projection_builder_version,content_revision,scope_state,affected_album_keys,membership_rows);
    former_view := library.zz_view(target_library_id,target_scope_key);
    raise exception using errcode='ZZ001';
  exception when sqlstate 'ZZ001' then null;
  end;
  latest := library.zz_patch_current(target_library_id,target_scope_key,expected_generation,target_generation,
    projection_builder_version,content_revision,scope_state,affected_album_keys,membership_rows);
  current_view := library.zz_view(target_library_id,target_scope_key);
  if former is distinct from latest or former_view is distinct from current_view then
    raise exception 'ZZ the two patches differ: % and %; % and %', former, latest, former_view, current_view;
  end if;
  return latest;
end $$;
