-- depends on: 0507_approve_ai_runs.sql
-- depends on: 0704_create_other_recordings.sql
-- MusicBrainz Delivery 9: the approvals of paid cover checks end when the server's owner switches AI off, as every AI run
-- does. Switched on again, nothing goes on by itself. Additive only.

create or replace function app.end_cover_approvals() returns trigger language plpgsql set search_path = pg_catalog as $$
begin
  update app.cover_check_settings set enabled = false, updated_at = now() where enabled;
  update app.edition_cover_settings set enabled = false, updated_at = now() where enabled;
  return null;
end $$;

drop trigger if exists ai_settings_end_cover_approvals on app.ai_settings;
create trigger ai_settings_end_cover_approvals after insert or update of enabled on app.ai_settings
  for each row when (not new.enabled) execute function app.end_cover_approvals();
