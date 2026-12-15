-- depends on: 0411_store_musicbrainz_release_group_tags.sql
-- MusicBrainz Delivery 2: MusicBrainz's official genre list, and what each MusicBrainz tag is.
-- Additive only. The list is stored as rows and replaced only by the explicit refresh job
-- (scripts/refresh_musicbrainz_genres.py), never on startup. Every tag is classified once, by
-- key, when an enrichment write first stores it; the refresh job reclassifies stored tags
-- against a new list. A reviewed class always wins over the computed one.

create table if not exists integration.musicbrainz_genres (
  mbid uuid primary key,
  name text not null check (char_length(name) between 1 and 256),
  disambiguation text check (disambiguation is null or char_length(disambiguation) <= 1024),
  -- The tag fold below, and the same without spaces ("synthpop" finds "synth-pop").
  normal_form text not null check (char_length(normal_form) between 1 and 256),
  squashed_form text generated always as (replace(normal_form, ' ', '')) stored,
  refreshed_at timestamptz not null
);
create index if not exists musicbrainz_genres_normal_form_idx on integration.musicbrainz_genres (normal_form);
create index if not exists musicbrainz_genres_squashed_form_idx on integration.musicbrainz_genres (squashed_form);

create table if not exists integration.musicbrainz_genre_aliases (
  genre_mbid uuid not null references integration.musicbrainz_genres(mbid) on delete cascade,
  alias text not null check (char_length(alias) between 1 and 256),
  normal_form text not null check (char_length(normal_form) between 1 and 256),
  primary key (genre_mbid, normal_form)
);
create index if not exists musicbrainz_genre_aliases_normal_form_idx
  on integration.musicbrainz_genre_aliases (normal_form);

-- The reviewed word map: words that name a genre at the end of a tag ("russian rock"), mood
-- words, places and nationalities, roles and other non-genre words, and abbreviations with
-- what they stand for. Reviews change these rows, never code.
create table if not exists integration.musicbrainz_tag_words (
  word text not null check (char_length(word) between 1 and 64 and word = lower(word)),
  kind text not null check (kind in ('genre_word', 'mood', 'place', 'junk', 'abbreviation')),
  expansion text check (expansion is null or char_length(expansion) between 1 and 128),
  check ((kind = 'abbreviation') = (expansion is not null)),
  -- A word may have several kinds: "prog" ends "neo-prog" and abbreviates "prog rock".
  primary key (word, kind)
);

-- One row per tag, keyed by MusicBrainz's normalized tag name. genre_name names the official
-- genre the tag is, when it is one.
create table if not exists integration.musicbrainz_tag_classes (
  tag_normalized text primary key check (char_length(tag_normalized) between 1 and 256),
  computed_class text not null check (computed_class in ('genre', 'mood', 'junk', 'unclassified')),
  computed_genre_name text check (computed_genre_name is null or char_length(computed_genre_name) between 1 and 256),
  -- official, alias, compound, genre word, year, place, role, mood; null when unclassified.
  rule text check (rule is null or char_length(rule) between 1 and 32),
  reviewed_class text check (reviewed_class is null or reviewed_class in ('genre', 'mood', 'junk')),
  reviewed_genre_name text check (reviewed_genre_name is null or char_length(reviewed_genre_name) between 1 and 256),
  tag_class text generated always as (coalesce(reviewed_class, computed_class)) stored,
  genre_name text generated always as (
    case when reviewed_class is null then computed_genre_name
         when reviewed_class = 'genre' then reviewed_genre_name end
  ) stored,
  classified_at timestamptz not null
);
create index if not exists musicbrainz_tag_classes_class_idx on integration.musicbrainz_tag_classes (tag_class);

-- One row: when the list was last refreshed and the stored tags last reclassified.
create table if not exists integration.musicbrainz_genre_catalog_state (
  id smallint primary key default 1 check (id = 1),
  genres_refreshed_at timestamptz,
  genre_count integer not null default 0 check (genre_count >= 0),
  tags_classified_at timestamptz,
  tag_count integer not null default 0 check (tag_count >= 0)
);

-- Lower case, "&" as "and", hyphens, slashes, underscores and dots as spaces, single spaces.
create or replace function integration.musicbrainz_tag_normal_form(value text)
returns text language sql immutable parallel safe as $$
  select btrim(regexp_replace(regexp_replace(lower(replace(coalesce(value, ''), '&', ' and ')),
    '[-_/.]+', ' ', 'g'), '\s+', ' ', 'g'))
$$;

