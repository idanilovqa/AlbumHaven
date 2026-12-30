// MusicBrainz Delivery 1 and 1.1, through the real UI: what an artist's MusicBrainz identity
// shows in the Gallery header, the artist panel and Album Details, and how an Unconfirmed
// match reaches Problematic Files. Acceptance case IDs are in each step name. The matcher's
// own rules are covered at unit and replay level (tests/py/test_musicbrainz_*), not here.
import { expect, test } from '../support/baseFixtures.js';
import {
  releaseMusicBrainzHydration,
  waitForMusicBrainzHydrationRequest,
} from '../helpers/musicbrainzProviderHelpers.js';
import { createMusicBrainzIdentityFixture } from '../helpers/musicbrainzIdentityFixture.js';
import { GenrePills } from '../poms/genrePills.js';

const GUEST = 'Compilation Signal Guest';
const CREDITED = 'Functional Balance Artist 03';
const LEAD = 'Compilation Signal Lead';
// Its album with no genre of its own: the card and Album Details show the artist's.
const LEAD_ALBUM = 'Compilation Lead Solo';
const PERSON_BAND = 'Control Signal Lead';
const NATIVE_ARTISTS = ['ДДТ', 'Ария'];
const HYDRATING = 'Compilation Signal Guest';
const ZERO_VOTE = 'Zero Vote Artist';
const CREDITED_DUO = 'Quillmere Duo';
const OUTAGE = 'Provider Outage Artist';
const CONFLICT_ASSIGN = 'Control Signal Partner';
// Its own artist, so the Problematic Files case never shares rows with the Gallery cases.
const UNCONFIRMED = 'Album Rating Contract';
// Every album the seed gives it, in name order.
const UNCONFIRMED_ALBUMS = [
  'Rating Absent', 'Rating Cleared Authority', 'Rating Import Candidate', 'Rating Malformed',
  'Rating Numeric Authority', 'Rating Out Of Range', 'Rating Zero',
];
// Albums one release job searches for by their songs (_MAX_SAMPLED_ALBUMS); the others wait for the next job.
const ALBUMS_SEARCHED_BY_SONGS = 3;
const MBID = {
  leadUk: '0e2e0001-0000-4000-8000-000000000003',
  leadSweden: '0e2e0001-0000-4000-8000-000000000004',
  person: '0e2e0001-0000-4000-8000-000000000005',
  band: '0e2e0001-0000-4000-8000-000000000006',
  unconfirmed: '0e2e0001-0000-4000-8000-000000000007',
  manual: '0e2e0001-0000-4000-8000-000000000008',
  guestNorth: '0e2e0001-0000-4000-8000-000000000009',
  guestSouth: '0e2e0001-0000-4000-8000-000000000010',
  nativeDdt: '0e2e0001-0000-4000-8000-000000000011',
  nativeAria: '0e2e0001-0000-4000-8000-000000000012',
  hydrating: '0e2e0001-0000-4000-8000-000000000013',
  zeroVote: '0e2e0001-0000-4000-8000-000000000016',
  conflictAssign: '0e2e0001-0000-4000-8000-000000000018',
  renamedMain: 'd6b3e0a2-7c1d-4f7c-90bc-73c8bd2ac431',
  undecidedUk: '0e2e0001-0000-4000-8000-000000000019',
  undecidedThird: '0e2e0001-0000-4000-8000-000000000021',
};
// Its own renamed artist and album (FTC-MBID-004), seeded as a split name's undecided album.
const UNDECIDED = 'Harbourline';
const UNDECIDED_ALBUM = 'Harbourline Tides';

async function openArtist({ galleryActions, searchToolbarActions }, artist, expectedTitle = artist) {
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await searchToolbarActions.search(artist, { submitWithEnter: true });
  if (expectedTitle === artist) await searchToolbarActions.waitForQuery(artist);
  await galleryActions.waitForContextName(expectedTitle);
}

async function albumDetailsTags({ galleryActions, trackModalActions }, artist, album) {
  await galleryActions.clickAlbumDetailsByArtistAndAlbum(artist, album);
  await trackModalActions.waitForInteractiveSummary();
  return trackModalActions.readHeaderTags();
}

