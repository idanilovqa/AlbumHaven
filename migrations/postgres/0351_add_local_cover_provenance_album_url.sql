-- Additive: a downloaded cover's provider badge links to the provider's own page for that album when the
-- provider gave one (owner 2026-12-05). Existing rows stay null and keep the provider-search link; nothing is
-- inferred. Rollback leaves the column unused.
alter table library.local_cover_provenance
    add column if not exists album_url text;

alter table library.local_cover_provenance
    drop constraint if exists local_cover_provenance_album_url_check;

alter table library.local_cover_provenance
    add constraint local_cover_provenance_album_url_check check (
        album_url is null or (album_url ~* '^https?://[^[:space:]]+$' and char_length(album_url) <= 2048)
    );
