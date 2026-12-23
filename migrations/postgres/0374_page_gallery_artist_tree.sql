-- 0374_page_gallery_artist_tree.sql
-- depends on: 0371_count_gallery_membership_header_artists.sql
-- Additive (design C, owner choice "Exact drag", 2026-12-10). The artist tree is read by window, never whole: a
-- scope's artists sit in counted blocks of a two-level tree, so an artist's rank, the artist at a rank and a window
-- from either read a bounded number of rows at any library size.
--
-- 1. gallery_membership_artists.tree_block: the block holding the artist; null until the scope's tree is built.
--    An index on the artists' names lets a jump find its artist by key (the gallery anchor read the scope before).
-- 2. library.gallery_artist_tree_blocks: contiguous runs of artists in gallery order, each with its artist count
--    and a first key (a lower bound of its artists' keys, above the previous block's artists).
--    library.gallery_artist_tree_upper_blocks: contiguous runs of blocks with their counts. Maintenance keeps a
--    block at 32..256 artists and an upper block at 32..256 blocks, except where no neighbour can take it.
-- 3. gallery_membership_headers.artist_tree_ready: false until the scope's tree is built. Readers answer pending
--    while it is false; nothing reads the whole tree instead.
-- 4. library.patch_gallery_membership: a full seed builds the tree in one pass after its artists. A keyed patch
--    upserts the affected artists in place instead of deleting and inserting them: an artist keeps its block while
--    its sort is unchanged, so an ordinary album edit does no tree work. Only an added, removed or re-sorted artist
--    changes its blocks' counts (an added or re-sorted one is placed by one keyed lookup in the same write), and
--    only a block that leaves 32..256 is split or merged. It never renumbers the scope. The body is otherwise
--    0371's; create or replace keeps every privilege, its SECURITY DEFINER owner and enable_seqscan = off.
--
-- 5. library.gallery_artist_tree_window and library.gallery_artist_tree_rank: the readers' two reads, planned with
--    sequential scans off.
--
-- 6. A membership payload may carry its album's eligible track_count and total_duration_seconds, which page cards
--    and previews read instead of the album's tracks and files. A keyed patch compares payloads, so a track added,
--    removed, made ineligible or re-timed rewrites its album's entries.
--
-- Existing scopes get their tree and rollups at their next full seed: the gallery builder version moves to
-- root-gallery-v7, so start-up re-seeds every scope once behind the existing preparation state. No SQL backfill.
--
-- Rollback: re-run 0371's definition of the function, drop the four tree functions and both tree tables, then the
-- two columns and the two indexes on the artists.

alter table library.gallery_membership_artists add column if not exists tree_block bigint;
alter table library.gallery_membership_headers
  add column if not exists artist_tree_ready boolean not null default false;
create index if not exists gallery_membership_artist_block_idx on library.gallery_membership_artists
  (library_id, scope_key, tree_block, artist_sort, artist_id collate "C");
-- A jump names its artist: find it by key, not by reading the scope's artists. The name leads: as
-- (library_id, scope_key, artist_name) the index also matched a scope-only prefix, and the patch's keyed
-- reads of a few affected artists then read every artist of the scope through it instead of the primary key.
create index if not exists gallery_membership_artist_name_idx on library.gallery_membership_artists
  (artist_name, library_id, scope_key);

create table if not exists library.gallery_artist_tree_upper_blocks (
  library_id bigint not null,
  scope_key text not null,
  upper_block bigint not null,
  first_sort text[] collate "C" not null,
  first_artist_id text collate "C" not null,
  block_count integer not null check (block_count >= 0),
  artist_count bigint not null check (artist_count >= 0),
  primary key (library_id, scope_key, upper_block),
  foreign key (library_id, scope_key) references library.gallery_membership_headers on delete cascade
);
create index if not exists gallery_artist_tree_upper_order_idx on library.gallery_artist_tree_upper_blocks
  (library_id, scope_key, first_sort, first_artist_id);

create table if not exists library.gallery_artist_tree_blocks (
  library_id bigint not null,
  scope_key text not null,
  block_id bigint not null,
  upper_block bigint not null,
  first_sort text[] collate "C" not null,
  first_artist_id text collate "C" not null,
  artist_count integer not null check (artist_count >= 0),
  primary key (library_id, scope_key, block_id),
  foreign key (library_id, scope_key) references library.gallery_membership_headers on delete cascade
);
create index if not exists gallery_artist_tree_block_order_idx on library.gallery_artist_tree_blocks
  (library_id, scope_key, first_sort, first_artist_id);
