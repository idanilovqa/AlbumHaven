import { expect, test } from '../support/baseFixtures.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';
import { LibraryHomeFromSettings } from '../poms/libraryHomeFromSettings.js';
import { StartupProgress } from '../poms/startupProgress.js';
import { framesFrom, startFrameStateRecorder } from '../helpers/frameStateRecorder.js';
import { observeNavigationWork } from '../helpers/navigationWorkTrace.js';
import { attachPageTimings } from '../helpers/pageTimings.js';
import { defineTimingBudget, expectTimingBudget } from '../helpers/timingBudget.js';
import { expectSquareCorners, measureAnchorCorners } from '../helpers/anchorCornerMeasure.js';
import { waitForSettledMotion } from '../helpers/settledMotion.js';
import { RARITY_ALBUM } from '../helpers/looseTracksScenario.js';
import { TIMED_FUNCTIONAL_FAILURE_TRACE } from '../../../scripts/playwright-trace-options.cjs';

test.use({ trace: TIMED_FUNCTIONAL_FAILURE_TRACE });

// Artists of the functional-core fixture: Mastodon has artist information; Neal Morse is another artist to search.
const INFO_ARTIST = 'Mastodon';
const SEARCH_ARTIST = 'Neal Morse';
// The looseTracks fixture scenario seeds loose tracks named "Rarity ..." beside the "Two Track Rarity Fixture" album.
const LOOSE_MATCH_QUERY = 'Rarity';
const artistPage = (artist) => `/?surface=albums&artist=${encodeURIComponent(artist)}`;
// Owner-approved timing contracts (2026-11-29): Home after a search keeps FTC-MOBILE-HOME-003's main-thread
// budget; the Admin page and its first-tap menu answer within the page and control budgets.
const HOME_MAIN_THREAD = defineTimingBudget({ metricId: 'phone.homeAfterSearchMainThreadMs', targetMaximum: 1000 });
const ADMIN_OPEN = defineTimingBudget({ metricId: 'phone.adminPageOpenMs', targetMaximum: 1000 });
const ADMIN_MENU_FIRST_TAP = defineTimingBudget({ metricId: 'phone.adminMenuFirstTapMs', targetMaximum: 500 });

