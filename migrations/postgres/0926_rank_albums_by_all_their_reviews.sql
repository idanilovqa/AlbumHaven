-- 0926_rank_albums_by_all_their_reviews.sql
-- depends on: 0915_score_reviews_and_keep_a_want_list.sql
--
-- Reviews shows one card per album, placed by the average of all its reviews (owner, 2027-01-01). The average stands on
-- each of the album's reviews, so "Highest rated" and "Lowest rated" read an index. It follows every change of a review, whoever makes it;
-- a change touches only the reviews of that one album.
--
-- Rollback: drop the trigger, the function, the indexes and the column.

alter table integration.release_reviews add column if not exists album_score numeric(5, 2);

update integration.release_reviews review set album_score = album.score
from (select identity_key, avg(score) as score from integration.release_reviews group by identity_key) album
where album.identity_key = review.identity_key and review.album_score is distinct from album.score::numeric(5, 2);

create index if not exists release_reviews_album_score_idx
  on integration.release_reviews (album_score desc nulls last, posted desc, id desc);
create index if not exists release_reviews_lowest_score_idx
  on integration.release_reviews (album_score, posted desc, id desc);

create or replace function integration.rank_reviewed_album()
returns trigger
language plpgsql
security invoker
set search_path = pg_catalog
as $function$
declare
  changed text[] := case tg_op
    when 'INSERT' then array[new.identity_key] when 'DELETE' then array[old.identity_key]
    else array[new.identity_key, old.identity_key] end;
begin
  update integration.release_reviews review set album_score = album.score
  from (select identity_key, avg(score)::numeric(5, 2) as score from integration.release_reviews
        where identity_key = any(changed) group by identity_key) album
  where album.identity_key = review.identity_key and review.album_score is distinct from album.score;
  return null;
end
$function$;

drop trigger if exists release_reviews_rank_album on integration.release_reviews;
create trigger release_reviews_rank_album
after insert or delete or update of score, identity_key on integration.release_reviews
for each row execute function integration.rank_reviewed_album();

revoke all on function integration.rank_reviewed_album() from public;
