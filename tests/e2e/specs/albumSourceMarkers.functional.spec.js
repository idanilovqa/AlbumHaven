import { expect, test } from '../support/baseFixtures.js';
import { AlbumSourceMarkers, expectSmoothResize } from '../poms/albumSourceMarkers.js';
import { SettingsIntegrations } from '../poms/settingsIntegrations.js';
import { OwnedLibraryRootActions } from '../actions/ownedLibraryRootActions.js';
import { writeOwnedSourceAlbum } from '../helpers/librarySourceAlbums.js';

// Owner (INT-020, INT-040, UI-1, SOURCE-01, SOURCE-02, COVER-SOURCE-BADGE-CENTERED, SOURCE-MARKER-HOVER-SMOOTH):
// an album from the Hoard or New Arrivals shows its source marker on the Album Details artwork as the Gallery
// card's badge (same size, roundness, border, glyph and colour), and the marker widens smoothly to its name on
// hover or keyboard focus without a grey background; on a phone it sits at the artwork's bottom-left and a tap
// expands it without moving the title or the track table.
// Enough tracks for Album Details to scroll under its sticky header.
// Enough tracks that the Album Details track list scrolls at 1440 x 960 (16 rows fill it exactly), for SOURCE-01.
const TRACK_TITLES = Array.from({ length: 32 }, (_, index) => `Signal ${index + 1}`);
const SOURCES = [
  { category: 'hoard', folder: 'Hoard source markers', artist: 'Source Marker Hoard Artist', album: 'Source Marker Hoard Album', name: 'Hoard' },
  { category: 'new_arrivals', folder: 'New Arrivals source markers', artist: 'Source Marker Arrivals Artist', album: 'Source Marker Arrivals Album', name: 'New Arrivals' },
];

