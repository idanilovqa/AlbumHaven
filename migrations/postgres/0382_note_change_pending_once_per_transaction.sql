-- depends on: 0189_create_library_change_events.sql
-- Reserved 2026-12-15 (ledger 0382; owner option 2, cut the reads before setting row limits).
-- library.note_change inserts this transaction's change_event_pending row only on its first change.
-- Before, every write statement ran the insert and its conflict check read the existing row: one table row
-- per loop write (delete loop 244 -> 245, reorder loops 344 -> 346 scanned rows). Function body only.

create or replace function library.note_change(
    p_library_id bigint,
    p_account_id bigint,
    p_kind text,
    p_refs_key text default null,
    p_refs text[] default null
) returns void
language plpgsql
security definer
set search_path = pg_catalog, pg_temp
as $$
declare
    hints jsonb := coalesce(nullif(current_setting('album_haven.change_hints', true), '')::jsonb, '{}'::jsonb);
    slot text := coalesce(p_library_id, 0)::text || ':' || coalesce(p_account_id, 0)::text;
    entry jsonb;
    merged jsonb;
begin
    -- Bulk fixture restores (CI checkpoints) change no user-visible state worth announcing.
    if current_setting('album_haven.suppress_change_events', true) = 'on' then
        return;
    end if;
    if p_library_id is null and p_account_id is null then
        raise exception 'A change needs a library or an account.';
    end if;
    entry := coalesce(hints -> slot, jsonb_build_object('kinds', '[]'::jsonb, 'refs', '{}'::jsonb, 'bulk', '[]'::jsonb));
    if not (entry -> 'kinds') ? p_kind then
        entry := jsonb_set(entry, '{kinds}', (entry -> 'kinds') || to_jsonb(p_kind));
    end if;
    if p_refs_key is not null and p_refs is not null and not (entry -> 'bulk') ? p_kind then
        select coalesce(jsonb_agg(value order by value), '[]'::jsonb)
        into merged
        from (
            select jsonb_array_elements_text(coalesce(entry -> 'refs' -> p_refs_key, '[]'::jsonb)) as value
            union
            select unnest(p_refs)
        ) refs
        where value is not null and value <> '';
        if jsonb_array_length(merged) > 200 then
            entry := jsonb_set(entry, '{bulk}', (entry -> 'bulk') || to_jsonb(p_kind));
        else
            entry := jsonb_set(entry, array['refs', p_refs_key], merged);
        end if;
    end if;
    -- The transaction's first change adds its pending row; the hints (transaction-local, undone with a
    -- savepoint exactly as the row is) are empty until then, so a later change skips the insert and its
    -- conflict check, which read the row back on every write statement.
    if hints = '{}'::jsonb then
        insert into library.change_event_pending default values on conflict do nothing;
    end if;
    perform set_config('album_haven.change_hints', jsonb_set(hints, array[slot], entry)::text, true);
end;
$$;
