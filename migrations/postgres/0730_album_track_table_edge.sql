-- Album page setting "Outline track tables".
-- Additive: existing rows keep today's look (the outline shows). Rollback: drop the column.
alter table app.user_appearance_preferences
    add column if not exists album_track_table_edge text not null default 'enabled';

alter table app.user_appearance_preferences
    drop constraint if exists user_appearance_album_track_table_edge_check;

alter table app.user_appearance_preferences
    add constraint user_appearance_album_track_table_edge_check
    check (album_track_table_edge in ('enabled', 'disabled'));
