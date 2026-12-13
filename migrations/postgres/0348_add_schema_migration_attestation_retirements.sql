-- depends on: 0210_create_schema_migration_attestations.sql
-- A later ledger reconciliation, still without rewriting history. 0210 lets one
-- reconciliation record attestations once; when repository files later arrive with
-- names or bytes the ledger already explains differently, that history must be
-- explained again, explicitly:
--   * an attestation stops applying only through one append-only retirement, recorded
--     by a later reconciliation migration with the owner's approval and a reason the
--     strict release migrator re-checks against the ledger and repository;
--   * a repository file whose exact bytes the ledger recorded under its former name is
--     accepted through an 'applied-under-former-name' attestation naming that ledger row;
--   * a re-attestation of the same (name, repository checksum, ledger checksum) by a
--     later reconciliation is a distinct row, so the identity includes the
--     reconciliation migration; the migrator still accepts exactly one active match.
-- Like 0210 this writes no rows: attestations and retirements are recorded per database
-- by the reviewed reconciliation tooling.

alter table ops.schema_migration_attestations add column if not exists applied_as text;

alter table ops.schema_migration_attestations
  drop constraint if exists schema_migration_attestations_disposition_check,
  drop constraint if exists schema_migration_attestations_shape_check;

alter table ops.schema_migration_attestations
  -- applied-under-former-name: the ledger holds these exact repository bytes under the
  --                            name in applied_as (a renumbered migration); the name
  --                            itself is absent from the ledger
  add constraint schema_migration_attestations_disposition_check check (
    disposition in (
      'contract-present', 'contract-present-with-extras', 'superseded-by-unmerged',
      'not-applied', 'historical-ledger-row', 'applied-under-former-name'
    )
  ),
  add constraint schema_migration_attestations_shape_check check (
    case disposition
      when 'historical-ledger-row' then repository_checksum is null and ledger_checksum is not null
      when 'applied-under-former-name' then repository_checksum is not null and ledger_checksum is null
      else repository_checksum is not null and repository_checksum is distinct from ledger_checksum
    end
    and (disposition = 'superseded-by-unmerged') = (superseded_by is not null)
    and (superseded_by is null or cardinality(superseded_by) > 0)
    and (disposition = 'applied-under-former-name') = (applied_as is not null)
    and (applied_as is null
         or (applied_as ~ '^[0-9]{4}_[a-z0-9_]+\.sql$' and applied_as <> migration_name))
  );

drop index if exists ops.schema_migration_attestations_identity_idx;
create unique index if not exists schema_migration_attestations_identity_idx
  on ops.schema_migration_attestations
     (migration_name, repository_checksum, ledger_checksum, reconciliation_migration_name)
  nulls not distinct;

create table if not exists ops.schema_migration_attestation_retirements (
  -- No foreign key: its check locks the attestation FOR KEY SHARE, which needs the UPDATE
  -- privilege 0210 revoked. The release migrator rejects a retirement naming no attestation.
  attestation_id bigint primary key,
  -- repository-file-arrived: a historical-ledger-row attestation whose name is now a
  --                          repository file, accepted by its own checksum or attestation
  -- reattested:              the same reconciliation recorded a fresh attestation of the
  --                          same name and checksums from current catalog evidence
  reason text not null,
  reconciliation_migration_name text not null,
  reconciliation_migration_checksum text not null,
  approval_reference text not null,
  approved_at timestamptz not null,
  retired_at timestamptz not null default now(),
  retired_by name not null default current_user,
  constraint schema_migration_attestation_retirements_reason_check
    check (reason in ('repository-file-arrived', 'reattested')),
  constraint schema_migration_attestation_retirements_reconciliation_check check (
    reconciliation_migration_name ~ '^[0-9]{4}_[a-z0-9_]+\.sql$'
    and reconciliation_migration_checksum ~ '^[0-9a-f]{64}$'
  ),
  constraint schema_migration_attestation_retirements_approval_check
    check (length(btrim(approval_reference)) > 0)
);

create or replace function ops.reject_schema_migration_retirement_change()
returns trigger
language plpgsql
set search_path = pg_catalog
as $function$
begin
  raise exception using
    errcode = '55000',
    message = 'ops.schema_migration_attestation_retirements is append-only';
end
$function$;

drop trigger if exists schema_migration_attestation_retirements_append_only
  on ops.schema_migration_attestation_retirements;
create trigger schema_migration_attestation_retirements_append_only
  before update or delete on ops.schema_migration_attestation_retirements
  for each row execute function ops.reject_schema_migration_retirement_change();

drop trigger if exists schema_migration_attestation_retirements_no_truncate
  on ops.schema_migration_attestation_retirements;
create trigger schema_migration_attestation_retirements_no_truncate
  before truncate on ops.schema_migration_attestation_retirements
  for each statement execute function ops.reject_schema_migration_retirement_change();

revoke update, delete, truncate on table ops.schema_migration_attestation_retirements from current_user;

do $$
begin
  if exists (select 1 from pg_roles where rolname = 'album_haven_app') then
    revoke all on table ops.schema_migration_attestation_retirements from album_haven_app;
  end if;
  if exists (select 1 from pg_roles where rolname = 'album_haven_readonly') then
    grant select on table ops.schema_migration_attestation_retirements to album_haven_readonly;
  end if;
end $$;