test.describe('phone owner regressions', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 } });

  test('FTC-MOBILE-HOME-004 phone Home shows Top albums and Top Artists disabled from its first frame and only Top tracks can be selected', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    let frames = [];

    await stepLogger.step('Mount Home for the first time from an artist page while every frame is recorded', async () => {
      await galleryActions.goto(artistPage(INFO_ARTIST));
      await galleryActions.waitForGalleryReady();
      await expect(mobileLayout.home).toBeHidden();
      const recorder = await startFrameStateRecorder(page, mobileLayout.homeTabProbes);
      await mobileLayout.homeLink.tap();
      await expect(mobileLayout.home).toBeVisible();
      await expect(mobileLayout.homeTab('tracks')).toHaveAttribute('aria-selected', 'true');

      // NEW-001: a finger on a disabled tab selects nothing.
      for (const key of ['albums', 'artists']) {
        const box = await mobileLayout.homeTab(key).boundingBox();
        await page.touchscreen.tap(box.x + box.width / 2, box.y + box.height / 2);
      }
      await page.waitForTimeout(500);
      frames = await recorder.finish();
    });

    await stepLogger.step('Every frame keeps Top albums and Top Artists disabled and Top tracks selected', async () => {
      const mounted = frames.filter(({ state }) => state.tracks.present);
      expect(mounted.length, 'Home tabs were recorded').toBeGreaterThan(0);
      for (const { at, state } of mounted) {
        for (const key of ['albums', 'artists']) {
          expect(state[key], `${key} at ${at} ms`).toMatchObject({ disabled: true, 'aria-disabled': 'true', 'aria-selected': 'false' });
        }
        expect(state.tracks, `tracks at ${at} ms`).toMatchObject({ disabled: false, 'aria-selected': 'true' });
        expect(state.albumsPanel.visible, `Top albums panel at ${at} ms`).toBe(false);
        expect(state.artistsPanel.visible, `Top Artists panel at ${at} ms`).toBe(false);
      }
      await expect(mobileLayout.homeTab('albums')).toBeDisabled();
      await expect(mobileLayout.homeTab('artists')).toBeDisabled();
      await expect(mobileLayout.homePanelFor('tracks')).toBeVisible();
      await expect(mobileLayout.homePanelFor('tracks')).toHaveText('Nothing to show yet. Work in progress.');
    });
  });

  test('FTC-MOBILE-HOME-005 phone search shows its results dot with the first results frame and Home after the search clears it at once within budget', { tag: ['@area:gallery-search', '@runner-exclusive'] }, async ({
    galleryActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    let initialFirstCard = '';

    await stepLogger.step('Open an artist page', async () => {
      await galleryActions.goto(artistPage(INFO_ARTIST));
      await galleryActions.waitForGalleryReady();
      await expect(mobileLayout.galleryCards.first()).toBeVisible();
      initialFirstCard = String(await mobileLayout.galleryCardTitles.first().textContent()).trim();
      await expect(mobileLayout.libraryButton).not.toHaveAttribute('data-search-results', /.*/);
    });

    await stepLogger.step('INT-016/INT-021: the dot is present in every frame from the first frame the results render', async () => {
      const recorder = await startFrameStateRecorder(page, mobileLayout.searchStateProbes);
      await mobileLayout.search(SEARCH_ARTIST);
      await searchToolbarActions.waitForQuery(SEARCH_ARTIST);
      await page.waitForTimeout(300);
      const frames = await recorder.finish();
      const results = framesFrom(frames, ({ state }) => state.firstCard.present && state.firstCard.text !== initialFirstCard);
      expect(results.length, 'the search results rendered while recorded').toBeGreaterThan(0);
      for (const { at, state } of results) {
        expect(state.libraryButton['data-search-results'], `results dot at ${at} ms after the submit`).toBe('true');
        expect(state.searchButton['data-indicator'], `query dot at ${at} ms`).toBe('dot');
        expect(state.searchButton['aria-description'], `query dot description at ${at} ms`).toBe('Search query present');
      }
    });

    await stepLogger.step('INT-016: Home clears the query, badge and dot in its first frame and stays within budget', async () => {
      const trace = await observeNavigationWork(page);
      const recorder = await startFrameStateRecorder(page, mobileLayout.searchStateProbes);
      await mobileLayout.homeLink.tap();
      await expect(mobileLayout.home).toBeVisible();
      await expect(mobileLayout.searchInput).toHaveValue('');
      await page.waitForTimeout(1500);
      const frames = await recorder.finish();
      const work = await trace.finish();
      const home = framesFrom(frames, ({ state }) => state.home.visible);
      expect(home.length, 'Home rendered while recorded').toBeGreaterThan(0);
      for (const { at, state } of home) {
        expect(state.input.value, `search field at ${at} ms`).toBe('');
        expect(state.searchButton['data-indicator'], `query dot at ${at} ms`).toBeNull();
        expect(state.searchButton['aria-description'], `query dot description at ${at} ms`).toBeNull();
        expect(state.libraryButton['data-search-results'], `results dot at ${at} ms`).toBeNull();
      }
      expect(new URL(page.url()).searchParams.get('q')).toBeNull();
      expectTimingBudget(expect, work.mainThreadMs, HOME_MAIN_THREAD, 'FTC-MOBILE-HOME-005 Home main-thread task time');
    });
  });

  test('FTC-MOBILE-HOME-007 a phone search with loose-track matches shows the Loose Tracks dot with the first results frame and Home clears both dots at once', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    let initialFirstCard = '';

    await stepLogger.step('Open an artist page with no search', async () => {
      await galleryActions.goto(artistPage(INFO_ARTIST));
      await galleryActions.waitForGalleryReady();
      initialFirstCard = String(await mobileLayout.galleryCardTitles.first().textContent()).trim();
      await expect(mobileLayout.looseTracksTab).not.toHaveAttribute('data-search-match', 'true');
    });

    await stepLogger.step('P2-MOB-1 / INT-016: the Artists dot and the Loose Tracks dot are present in every frame from the first results frame', async () => {
      const recorder = await startFrameStateRecorder(page, mobileLayout.searchStateProbes);
      await mobileLayout.search(LOOSE_MATCH_QUERY);
      await searchToolbarActions.waitForQuery(LOOSE_MATCH_QUERY);
      await galleryActions.waitForAlbumVisible(RARITY_ALBUM);
      await page.waitForTimeout(300);
      const frames = await recorder.finish();
      const results = framesFrom(frames, ({ state }) => state.firstCard.present && state.firstCard.text !== initialFirstCard);
      expect(results.length, 'the search results rendered while recorded').toBeGreaterThan(0);
      for (const { at, state } of results) {
        expect(state.libraryButton['data-search-results'], `Artists dot at ${at} ms after the submit`).toBe('true');
        expect(state.looseTracksTab['data-search-match'], `Loose Tracks dot at ${at} ms after the submit`).toBe('true');
        expect(state.looseTracksTab['aria-description'], `Loose Tracks dot description at ${at} ms`).toBe('Contains tracks matching your search');
      }
    });

    await stepLogger.step('INT-016/INT-021: Home clears the query and both dots in its first frame', async () => {
      const recorder = await startFrameStateRecorder(page, mobileLayout.searchStateProbes);
      await mobileLayout.homeLink.tap();
      await expect(mobileLayout.home).toBeVisible();
      await page.waitForTimeout(1000);
      const home = framesFrom(await recorder.finish(), ({ state }) => state.home.visible);
      expect(home.length, 'Home rendered while recorded').toBeGreaterThan(0);
      for (const { at, state } of home) {
        expect(state.input.value, `search field at ${at} ms`).toBe('');
        expect(state.libraryButton['data-search-results'], `Artists dot at ${at} ms`).toBeNull();
        expect(state.looseTracksTab['data-search-match'], `Loose Tracks dot at ${at} ms`).not.toBe('true');
      }
    });
  });

  test('FTC-MOBILE-HOME-006 phone empty search submit restores the full Artists tree and keeps the selected band instead of going Home', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    searchToolbarActions,
    stepLogger,
  }, testInfo) => {
    const mobileLayout = new MobileLayoutPage(page);
    let fullTree = [];
    let band = '';

    await stepLogger.step('Select a band from the full Artists tree', async () => {
      await galleryActions.goto('/?surface=albums');
      await mobileLayout.libraryButton.click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
      await mobileLayout.allArtists.click();
      await galleryActions.waitForGalleryReady();
      await mobileLayout.libraryButton.click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
      fullTree = await mobileLayout.readTreeArtistNames();
      expect(fullTree.length).toBeGreaterThan(3);
      band = fullTree.at(-1);
      await mobileLayout.artist(band).scrollIntoViewIfNeeded();
      await mobileLayout.artist(band).click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'true');
      await galleryActions.waitForGalleryReady();
    });

    await stepLogger.step('Search filters the tree', async () => {
      await mobileLayout.search(band);
      await searchToolbarActions.waitForQuery(band);
      await expect.poll(() => mobileLayout.readTreeArtistNames()).not.toEqual(fullTree);
    });

    await stepLogger.step('INT-021 / MOBILE-EMPTY-SEARCH: emptying the field and submitting restores the tree with the band kept', async () => {
      if (!(await mobileLayout.searchInput.isVisible())) await mobileLayout.searchButton.tap();
      await mobileLayout.searchInput.fill('');
      await mobileLayout.searchInput.press('Enter');
      await searchToolbarActions.waitForQuery('');
      await expect.poll(() => new URL(page.url()).searchParams.get('q')).toBeNull();
      await expect(mobileLayout.libraryButton).not.toHaveAttribute('data-search-results', /.*/);
      await expect(mobileLayout.home).toBeHidden();
      await expect(mobileLayout.galleryContextName).toHaveText(band);
      await expect.poll(() => mobileLayout.readTreeArtistNames()).toEqual(fullTree);
      const recorder = await startFrameStateRecorder(page, mobileLayout.drawerRevealProbes);
      await mobileLayout.libraryButton.click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
      await page.waitForTimeout(1200);
      const frames = await recorder.finish();
      await testInfo.attach('drawer-reveal-frames.json', { body: JSON.stringify(frames, null, 1), contentType: 'application/json' });
      // Once the drawer settles, the selected band sits whole inside the tree's visible box.
      const settled = frames.at(-1).state;
      expect(settled.rail.transform, 'the drawer finished sliding in').toBe('matrix(1, 0, 0, 1, 0, 0)');
      expect(settled.selected['data-sidebar-artist']).toBe(band);
      expect(settled.selected.rect.y, 'band row top inside the tree').toBeGreaterThanOrEqual(settled.list.rect.y);
      expect(settled.selected.rect.y + settled.selected.rect.height, 'band row bottom inside the tree')
        .toBeLessThanOrEqual(settled.list.rect.y + settled.list.rect.height);
      await expect(mobileLayout.currentTreeEntries).toHaveAttribute('data-sidebar-artist', band);
      await expect(mobileLayout.currentTreeEntries).toBeInViewport();
    });
  });

  test('FTC-MOBILE-SEARCH-001 phone search reopens with the query intact and the caret at its end every time', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    searchToolbarActions,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);

    const length = SEARCH_ARTIST.length;
    await stepLogger.step('Search: the field stays open with the query and gives up focus', async () => {
      await galleryActions.goto(artistPage(INFO_ARTIST));
      await galleryActions.waitForGalleryReady();
      await mobileLayout.search(SEARCH_ARTIST);
      await searchToolbarActions.waitForQuery(SEARCH_ARTIST);
      await expect(mobileLayout.searchInput).toBeVisible();
      await expect(mobileLayout.searchInput).not.toBeFocused();
      await expect(mobileLayout.searchInput).toHaveValue(SEARCH_ARTIST);
    });

    for (const round of [1, 2]) {
      await stepLogger.step(`INT-044 round ${round}: a finger on the start of the open field's query focuses it with the caret after the query`, async () => {
        await mobileLayout.tapSearchTextStart();
        await expect(mobileLayout.searchInput).toBeFocused();
        await mobileLayout.expectSearchCaretSettledAt(SEARCH_ARTIST, length);
        // Once focused, a finger places the caret where it lands.
        await mobileLayout.tapSearchTextStart();
        await expect.poll(async () => (await mobileLayout.readSearchCaret()).start).toBeLessThan(length);
        // Submitting again leaves the field open with the query and without focus, as the search did.
        await mobileLayout.searchInput.press('Enter');
        await expect(mobileLayout.searchInput).not.toBeFocused();
        await expect(mobileLayout.searchInput).toHaveValue(SEARCH_ARTIST);
      });
    }

    await stepLogger.step('Collapse the search field', async () => {
      await mobileLayout.tapSearchTextStart();
      await expect(mobileLayout.searchInput).toBeFocused();
      await mobileLayout.collapseSearch();
    });

    for (const round of [1, 2, 3]) {
      await stepLogger.step(`INT-043 round ${round}: the search button reopens the field with the caret after the query`, async () => {
        await mobileLayout.searchButton.tap();
        await expect(mobileLayout.searchInput).toBeVisible();
        await expect(mobileLayout.searchInput).toBeFocused();
        await mobileLayout.expectSearchCaretSettledAt(SEARCH_ARTIST, length);
        // The next round starts after a finger put the caret at the start of the query.
        await mobileLayout.tapSearchTextStart();
        await expect.poll(async () => (await mobileLayout.readSearchCaret()).start).toBeLessThan(length);
        await mobileLayout.collapseSearch();
        await mobileLayout.expectSearchDot(true);
      });
    }
  });

  test('FTC-MOBILE-SHEET-001 phone Artist information slides up on open and slides down on X and on a backdrop tap', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    const sheetShown = ({ state }) => state.sheet.visible && String(state.sheet.class).includes('is-mobile-artist-dialog');

    await stepLogger.step('Open an artist page with artist information', async () => {
      await galleryActions.goto(artistPage(INFO_ARTIST));
      await galleryActions.waitForGalleryReady();
      await expect(mobileLayout.galleryArtistInfoTrigger).toBeVisible();
    });

    for (const close of ['X', 'backdrop']) {
      await stepLogger.step(`INT-023: the sheet slides up, then slides down when closed with the ${close}`, async () => {
        const opening = await startFrameStateRecorder(page, mobileLayout.artistInfoSheetProbes);
        await mobileLayout.galleryArtistInfoTrigger.tap();
        await expect(mobileLayout.artistInfoSheet).toBeVisible();
        await expect(mobileLayout.artistInfoBackdrop).toBeVisible();
        await page.waitForTimeout(500);
        const opened = (await opening.finish()).filter(sheetShown);
        expect(opened.some(({ state }) => state.sheet.animations.includes('bottom-sheet-enter')), 'opening slides up').toBe(true);
        const restingTop = opened.at(-1).state.sheet.rect.y;

        const closing = await startFrameStateRecorder(page, mobileLayout.artistInfoSheetProbes);
        if (close === 'X') {
          await mobileLayout.artistInfoClose.tap();
        } else {
          const sheet = await mobileLayout.artistInfoSheet.boundingBox();
          await page.touchscreen.tap(195, Math.max(40, sheet.y / 2));
        }
        await expect(mobileLayout.artistInfoSheet).toBeHidden();
        await expect(mobileLayout.artistInfoBackdrop).toBeHidden();
        const closed = await closing.finish();
        const exiting = closed.filter(({ state }) => state.sheet.visible && state.sheet.animations.includes('bottom-sheet-exit'));
        expect(exiting.length, `closing with the ${close} slides down`).toBeGreaterThan(0);
        expect(Math.max(...exiting.map(({ state }) => state.sheet.rect.y)), `the sheet moves down while closing with the ${close}`)
          .toBeGreaterThan(restingTop);
        expect(closed.some(({ state }) => state.backdrop.animations.includes('bottom-sheet-backdrop-exit')), 'the backdrop fades out').toBe(true);
        // No frame drops the sheet before it has slid (no "just disappear").
        const firstHidden = closed.findIndex(({ state }) => !state.sheet.visible);
        expect(firstHidden, 'the sheet disappears only after its exit motion').toBeGreaterThan(closed.indexOf(exiting[0]));
      });
    }
  });

  test('FTC-MOBILE-DISMISS-001 a phone tap over an album behind an open drawer or dropdown only closes it and never opens or frames the album', { tag: '@area:gallery-search' }, async ({
    galleryActions,
    page,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);
    // Each surface at rest: its open state, then (the drawer) its resting place, then no motion left on it.
    const surfaces = [
      { name: 'Artists drawer', open: () => mobileLayout.libraryButton.tap(), surface: mobileLayout.artistRail,
        isOpen: async () => {
          await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
          // parity-check: allow-read-only-measurement-evaluate -- read the drawer's computed transform at rest
          await expect.poll(() => mobileLayout.artistRail.evaluate((rail) => getComputedStyle(rail).transform))
            .toBe('matrix(1, 0, 0, 1, 0, 0)');
          await waitForSettledMotion(mobileLayout.artistRail);
        },
        isClosed: () => expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'true') },
      { name: 'account dropdown', open: () => mobileLayout.settingsButton.tap(), surface: mobileLayout.accountMenu,
        isOpen: async () => {
          await expect(mobileLayout.accountMenu).toBeVisible();
          await waitForSettledMotion(mobileLayout.accountMenu);
        },
        isClosed: () => expect(mobileLayout.accountMenu).toBeHidden() },
    ];

    await stepLogger.step('Open the All artists gallery, whose cards fill every column', async () => {
      await galleryActions.goto('/?surface=albums');
      await mobileLayout.libraryButton.click();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'false');
      await mobileLayout.allArtists.click();
      await galleryActions.waitForGalleryReady();
      await expect(mobileLayout.artistRail).toHaveAttribute('aria-hidden', 'true');
      await expect(mobileLayout.galleryCards.nth(2)).toBeVisible();
    });

    for (const { name, open, surface, isOpen, isClosed } of surfaces) {
      await stepLogger.step(`SMALL-19: one tap over an album closes the ${name} and leaves the album untouched`, async () => {
        await open();
        await isOpen();
        const point = await mobileLayout.galleryCardPointBeside(surface);
        const recorder = await startFrameStateRecorder(page, mobileLayout.backdropTapProbes);
        await page.touchscreen.tap(point.x, point.y);
        await isClosed();
        await page.waitForTimeout(800);
        const frames = await recorder.finish();
        for (const { at, state } of frames) {
          expect(state.albumDetails.visible ?? false, `Album Details at ${at} ms`).toBe(false);
          for (const selector of mobileLayout.backdropTapProbes.gallery.matches) {
            expect(state.gallery[selector], `${selector} at ${at} ms`).toBe(0);
          }
        }
        await expect(mobileLayout.albumPage).toHaveCount(0);
        await expect(mobileLayout.home).toBeHidden();
      });
    }
  });

  test('FTC-SETTINGS-NAV-002 the phone Admin page opens and its menu opens on the first tap within budget', { tag: ['@area:settings', '@runner-exclusive'] }, async ({
    galleryActions,
    page,
    stepLogger,
  }, testInfo) => {
    const settings = new LibraryHomeFromSettings(page);
    const mobileLayout = new MobileLayoutPage(page);

    await stepLogger.step('ADMIN-SLOW: the Admin page opens within budget', async () => {
      await galleryActions.goto('/');
      await expect(mobileLayout.home).toBeVisible();
      // The owner taps Settings once the start-up screen has released the page, so the Admin clock
      // times opening Admin, not the end of start-up still running under that screen.
      await expect(new StartupProgress(page).overlay).toBeHidden();
      await mobileLayout.settingsButton.tap();
      await expect(mobileLayout.adminLink).toBeVisible();
      const recorder = await startFrameStateRecorder(page, settings.settingsProbes);
      try {
        await mobileLayout.adminLink.tap();
        await expect(settings.pageTitle).toHaveText('Users & access');
        const frames = await recorder.finish();
        const shown = frames.find(({ state }) => state.pageTitle.visible && state.pageTitle.text === 'Users & access');
        expect(shown, 'the Admin page title was recorded').toBeTruthy();
        expectTimingBudget(expect, shown.at, ADMIN_OPEN, 'FTC-SETTINGS-NAV-002 Admin page open');
      } catch (error) {
        // A slow open names its request or task (run 51662938559: 2020 ms with a silent server). Read only here,
        // after the open already failed: nothing is added between the tap and the recorded title.
        await attachPageTimings(testInfo, page, 'ftc-settings-nav-002-admin-open');
        throw error;
      }
    });

    await stepLogger.step('ADMIN-MENU-FIRST-TAP: the first tap on the menu button opens it within budget', async () => {
      await expect(settings.nav).toBeHidden();
      const recorder = await startFrameStateRecorder(page, settings.settingsProbes);
      await settings.navToggle.tap();
      await expect(settings.nav).toBeVisible();
      const frames = await recorder.finish();
      const opened = frames.find(({ state }) => state.nav.present && state.nav.visible);
      expect(opened, 'the opened menu was recorded').toBeTruthy();
      await expect(settings.navToggle).toHaveAttribute('aria-expanded', 'true');
      expectTimingBudget(expect, opened.at, ADMIN_MENU_FIRST_TAP, 'FTC-SETTINGS-NAV-002 Admin menu first tap');
    });
  });
});

