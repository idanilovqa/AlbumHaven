-- D2 row 21: Settings "Exclude languages". The languages whose Latin forms (track titles, album
-- titles, artist names) are hidden for this account and client profile. Cyrillic is never given a
-- Latin form, so Russian is not a choice. Additive: empty for every existing row, no backfill.
-- Rollback: drop the column.
alter table app.user_appearance_preferences
    add column if not exists excluded_transliteration_languages text[] not null default '{}';

alter table app.user_appearance_preferences
    drop constraint if exists user_appearance_excluded_transliteration_languages_check;

alter table app.user_appearance_preferences
    add constraint user_appearance_excluded_transliteration_languages_check
    check (excluded_transliteration_languages <@ array['jpn', 'zho', 'kor', 'ell', 'ara', 'heb', 'tha', 'other']::text[]);
