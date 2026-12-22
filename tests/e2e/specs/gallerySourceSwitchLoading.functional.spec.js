import fs from 'node:fs';
import path from 'node:path';

import { expect, test } from '../support/baseFixtures.js';
import { NavigationFrameActions } from '../actions/navigationFrameActions.js';
import {
  generatePlayableMp3Source,
  materializeTaggedAlbum,
  materializeTaggedTrack,
} from '../helpers/libraryFilesystemWatcherFixture.js';
import { createLibraryRootsFixture } from '../helpers/libraryRootsFixture.js';
import { AlbumCard } from '../poms/albumCard.js';
import { GallerySourceSwitch } from '../poms/gallerySourceSwitch.js';
import { SettingsIntegrations } from '../poms/settingsIntegrations.js';

const ARTIST = 'Source Switch Arrivals Artist';
const ALBUM = 'Source Switch Arrivals Album';
const OWNED_FOLDER = 'New Arrivals source switch';

async function writeNewArrivalsAlbum(ownedRoot) {
  const sourceRoot = fs.mkdtempSync(path.join(path.dirname(ownedRoot), '.source-switch-'));
  try {
    const source = path.join(sourceRoot, 'source.mp3');
    await generatePlayableMp3Source(source);
    await materializeTaggedAlbum({
      stagingParent: path.dirname(ownedRoot),
      destination: path.join(ownedRoot, ARTIST, ALBUM),
      buildAlbum: album => materializeTaggedTrack({
        source,
        destination: path.join(album, '01 - Arrival Signal.mp3'),
        metadata: { trackArtist: ARTIST, albumArtist: ARTIST, album: ALBUM, year: 2026, title: 'Arrival Signal', trackNumber: 1 },
      }),
    });
  } finally {
    fs.rmSync(sourceRoot, { recursive: true });
  }
}

async function openLibrarySettings({ settings, settingsModalAppBarActions, utilityIntegrationsActions, utilityTabBarActions }) {
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('integrations');
  await utilityIntegrationsActions.waitForReady();
  await settings.navigation('Library').click();
  await expect(settings.save).toBeEnabled();
}

// Adds a New Arrivals folder holding one album; returns the settings to restore and that folder.
async function addNewArrivalsAlbum(fixtures) {
  const { settings, appBarActions } = fixtures;
  await openLibrarySettings(fixtures);
  const before = await settings.readSettings();
  if (before.new_arrivals_roots.length) await settings.add('New Arrivals');
  // The picker base belongs to this app; a chosen sibling folder reveals where it is.
  await settings.chooseLast('New Arrivals', 'Incoming additional');
  const ownedRoot = path.join(path.dirname(await settings.roots('New Arrivals').last().inputValue()), OWNED_FOLDER);
  await writeNewArrivalsAlbum(ownedRoot);
  await settings.chooseLast('New Arrivals', OWNED_FOLDER);
  expect((await settings.saveResult()).status).toBe(200);
  await appBarActions.waitForIncrementalScanComplete();
  return { before, ownedRoot };
}

async function restoreNewArrivals(fixtures, { before, ownedRoot } = {}) {
  const { settings, appBarActions } = fixtures;
  if (before) {
    await openLibrarySettings(fixtures);
    const retained = Math.max(1, before.new_arrivals_roots.length);
    while (await settings.roots('New Arrivals').count() > retained) await settings.removeLast('New Arrivals');
    if (!before.new_arrivals_roots.length) await settings.removeLast('New Arrivals');
    expect((await settings.saveResult()).status).toBe(200);
    expect(await settings.readSettings()).toEqual(before);
    await appBarActions.waitForIncrementalScanComplete();
  }
  if (ownedRoot && fs.existsSync(ownedRoot)) fs.rmSync(ownedRoot, { recursive: true, maxRetries: 10, retryDelay: 200 });
}

const sourcesUrl = categories => `/?surface=albums&gallery_scope=all${categories.map(category => `&category=${category}`).join('')}`;