create index if not exists gallery_artist_tree_block_upper_idx on library.gallery_artist_tree_blocks
  (library_id, scope_key, upper_block, first_sort, first_artist_id);

-- The scope's tree in one pass over its artists: a full seed only. The patch runs with enable_seqscan = off for its
-- keyed statements; this whole-scope pass turns it back on, or the renumbering join plans as a quadratic nested loop.
create or replace function library.build_gallery_artist_tree(target_library_id bigint, target_scope_key text)
returns void language plpgsql security definer set search_path = pg_catalog
  set enable_seqscan = on as $$
begin
  delete from library.gallery_artist_tree_upper_blocks
    where library_id=target_library_id and scope_key=target_scope_key;
  delete from library.gallery_artist_tree_blocks
    where library_id=target_library_id and scope_key=target_scope_key;
  -- Each numbered row is updated by its own row address: a scope just rewritten has no statistics yet, and
  -- a join on artist_id planned for one row filtered every row against every row.
  update library.gallery_membership_artists artist set tree_block=numbered.ordinal/128
    from (select ctid as row_address, row_number() over (order by artist_sort, artist_id collate "C")-1 as ordinal
          from library.gallery_membership_artists
          where library_id=target_library_id and scope_key=target_scope_key) numbered
    where artist.ctid=numbered.row_address;
  -- Each block's first artist and counts (array_agg would nest the text[] sort keys).
  insert into library.gallery_artist_tree_blocks
    (library_id,scope_key,block_id,upper_block,first_sort,first_artist_id,artist_count)
    select distinct on (tree_block) target_library_id,target_scope_key,tree_block,tree_block/128,
      artist_sort,artist_id,count(*) over (partition by tree_block)
    from library.gallery_membership_artists
    where library_id=target_library_id and scope_key=target_scope_key
    order by tree_block, artist_sort, artist_id collate "C";
  insert into library.gallery_artist_tree_upper_blocks
    (library_id,scope_key,upper_block,first_sort,first_artist_id,block_count,artist_count)
    select distinct on (upper_block) target_library_id,target_scope_key,upper_block,
      first_sort,first_artist_id,count(*) over (partition by upper_block),
      sum(artist_count) over (partition by upper_block)
    from library.gallery_artist_tree_blocks
    where library_id=target_library_id and scope_key=target_scope_key
    order by upper_block, first_sort, first_artist_id;
  update library.gallery_membership_headers set artist_tree_ready=true
    where library_id=target_library_id and scope_key=target_scope_key;
end;
$$;

-- Cut a touched block above 256 artists into parts of at most 128; merge one below 32 with a neighbour in its upper
-- block when the two fit in 256; drop an empty one. Then split or merge the touched upper blocks by blocks. Each step reads one
-- block's artists (or one upper block's blocks) by key: never the scope.
create or replace function library.rebalance_gallery_artist_tree(
  target_library_id bigint, target_scope_key text, touched_blocks bigint[]
) returns void language plpgsql security definer set search_path = pg_catalog set enable_seqscan = off as $$
declare
  queue bigint[] := touched_blocks;
  queue_at integer := 1;
  touched_uppers bigint[] := '{}';
  touched_id bigint;
  block library.gallery_artist_tree_blocks%rowtype;
  upper library.gallery_artist_tree_upper_blocks%rowtype;
  neighbour library.gallery_artist_tree_blocks%rowtype;
  upper_neighbour library.gallery_artist_tree_upper_blocks%rowtype;
  keep_id bigint;
  drop_id bigint;
  new_id bigint;
  split_sort text[] collate "C";
  split_id text collate "C";
  moved_artists bigint;
  moved_blocks bigint;
  parts integer;
