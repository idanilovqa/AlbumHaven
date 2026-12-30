-- 0918_prepare_release_covers_and_note_sources.sql
-- depends on: 0917_keep_a_want_list_per_member.sql
--
-- New Releases (owner, 2026-12-30): every card shows its cover at once, and names the site its album comes from.
--
-- integration.release_catalog.source: the news site that announced the album, '' when MusicBrainz lists it or the
--   site was not noted. Rows from before this file stay unknown until their site names them again.
-- integration.release_catalog.cover_ready_at: when the card's picture was put into library.remote_cover_previews.
-- integration.release_catalog.cover_tried_at: when that was last tried, so a picture that fails waits an hour.
-- integration.release_shop_links.picture_ready_at, picture_tried_at: the same for a shop's own picture.
-- integration.release_shop_links.price, currency: the shop's lowest price of the edition, null when it states none.
-- hidden_reason 'double': the same album is listed under another name (same artist, date, tracks and length).
--
-- Rollback: drop the index and the seven columns.

alter table integration.release_catalog add column if not exists source text not null default '';
alter table integration.release_catalog add column if not exists cover_ready_at timestamptz;
alter table integration.release_catalog add column if not exists cover_tried_at timestamptz;
alter table integration.release_shop_links add column if not exists picture_ready_at timestamptz;
alter table integration.release_shop_links add column if not exists picture_tried_at timestamptz;
alter table integration.release_shop_links add column if not exists price numeric(10, 2);
alter table integration.release_shop_links add column if not exists currency text not null default '';
create index if not exists release_catalog_cover_waiting_idx
  on integration.release_catalog (release_date desc, id desc)
  where cover_url <> '' and cover_ready_at is null;