test('FTC-GALLERY-SOURCES-001 switching to only New Arrivals shows loading, never an empty Library', {
  tag: '@area:gallery-search',
}, async ({
  page, appBarActions, galleryActions, settingsModalAppBarActions, stepLogger,
  utilityIntegrationsActions, utilityTabBarActions,
}) => {
  test.setTimeout(240000);
  const settings = new SettingsIntegrations(page);
  const gallery = new GallerySourceSwitch(page);
  const fixtures = { settings, appBarActions, settingsModalAppBarActions, utilityIntegrationsActions, utilityTabBarActions };
  let added;
  try {
    await stepLogger.step('Add a New Arrivals folder holding one album', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      added = await addNewArrivalsAlbum(fixtures);
    });

    await stepLogger.step('Open the Main Library alone, then turn every source off', async () => {
      await galleryActions.goto(sourcesUrl(['main_library']));
      await galleryActions.waitForGalleryReady();
      await expect(gallery.cards.first()).toBeVisible();
      expect(await galleryActions.hasVisibleAlbum(ALBUM)).toBe(false);
      await gallery.openSources();
      await gallery.source('Main Library').click();
      await expect(gallery.source('Main Library')).toHaveAttribute('aria-checked', 'false');
      await expect(gallery.emptySelection).toHaveText('Select at least one of the sources to see the Library');
    });

    await stepLogger.step('Switch to only New Arrivals: loading shows until its album renders', async () => {
      const observation = await gallery.observeFramesWhileEnabling('new_arrivals');
      let frames;
      try {
        await gallery.source('New Arrivals').click();
        await galleryActions.waitForAlbumVisible(ALBUM, { timeout: 60000 });
        await expect(gallery.loader).toBeHidden();
      } finally {
        frames = (await observation.finish()).filter(frame => frame.sourceOn);
      }
      expect(frames.length).toBeGreaterThan(0);
      expect(frames.filter(frame => !frame.loaderVisible && frame.cards === 0)).toEqual([]);
      expect(frames.some(frame => frame.loaderVisible && !frame.galleryVisible
        && frame.loaderTitle === 'Loading selection')).toBe(true);
      await expect(gallery.cards).toHaveCount(1);
      await expect(gallery.cards.first()).toContainText(ALBUM);
    });
  } finally {
    await restoreNewArrivals(fixtures, added);
  }
});

// SMALL-12: each switch shows its scope's exact count at once; the subheader never disappears or moves.
const SOURCE_TOGGLES = Object.freeze([
  { label: 'New Arrivals', after: ['main_library'] },
  { label: 'New Arrivals', after: ['main_library', 'new_arrivals'] },
  { label: 'Main Library', after: ['new_arrivals'] },
  { label: 'Main Library', after: ['main_library', 'new_arrivals'] },
]);

test('FTC-GALLERY-SOURCES-010 every source switch shows its exact count on the first frame and the subheader never moves', {
  tag: '@area:gallery-search',
}, async ({
  page, appBarActions, freshBrowserSession, galleryActions, settingsModalAppBarActions, stepLogger,
  utilityIntegrationsActions, utilityTabBarActions,
}, testInfo) => {
  test.setTimeout(300000);
  const settings = new SettingsIntegrations(page);
  const gallery = new GallerySourceSwitch(page);
  const frames = new NavigationFrameActions(page, testInfo);
  const fixtures = { settings, appBarActions, settingsModalAppBarActions, utilityIntegrationsActions, utilityTabBarActions };
  let added;
  try {
    await stepLogger.step('Add a New Arrivals folder holding one album', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      added = await addNewArrivalsAlbum(fixtures);
    });

    const expectedSummaries = await stepLogger.step('Read each source scope\'s count from a fresh load of that scope', async () => {
      const session = await freshBrowserSession.create();
      const sessionFrames = new NavigationFrameActions(session.page, testInfo);
      const summaries = {};
      for (const categories of [['main_library'], ['new_arrivals'], ['main_library', 'new_arrivals']]) {
        await session.galleryActions.goto(sourcesUrl(categories));
        await session.galleryActions.waitForGalleryReady();
        const settled = await sessionFrames.readSettled();
        expect(settled.summary).toMatch(/\d/u);
        summaries[categories.join('|')] = settled.summary;
      }
      expect(new Set(Object.values(summaries)).size).toBe(3);
      return summaries;
    });

    await stepLogger.step('Open Main Library and New Arrivals together', async () => {
      await galleryActions.goto(sourcesUrl(['main_library', 'new_arrivals']));
      await galleryActions.waitForGalleryReady();
      await gallery.openSources();
    });

    for (const { label, after } of SOURCE_TOGGLES) {
      await stepLogger.step(`Switch ${label} to show ${after.join(' and ')}: the exact count shows at once`, async () => {
        const expected = expectedSummaries[after.join('|')];
        const before = await frames.readSettled();
        const recording = await frames.record();
        await gallery.source(label).click();
        await expect.poll(async () => (await recording.read()).at(-1)?.summary, { timeout: 60000 }).toBe(expected);
        const recorded = await frames.finishWhenQuiet(recording);
        const switched = recorded.filter(frame => Object.entries(frame.sources)
          .every(([source, on]) => on === after.includes(source)));
        expect(switched.length).toBeGreaterThan(0);
        // From the frame the switch shows the new sources, the count is already theirs.
        expect(switched.filter(frame => frame.summary !== expected)
          .map(({ at, summary, contextName, loaderVisible, galleryVisible }) => ({
            at, summary, contextName, loaderVisible, galleryVisible,
          }))).toEqual([]);
        // The subheader never disappears, shows another number, or moves.
        expect(recorded.filter(frame => ![before.summary, expected].includes(frame.summary)
          || frame.summaryBox?.x !== before.summaryBox.x || frame.summaryBox?.y !== before.summaryBox.y)
          .map(({ at, summary, summaryBox, contextName, loaderVisible, loaderTitle, galleryVisible, sources }) => ({
            at, summary, summaryBox, contextName, loaderVisible, loaderTitle, galleryVisible, sources,
          }))).toEqual([]);
      });
    }
  } finally {
    await restoreNewArrivals(fixtures, added);
  }
});

