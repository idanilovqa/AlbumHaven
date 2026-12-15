// DIAG (P9-CI-033, never merged): request origins and database rows for FTC-SEARCH-NAV-002:412 and FTC-TAGS-052.
import { execFile } from 'node:child_process';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { resolvePlaywrightPython } = require('../../../scripts/playwright-python.cjs');

export async function startRequestOriginLog(page, label, pattern = /\/view-data|\/album-details/) {
  const started = Date.now();
  const session = await page.context().newCDPSession(page);
  await session.send('Network.enable');
  session.on('Network.requestWillBeSent', ({ request, initiator }) => {
    if (!pattern.test(request.url)) return;
    const frames = (initiator?.stack?.callFrames || [])
      .concat(initiator?.stack?.parent?.callFrames || [], initiator?.stack?.parent?.parent?.callFrames || [])
      .slice(0, 18)
      .map(({ functionName, url, lineNumber }) => `${functionName || '(anon)'}@${String(url).split('/').pop()}:${lineNumber + 1}`);
    console.log(`[p9-diag] ${label} +${Date.now() - started}ms ${request.method} ${request.url.replace(/^https?:\/\/[^/]+/, '')} via ${frames.join(' < ')}`);
  });
  return { mark: (text) => console.log(`[p9-diag] ${label} +${Date.now() - started}ms mark ${text}`) };
}

export async function logViewState(page, label) {
  // parity-check: allow-read-only-measurement-evaluate -- DIAG: the selected artist's mounted albums versus the counts the clear compares
  const view = await page.evaluate(() => {
    const v = typeof state !== 'undefined' ? state.view || {} : {};
    const selected = String(v.selected_artist || '').trim();
    const group = (v.primary_artist_groups || []).find((g) => String(g?.artist || g?.artist_display || '').trim() === selected);
    const sidebar = (list) => (Array.isArray(list) ? list.find((item) => String(item?.artist || '').trim() === selected)?.count : undefined) ?? null;
    const scope = v.listen_through_scope_candidates?.artist;
    return {
      query: v.query ?? null, selected,
      mountedPrimaryAlbums: Array.isArray(group?.albums) ? group.albums.length : null,
      mountedPrimaryRelationships: (group?.albums || []).reduce((acc, a) => { const k = a?.artist_relationship || 'none'; acc[k] = (acc[k] || 0) + 1; return acc; }, {}),
      currentSidebarCount: sidebar(v.artists_sidebar),
      preSearchSidebarCount: sidebar(state.ui?.preSearchView?.artists_sidebar),
      completionDenominator: String(scope?.artist_ref || '').trim() === selected ? scope?.local_completion_denominator?.album_count ?? null : null,
      groups: (v.artist_groups || []).map((g) => `${g?.artist}:${(g?.albums || []).length}`).slice(0, 12),
    };
  });
  console.log(`[p9-diag] ${label} view ${JSON.stringify(view).slice(0, 3000)}`);
}

export async function dumpRowsMatching(needle, label, tablePattern = '%') {
  const script = `
import os, sys, psycopg
from psycopg import sql
needle = sys.argv[1]
try:
    with psycopg.connect(os.environ["ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL"]) as c:
        tables = c.execute("select table_schema, table_name from information_schema.tables where table_schema in ('library', 'app', 'ops') and table_type = 'BASE TABLE' and table_name similar to %s order by 1, 2", (sys.argv[2],)).fetchall()
        for schema, table in tables:
            try:
                rows = c.execute(sql.SQL("select row_to_json(t)::text from {} t where row_to_json(t)::text ilike %s limit 25").format(sql.Identifier(schema, table)), ('%' + needle + '%',)).fetchall()
            except Exception as error:
                c.rollback(); print(f"[p9-diag] ${label} rows {schema}.{table} unavailable {type(error).__name__}"); continue
            for (row,) in rows: print(f"[p9-diag] ${label} rows {schema}.{table} {row[:2500]}")
except Exception as error:
    print(f"[p9-diag] ${label} rows failed {type(error).__name__}")
`;
  const output = await new Promise((resolve) => execFile(resolvePlaywrightPython(), ['-c', script, needle, tablePattern],
    { env: process.env, maxBuffer: 64 * 1024 * 1024 },
    (error, stdout) => resolve(`${stdout}${error ? `[p9-diag] ${label} rows exit ${error.code}` : ''}`)));
  console.log(output);
}