begin
  -- A queue, not one pass: a patch that adds many artists to one block splits it until each part fits, and a
  -- merge that still leaves a small block tries again.
  while queue_at <= cardinality(queue) loop
    touched_id := queue[queue_at];
    queue_at := queue_at + 1;
    select * into block from library.gallery_artist_tree_blocks
      where library_id=target_library_id and scope_key=target_scope_key and block_id=touched_id;
    continue when not found;
    touched_uppers := touched_uppers || block.upper_block;
    if block.artist_count > 256 then
      -- Cut into near-equal parts of at most 128 in one pass: the block keeps the first part, each later part
      -- becomes a new block right after it, and every moved artist is rewritten once.
      select coalesce(max(block_id), -1)+1 into new_id from library.gallery_artist_tree_blocks
        where library_id=target_library_id and scope_key=target_scope_key;
      parts := ceil(block.artist_count / 128.0)::integer;
      with ordered as (
        select artist_id, artist_sort,
          ((row_number() over (order by artist_sort, artist_id collate "C") - 1) * parts / block.artist_count)
            ::integer as part
        from library.gallery_membership_artists
        where library_id=target_library_id and scope_key=target_scope_key and tree_block=block.block_id
      ), moved as (
        update library.gallery_membership_artists artist set tree_block=new_id+ordered.part-1
          from ordered
          where artist.library_id=target_library_id and artist.scope_key=target_scope_key
            and artist.artist_id=ordered.artist_id and ordered.part > 0
          returning artist.tree_block
      ), created as (
        insert into library.gallery_artist_tree_blocks
          (library_id,scope_key,block_id,upper_block,first_sort,first_artist_id,artist_count)
          select distinct on (part) target_library_id,target_scope_key,new_id+part-1,block.upper_block,
            artist_sort,artist_id,count(*) over (partition by part)
          from ordered where part > 0
          order by part, artist_sort, artist_id collate "C"
          returning artist_count
      ) select coalesce(sum(artist_count), 0), count(*) into moved_artists, moved_blocks from created;
      update library.gallery_artist_tree_blocks
        set artist_count=artist_count-moved_artists
        where library_id=target_library_id and scope_key=target_scope_key and block_id=block.block_id;
      update library.gallery_artist_tree_upper_blocks set block_count=block_count+moved_blocks
        where library_id=target_library_id and scope_key=target_scope_key and upper_block=block.upper_block;
    elsif block.artist_count < 32 then
      keep_id := null;
      drop_id := null;
      select * into neighbour from library.gallery_artist_tree_blocks
        where library_id=target_library_id and scope_key=target_scope_key and upper_block=block.upper_block
          and (first_sort, first_artist_id) < (block.first_sort, block.first_artist_id)
        order by first_sort desc, first_artist_id desc limit 1;
      if found and neighbour.artist_count+block.artist_count <= 256 then
        keep_id := neighbour.block_id; drop_id := block.block_id;
      else
        select * into neighbour from library.gallery_artist_tree_blocks
          where library_id=target_library_id and scope_key=target_scope_key and upper_block=block.upper_block
            and (first_sort, first_artist_id) > (block.first_sort, block.first_artist_id)
          order by first_sort, first_artist_id limit 1;
        if found and neighbour.artist_count+block.artist_count <= 256 then
          keep_id := block.block_id; drop_id := neighbour.block_id;
        end if;
      end if;
      if keep_id is not null then
        update library.gallery_membership_artists set tree_block=keep_id
          where library_id=target_library_id and scope_key=target_scope_key and tree_block=drop_id;
        update library.gallery_artist_tree_blocks
          set artist_count=block.artist_count+neighbour.artist_count
          where library_id=target_library_id and scope_key=target_scope_key and block_id=keep_id;
        queue := queue || keep_id;
      elsif block.artist_count = 0 then
        drop_id := block.block_id;
      end if;
      if drop_id is not null then
        delete from library.gallery_artist_tree_blocks
          where library_id=target_library_id and scope_key=target_scope_key and block_id=drop_id;
        update library.gallery_artist_tree_upper_blocks set block_count=block_count-1
          where library_id=target_library_id and scope_key=target_scope_key and upper_block=block.upper_block;
      end if;
    end if;
  end loop;
  queue := touched_uppers;
  queue_at := 1;
  while queue_at <= cardinality(queue) loop
    touched_id := queue[queue_at];
    queue_at := queue_at + 1;
    select * into upper from library.gallery_artist_tree_upper_blocks
      where library_id=target_library_id and scope_key=target_scope_key and upper_block=touched_id;
    continue when not found;
    if upper.block_count > 256 then
      select coalesce(max(upper_block), -1)+1 into new_id from library.gallery_artist_tree_upper_blocks
        where library_id=target_library_id and scope_key=target_scope_key;
      select first_sort, first_artist_id into split_sort, split_id from library.gallery_artist_tree_blocks
        where library_id=target_library_id and scope_key=target_scope_key and upper_block=upper.upper_block
        order by first_sort, first_artist_id offset upper.block_count/2 limit 1;
      with moved as (
        update library.gallery_artist_tree_blocks set upper_block=new_id
          where library_id=target_library_id and scope_key=target_scope_key and upper_block=upper.upper_block
            and (first_sort, first_artist_id) >= (split_sort, split_id)
          returning artist_count
      ) select count(*), coalesce(sum(artist_count), 0) into moved_blocks, moved_artists from moved;
      insert into library.gallery_artist_tree_upper_blocks
        (library_id,scope_key,upper_block,first_sort,first_artist_id,block_count,artist_count)
        values (target_library_id,target_scope_key,new_id,split_sort,split_id,moved_blocks,moved_artists);
      queue := queue || upper.upper_block || new_id;
      update library.gallery_artist_tree_upper_blocks
        set block_count=block_count-moved_blocks, artist_count=artist_count-moved_artists
        where library_id=target_library_id and scope_key=target_scope_key and upper_block=upper.upper_block;
    elsif upper.block_count < 32 then
      keep_id := null;
      select * into upper_neighbour from library.gallery_artist_tree_upper_blocks
        where library_id=target_library_id and scope_key=target_scope_key
          and (first_sort, first_artist_id) < (upper.first_sort, upper.first_artist_id)
        order by first_sort desc, first_artist_id desc limit 1;
      if found and upper_neighbour.block_count+upper.block_count <= 256 then
        keep_id := upper_neighbour.upper_block; drop_id := upper.upper_block;
      else
        select * into upper_neighbour from library.gallery_artist_tree_upper_blocks
          where library_id=target_library_id and scope_key=target_scope_key
            and (first_sort, first_artist_id) > (upper.first_sort, upper.first_artist_id)
          order by first_sort, first_artist_id limit 1;
        if found and upper_neighbour.block_count+upper.block_count <= 256 then
          keep_id := upper.upper_block; drop_id := upper_neighbour.upper_block;
        end if;
      end if;
      if keep_id is not null then
        update library.gallery_artist_tree_blocks set upper_block=keep_id
          where library_id=target_library_id and scope_key=target_scope_key and upper_block=drop_id;
        update library.gallery_artist_tree_upper_blocks
          set block_count=upper.block_count+upper_neighbour.block_count,
            artist_count=upper.artist_count+upper_neighbour.artist_count
          where library_id=target_library_id and scope_key=target_scope_key and upper_block=keep_id;
        queue := queue || keep_id;
        delete from library.gallery_artist_tree_upper_blocks
          where library_id=target_library_id and scope_key=target_scope_key and upper_block=drop_id;
      elsif upper.block_count = 0 then
        delete from library.gallery_artist_tree_upper_blocks
          where library_id=target_library_id and scope_key=target_scope_key and upper_block=upper.upper_block;
      end if;
    end if;
  end loop;