const SOURCES_ARTIST = 'Roots Sources Artist';
const SOURCES_ALBUMS = Object.freeze({
  'Main Library': 'Roots Sources Main Album',
  Hoard: 'Roots Sources Hoard Album',
  'New Arrivals': 'Roots Sources Arrival Album',
});

// Owner-approved 2026-11-29 (catalog N4, N5 / CHAT-01, FTC-LIBROOTS-009 / 010): the Sources selection is
// carried by the address bar through Back, Forward and reload, is remembered for the account in a fresh
// sign-in, and hiding then showing a source hides then restores exactly its albums.
test('FTC-GALLERY-SOURCES-002 the Sources selection follows Back and Forward and reload and is remembered for the account', {
  tag: '@area:gallery-search',
}, async ({
  page, freshBrowserSession, galleryActions, libraryRootsActions, searchToolbarActions, stepLogger,
}) => {
  test.setTimeout(420000);
  const gallery = new GallerySourceSwitch(page);
  const { albumCard } = galleryActions.galleryPage;
  let before;
  let fixture;
  const expectAlbums = async (cards, visibleLabels) => {
    for (const [label, album] of Object.entries(SOURCES_ALBUMS)) {
      await expect(cards.cardByAlbumName(album)).toHaveCount(visibleLabels.includes(label) ? 1 : 0, { timeout: 60000 });
    }
  };
  try {
    await stepLogger.step('Save a Main Library, a Hoard and a New Arrivals root with one album each', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      for (const [label, album] of Object.entries(SOURCES_ALBUMS)) {
        const root = fixture.root(`Roots E2E Sources ${label}`);
        await fixture.album({ directory: path.join(root, album), artist: SOURCES_ARTIST, album, year: 2010, titles: [`${label} Signal`] });
        await libraryRootsActions.chooseRoot(label, path.basename(root));
      }
      await libraryRootsActions.saveAndIndex();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(SOURCES_ARTIST, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(SOURCES_ARTIST);
      await expectAlbums(albumCard, ['Main Library', 'Hoard', 'New Arrivals']);
      await expect(albumCard.cardByAlbumName(SOURCES_ALBUMS['New Arrivals'])).toHaveAttribute('data-library-sources', 'new_arrivals');
      await expect(albumCard.cardByAlbumName(SOURCES_ALBUMS.Hoard)).toHaveAttribute('data-library-sources', 'hoard');
      await expect(albumCard.cardByAlbumName(SOURCES_ALBUMS['Main Library'])).toHaveAttribute('data-library-sources', 'main');
    });

    await stepLogger.step('Turning Hoard off, then New Arrivals off, hides exactly their albums and writes the address bar', async () => {
      await gallery.toggle('Hoard');
      await expectAlbums(albumCard, ['Main Library', 'New Arrivals']);
      expect(gallery.urlCategories()).toEqual(['main_library', 'new_arrivals']);
      await gallery.toggle('New Arrivals');
      await expectAlbums(albumCard, ['Main Library']);
      expect(gallery.urlCategories()).toEqual(['main_library']);
    });

    await stepLogger.step('Back restores Hoard-off, Forward New Arrivals-off, and reload keeps it', async () => {
      await page.goBack();
      await expectAlbums(albumCard, ['Main Library', 'New Arrivals']);
      expect(gallery.urlCategories()).toEqual(['main_library', 'new_arrivals']);
      await gallery.openSources();
      expect(await gallery.readSourceStates()).toEqual({ 'Main Library': 'true', Hoard: 'false', 'New Arrivals': 'true' });
      await page.goForward();
      await expectAlbums(albumCard, ['Main Library']);
      expect(gallery.urlCategories()).toEqual(['main_library']);
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await expectAlbums(albumCard, ['Main Library']);
      await gallery.openSources();
      expect(await gallery.readSourceStates()).toEqual({ 'Main Library': 'true', Hoard: 'false', 'New Arrivals': 'false' });
    });

    await stepLogger.step('A fresh sign-in without a selection in the address bar opens with the remembered sources', async () => {
      const other = await freshBrowserSession.create();
      const otherGallery = new GallerySourceSwitch(other.page);
      const otherCards = new AlbumCard(other.page, test.info());
      await other.page.goto(`/?surface=albums&q=${encodeURIComponent(SOURCES_ARTIST)}`);
      await expect(otherCards.cardByAlbumName(SOURCES_ALBUMS['Main Library'])).toHaveCount(1, { timeout: 60000 });
      await expectAlbums(otherCards, ['Main Library']);
      await otherGallery.openSources();
      expect(await otherGallery.readSourceStates()).toEqual({ 'Main Library': 'true', Hoard: 'false', 'New Arrivals': 'false' });
    });

    await stepLogger.step('Showing Hoard and New Arrivals again restores their albums', async () => {
      await gallery.toggle('Hoard');
      await expectAlbums(albumCard, ['Main Library', 'Hoard']);
      await gallery.toggle('New Arrivals');
      await expectAlbums(albumCard, ['Main Library', 'Hoard', 'New Arrivals']);
    });
  } finally {
    if (before) await libraryRootsActions.restore(before);
    fixture?.cleanup();
  }
});