async function openMusicBrainzProblem({
  galleryActions,
  settingsModalAppBarActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}, filter, artist) {
  await galleryActions.goto('/?surface=albums');
  await galleryActions.waitForGalleryReady();
  await settingsModalAppBarActions.openSettings();
  await utilityTabBarActions.openTab('problematic-files');
  await utilityProblematicFilesActions.waitForReady();
  await utilityProblematicFilesActions.applySingleProblemFilter(filter);
  return utilityProblematicFilesActions.selectAlbumByTitle(artist);
}

test('FTC-MBID-001 a matched artist shows its MusicBrainz name, country, genres and links', { tag: '@area:gallery-search' }, async ({
  galleryActions,
  navigationPanelActions,
  page,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}, testInfo) => {
    const fixture = await createMusicBrainzIdentityFixture();
    await stepLogger.step('MBD1-07: native-script names stay canonical while Latin forms remain stored only', async () => {
      const nativeCases = [
        { name: NATIVE_ARTISTS[0], mbid: MBID.nativeDdt, latin: 'DDT' },
        { name: NATIVE_ARTISTS[1], mbid: MBID.nativeAria, latin: 'Aria' },
      ];
      for (const nativeCase of nativeCases) {
        expect(await fixture.readStoredArtist(nativeCase.mbid)).toEqual({
          aliases: [nativeCase.latin],
          canonicalName: nativeCase.name,
          nativeName: nativeCase.name,
          sortName: nativeCase.latin,
        });
        await openArtist({ galleryActions, searchToolbarActions }, nativeCase.name);
        expect(await navigationPanelActions.readSidebarArtistLabel(nativeCase.name)).toBe(nativeCase.name);
        const headings = await galleryActions.readArtistHeadings();
        expect(headings).toContain(nativeCase.name);
        expect(headings).not.toContain(nativeCase.latin);
        await galleryActions.openArtistInfoPanel();
        await expect.poll(() => galleryActions.readArtistInfoSnapshot(), { timeout: 60000 }).toEqual(
          expect.objectContaining({
            heading: nativeCase.name,
            taggedAsLines: [],
            identityRows: [],
          }),
        );
        await galleryActions.closeArtistInfoPanel();
      }
    });

    await stepLogger.step('MBD1-04: the open artist information panel survives delayed metadata hydration', async () => {
      await waitForMusicBrainzHydrationRequest(testInfo);
      let hydrationReleased = false;
      try {
        await openArtist({ galleryActions, searchToolbarActions }, HYDRATING);
        await galleryActions.scrollGalleryToMiddle();
        await galleryActions.waitForContextName(HYDRATING);
        expect((await galleryActions.readArtistContextLayout()).infoLabel).toBe(`Information about ${HYDRATING}`);
        await galleryActions.openArtistInfoPanel();
        await releaseMusicBrainzHydration(testInfo);
        hydrationReleased = true;
        await expect.poll(() => galleryActions.readArtistInfoSnapshot(), { timeout: 60000 }).toEqual(
          expect.objectContaining({
            heading: HYDRATING,
            countries: ['Finland'],
            genres: ['progressive rock', 'art rock', 'doom metal'],
            links: expect.arrayContaining([`https://musicbrainz.org/artist/${MBID.hydrating}`]),
          }),
        );
        await galleryActions.closeArtistInfoPanel();
      } finally {
        if (!hydrationReleased) await releaseMusicBrainzHydration(testInfo);
      }
    });

    await stepLogger.step('MBD1-06: the sticky header keeps the artist, country and highest-ranked genre together', async () => {
      await openArtist({ galleryActions, searchToolbarActions }, LEAD);
      await galleryActions.scrollGalleryToMiddle();
      await expect.poll(async () => (
        await galleryActions.readGalleryScrollState()
      ).scrollTop, { timeout: 60000 }).toBeGreaterThan(0);
      await galleryActions.waitForContextName(LEAD);
      await expect.poll(() => galleryActions.readArtistContextMetadata(), { timeout: 60000 }).toEqual({
        countries: ['Finland'],
        // The header names the highest-ranked genre alone; the artist panel above lists them all.
        genres: ['progressive rock'],
      });
      await expect.poll(() => galleryActions.readArtistContextLayout(), { timeout: 60000 }).toEqual({
        name: LEAD,
        infoLabel: `Information about ${LEAD}`,
        divider: '•',
        albumCount: '21 albums',
        titleLineAligned: true,
        metadataBelowTitle: true,
        unclipped: true,
      });
    });

    await stepLogger.step('An album with no genre of its own shows its artist\'s, in lower case, on its card and in Album Details', async () => {
      const pills = new GenrePills(page);
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await searchToolbarActions.search(LEAD_ALBUM, { submitWithEnter: true });
      await searchToolbarActions.waitForQuery(LEAD_ALBUM);
      await galleryActions.waitForAlbumVisible(LEAD_ALBUM);
      await expect.poll(async () => (await pills.readList(pills.card(LEAD_ALBUM))).pills).toEqual(['progressive rock']);
      await galleryActions.clickAlbumDetailsByArtistAndAlbum(LEAD, LEAD_ALBUM);
      await trackModalActions.waitForInteractiveSummary();
      await expect.poll(async () => (await trackModalActions.readReleaseTypeAndGenres()).genres).toEqual(['progressive rock']);
    });

    await stepLogger.step('MBD1-06: zero-vote MusicBrainz genres remain visible', async () => {
      await openArtist({ galleryActions, searchToolbarActions }, ZERO_VOTE);
      // The header shows the first of them; the artist panel in the next step lists both.
      await expect.poll(() => galleryActions.readArtistContextMetadata(), { timeout: 60000 }).toEqual({
        countries: ['Finland'],
        genres: ['ambient'],
      });
    });

    await stepLogger.step('MBD1-19: the artist panel links to MusicBrainz and Discogs', async () => {
      await openArtist({ galleryActions, searchToolbarActions }, ZERO_VOTE);
      await galleryActions.openArtistInfoPanel();
      await expect.poll(() => galleryActions.readArtistInfoSnapshot(), { timeout: 60000 }).toEqual(
        expect.objectContaining({
          taggedAsLines: [],
          countries: ['Finland'],
          genres: ['ambient', 'dark wave'],
          links: expect.arrayContaining([
            `https://musicbrainz.org/artist/${MBID.zeroVote}`,
            'https://www.discogs.com/artist/424242',
          ]),
        }),
      );
    });

    await stepLogger.step('MBD1-38: an artist matched under another name shows that name', async () => {
      await openArtist({ galleryActions, searchToolbarActions }, CREDITED, 'Signal Guest Collective');
      await galleryActions.openArtistInfoPanel();
      await expect.poll(() => galleryActions.readArtistInfoSnapshot(), { timeout: 60000 }).toEqual(
        expect.objectContaining({
          heading: 'Signal Guest Collective',
          taggedAsLines: [],
        }),
      );
    });

    await stepLogger.step('MBD1-40: Quillmere Duo resolves through First Embers to Brackenfold Choir', async () => {
      await openArtist({ galleryActions, searchToolbarActions }, CREDITED_DUO, 'Brackenfold Choir');
      await galleryActions.openArtistInfoPanel();
      await expect.poll(() => galleryActions.readArtistInfoSnapshot(), { timeout: 60000 }).toEqual(
        expect.objectContaining({
          heading: 'Brackenfold Choir',
          taggedAsLines: [],
          links: expect.arrayContaining([`https://musicbrainz.org/artist/${MBID.renamedMain}`]),
        }),
      );
      await galleryActions.closeArtistInfoPanel();
      // No artist notes in the Album Details header.
      const tags = await albumDetailsTags({ galleryActions, trackModalActions }, 'Brackenfold Choir', 'First Embers');
      expect(tags.filter((tag) => tag.startsWith('Tagged as'))).toEqual([]);
      await trackModalActions.closeIfOpen();
    });
});