-- The official genre a tag names: exactly, without spaces, or with its abbreviations spelled out.
create or replace function integration.musicbrainz_official_genre(value text)
returns text language sql stable parallel safe as $$
  with forms as (
    select integration.musicbrainz_tag_normal_form(value) as normal_form
  ), expanded as (
    select forms.normal_form, coalesce((
      select string_agg(coalesce(words.expansion, part.word), ' ' order by part.position)
      from unnest(string_to_array(forms.normal_form, ' ')) with ordinality as part(word, position)
      left join integration.musicbrainz_tag_words words on words.word = part.word and words.kind = 'abbreviation'
    ), forms.normal_form) as expanded_form
    from forms
  )
  select genres.name
  from expanded
  join integration.musicbrainz_genres genres
    on genres.normal_form in (expanded.normal_form, expanded.expanded_form)
    or genres.squashed_form in (replace(expanded.normal_form, ' ', ''), replace(expanded.expanded_form, ' ', ''))
  order by genres.normal_form = expanded.normal_form desc, genres.name
  limit 1
$$;

-- The rules, in order: an official genre; an alias of one; a compound whose every part is a genre
-- ("jazz and blues", "alternative/indie rock"); a year or decade; only places; a last word that
-- names a genre; a role or other non-genre word; only mood words; else unclassified.
create or replace function integration.classify_musicbrainz_tag(value text)
returns table (tag_class text, genre_name text, rule text)
language plpgsql stable parallel safe as $$
declare
  v_normal text := integration.musicbrainz_tag_normal_form(value);
  v_words text[] := string_to_array(integration.musicbrainz_tag_normal_form(value), ' ');
  v_last text;
  v_parts text[];
  v_genre text;
begin
  if v_normal = '' then
    return query select 'junk'::text, null::text, 'role'::text;
    return;
  end if;
  v_last := v_words[cardinality(v_words)];
  v_genre := integration.musicbrainz_official_genre(value);
  if v_genre is not null then
    return query select 'genre'::text, v_genre, 'official'::text;
    return;
  end if;
  select genres.name into v_genre
  from integration.musicbrainz_genre_aliases aliases
  join integration.musicbrainz_genres genres on genres.mbid = aliases.genre_mbid
  where aliases.normal_form = v_normal
  order by genres.name limit 1;
  if v_genre is not null then
    return query select 'genre'::text, v_genre, 'alias'::text;
    return;
  end if;
  v_parts := array(
    select btrim(piece.text) from regexp_split_to_table(lower(value), '\s*(/|,|\+|&|\mand\M)\s*') as piece(text)
    where btrim(piece.text) <> '');
  if cardinality(v_parts) > 1 and not exists (
    select 1 from unnest(v_parts) as part(text)
    where integration.musicbrainz_official_genre(part.text) is null
      and not exists (
        select 1 from integration.musicbrainz_tag_words tag_words
        where tag_words.kind = 'genre_word'
          and tag_words.word = (regexp_split_to_array(integration.musicbrainz_tag_normal_form(part.text), ' '))[
            array_length(regexp_split_to_array(integration.musicbrainz_tag_normal_form(part.text), ' '), 1)])
  ) then
    return query select 'genre'::text, null::text, 'compound'::text;
    return;
  end if;
  if v_normal ~ '\m(1[89]|20)[0-9]{2}\M|\m[0-9]+s\M' and not exists (
    select 1 from integration.musicbrainz_tag_words tag_words where tag_words.kind = 'genre_word' and tag_words.word = v_last
  ) then
    return query select 'junk'::text, null::text, 'year'::text;
    return;
  end if;
  if not exists (
    select 1 from unnest(v_words) as part(word)
    where not exists (select 1 from integration.musicbrainz_tag_words tag_words
                      where tag_words.word = part.word and tag_words.kind = 'place')
  ) then
    return query select 'junk'::text, null::text, 'place'::text;
    return;
  end if;
  if exists (select 1 from integration.musicbrainz_tag_words tag_words
             where tag_words.kind = 'genre_word' and tag_words.word = v_last) then
    return query select 'genre'::text, null::text, 'genre word'::text;
    return;
  end if;
  if exists (select 1 from unnest(v_words) as part(word) join integration.musicbrainz_tag_words tag_words
             on tag_words.word = part.word and tag_words.kind = 'junk') then
    return query select 'junk'::text, null::text, 'role'::text;
    return;
  end if;
  if not exists (
    select 1 from unnest(v_words) as part(word)
    where not exists (select 1 from integration.musicbrainz_tag_words tag_words
                      where tag_words.word = part.word and tag_words.kind = 'mood')
  ) then
    return query select 'mood'::text, null::text, 'mood'::text;
    return;
  end if;
  return query select 'unclassified'::text, null::text, null::text;
