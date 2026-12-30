import { expect, test } from '../support/baseFixtures.js';
import { GallerySplitAlbums } from '../poms/gallerySplitAlbums.js';
import { SettingsIntegrations } from '../poms/settingsIntegrations.js';
import { OwnedLibraryRootActions } from '../actions/ownedLibraryRootActions.js';
import { writeOwnedSourceAlbum } from '../helpers/librarySourceAlbums.js';
import { runIsolatedSetupStatement } from '../helpers/postgresProjectionFixture.js';

// An artist reached by typing its name in the search box showed no section headings, no
// Customize and no Boxset type, because sections needed an empty search box. The case owns its artist: nine albums
// in a folder of its own, eight given their type as the Fix window gives it and one left without a type.
const ARTIST = 'Section Search Lanterns';
const TYPED = [
  ['Lantern Studio Record', 'studio'], ['Lantern Short Record', 'ep'], ['Lantern Stage Record', 'live'],
  ['Lantern Rough Record', 'demo'], ['Lantern Gathered Record', 'compilation'], ['Lantern One Song Record', 'single'],
  ['Lantern Boxed Record', 'boxset'], ['Lantern Film Record', 'soundtrack'],
];
const UNTYPED = 'Lantern Unsorted Record';
const HEADINGS = ['Studio & EP', 'Live Albums', 'Demos', 'Compilations', 'Singles', 'Boxsets', 'Soundtracks', 'Unknown Type'];
const literal = (value) => `convert_from(decode('${Buffer.from(String(value)).toString('base64')}','base64'),'UTF8')`;

test('FTC-SECTIONS-SEARCH-001 an artist reached through the search box has its section headings, Customize and its Boxset type', {
  tag: '@area:gallery-search',
}, async ({
  page, appBarActions, galleryActions, searchToolbarActions, settingsModalAppBarActions, stepLogger, utilityIntegrationsActions,
  utilityTabBarActions,
}) => {
  test.setTimeout(420000);
  const gallery = new GallerySplitAlbums(page);
  const customize = gallery.albumTypesMenu.locator('[data-gallery-customize]');
  const roots = new OwnedLibraryRootActions({ settings: new SettingsIntegrations(page), appBarActions, galleryActions,
    settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions });
  try {
    await stepLogger.step('Add a folder holding one artist with nine albums', async () => {
      await roots.addRoots([{ category: 'new_arrivals', folder: 'Sections from search', write: async (ownedRoot) => {
        for (const [album] of [...TYPED, [UNTYPED]]) {
          await writeOwnedSourceAlbum(ownedRoot, { artist: ARTIST, album, tracks: [{ artist: ARTIST, title: `${album} One` }] });
        }
      } }]);
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(ARTIST)}`);
      await galleryActions.waitForAlbumVisible(UNTYPED, { timeout: 90000 });
    });

    await stepLogger.step('MusicBrainz knows none of them; eight get their type as the Fix window saves it', async () => {
      // An album MusicBrainz was asked about and did not find has the type Unknown, which is the one a user may change.
      const keys = (await runIsolatedSetupStatement(`
        with owned as (
          select albums.library_id, albums.album_key, albums.title
          from library.local_albums albums join library.local_artists artists on artists.id = albums.artist_id
          where artists.name = ${literal(ARTIST)}
        ), decided as (
          insert into library.local_album_musicbrainz_releases
            (library_id, album_key, state, diagnostic, signals, matcher_version, observed_at)
          select library_id, album_key, 'unresolved', 'no_title_match', '{}', 999, now() from owned
          on conflict (library_id, album_key) do update set state = excluded.state, diagnostic = excluded.diagnostic
          returning album_key
        )
        select owned.title || chr(9) || owned.album_key from owned join decided using (album_key);`))
        .split(/\r?\n/u).filter(Boolean).map((line) => line.split('\t'));
      expect(keys.map(([title]) => title).sort()).toEqual([...TYPED.map(([title]) => title), UNTYPED].sort());
      const byTitle = new Map(keys);
      const saved = await page.evaluate(async (albums) => {
        const response = await fetch('/api/library/album-types', {
          method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ albums }) });
        return { status: response.status, body: await response.json() };
      }, Object.fromEntries(TYPED.map(([title, type]) => [byTitle.get(title), type])));
      expect(saved.status, JSON.stringify(saved.body)).toBe(200);
    });

    await stepLogger.step('Type the artist into the search box and pick it from what is found', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(ARTIST, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(ARTIST);
      const found = page.locator(`[data-sidebar-artist=${JSON.stringify(ARTIST)}]`).first();
      await expect(found).toBeVisible({ timeout: 60000 });
      await found.click();
      await galleryActions.waitForAlbumVisible(UNTYPED, { timeout: 60000 });
      await expect(page.locator('#search-input'), 'the search text is still there: the artist was reached by the search').toHaveValue(ARTIST);
    });

    await stepLogger.step('Every section heading shows above its albums, none with 0 albums', async () => {
      await expect.poll(async () => (await gallery.sectionTitles.allTextContents()).map((title) => title.trim()), { timeout: 30000 })
        .toEqual(HEADINGS);
      const counts = (await page.locator('#artist-groups .artist-subsection-count').allTextContents()).map((count) => count.trim());
      expect(counts.filter((count) => /^0\b/u.test(count))).toEqual([]);
      // Each heading stands above the first album of its section, fully inside the page.
      const first = page.locator('#artist-groups .artist-subsection-label').first();
      await expect(first).toBeInViewport({ ratio: 1 });
      const headingBottom = (await first.boundingBox()).y + (await first.boundingBox()).height;
      const cardTop = (await page.locator('#artist-groups [data-album-key]').first().boundingBox()).y;
      expect(cardTop).toBeGreaterThanOrEqual(headingBottom - 1);
    });

    await stepLogger.step('The Album Types menu has Customize and a Boxset row, and Customize opens', async () => {
      await gallery.albumTypesTrigger.click();
      await expect(gallery.albumTypesMenu).toBeVisible();
      await expect(gallery.albumTypesMenu.locator('[data-gallery-album-type="boxset"]')).toBeVisible();
      await expect(customize).toBeVisible();
      await customize.click();
      const editor = page.getByRole('dialog');
      await expect(editor).toBeVisible();
      await expect(editor.getByText('Lantern Boxed Record', { exact: true })).toBeVisible();
      await editor.getByRole('button', { name: 'Cancel', exact: true }).click();
      await expect(editor).toBeHidden();
    });
  } finally {
    await roots.restore();
  }
});
