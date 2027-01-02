import { runIsolatedSetupStatement } from './postgresProjectionFixture.js';

const TABLE = 'library.local_album_musicbrainz_correction_groups';
const literal = (value) => `'${String(value).replaceAll("'", "''")}'`;
// Words of the statement that reads a kind's page of albums (_KIND_PAGE_ALBUMS_SQL in musicbrainz_corrections_postgres.py)
// and of no other statement of the app that reads this table.
const PAGE_READ = 'as kinds(kind)';

// The isolated E2E database refuses the app's reads of some Edits Queue kinds: `times` is how often each kind's reads
// fail, null for every time. The app's role meets a policy that raises for a row of such a kind; the read's own section
// and kind are compared first (cheap and leakproof), so no other kind's read meets one. A refused read is counted by a
// sequence, which its rollback leaves counted. Only the queue's own page read is refused (PAGE_READ): the app's
// background comparison reads the same rows by no kind, 5 s after a start and after saves, and one that met the policy
// spent a kind's only refusal before the page asked (FTC-MBID-063, 01-02).
// Returns `allow(kind)`, after which that kind's reads answer, and `remove()`.
export async function refuseEditsQueueKinds(times) {
  const name = `e2e_refuse_kinds_${process.pid}_${Date.now()}`;
  const kinds = Object.entries(times).map(([kind, count], index) => ({ kind, count, sequence: `library.${name}_${index}` }));
  await runIsolatedSetupStatement([
    'begin;',
    ...kinds.map(({ sequence }) => `create sequence ${sequence};`),
    `create function library.${name}(grouping_read text) returns boolean language plpgsql volatile security definer cost 10000 as $refuse$ begin`,
    `if position(${literal(PAGE_READ)} in current_query()) = 0 then return true; end if;`,
    ...kinds.map(({ kind, count, sequence }) => `if grouping_read = ${literal(kind)}`
      + (count === null ? '' : ` and nextval('${sequence}') <= ${Number(count)}`)
      + " then raise exception 'E2E: the database refuses this kind'; end if;"),
    'return true; end $refuse$;',
    `create policy ${name}_all on ${TABLE} for all using (true) with check (true);`,
    `create policy ${name} on ${TABLE} as restrictive for select using (library.${name}(grouping));`,
    `alter table ${TABLE} enable row level security;`,
    'commit;',
  ].join('\n'));
  return {
    allow: (kind) => runIsolatedSetupStatement(`alter policy ${name} on ${TABLE}
      using (grouping = ${literal(kind)} or library.${name}(grouping));`),
    remove: async () => {
      await runIsolatedSetupStatement(['begin;', `alter table ${TABLE} disable row level security;`,
        `drop policy ${name} on ${TABLE};`, `drop policy ${name}_all on ${TABLE};`, `drop function library.${name}(text);`,
        ...kinds.map(({ sequence }) => `drop sequence ${sequence};`), 'commit;'].join('\n'));
      const left = await runIsolatedSetupStatement(`select count(*) from pg_catalog.pg_policy where polname like '${name}%';`);
      if (left !== '0') throw new Error('The E2E policy that refuses Edits Queue kinds is still there.');
    },
  };
}
