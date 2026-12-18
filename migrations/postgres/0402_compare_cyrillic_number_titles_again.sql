-- depends on: 0190_create_musicbrainz_release_identity.sql
-- MusicBrainz Delivery 2: a one-time keyed requeue. A Cyrillic title with a number ("20 ..." or
-- "Двадцать ...") now reads its number words as digits, so each artist with such an automatic
-- unresolved album gets one album-release job (insert-only, never over an active job). The matcher compares its albums again;
-- no decision, match or album row changes here, and nothing is inferred as the library owner's choice.
insert into ops.metadata_enrichment_jobs (
  library_id, local_artist_id, target_kind, job_kind, reason, state, next_attempt_at, created_at, updated_at)
select distinct albums.library_id, albums.artist_id, 'artist', 'musicbrainz_album_releases',
       'cyrillic_number_words', 'queued', now(), now(), now()
from library.local_album_musicbrainz_releases decision
join library.local_albums albums
  on albums.library_id = decision.library_id and albums.album_key = decision.album_key
where decision.state = 'unresolved' and decision.decision_source = 'automatic'
  and decision.diagnostic <> 'budget_exhausted' and albums.artist_id is not null
  and albums.title ~ '[А-Яа-яЁё]'
  -- Both letter cases are spelled out: lower() leaves Cyrillic alone under a C locale.
  and (albums.title ~ '[0-9]' or albums.title ~ ('(^|[^А-Яа-яЁё])('
       '[Оо]дин|[Дд]ва|[Тт]ри|[Чч]етыре|[Пп]ять|[Шш]есть|[Сс]емь|[Вв]осемь|[Дд]евять|[Дд]есять'
       '|[Оо]диннадцать|[Дд]венадцать|[Тт]ринадцать|[Чч]етырнадцать|[Пп]ятнадцать|[Шш]естнадцать'
       '|[Сс]емнадцать|[Вв]осемнадцать|[Дд]евятнадцать|[Дд]вадцать|[Тт]ридцать|[Сс]орок'
       '|[Пп]ятьдесят|[Шш]естьдесят|[Сс]емьдесят|[Вв]осемьдесят|[Дд]евяносто|[Сс]то'
       ')([^А-Яа-яЁё]|$)'))
on conflict (library_id, local_artist_id, job_kind) where state in ('queued', 'leased', 'retry_wait')
do nothing;