end
$$;

-- A tag stored by an enrichment write is classified once, by key; a tag already classified (or
-- reviewed) is left as it is. Called once per write statement with that write's tags.
create or replace function integration.classify_new_musicbrainz_tags(tags text[])
returns void language sql as $$
  insert into integration.musicbrainz_tag_classes (
    tag_normalized, computed_class, computed_genre_name, rule, classified_at)
  select stored.tag_normalized, classified.tag_class, classified.genre_name, classified.rule, now()
  from (
    select distinct tag as tag_normalized from unnest(tags) as tag
    where char_length(tag) between 1 and 256
      and not exists (select 1 from integration.musicbrainz_tag_classes classes where classes.tag_normalized = tag)
  ) stored
  cross join lateral integration.classify_musicbrainz_tag(stored.tag_normalized) classified
  on conflict (tag_normalized) do nothing
$$;

create or replace function integration.classify_new_musicbrainz_artist_tags()
returns trigger language plpgsql as $$
begin
  perform integration.classify_new_musicbrainz_tags(array(select inserted.tag_normalized from inserted_tags inserted));
  return null;
end
$$;

drop trigger if exists musicbrainz_artist_tags_classify on integration.musicbrainz_artist_tags;
create trigger musicbrainz_artist_tags_classify
  after insert on integration.musicbrainz_artist_tags
  referencing new table as inserted_tags
  for each statement execute function integration.classify_new_musicbrainz_artist_tags();