test('FTC-MBID-002 a split name lists each MusicBrainz artist; a person and their band are separate artists', { tag: '@area:album-details' }, async ({
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  stepLogger,
  trackModalActions,
}) => {
    await stepLogger.step('MBD1-37: the panel lists both same-named bands with their albums and links', async () => {
      await openArtist({ galleryActions, searchToolbarActions }, LEAD);
      await galleryActions.openArtistInfoPanel();
      await expect.poll(() => galleryActions.readArtistInfoSnapshot(), { timeout: 60000 }).toEqual(
        expect.objectContaining({
          identities: expect.stringContaining('Your albums belong to 2 MusicBrainz artists:'),
          identityRows: [
            expect.stringMatching(/Compilation Signal Lead \(UK band\) · 2 albums/),
            expect.stringMatching(/Compilation Signal Lead \(Swedish band\) · 1 album/),
          ],
          links: expect.arrayContaining([
            `https://musicbrainz.org/artist/${MBID.leadUk}`,
            `https://musicbrainz.org/artist/${MBID.leadSweden}`,
          ]),
        }),
      );
      await galleryActions.closeArtistInfoPanel();
    });

    await stepLogger.step('Album Details of a split name\'s album shows that band, with no MusicBrainz: label', async () => {
      // The search lands on the plain name (its undecided albums); the
      // Swedish band's albums are under its own tree row, so the step switches to it.
      const band = `${LEAD} (Swedish band)`;
      await openArtist({ galleryActions, searchToolbarActions }, LEAD);
      await navigationPanelActions.waitForSidebarSelection(LEAD);
      expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(LEAD);
      await navigationPanelActions.selectSidebarArtistByName(band);
      await navigationPanelActions.waitForSidebarSelection(band);
      expect(await navigationPanelActions.readActiveSidebarArtistName()).toBe(band);
      // The band's own gallery names it "Compilation Signal Lead", its qualifier dimmed beside.
      const tags = await albumDetailsTags({ galleryActions, trackModalActions }, LEAD, 'Functional Fixture Album 250');
      const { title } = await trackModalActions.readSummary();
      expect(title).toContain(band);
      expect(title).toContain('Functional Fixture Album 250');
      expect(tags.filter((tag) => tag.startsWith('MusicBrainz:'))).toEqual([]);
      await trackModalActions.closeIfOpen();
    });

    await stepLogger.step('Delivery 2 S2a: a person and the same-named band they belong to are separate artists', async () => {
      await openArtist({ galleryActions, searchToolbarActions }, PERSON_BAND, `${PERSON_BAND} family`);
      await galleryActions.openArtistInfoPanel(PERSON_BAND);
      await expect.poll(() => galleryActions.readArtistInfoSnapshot(), { timeout: 60000 }).toEqual(
        expect.objectContaining({
          identities: expect.stringContaining('Your albums belong to 2 MusicBrainz artists:'),
          identityRows: [
            expect.stringMatching(/Control Signal Lead · 1 album/),
            expect.stringMatching(/Control Signal Lead \(the band\) · 1 album/),
          ],
          links: expect.arrayContaining([
            `https://musicbrainz.org/artist/${MBID.person}`,
            `https://musicbrainz.org/artist/${MBID.band}`,
          ]),
        }),
      );
      await galleryActions.closeArtistInfoPanel();
      const tags = await albumDetailsTags({ galleryActions, trackModalActions }, 'Control Signal Lead / Control Signal Partner', 'Non-Compilation Cross-Credits');
      expect(tags.filter((tag) => tag.startsWith('MusicBrainz:') || tag.startsWith('Tagged as'))).toEqual([]);
      await trackModalActions.closeIfOpen();
    });
});

