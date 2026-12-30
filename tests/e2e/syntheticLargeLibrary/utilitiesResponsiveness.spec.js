import fs from 'node:fs';
import { seedLongAlbumCorrections } from '../helpers/musicbrainzLongAlbumCorrectionsFixture.js';
import { expect, test } from '../support/performanceFixtures.js';

import {
  buildBenchmarkValidationPayload,
  collectJsonResponsesDuringAction,
  evaluateUtilityRulesLocalBenchmark,
  expectPostgresLibraryBrowseTelemetry,
  logBenchmarkTimingResults,
  measureRulesOpen,
  measureUtilityTabSwitch,
  summarizePeakBytes,
  waitForUtilitiesBenchmarkWarmRoot,
} from '../helpers/index.js';
import { requirePostgresRuntimeEnv } from '../helpers/realAppBenchmarkHelpers.js';

const RULES_CASE_ID = 'FTC-UTIL-RULES-002';
const RULES_PATHNAME = '/utilities/rules';

// Run-only: the same pages before a decision, right after it and eight seconds later, with the earlier and the new way of
// following it in turns on one server and library.
async function measureDecisions(page) {
  const say = (label, value) => console.log(`[decision-run] ${label} ${JSON.stringify(value)}`);
  const builds = () => { const text = fs.existsSync('decision-run-builds.txt') ? fs.readFileSync('decision-run-builds.txt', 'utf8') : ''; fs.writeFileSync('decision-run-builds.txt', ''); return text.trim().split('\n').filter(Boolean).map((line) => JSON.parse(line)); };
  say('seeded', await seedLongAlbumCorrections({ appliedAlbums: 200, waitingAlbums: 60 }));
  const read = (url) => page.evaluate(async (target) => {
    const from = performance.now();
    const response = await fetch(target, { headers: { Accept: 'application/json' }, cache: 'no-store' });
    const text = await response.text();
    return { ms: Math.round(performance.now() - from), status: response.status, bytes: text.length, text };
  }, url);
  const pages = { gallery: '/view-data?surface=albums', start: '/', search: '/view-data?surface=albums&q=Long%20Fixture%20Album%2000010',
    rules: '/utilities/rules', loose: '/library/loose-tracks', problematic: '/utilities/problematic-files', queue: '/api/musicbrainz/corrections/edits' };
  const visit = async () => {
    const times = {};
    for (const [name, url] of Object.entries(pages)) { const seen = await read(url); times[name] = seen.status === 200 ? seen.ms : `HTTP ${seen.status}`; }
    return times;
  };
  const picked = async (section, kind, index) => {
    const album = JSON.parse((await read(`/api/musicbrainz/corrections/edits/${kind}?section=${section}`)).text).albums[index];
    const { field, disc_number, track_number, current_value, proposed_value } = album.rows[0];
    return { album_key: album.album_key, field, disc_number, track_number, current_value, proposed_value };
  };
  const decide = (action, section, row) => page.evaluate(async ([name, body]) => {
    const from = performance.now();
    const response = await fetch(`/api/musicbrainz/corrections/rows/${name}`, { method: 'POST', headers: { 'Content-Type': 'application/json', Accept: 'application/json' }, body: JSON.stringify(body) });
    return { ms: Math.round(performance.now() - from), status: response.status, answer: (await response.text()).slice(0, 200) };
  }, [action, { section, rows: [row] }]);
  await visit();
  await page.waitForTimeout(20000);
  say('settled', { times: await visit(), built: builds() });
  let round = 0;
  for (const mode of ['before 0', 'cure 0', 'before 1', 'cure 1', 'before 0', 'cure 0', 'before 1', 'cure 1']) {
    round += 1;
    try {
      fs.writeFileSync('decision-run-mode.txt', mode);
      const applied = await picked('applied', 'case', round);
      const waiting = await picked('review', 'track_title', round);
      for (const [action, section, row] of [['undo', 'applied', applied], ['redo', 'applied', applied], ['approve', 'review', waiting]]) {
        await visit();
        const earlier = await visit();
        builds();
        const decided = await decide(action, section, row);
        const after = await visit();
        const built = builds();
        await page.waitForTimeout(8000);
        const later = await visit();
        say(`${mode} round ${round} ${action}`, { decided, earlier, after, later, built, builtLater: builds() });
      }
    } catch (error) {
      say(`${mode} round ${round} ended early`, error.message.slice(0, 500));
    }
  }
}