const EMPTY_ARRIVALS_ARTIST = 'Roots Empty Arrivals Artist';
const EMPTY_ARRIVALS_ALBUM = 'Roots Empty Arrivals Album';

// Owner decision 2026-11-29 (catalog N6): New Arrivals alone with no album shows "No new arrivals.", a
// newly copied album replaces it without a reload, and deleting that album brings it back.
test('FTC-GALLERY-SOURCES-003 New Arrivals alone and empty says No new arrivals until an album arrives', {
  tag: '@area:gallery-search',
}, async ({
  page, galleryActions, libraryFilesystemWatcherActions, libraryRootsActions, stepLogger,
}) => {
  test.setTimeout(420000);
  const gallery = new GallerySourceSwitch(page);
  const { albumCard } = galleryActions.galleryPage;
  let before;
  let fixture;
  let arrivals;
  try {
    await stepLogger.step('Save an empty New Arrivals root and show New Arrivals alone', async () => {
      await galleryActions.goto();
      await galleryActions.waitForGalleryReady();
      await libraryRootsActions.open();
      before = await libraryRootsActions.readSettings();
      fixture = createLibraryRootsFixture(await libraryRootsActions.readPickerBase());
      arrivals = fixture.root('Roots E2E Empty Arrivals');
      await libraryRootsActions.chooseRoot('New Arrivals', path.basename(arrivals));
      await libraryRootsActions.saveAndIndex();
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await gallery.toggle('Hoard');
      await gallery.toggle('Main Library');
      await expect(gallery.emptySelection).toHaveText('No new arrivals.', { timeout: 60000 });
      await expect(gallery.cards).toHaveCount(0);
      await expect(gallery.loader).toBeHidden();
    });

    await stepLogger.step('A copied album replaces the message without a reload', async () => {
      const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
      await fixture.album({
        directory: path.join(arrivals, EMPTY_ARRIVALS_ALBUM), artist: EMPTY_ARRIVALS_ARTIST, album: EMPTY_ARRIVALS_ALBUM,
        year: 2024, titles: ['Empty Arrivals Signal'],
      });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
      await expect(albumCard.cardByAlbumName(EMPTY_ARRIVALS_ALBUM)).toHaveAttribute('data-library-sources', 'new_arrivals', { timeout: 60000 });
      await expect(gallery.emptySelection).toHaveCount(0);
    });

    await stepLogger.step('Deleting it leaves New Arrivals empty again', async () => {
      const { inventory_mutation_revision: revision } = await libraryFilesystemWatcherActions.readStatus();
      fs.rmSync(path.join(arrivals, EMPTY_ARRIVALS_ALBUM), { recursive: true });
      await libraryFilesystemWatcherActions.waitForRevisionAfter(revision);
      await expect(albumCard.cardByAlbumName(EMPTY_ARRIVALS_ALBUM)).toHaveCount(0, { timeout: 60000 });
      await expect(gallery.emptySelection).toHaveText('No new arrivals.', { timeout: 60000 });
      // The account remembers New Arrivals alone, so a reload opens on the same message.
      await page.reload();
      await expect(gallery.emptySelection).toHaveText('No new arrivals.', { timeout: 60000 });
      await expect(gallery.cards).toHaveCount(0);
    });
  } finally {
    if (before) {
      await galleryActions.goto('/?surface=albums');
      for (const label of ['Main Library', 'Hoard']) {
        await gallery.openSources();
        if (await gallery.source(label).getAttribute('aria-checked') !== 'true') await gallery.toggle(label);
      }
      await libraryRootsActions.restore(before);
    }
    fixture?.cleanup();
  }
});
