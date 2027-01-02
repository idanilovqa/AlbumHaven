-- depends on: 0794_ask_who_settled_an_album_only_for_a_group.sql
-- MusicBrainz Delivery 3: an answer that names an album's exact release stays when a person saves that release's own
-- group: the group says less than the answer, also where the app put one of the group's other editions with it (a group
-- found by sound, approved). It goes once refused, for another group, and for a release the person picks by hand.
-- Rollback: restore 0500's and 0506's functions; the column can stay.

-- The release group of proposed_release_mbid; null for an answer stored before this, which goes as before.
alter table library.research_answers add column if not exists proposed_release_group_mbid uuid;

-- 0500's function, which keeps such an answer.
create or replace function library.retire_album_research(changed_library_id bigint, changed_album_key text,
  kept library.local_album_musicbrainz_releases)
returns void language sql set search_path = pg_catalog as $$
  update library.research_answers answers set is_current = false
  where answers.library_id = changed_library_id and answers.album_key = changed_album_key
    and answers.subject_kind = 'album' and answers.is_current
    and ((kept).decision_source is distinct from 'automatic'
         or (kept).state is distinct from answers.asked_state
         or (kept).release_mbid is distinct from answers.asked_release_mbid
         or (kept).release_group_mbid is distinct from answers.asked_release_group_mbid)
    and not (coalesce((kept).decision_source = 'manual' and (kept).release_group_mbid = answers.proposed_release_group_mbid, false)
             and (kept).release_mbid is distinct from answers.proposed_release_mbid
             and ((kept).state = 'release_group' or exists (
               select 1 from library.local_album_musicbrainz_correction_decisions approved
               where approved.library_id = answers.library_id and approved.album_key = answers.album_key
                 and approved.field = 'release' and approved.disc_number = 0 and approved.track_number = 0
                 and approved.current_value = '' and approved.proposed_value = (kept).release_group_mbid::text
                 and approved.decision = 'approved'))
             and not exists (
               select 1 from library.local_album_musicbrainz_correction_decisions refused
               where refused.library_id = answers.library_id and refused.album_key = answers.album_key
                 and refused.field = 'release' and refused.decision in ('undone', 'skipped')
                 and refused.proposed_value = answers.proposed_release_title
                     || ' · https://musicbrainz.org/release/' || answers.proposed_release_mbid))
$$;

-- 0506's function: a person who changes the release chosen before has decided anew, whatever was approved earlier.
create or replace function library.queue_research_of_decision()
returns trigger language plpgsql security definer set search_path = pg_catalog as $$
begin
  if tg_op = 'DELETE' then
    perform library.retire_album_research(old.library_id, old.album_key, null::library.local_album_musicbrainz_releases);
    return null;
  end if;
  if tg_op = 'UPDATE' and old.decision_source = 'manual'
     and (old.release_group_mbid, old.release_mbid) is distinct from (new.release_group_mbid, new.release_mbid) then
    perform library.retire_album_research(new.library_id, new.album_key, null::library.local_album_musicbrainz_releases);
  else
    perform library.retire_album_research(new.library_id, new.album_key, new);
  end if;
  perform library.sort_album_for_research(new.library_id, new.album_key);
  return null;
end $$;
