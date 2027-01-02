-- The album titles a user set in Edit Tags. One row per album artist, title and edition, written by that save
-- alone, in its transaction. The title-typo rule (two titles one letter apart in one folder are one album) never
-- joins an album whose title is here: a split the user saved stays a split each time its folder is built again.
--
-- The keys are the builder's own: the folded album artist, title and edition of the saved files. A build reads
-- the rows of the titles it is building, by (library_id, title_key). At most one row per title a user typed;
-- nothing is written at migration time and no existing tag is read as a choice. Rollback: drop the table.

create table if not exists library.user_titled_albums (
  library_id bigint not null references library.libraries(id) on delete cascade,
  title_key text not null check (title_key <> ''),
  artist_key text not null,
  edition_key text not null default '',
  account_id bigint,
  set_at timestamptz not null default now(),
  primary key (library_id, title_key, artist_key, edition_key)
);

revoke all on table library.user_titled_albums from public;

do $privileges$
begin
  if pg_catalog.to_regrole('album_haven_app') is not null then
    grant select, insert, update, delete on table library.user_titled_albums to album_haven_app;
  end if;
  if pg_catalog.to_regrole('album_haven_readonly') is not null then
    grant select on table library.user_titled_albums to album_haven_readonly;
  end if;
  if pg_catalog.to_regrole('album_haven_migrator') is not null then
    grant all privileges on table library.user_titled_albums to album_haven_migrator;
  end if;
end
$privileges$;