test('FTC-SOURCE-MARKERS-001 Hoard and New Arrivals markers in Album Details are the Gallery badges on desktop and phone', {
  tag: '@area:album-details',
}, async ({
  page, appBarActions, freshBrowserSession, galleryActions, settingsModalAppBarActions, stepLogger,
  utilityIntegrationsActions, utilityTabBarActions,
}) => {
  test.setTimeout(300000);
  const markers = new AlbumSourceMarkers(page);
  const roots = new OwnedLibraryRootActions({ settings: new SettingsIntegrations(page), appBarActions, galleryActions,
    settingsModalAppBarActions, utilityTabBarActions, utilityIntegrationsActions });
  try {
    await stepLogger.step('Add a Hoard folder and a New Arrivals folder, each holding one album', async () => {
      await roots.addRoots(SOURCES.map(source => ({ category: source.category, folder: source.folder,
        write: ownedRoot => writeOwnedSourceAlbum(ownedRoot, { artist: source.artist, album: source.album,
          tracks: TRACK_TITLES.map(title => ({ artist: source.artist, title: `${source.name} ${title}` })) }) })));
    });

    for (const source of SOURCES) {
      await stepLogger.step(`Desktop: the ${source.name} marker is the card badge and widens smoothly`, async () => {
        await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(source.artist)}`);
        await galleryActions.waitForAlbumVisible(source.album, { timeout: 60000 });
        // Desktop shows a card's badges while the card is hovered.
        await markers.cardArtbox(source.album).hover();
        const badge = markers.cardBadge(source.album, source.category);
        await expect(badge).toBeVisible();
        const galleryBadge = await markers.readBadge(badge);
        expect(galleryBadge.classes).toContain(`small-alert--tone-${source.category}`);
        await galleryActions.clickAlbumDetailsByAlbumName(source.album);
        const marker = markers.detailsMarker(source.category);
        await expect(marker).toBeVisible();
        await page.mouse.move(1, 1);
        await expect.poll(async () => (await markers.readBadge(marker)).width).toBe(galleryBadge.width);
        expect(await markers.readBadge(marker), `${source.name}: the Album Details marker is the Gallery badge`).toEqual(galleryBadge);
        const collapsed = (await markers.readBox(marker)).width;

        // Web shows the markers while the artwork is hovered (INT-040): the pointer reaches the art, then its marker.
        await markers.detailsArtwork.hover();
        const opening = await markers.startFrames(marker);
        await marker.hover();
        await expect(marker).toContainText(source.name);
        await expect.poll(async () => (await markers.readBox(marker)).width).toBeGreaterThan(collapsed + 30);
        await markers.waitForTransitions(marker);
        const expanded = (await markers.readBox(marker)).width;
        expectSmoothResize(await opening.finish(), { from: collapsed, to: expanded, resting: galleryBadge.colors, label: `${source.name} opening` });

        const closing = await markers.startFrames(marker);
        await page.mouse.move(1, 1);
        await expect.poll(async () => (await markers.readBox(marker)).width).toBe(collapsed);
        expectSmoothResize(await closing.finish(), { from: expanded, to: collapsed, resting: galleryBadge.colors, label: `${source.name} closing` });

        // UI-1: keyboard focus expands the marker to its name as well. The marker widens on :focus-visible, which a
        // focus after mouse use only matches once the person is using the keyboard (a key press, as a Tab is).
        await page.keyboard.press('Shift');
        await marker.focus();
        await expect.poll(async () => (await markers.readBox(marker)).width).toBeGreaterThan(collapsed + 30);

        // SOURCE-01: the marker stays on the artwork while Album Details scrolls.
        const art = await markers.readBox(markers.detailsArt);
        const attached = await markers.readBox(marker);
        const table = await markers.readBox(markers.detailsTrackTable);
        await markers.detailsTrackTable.hover();
        await page.mouse.wheel(0, 300);
        await expect.poll(async () => (await markers.readBox(markers.detailsTrackTable)).top, 'Album Details scrolls').toBeLessThan(table.top - 20);
        const [artAfter, attachedAfter] = [await markers.readBox(markers.detailsArt), await markers.readBox(marker)];
        expect(attachedAfter.top - artAfter.top, `${source.name}: the marker stays attached to the artwork`).toBeCloseTo(attached.top - art.top, 0);
        expect(attachedAfter.left - artAfter.left, `${source.name}: the marker stays attached to the artwork`).toBeCloseTo(attached.left - art.left, 0);
      });
    }

    await stepLogger.step('Phone: markers sit at the artwork bottom-left as the card badges and a tap moves nothing', async () => {
      const phone = await freshBrowserSession.create({ phone: true });
      const phoneMarkers = new AlbumSourceMarkers(phone.page);
      for (const source of SOURCES) {
        await phone.galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(source.artist)}`);
        await phone.galleryActions.waitForAlbumVisible(source.album, { timeout: 60000 });
        const badge = phoneMarkers.cardBadge(source.album, source.category);
        await expect(badge).toBeVisible();
        const galleryBadge = await phoneMarkers.readBadge(badge);
        await phone.galleryActions.clickAlbumDetailsByAlbumName(source.album);
        const marker = phoneMarkers.detailsMarker(source.category);
        await expect(marker).toBeVisible();
        expect(await phoneMarkers.readBadge(marker), `${source.name}: the phone marker is the phone Gallery badge`).toEqual(galleryBadge);
        const art = await phoneMarkers.readBox(phoneMarkers.detailsArt);
        const box = await phoneMarkers.readBox(marker);
        expect(box.left - art.left, `${source.name}: the marker sits at the artwork's left edge`).toBeGreaterThanOrEqual(0);
        expect(box.left - art.left, `${source.name}: the marker sits at the artwork's left edge`).toBeLessThanOrEqual(12);
        expect(art.bottom - box.bottom, `${source.name}: the marker sits at the artwork's bottom edge`).toBeGreaterThanOrEqual(0);
        expect(art.bottom - box.bottom, `${source.name}: the marker sits at the artwork's bottom edge`).toBeLessThanOrEqual(12);
        const table = await phoneMarkers.readBox(phoneMarkers.detailsTrackTable);
        const heading = await phoneMarkers.readBox(phoneMarkers.detailsHeading);
        await marker.tap();
        await expect.poll(async () => (await phoneMarkers.readBox(phoneMarkers.detailsTrackTable)).top).toBe(table.top);
        expect(await phoneMarkers.readBox(phoneMarkers.detailsHeading), `${source.name}: a tap does not move the title`).toEqual(heading);
        expect(await phoneMarkers.readBox(phoneMarkers.detailsTrackTable), `${source.name}: a tap does not move the track table`).toEqual(table);
      }
    });
  } finally {
    await roots.restore();
  }
});
