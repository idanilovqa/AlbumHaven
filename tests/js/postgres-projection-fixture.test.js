import assert from 'node:assert/strict';
import test from 'node:test';

test('projection fixture stales one isolated local library through the setup role', async () => {
  const { markRelationProjectionStale } = await import('../e2e/helpers/postgresProjectionFixture.js');
  const calls = [];
  const env = {
    ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL:
      'postgresql://album_haven_migrator:test-only@127.0.0.1:54329/album_haven_fake_e2e',
  };

  const affected = await markRelationProjectionStale({
    env,
    platform: 'linux',
    execFileAsync: async (command, args, options) => {
      calls.push({ command, args, options });
      return { stdout: '1\n' };
    },
  });

  assert.equal(affected, 1);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].command, 'psql');
  assert.match(calls[0].args.find((argument) => argument.startsWith('--dbname=')),
    /^--dbname=postgresql:\/\/album_haven_migrator@127\.0\.0\.1:54329\/album_haven_fake_e2e$/u);
  assert.equal(calls[0].options.env.PGPASSWORD, 'test-only');
  const sql = calls[0].args.at(-1);
  assert.match(sql, /join app\.bootstrap_owners/u);
  assert.match(sql, /'relation_projection'.*'relation_views'.*'relations_last_built'/su);
  assert.match(sql, /select count\(\*\) from updated/u);
});

test('projection fixture rejects non-isolated databases before launching psql', async () => {
  const { markRelationProjectionStale } = await import('../e2e/helpers/postgresProjectionFixture.js');
  await assert.rejects(
    markRelationProjectionStale({
      env: { ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL: 'postgresql://postgres@localhost:54329/postgres' },
      execFileAsync: async () => { throw new Error('must not connect'); },
    }),
    /requires album_haven_fake_e2e\/album_haven_migrator/u,
  );
});

test('projection fixture removes one library relation compatibility evidence through the setup role', async () => {
  const { removeRelationCompatibilityEvidence } = await import('../e2e/helpers/postgresProjectionFixture.js');
  const calls = [];
  const removed = await removeRelationCompatibilityEvidence({
    env: {
      ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL:
        'postgresql://album_haven_migrator:test-only@127.0.0.1:54329/album_haven_fake_e2e',
    },
    platform: 'linux',
    execFileAsync: async (command, args) => {
      calls.push({ command, args });
      return { stdout: '1\n' };
    },
  });

  assert.equal(removed, 1);
  const sql = calls[0].args.at(-1);
  assert.match(sql, /delete from library\.local_relation_compatibility_state/u);
  assert.match(sql, /join app\.bootstrap_owners/u);
});

test('projection fixture reads the first-start work still to build through the setup role', async () => {
  const { readFirstStartWork } = await import('../e2e/helpers/postgresProjectionFixture.js');
  const calls = [];
  const work = await readFirstStartWork({
    env: {
      ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL:
        'postgresql://album_haven_migrator:test-only@127.0.0.1:54329/album_haven_fake_e2e',
    },
    platform: 'linux',
    execFileAsync: async (command, args) => {
      calls.push({ command, args });
      return { stdout: '0 0\n' };
    },
  });

  assert.deepEqual(work, { relationStates: 0, galleryHeaders: 0 });
  const sql = calls[0].args.at(-1);
  assert.match(sql, /library\.local_relation_projection_state/u);
  assert.match(sql, /library\.gallery_membership_headers/u);
  assert.doesNotMatch(sql, /\b(insert|update|delete)\b/iu);
});