test.describe('phone Appearance section picker', () => {
  test.use({ hasTouch: true, viewport: { width: 390, height: 844 }, deviceScaleFactor: 2 });

  test('FTC-APPEARANCE-ANCHOR-001 the phone Appearance section picker joins its menu with square corners and no grey or rounded bits', { tag: '@area:settings' }, async ({
    galleryActions,
    page,
    stepLogger,
  }) => {
    const mobileLayout = new MobileLayoutPage(page);

    await stepLogger.step('Open the phone Appearance section picker in the running app', async () => {
      await galleryActions.goto('/');
      await expect(mobileLayout.home).toBeVisible();
      // While it fades out, the start-up screen lets clicks through but still covers what a screenshot measures.
      await expect(new StartupProgress(page).overlay).toBeHidden();
      await mobileLayout.openSettings();
      await mobileLayout.subsectionButton.click();
      await expect(mobileLayout.subsectionMenu).toBeVisible();
      await expect(mobileLayout.settingsSectionControl).toHaveClass(/trigger-anchor-open/);
      await waitForSettledMotion(mobileLayout.subsectionMenu);
      await waitForSettledMotion(mobileLayout.settingsSectionControl);
    });

    await stepLogger.step('APPEARANCE-SECTION-DROPDOWN / DROPDOWN-CORNER-JOINS: every joined corner is square with one 2 px line', async () => {
      const result = await measureAnchorCorners(page, mobileLayout.settingsSectionControl, mobileLayout.subsectionMenu);
      expectSquareCorners(expect, result, { label: 'phone Appearance sections' });
    });
  });
});