test('FTC-MBID-003 an Unconfirmed match and its filter are in the first Problematic Files page', { tag: '@area:problematic-files' }, async ({
  galleryActions,
  page,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
    await stepLogger.step('MBD1-10, MBD1-21: the filter and the Artist row arrive with the first page', async () => {
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      // Settings opens on Problematic Files and requests the first page itself; listen before it
      // opens, or that response can arrive first and the tab click (rightly) sends no other.
      const boundedPage = utilityProblematicFilesActions.waitForBoundedPageEvidence(
        'MBID: Unconfirmed match',
        UNCONFIRMED,
      );
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.openProblemFilterMenu();
      await boundedPage;
      await utilityProblematicFilesActions.closeProblemFilterMenu();
      await utilityProblematicFilesActions.waitForFirstVisible();
      expect(await utilityProblematicFilesActions.readProblemFilterValues()).toContain('MBID: Unconfirmed match');
      await utilityProblematicFilesActions.waitForAlbumInSidebarList(UNCONFIRMED);
    });

    await stepLogger.step('MBD1-20: the Unconfirmed match suggests its MusicBrainz artist', async () => {
      await utilityProblematicFilesActions.waitForReady();
      await utilityProblematicFilesActions.applySingleProblemFilter('MBID: Unconfirmed match');
      const detail = await utilityProblematicFilesActions.selectAlbumByTitle(UNCONFIRMED);
      expect(detail.title).toBe(UNCONFIRMED);
      expect(detail.problemReasons).toContain('MBID: Unconfirmed match');
      expect(await utilityProblematicFilesActions.readMusicBrainzIdentityTable()).toEqual({
        frame: 'outline',
        headers: ['Candidate artist / MBID', 'Local evidence', 'Actions'],
        rows: [expect.stringMatching(new RegExp(
          `${UNCONFIRMED}.*Finland.*Group.*Finnish band.*${MBID.unconfirmed}.*0 of 1 album agree`, 's',
        ))],
      });
      await utilityProblematicFilesActions.openMusicBrainzCandidate(
        UNCONFIRMED,
        `https://musicbrainz.org/artist/${MBID.unconfirmed}`,
      );
      await utilityProblematicFilesActions.selectMusicBrainzCandidate(`Select ${UNCONFIRMED}`);
      await utilityProblematicFilesActions.assignSelectedMusicBrainzIdentity(UNCONFIRMED);
      await settingsModalAppBarActions.closeSettings();
      await openArtist({ galleryActions, searchToolbarActions }, UNCONFIRMED);
      await expect.poll(() => galleryActions.readArtistContextMetadata(), { timeout: 60000 }).toEqual({
        countries: ['Finland'],
        genres: [], // No genre shows no pill or text.
      });
    });

    await stepLogger.step('MBD1-11: an invalid manual value stays disabled and a verified artist can be assigned', async () => {
      await openMusicBrainzProblem({ galleryActions, settingsModalAppBarActions, utilityProblematicFilesActions, utilityTabBarActions },
        'MBID: Not found', CREDITED);
      await utilityProblematicFilesActions.openMusicBrainzManualSearch(
        `https://musicbrainz.org/search?query=${encodeURIComponent(CREDITED)}&type=artist&method=indexed`,
      );
      expect(await utilityProblematicFilesActions.enterManualArtistReference(
        'https://musicbrainz.org/release/0e2e0001-0000-4000-8000-000000000008',
      )).toEqual({ assignEnabled: false, openEnabled: false });
      const artistUrl = `https://musicbrainz.org/artist/${MBID.manual}`;
      await utilityProblematicFilesActions.enterManualArtistReference(artistUrl);
      await utilityProblematicFilesActions.waitForVerifiedManualArtist(CREDITED);
      await utilityProblematicFilesActions.openEnteredMusicBrainzArtist(artistUrl);
      await utilityProblematicFilesActions.assignSelectedMusicBrainzIdentity(CREDITED);
      await settingsModalAppBarActions.closeSettings();
      await openArtist({ galleryActions, searchToolbarActions }, CREDITED);
      await expect.poll(() => galleryActions.readArtistContextMetadata(), { timeout: 60000 }).toEqual({
        countries: ['United States'],
        genres: [], // No genre shows no pill or text.
      });
    });

    await stepLogger.step('MBD1-12: a candidate stays unassigned until its radio is selected', async () => {
      await openMusicBrainzProblem({ galleryActions, settingsModalAppBarActions, utilityProblematicFilesActions, utilityTabBarActions },
        'MBID: Multiple matches', GUEST);
      expect(await utilityProblematicFilesActions.readMusicBrainzIdentityTable()).toEqual({
        frame: 'outline',
        headers: ['Candidate artist / MBID', 'Local evidence', 'Actions'],
        rows: [
          expect.stringMatching(new RegExp(`Compilation Signal Guest North.*Canada.*Group.*Canadian studio project.*${MBID.guestNorth}.*1 of 1 album agree`, 's')),
          expect.stringMatching(new RegExp(`Compilation Signal Guest South.*Finland.*Group.*Finnish live act.*${MBID.guestSouth}.*1 of 1 album agree`, 's')),
        ],
      });
      const expectedPresentation = {
        selection: 'single',
        mobile: 'preserve',
        rows: [
          { cellCount: 3, cellLines: true, radioInIdentity: true, iconOnlyAction: true, fullHeightAction: true },
          { cellCount: 3, cellLines: true, radioInIdentity: true, iconOnlyAction: true, fullHeightAction: true },
        ],
        assignBelowTable: true,
        assignPrimary: true,
        keepCurrentHollow: null,
      };
      expect(await utilityProblematicFilesActions.readMusicBrainzIdentityPresentation()).toEqual(expectedPresentation);
      const originalViewport = page.viewportSize();
      await page.setViewportSize({ width: 390, height: 844 });
      await utilityProblematicFilesActions.selectAlbumByTitle(GUEST);
      await expect.poll(
        () => utilityProblematicFilesActions.readMusicBrainzIdentityPresentation(),
      ).toEqual(expectedPresentation);
      if (originalViewport) await page.setViewportSize(originalViewport);
      await utilityProblematicFilesActions.expectMusicBrainzAssignmentDisabled();
      await utilityProblematicFilesActions.openMusicBrainzCandidate(
        'Compilation Signal Guest South',
        `https://musicbrainz.org/artist/${MBID.guestSouth}`,
      );
      await utilityProblematicFilesActions.selectMusicBrainzCandidate('Select Compilation Signal Guest South');
      await utilityProblematicFilesActions.assignSelectedMusicBrainzIdentity(GUEST);
      await settingsModalAppBarActions.closeSettings();
    });

    await stepLogger.step('MBD1-13: a metadata conflict can keep its current MBID', async () => {
      await openMusicBrainzProblem({ galleryActions, settingsModalAppBarActions, utilityProblematicFilesActions, utilityTabBarActions },
        'MBID: Metadata conflict', LEAD);
      expect(await utilityProblematicFilesActions.readMusicBrainzIdentityTable()).toEqual({
        frame: 'outline',
        headers: ['Artist identity / MBID', 'Local evidence', 'Actions'],
        rows: [
          expect.stringMatching(new RegExp(`Currently assigned: Compilation Signal Lead.*United Kingdom.*Group.*UK group.*${MBID.leadUk}`, 's')),
          expect.stringMatching(new RegExp(`Suggested: Compilation Signal Lead.*Sweden.*Group.*Swedish group.*${MBID.leadSweden}`, 's')),
        ],
      });
      expect(await utilityProblematicFilesActions.readMusicBrainzIdentityPresentation()).toEqual({
        selection: 'single',
        mobile: 'preserve',
        rows: [
          { cellCount: 3, cellLines: true, radioInIdentity: true, iconOnlyAction: true, fullHeightAction: true },
          { cellCount: 3, cellLines: true, radioInIdentity: true, iconOnlyAction: true, fullHeightAction: true },
        ],
        assignBelowTable: true,
        assignPrimary: true,
        keepCurrentHollow: true,
      });
      await utilityProblematicFilesActions.keepCurrentMusicBrainzIdentity(LEAD);
      await settingsModalAppBarActions.closeSettings();
      await openArtist({ galleryActions, searchToolbarActions }, LEAD);
      await expect.poll(() => galleryActions.readArtistContextMetadata(), { timeout: 60000 }).toEqual({
        countries: ['United Kingdom'],
        genres: [], // No genre shows no pill or text.
      });
    });

    await stepLogger.step('MBD1-13: a metadata conflict can assign its suggested MBID and keep it after reload', async () => {
      await openMusicBrainzProblem({ galleryActions, settingsModalAppBarActions, utilityProblematicFilesActions, utilityTabBarActions },
        'MBID: Metadata conflict', CONFLICT_ASSIGN);
      await utilityProblematicFilesActions.selectMusicBrainzCandidate(`Select Suggested: ${CONFLICT_ASSIGN}`);
      await utilityProblematicFilesActions.assignSelectedMusicBrainzIdentity(CONFLICT_ASSIGN);
      await settingsModalAppBarActions.closeSettings();
      await openArtist({ galleryActions, searchToolbarActions }, CONFLICT_ASSIGN, `${CONFLICT_ASSIGN} family`);
      await page.reload();
      await galleryActions.waitForGalleryReady();
      await openArtist({ galleryActions, searchToolbarActions }, CONFLICT_ASSIGN, `${CONFLICT_ASSIGN} family`);
      await galleryActions.openArtistInfoPanel(CONFLICT_ASSIGN);
      await expect.poll(() => galleryActions.readArtistInfoSnapshot(), { timeout: 60000 }).toEqual(
        expect.objectContaining({
          heading: CONFLICT_ASSIGN,
          countries: ['Finland'],
          genres: [], // No genre shows no pill or text.
          links: expect.arrayContaining([
            `https://musicbrainz.org/artist/${MBID.conflictAssign}`,
          ]),
        }),
      );
      await galleryActions.closeArtistInfoPanel();
    });

    await stepLogger.step('MBD1-14, MBD1-39: provider outage keeps local data and Retry now resolves and removes the row', async () => {
      await openArtist({ galleryActions, searchToolbarActions }, OUTAGE);
      await expect.poll(() => galleryActions.readArtistContextMetadata(), { timeout: 60000 }).toEqual({
        countries: ['United States'],
        genres: ['rock'],
      });
      const detail = await openMusicBrainzProblem({ galleryActions, settingsModalAppBarActions, utilityProblematicFilesActions, utilityTabBarActions },
        'MusicBrainz: Provider unavailable', OUTAGE);
      expect(detail.problemReasons).toContain('MusicBrainz: Provider unavailable');
      const retryStatus = await utilityProblematicFilesActions.readMusicBrainzRetryStatus();
      expect(retryStatus).toMatch(/Last attempt .+ Next retry .+ Configured provider Local metadata service Local library Unaffected/);
      await utilityProblematicFilesActions.retryMusicBrainzIdentity(OUTAGE);
      await utilityProblematicFilesActions.clearProblemFilter('MusicBrainz: Provider unavailable');
      await utilityProblematicFilesActions.search(OUTAGE);
      // The artist's row is gone. Once its identity resolves, Delivery 2 compares its albums with
      // MusicBrainz, so albums it has no release for stay listed under the artist with their own
      // album label ("MBID: Album not found", C2).
      await utilityProblematicFilesActions.waitForSearchResults(OUTAGE);
      const remaining = await utilityProblematicFilesActions.readVisibleListItems();
      expect(remaining.filter((item) => item.key.startsWith('musicbrainz-artist:'))).toEqual([]);
      // List rows carry no issue line, so each remaining album's label is read from its detail.
      expect(remaining.length).toBeGreaterThan(0);
      for (const item of remaining) {
        expect(item.meta.startsWith(OUTAGE)).toBe(true);
        await utilityProblematicFilesActions.expectMusicBrainzHasNoInfo(item);
      }
      await settingsModalAppBarActions.closeSettings();
      await openArtist({ galleryActions, searchToolbarActions }, OUTAGE);
      await expect.poll(() => galleryActions.readArtistContextMetadata(), { timeout: 60000 }).toEqual({
        countries: ['United States'],
        genres: ['rock'],
      });
    });

    await stepLogger.step('MBD1-39: a resolved Unconfirmed artist stays gone and its albums are listed as unknown to MusicBrainz', async () => {
      // The assignment has its albums compared in the background. MusicBrainz has no release for any of them, so
      // each is listed under its own label (C2), once it was searched for: a job searches by the songs of a few
      // albums, and the artist's next job, brought forward here, asks the ones still waiting. An open list keeps
      // its answer: it is opened again until the comparison shows.
      const fixture = await createMusicBrainzIdentityFixture();
      for (let asked = 0; asked < UNCONFIRMED_ALBUMS.length;) {
        asked = Math.min(asked + ALBUMS_SEARCHED_BY_SONGS, UNCONFIRMED_ALBUMS.length);
        await expect(async () => {
          await fixture.askWaitingAlbumsNow(UNCONFIRMED);
          await galleryActions.goto('/?surface=albums');
          await galleryActions.waitForGalleryReady();
          await settingsModalAppBarActions.openSettings();
          await utilityTabBarActions.openTab('problematic-files');
          await utilityProblematicFilesActions.waitForReady();
          await utilityProblematicFilesActions.search(UNCONFIRMED);
          await utilityProblematicFilesActions.waitForSearchResults(UNCONFIRMED, { timeout: 5000 });
          const titles = (await utilityProblematicFilesActions.readVisibleListItems()).map((item) => item.title);
          expect(titles.length).toBeGreaterThanOrEqual(asked);
          if (asked === UNCONFIRMED_ALBUMS.length) expect(titles.sort()).toEqual(UNCONFIRMED_ALBUMS);
        }).toPass({ timeout: 60000 });
      }
      const listed = await utilityProblematicFilesActions.readVisibleListItems();
      expect(listed.filter((item) => item.key.startsWith('musicbrainz-artist:'))).toEqual([]);
      for (const item of listed) {
        expect(item.meta.startsWith(UNCONFIRMED)).toBe(true);
        await utilityProblematicFilesActions.expectMusicBrainzHasNoInfo(item);
      }
      await settingsModalAppBarActions.closeSettings();
    });

    await stepLogger.step('MBD1-43: the app rating wins over a differing file rating tag, which is no problem', async () => {
      const ratingCases = [
        { artist: 'Arcade Fire', album: 'Reflektor', rating: 6 },
        { artist: 'Orphaned Land', album: 'Mabool: the Story of the Three Sons of Seven', rating: 10 },
      ];
      for (const ratingCase of ratingCases) {
        await openArtist({ galleryActions, searchToolbarActions }, ratingCase.artist);
        await expect.poll(async () => {
          const rating = await galleryActions.readAlbumRatingSurface(ratingCase.artist, ratingCase.album);
          return {
            filledStarCount: rating.filledStarCount,
            colorsReady: Boolean(rating.filledColor && (rating.emptyStarCount === 0 || rating.emptyColor)),
          };
        }, { timeout: 60000 }).toEqual({ filledStarCount: ratingCase.rating, colorsReady: true });
      }
      await galleryActions.goto('/?surface=albums');
      await galleryActions.waitForGalleryReady();
      await settingsModalAppBarActions.openSettings();
      await utilityTabBarActions.openTab('problematic-files');
      await utilityProblematicFilesActions.waitForReady({ requirePopulated: true });
      await utilityProblematicFilesActions.openProblemFilterMenu();
      const filterValues = await utilityProblematicFilesActions.readProblemFilterValues();
      await utilityProblematicFilesActions.closeProblemFilterMenu();
      expect(filterValues.length).toBeGreaterThan(0);
      expect(filterValues).not.toContain('File rating mismatch');
      await settingsModalAppBarActions.closeSettings();
    });
});

test('FTC-MBID-004 artist undecided suggests a third same-named band, and Assign artist files the album under it', { tag: '@area:problematic-files' }, async ({
  galleryActions,
  navigationPanelActions,
  searchToolbarActions,
  settingsModalAppBarActions,
  stepLogger,
  trackModalActions,
  utilityProblematicFilesActions,
  utilityTabBarActions,
}) => {
    await stepLogger.step('U8: the third band is Suggested, with its disambiguation, and pre-selected', async () => {
      const detail = await openMusicBrainzProblem({
        galleryActions, settingsModalAppBarActions, utilityProblematicFilesActions, utilityTabBarActions,
      }, 'MBID: Artist undecided', UNDECIDED_ALBUM);
      expect(detail.title).toBe(UNDECIDED_ALBUM);
      expect(await utilityProblematicFilesActions.readMusicBrainzIdentityTable()).toEqual({
        frame: 'outline',
        headers: ['Candidate artist / MBID', 'Local evidence', 'Actions'],
        rows: [
          expect.stringMatching(new RegExp(`^Suggested: ${UNDECIDED}.*Swedish trio.*${MBID.undecidedThird}.*2 of 3 sampled recordings`, 's')),
          expect.stringMatching(new RegExp(`^${UNDECIDED}.*UK band.*${MBID.undecidedUk}.*No sampled recordings`, 's')),
        ],
      });
      expect(await utilityProblematicFilesActions.readMusicBrainzIdentityChoiceChecked(`Select Suggested: ${UNDECIDED}`)).toBe(true);
      expect(await utilityProblematicFilesActions.readMusicBrainzIdentityChoiceChecked(`Select ${UNDECIDED}`)).toBe(false);
    });

    await stepLogger.step('U8: Assign artist removes the entry, and Album Details names the third band', async () => {
      await utilityProblematicFilesActions.assignMusicBrainzAlbumArtist(UNDECIDED_ALBUM);
      // A fresh page: nothing here depends on the gallery's own refresh after the assignment.
      await openArtist({ galleryActions, searchToolbarActions }, UNDECIDED);
      await navigationPanelActions.waitForSidebarSelection(UNDECIDED);
      // The search lands on the plain name (its undecided albums). The album is now the third band's, under its
      // own tree row, named by the band's country: the first qualifier that tells same-named bands apart.
      const band = `${UNDECIDED} (Sweden)`;
      await navigationPanelActions.selectSidebarArtistByName(band);
      await navigationPanelActions.waitForSidebarSelection(band);
      // Found by its title: the plain name's gallery no longer holds it.
      await galleryActions.clickAlbumDetailsByAlbumName(UNDECIDED_ALBUM);
      await trackModalActions.waitForInteractiveSummary();
      const { title } = await trackModalActions.readSummary();
      expect(title).toContain(band);
      expect(title).toContain(UNDECIDED_ALBUM);
      await trackModalActions.closeIfOpen();
    });
});