test.describe(`${RULES_CASE_ID} synthetic-large utilities rules and sibling-tab responsiveness`, () => {

  test(`${RULES_CASE_ID} warmed Rules and the other utility tabs stay responsive and render their main information`, async ({
    galleryActions,
    navigationPanelActions,
    page,
    settingsModalAppBarActions,
    stepLogger,
    utilityAppearanceActions,
    utilityIntegrationsActions,
    utilityLogHistoryActions,
    utilityLoopsActions,
    utilityRulesActions,
    utilityRulesLocalReport,
    utilityTabBarActions,
  }) => {
    requirePostgresRuntimeEnv('the Rules benchmark');
    await galleryActions.goto();

    await stepLogger.step('Warm the root browse before opening Utilities into Rules', async () => {
      await waitForUtilitiesBenchmarkWarmRoot(galleryActions, navigationPanelActions);
    });
    test.setTimeout(1500000);
    await measureDecisions(page);

    let rulesPayloads = [];
    const rulesReadyMs = await stepLogger.step('Open Settings and switch directly into Rules', async () => {
      let timingMs = 0;
      rulesPayloads = await collectJsonResponsesDuringAction(
        page,
        (request) => new URL(request.url()).pathname === RULES_PATHNAME,
        async () => {
          timingMs = await measureRulesOpen(
            settingsModalAppBarActions,
            utilityTabBarActions,
            utilityRulesActions,
          );
        },
      );
      await utilityRulesLocalReport.recordTimingCheckpoint({
        key: 'rules-ready',
        label: 'Rules ready after opening Settings',
        timingMs,
      });
      return timingMs;
    });

    const rulesSummary = await stepLogger.step('Verify the Rules tab layout and selected rule detail', async () => {
      const rulesPayload = rulesPayloads.at(-1);
      expect(rulesPayload, 'Expected a live Rules response during the visible Settings flow.').toBeTruthy();
      expectPostgresLibraryBrowseTelemetry(rulesPayload);
      expect(rulesPayload.ok).toBe(true);
      expect(Array.isArray(rulesPayload.rules)).toBe(true);
      expect(rulesPayload.rules.length).toBeGreaterThan(0);
      expect(Array.isArray(rulesPayload.ignored_version_keys)).toBe(true);
      await utilityRulesActions.expectLayoutVisible();
      const summary = await utilityRulesActions.readSelectedRuleSummary();
      expect(summary.title, 'Expected the Rules detail title to render.').not.toBe('');
      expect(summary.description, 'Expected the Rules detail description to render.').not.toBe('');
      const count = await utilityRulesActions.utilityRulesTab.listItems.count();
      expect(count).toBe(rulesPayload.rules.length);
      return { ...summary, count };
    });

    const rulesMemory = await stepLogger.step('Sample idle memory after Rules becomes ready', async () => (
      utilityRulesLocalReport.recordPeakMemoryCheckpoint({
        key: 'rules-memory',
        label: 'Rules idle memory after initial load',
        details: {
          phase: 'rules_ready',
        },
      })
    ));

    const secondaryTabResults = [];
    await stepLogger.step('Open every other utility tab and verify its main information', async () => {
      const tabDefinitions = [
        {
          key: 'loops',
          readyAction: (options) => utilityLoopsActions.waitForReady(options),
          readSummary: () => utilityLoopsActions.readSummary(),
          checkpointKey: 'loops-ready',
          checkpointLabel: 'Loops ready after switching from Rules',
          memoryKey: 'loops-memory',
          memoryLabel: 'Loops idle memory after ready',
          assertSummary(summary) {
            expect(
              summary.groupCount > 0 || Boolean(summary.emptyState),
              'Expected the Loops tab to show either loop groups or its empty state.',
            ).toBe(true);
          },
        },
        {
          key: 'log-history',
          readyAction: (options) => utilityLogHistoryActions.waitForReady(options),
          readSummary: () => utilityLogHistoryActions.readSummary(),
          checkpointKey: 'log-history-ready',
          checkpointLabel: 'Log History ready after switching from Rules',
          memoryKey: 'log-history-memory',
          memoryLabel: 'Log History idle memory after ready',
          assertSummary(summary) {
            expect(
              summary.itemCount > 0 || Boolean(summary.emptyState),
              'Expected the Log History tab to show either history entries or its empty state.',
            ).toBe(true);
          },
        },
        {
          key: 'integrations',
          readyAction: (options) => utilityIntegrationsActions.waitForReady(options),
          readSummary: () => utilityIntegrationsActions.readSummary(),
          checkpointKey: 'integrations-ready',
          checkpointLabel: 'Integrations ready after switching from Rules',
          memoryKey: 'integrations-memory',
          memoryLabel: 'Integrations idle memory after ready',
          assertSummary(summary) {
            expect(summary.itemCount, 'Expected at least one Integrations list item.').toBeGreaterThan(0);
            expect(summary.detailTitle, 'Expected the Integrations detail title to render.').not.toBe('');
            expect(
              summary.hasLastfmForm || summary.libraryRootInputCount > 0,
              'Expected Integrations detail to show the Last.FM form or library settings inputs.',
            ).toBe(true);
          },
        },
        {
          key: 'appearance',
          readyAction: (options) => utilityAppearanceActions.waitForReady(options),
          readSummary: () => utilityAppearanceActions.readSummary(),
          checkpointKey: 'appearance-ready',
          checkpointLabel: 'Appearance ready after switching from Rules',
          memoryKey: 'appearance-memory',
          memoryLabel: 'Appearance idle memory after ready',
          assertSummary(summary) {
            expect(summary.itemCount, 'Expected all five Appearance pages.').toBe(5);
            expect(summary.sectionLabels).toEqual([
              'Main elements',
              'Player & Seekbar',
              'Selection & Hover',
              'Alerts',
              'Album page',
            ]);
            expect(summary.seekbarModeCount, 'Player controls stay unmounted on the Main elements page.').toBe(0);
            expect(summary.detailTitle).toBe('Main elements');
          },
        },
      ];

      for (const definition of tabDefinitions) {
        const readyMs = await measureUtilityTabSwitch(
          definition.key,
          utilityTabBarActions,
          definition.readyAction,
        );
        await utilityRulesLocalReport.recordTimingCheckpoint({
          key: definition.checkpointKey,
          label: definition.checkpointLabel,
          timingMs: readyMs,
        });

        const summary = await definition.readSummary();
        definition.assertSummary(summary);

        const memorySummary = await utilityRulesLocalReport.recordPeakMemoryCheckpoint({
          key: definition.memoryKey,
          label: definition.memoryLabel,
          details: {
            phase: definition.key,
          },
        });

        secondaryTabResults.push({
          key: definition.key,
          readyMs,
          summary,
          memorySummary,
        });
      }
    });

    await stepLogger.step('Close Settings cleanly after the Rules tab pass', async () => {
      await settingsModalAppBarActions.closeSettings();
    });

    const rawMetrics = {
      rulesReadyMs,
      rulesSummary,
      rulesCount: rulesSummary.count,
      rulesMemory,
      loopsReadyMs: secondaryTabResults.find((result) => result.key === 'loops')?.readyMs || 0,
      logHistoryReadyMs: secondaryTabResults.find((result) => result.key === 'log-history')?.readyMs || 0,
      integrationsReadyMs: secondaryTabResults.find((result) => result.key === 'integrations')?.readyMs || 0,
      appearanceReadyMs: secondaryTabResults.find((result) => result.key === 'appearance')?.readyMs || 0,
      peakTabMemoryBytes: summarizePeakBytes([
        rulesMemory,
        ...secondaryTabResults.map((result) => result.memorySummary),
      ]),
      validatedTabCount: secondaryTabResults.length + 1,
      secondaryTabResults,
    };

    const benchmarkEvaluation = evaluateUtilityRulesLocalBenchmark(rawMetrics);
    logBenchmarkTimingResults(benchmarkEvaluation);
    utilityRulesLocalReport.setMetricsPayload({
      ...rawMetrics,
      benchmarkValidation: buildBenchmarkValidationPayload(benchmarkEvaluation),
      benchmark: benchmarkEvaluation.benchmark,
      benchmarkResults: benchmarkEvaluation.results,
      benchmarkFailures: benchmarkEvaluation.failures,
    });
    expect(benchmarkEvaluation.failures, benchmarkEvaluation.failures.join('\n')).toEqual([]);
  });
});