-- Release-group tags (0411's tags jsonb, [{name, count}]) are keyed like artist tags: the name
-- casefolded. Only rows whose tags changed are read; 0411's one-time backfill writes through the
-- same upsert, so every release-group tag reaches this trigger.
create or replace function integration.musicbrainz_release_group_tag_keys(tags jsonb)
returns setof text language sql immutable parallel safe as $$
  select lower(normalize(btrim(tag ->> 'name'), NFC))
  from jsonb_array_elements(case when jsonb_typeof(tags) = 'array' then tags else '[]'::jsonb end) as tag
$$;

create or replace function integration.classify_inserted_musicbrainz_release_group_tags()
returns trigger language plpgsql as $$
begin
  perform integration.classify_new_musicbrainz_tags(array(
    select integration.musicbrainz_release_group_tag_keys(changed.tags) from changed_groups changed));
  return null;
end
$$;

create or replace function integration.classify_updated_musicbrainz_release_group_tags()
returns trigger language plpgsql as $$
begin
  perform integration.classify_new_musicbrainz_tags(array(
    select integration.musicbrainz_release_group_tag_keys(changed.tags)
    from changed_groups changed join previous_groups previous on previous.mbid = changed.mbid
    where previous.tags is distinct from changed.tags));
  return null;
end
$$;

-- Postgres allows no transition tables with a column list, so the update trigger compares old
-- and new tags itself.
drop trigger if exists musicbrainz_release_group_tags_classify_insert on integration.musicbrainz_release_groups;
create trigger musicbrainz_release_group_tags_classify_insert
  after insert on integration.musicbrainz_release_groups
  referencing new table as changed_groups
  for each statement execute function integration.classify_inserted_musicbrainz_release_group_tags();
drop trigger if exists musicbrainz_release_group_tags_classify_update on integration.musicbrainz_release_groups;
create trigger musicbrainz_release_group_tags_classify_update
  after update on integration.musicbrainz_release_groups
  referencing old table as previous_groups new table as changed_groups
  for each statement execute function integration.classify_updated_musicbrainz_release_group_tags();

insert into integration.musicbrainz_genre_catalog_state (id) values (1) on conflict (id) do nothing;

-- The reviewed word map, drafted against the 2,232-genre list and a production-size library's tags.
insert into integration.musicbrainz_tag_words (word, kind, expansion)
select word, 'genre_word', null from unnest(array[
  'rock', 'metal', 'jazz', 'pop', 'punk', 'prog', 'blues', 'folk', 'core', 'hardcore', 'wave', 'hop', 'step',
  'house', 'techno', 'trance', 'soul', 'funk', 'rap', 'ambient', 'electronic', 'electronica', 'grunge', 'doom',
  'thrash', 'sludge', 'psychedelia', 'fusion', 'reggae', 'ska', 'disco', 'country', 'classical', 'opera',
  'chanson', 'schlager'
]) as word
union all
select word, 'mood', null from unnest(array[
  'melancholic', 'melancholy', 'dark', 'mellow', 'romantic', 'epic', 'sad', 'happy', 'chill', 'calm',
  'aggressive', 'energetic', 'uplifting', 'dreamy', 'emotional', 'beautiful', 'relaxing', 'angry', 'moody',
  'haunting', 'ethereal'
]) as word
union all
select word, 'place', null from unnest(array[
  'british', 'uk', 'english', 'american', 'russian', 'european', 'german', 'swedish', 'italian', 'finnish',
  'usa', 'norwegian', 'canadian', 'french', 'irish', 'japanese', 'dutch', 'united', 'states', 'kingdom',
  'estados', 'unidos', 'reino', 'unido', 'alemanha', 'brasil', 'noruega', 'scottish', 'welsh', 'australian',
  'polish', 'spanish', 'brazilian', 'danish', 'belgian', 'austrian', 'swiss', 'icelandic', 'greek',
  'portuguese', 'hungarian', 'czech', 'ukrainian', 'israeli', 'mexican', 'argentinian', 'argentine',
  'chilean', 'turkish', 'indian', 'chinese', 'korean', 'soviet', 'ussr', 'scandinavian', 'nordic', 'african',
  'finland', 'sweden', 'norway', 'germany', 'england', 'britain', 'london', 'canada', 'russia', 'japan',
  'france', 'italy', 'ireland', 'australia', 'new', 'york', 'california', 'international'
]) as word
union all
select word, 'junk', null from unnest(array[
  'composer', 'composers', 'producer', 'singer', 'singers', 'songwriter', 'vocalist', 'guitarist', 'pianist',
  'drummer', 'bassist', 'conductor', 'dj', 'band', 'group', 'duo', 'trio', 'female', 'male', 'vocals', 'vocal',
  'victim', 'died', 'dead', 'seen', 'favorite', 'favourite', 'favorites', 'owned', 'check', 'artist',
  'artists', 'label', 'award', 'winner', 'academy', 'queer', 'lgbt'
]) as word
union all
select word, 'abbreviation', expansion from (values
  ('prog', 'progressive'), ('alt', 'alternative'), ('trad', 'traditional')
) as abbreviations(word, expansion)
on conflict (word, kind) do nothing;

-- Reviewed classes: the artist tags of a production-size library that the rules above left
-- unclassified, each read and decided by hand: a style of music, including regional and scene
-- styles, is a genre; moods, places, years, roles, instruments alone, ratings and personal tags are
-- not. Tags genuinely unsure stay
-- unclassified (not shown) and are not listed; so are the non-genres that name people, places or
-- labels, which unclassified hides the same way. Three rule-made non-genres are overridden to genre.
-- The computed class stays 'unclassified' until the refresh job computes it; the review wins either way.
insert into integration.musicbrainz_tag_classes (tag_normalized, computed_class, reviewed_class, classified_at)
select reviewed.tag, 'unclassified', reviewed.class, now()
from (
select tag, 'genre' from unnest(array[
  'a cappella', 'acid croft', 'adult alternative', 'adult contemporary', 'afro-cuban', 'afrosoul',
  'alternative', 'alternative progressive', 'alternative rnb', 'alternative rock music', 'alternative
  singer/songwriter', 'ambient music', 'american primitivism', 'arabic classical music', 'arabic music',
  'avant-garde music', 'beat', 'big music', 'british invasion', 'britrock', 'canadian soundtrack', 'cantautore',
  'canterbury', 'chamber avantprog', 'chamber music', 'chiptunes', 'choral', 'cinematic music', 'classic
  soundtrack', 'classical music', 'comedy music', 'congotronics', 'contemporary classical music', 'contemporary
  folk music', 'contemporary instrumental', 'contemporary singer/songwriter', 'cool cymru', 'dance music',
  'dimotika', 'doujin', 'easy listening soundtracks and musicals', 'egyptian music', 'electronic dance music',
  'electronic grind', 'electronic music', 'elektroniskt', 'english folk music', 'epic black', 'epic music',
  'experimental electro', 'experimental music', 'film music', 'film score', 'film soundtrack', 'folk baroque',
  'folk music', 'folkprog', 'french touch', 'gabberpop', 'glam rock music', 'goth', 'gothenburg sound',
  'hawaiian music', 'heavy metal music', 'hindustani classical music', 'house music', 'indie', 'indie dance',
  'irish folk music', 'italian soundtrack', 'japanese soundtrack', 'jazz piano', 'jazzcore', 'kannada
  devotional', 'kosmische', 'kosmische musik', 'kote kei', 'koteosa kei', 'kraut', 'lo-fi indie', 'lăutărească',
  'melodic death', 'middle eastern music', 'minimalist music', 'mizrahi', 'modern composition', 'modern jazz
  piano', 'modern swing', 'motion picture music', 'motorik', 'movie tunes', 'musical theater', 'musiques du
  monde', 'neo-canterbury', 'neo-medieval music', 'neo-psychedelic', 'neoceltic', 'neoclassical', 'neoclassical
  progressive', 'neoprog', 'neotango', 'new age music', 'new weird america', 'nordic folk music', 'nu-gaze',
  'nubian music', 'orchestral soundtrack', 'original score', 'osdm', 'pbr&b', 'pop and chart', 'pop music',
  'popular music', 'post black', 'post-alternative', 'prog related', 'progressive new age', 'progressive rock
  music', 'progressive thrash powermetal', 'progrock', 'pronk', 'proto-hyperpop', 'psych', 'psychedelic rock
  music', 'psychrock', 'psydub', 'raga', 'reggae music', 'rio', 'rnb', 'rock and indie', 'rock español', 'rock
  in opposition', 'rock music', 'rock n roll', 'rock progresivo italiano', 'rock progressivo italiano', 'rock''n
  roll', 'rpi', 'score', 'scorecore', 'show/musical', 'shred', 'soul music', 'soundtrack', 'soundtrack music',
  'soundtracks', 'southern gothic', 'space music', 'spacegrunge', 'spaghetti western', 'stage & screen',
  'standards', 'stoner', 'swing music', 'swingmetal', 'symphonic power', 'synthpunk', 'taiko', 'tanbi kei',
  'television music', 'tishoumaren', 'traditional folk music', 'traditional music', 'traditional: ireland',
  'trancecore', 'tuareg guitar', 'tuareg music', 'turkish psych', 'variété française', 'vgm', 'video game
  music', 'viking music', 'vikingarock', 'vintage italian soundtrack', 'vocal music', 'western classical music',
  'windmill scene', 'world', 'world music', 'サウンドトラック', 'ポップ', '和太鼓'
]::text[]) as tag
union all
select tag, 'mood' from unnest(array[
  'alienation', 'anthemic', 'anxiety', 'beauty', 'bittersweet', 'cold', 'coldness', 'darkness', 'delicate',
  'depressive', 'dissonant', 'droning', 'emotions', 'evil', 'existential', 'feelings', 'funereal', 'futuristic',
  'glorious', 'glory', 'groovy', 'happiness', 'hatred', 'hope', 'hypnotic', 'introspection', 'introspective',
  'joy', 'lethargic', 'lonely', 'longing', 'loss', 'love', 'lush', 'meditative', 'melancholia', 'minimalistic',
  'mysterious', 'mysticism', 'nihilistic', 'nocturnal', 'ominous', 'pastoral', 'peace', 'poetic', 'power',
  'relaxed', 'repetitive', 'romance', 'sad music', 'sad songs', 'sentimental', 'slow', 'solitude', 'somber',
  'sombre', 'soothing', 'sorrow', 'spacey', 'suffering', 'unique', 'warm'
]::text[]) as tag
) as reviewed(tag, class)
on conflict (tag_normalized) do update set reviewed_class = excluded.reviewed_class;

revoke all on table
  integration.musicbrainz_genres,
  integration.musicbrainz_genre_aliases,
  integration.musicbrainz_tag_words,
  integration.musicbrainz_tag_classes,
  integration.musicbrainz_genre_catalog_state
from public;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table integration.musicbrainz_genres, integration.musicbrainz_genre_aliases,
      integration.musicbrainz_tag_words, integration.musicbrainz_tag_classes,
      integration.musicbrainz_genre_catalog_state to album_haven_readonly;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    -- The refresh job replaces the list and reclassifies; enrichment writes add tag classes.
    grant select, insert, update, delete on table integration.musicbrainz_genres,
      integration.musicbrainz_genre_aliases to album_haven_app;
    grant select, insert, update on table integration.musicbrainz_tag_classes,
      integration.musicbrainz_genre_catalog_state to album_haven_app;
    grant select on table integration.musicbrainz_tag_words to album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_migrator') then
    grant select, insert, update, delete on table integration.musicbrainz_genres,
      integration.musicbrainz_genre_aliases, integration.musicbrainz_tag_words,
      integration.musicbrainz_tag_classes, integration.musicbrainz_genre_catalog_state to album_haven_migrator;
  end if;
end $$;
