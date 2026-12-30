-- depends on: 0702_mark_doubtful_covers_for_problematic_index.sql
-- MusicBrainz Delivery 9: a cover that came with its album and that the check can neither prove nor doubt is no problem
-- to list. Its answer stays with it. Every other cover that is not sure lists "Cover may be wrong" as before.
alter table library.album_cover_verdicts add column if not exists nothing_against boolean not null default false;
alter table library.album_cover_states add column if not exists nothing_against boolean not null default false;

drop trigger if exists album_cover_states_problematic on library.album_cover_states;
create trigger album_cover_states_problematic
  after update of state, reason, nothing_against on library.album_cover_states
  for each row when ((old.state = 'not_sure' and not old.nothing_against) is distinct from (new.state = 'not_sure' and not new.nothing_against)
                     or new.state = 'not_sure' and not new.nothing_against and old.reason is distinct from new.reason)
  execute function library.mark_doubtful_cover_album();