end;
$$;

create or replace function library.patch_gallery_membership(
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

-- The readers (music_app/services/gallery_artist_tree.py) read the tree through these two functions, planned with
-- sequential scans off like the patch (0323): on small or freshly seeded tables the planner otherwise reads every
-- scope's blocks, which grows with the library. Invoker's rights; the app and read-only roles read the tables.
create or replace function library.gallery_artist_tree_window(
  target_library_id bigint, target_scope_key text, target_rank bigint, target_size integer
) returns table (artist_id text, artist_name text, artist_display text, occurrence_count bigint)
language sql stable set search_path = pg_catalog set enable_seqscan = off as $$
    with uppers as materialized (
      select upper_block, sum(artist_count) over (order by first_sort, first_artist_id) - artist_count as before,
        artist_count
      from library.gallery_artist_tree_upper_blocks where library_id = target_library_id and scope_key = target_scope_key),
    upper as materialized (
      select upper_block, before from uppers
      where target_rank >= before and target_rank < before + artist_count),
    blocks as materialized (
      select block_id, (select before from upper)
          + sum(artist_count) over (order by first_sort, first_artist_id) - artist_count as before, artist_count
      from library.gallery_artist_tree_blocks
      where library_id = target_library_id and scope_key = target_scope_key and upper_block = (select upper_block from upper)),
    block as materialized (
      select block_id, before from blocks
      where target_rank >= before and target_rank < before + artist_count),
    first as materialized (
      select artist_sort, artist_id from library.gallery_membership_artists
      where library_id = target_library_id and scope_key = target_scope_key and tree_block = (select block_id from block)
      order by artist_sort, artist_id collate "C"
      offset (select (target_rank - before)::bigint from block) limit 1)
    select artist_id, artist_name, artist_display, occurrence_count from library.gallery_membership_artists
    where library_id = target_library_id and scope_key = target_scope_key and (artist_sort, artist_id collate "C")
      >= ((select artist_sort from first), (select artist_id from first) collate "C")
    order by artist_sort, artist_id collate "C"
    limit target_size;
$$;

create or replace function library.gallery_artist_tree_rank(
  target_library_id bigint, target_scope_key text, target_artist_id text
) returns table (rank bigint, artist_id text)
language sql stable set search_path = pg_catalog set enable_seqscan = off as $$
    with artist as materialized (
      select artist_id, artist_sort, tree_block from library.gallery_membership_artists
      where library_id = target_library_id and scope_key = target_scope_key and artist_id = target_artist_id),
    block as materialized (
      select upper_block, first_sort, first_artist_id from library.gallery_artist_tree_blocks
      where library_id = target_library_id and scope_key = target_scope_key and block_id = (select tree_block from artist)),
    upper as materialized (
      select first_sort, first_artist_id from library.gallery_artist_tree_upper_blocks
      where library_id = target_library_id and scope_key = target_scope_key and upper_block = (select upper_block from block))
    select (
      (select coalesce(sum(artist_count), 0) from library.gallery_artist_tree_upper_blocks
        where library_id = target_library_id and scope_key = target_scope_key and (first_sort, first_artist_id)
          < ((select first_sort from upper), (select first_artist_id from upper)))
      + (select coalesce(sum(artist_count), 0) from library.gallery_artist_tree_blocks
        where library_id = target_library_id and scope_key = target_scope_key and upper_block = (select upper_block from block) and (first_sort, first_artist_id)
          < ((select first_sort from block), (select first_artist_id from block)))
      + (select count(*) from library.gallery_membership_artists
        where library_id = target_library_id and scope_key = target_scope_key and tree_block = (select tree_block from artist) and (artist_sort, artist_id collate "C")
          < ((select artist_sort from artist), (select artist_id from artist) collate "C")))::bigint as rank,
      (select artist_id from artist) as artist_id;
$$;

revoke all on function library.build_gallery_artist_tree(bigint,text),library.rebalance_gallery_artist_tree(bigint,text,bigint[]) from public;
revoke all on library.gallery_artist_tree_blocks,library.gallery_artist_tree_upper_blocks from public;
do $$ begin
  if exists(select 1 from pg_roles where rolname='album_haven_app') then
    revoke all on library.gallery_artist_tree_blocks,library.gallery_artist_tree_upper_blocks from album_haven_app;
    revoke all on function library.build_gallery_artist_tree(bigint,text),library.rebalance_gallery_artist_tree(bigint,text,bigint[]) from album_haven_app;
    grant select on library.gallery_artist_tree_blocks,library.gallery_artist_tree_upper_blocks to album_haven_app;
  end if;
  if exists(select 1 from pg_roles where rolname='album_haven_readonly') then
    revoke all on library.gallery_artist_tree_blocks,library.gallery_artist_tree_upper_blocks from album_haven_readonly;
    revoke all on function library.build_gallery_artist_tree(bigint,text),library.rebalance_gallery_artist_tree(bigint,text,bigint[]) from album_haven_readonly;
    grant select on library.gallery_artist_tree_blocks,library.gallery_artist_tree_upper_blocks to album_haven_readonly;
  end if;
  if exists(select 1 from pg_roles where rolname='album_haven_migrator') then
    grant all on library.gallery_artist_tree_blocks,library.gallery_artist_tree_upper_blocks to album_haven_migrator;
  end if;
end $$;

-- A full scope rewrite analyzes the tree tables (above); analyzed empty here as 0349 left the other gallery tables,
-- so a database's statistics start from the state that rewrite refreshes.
analyze library.gallery_artist_tree_blocks, library.gallery_artist_tree_upper_blocks;
