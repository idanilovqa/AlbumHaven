-- depends on: 0484_apply_album_bonus_joins.sql
-- Matcher 23: the volumes of a box are albums of their own and are stored apart as box_volumes, with the box's release
-- and their disc (album_bonus_joins). The reason joins the stored reasons. Looked up again are the albums held for one
-- disc of a release another local album holds another disc of, unless a join of the two is applied: one album-release
-- job per artist (or per album without one), never over an active job. A join of those albums that is decided and not
-- applied waits apart until its job decides it again (a join decided again queues its own albums, 0484), so nothing
-- applies a join of a box before the matcher has looked at it. A join that is applied, and one a person took apart,
-- is not touched; no release decision, correction or tag is changed here.
-- Rollback: delete the queued jobs of the reason; the wider check may stay, and the joins held here are decided again
-- by any job of their artist.
alter table library.album_bonus_joins drop constraint if exists album_bonus_joins_reason_check;
alter table library.album_bonus_joins add constraint album_bonus_joins_reason_check check (reason in (
  'uncertain_match', 'songs_overlap', 'not_on_one_edition', 'several_mains', 'bonus_numbers_unclear', 'main_disc',
  'album_changed', 'user_apart', 'box_volumes'));

create temporary table albums_asked_again_for_box_volumes on commit drop as
select distinct albums.id as album_id, albums.library_id, albums.album_key, albums.artist_id
from library.local_album_musicbrainz_releases decisions
join library.local_album_musicbrainz_releases sibling
  on sibling.library_id = decisions.library_id and sibling.release_mbid = decisions.release_mbid
 and sibling.album_key <> decisions.album_key and sibling.state = 'release'
 and sibling.disc_position <> decisions.disc_position
join library.local_albums albums
  on albums.library_id = decisions.library_id and albums.album_key = decisions.album_key
where decisions.state = 'release' and decisions.disc_position is not null
  and not exists (select 1 from library.album_bonus_joins joins
                  where joins.library_id = decisions.library_id and joins.state = 'joined'
                    and joins.applied_at is not null
                    and joins.bonus_album_key in (decisions.album_key, sibling.album_key));

update library.album_bonus_joins joins
set state = 'apart', reason = 'uncertain_match', decided_at = now()
from albums_asked_again_for_box_volumes asked
where joins.library_id = asked.library_id and joins.bonus_album_key = asked.album_key
  and joins.state = 'joined' and joins.applied_at is null;

insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct library_id, artist_id, 'artist', 'musicbrainz_album_releases', 'release_rules_23', 'queued',
       now(), now(), now()
from albums_asked_again_for_box_volumes where artist_id is not null
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;

insert into ops.metadata_enrichment_jobs (
  library_id, local_album_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select library_id, album_id, 'album', 'musicbrainz_album_releases', 'release_rules_23', 'queued', now(), now(), now()
from albums_asked_again_for_box_volumes where artist_id is null
on conflict (library_id, local_album_id, job_kind)
  where state in ('queued', 'leased', 'retry_wait') and local_album_id is not null
do nothing;
