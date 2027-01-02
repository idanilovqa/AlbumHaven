-- depends on: 0709_leave_undecided_covers_unlabelled.sql
-- Covers the app adds to an artbox no longer change what the album says of its first cover's origin. The app
-- marks such an artbox instead (metadata 'selected_covers_by' = 'app'); a Save by the user removes the mark.
-- An origin 'user' with an artbox of the app's own is therefore no choice made in the app: the album's cover
-- stays "not checked" and is never taken for chosen. Nothing stored is changed here.
-- Rollback: restore the definition of 0700 (the same without the last condition).
create or replace function library.cover_is_chosen(metadata jsonb)
returns boolean language sql immutable parallel safe set search_path = pg_catalog as $$
  select coalesce(metadata ->> 'cover_selection_provenance' = 'explicit', false)
    or coalesce(metadata ->> 'cover_selection_origin' = 'user' and metadata ? 'selected_covers'
                and metadata ->> 'selected_covers_by' is distinct from 'app', false)
$$;
