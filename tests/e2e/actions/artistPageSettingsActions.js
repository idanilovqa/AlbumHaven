import { expect } from '../helpers/clockExpect.js';
import { stopPageRecorder } from '../helpers/frameStateRecorder.js';
import { trackReferenceForPath } from '../helpers/trackReferences.js';

import {
  finishLooseTracksFrameRecording,
  readHeaderGeometry,
  startLooseTracksFrameRecording,
} from '../helpers/looseTracksFrames.js';

export class ArtistPageSettingsActions {
  async expectNonAlbumTrackPaths(paths) {
    for (const trackPath of paths) {
      // Rows name their file by the reference the server gave it.
      const reference = await trackReferenceForPath(trackPath);
      expect(reference, `no track file ${trackPath}`).toBeTruthy();
      await expect(this.artistPageSettings.nonAlbumTrackRowByPath(reference)).toHaveCount(1);
    }
  }
  constructor(artistPageSettings) {
    this.artistPageSettings = artistPageSettings;
  }

  async open(options = {}) {
    const menuVisible = await this.artistPageSettings.menu.isVisible();
    if (!menuVisible) {
      await this.artistPageSettings.button.click({ noWaitAfter: true, ...options });
    }
    await this.artistPageSettings.waitForVisible(this.artistPageSettings.menu, { timeout: options.timeout || 10000 });
  }

  async expectOpen(options = {}) {
    await expect(this.artistPageSettings.menu).toBeVisible({
      timeout: options.timeout || 10000,
    });
  }

  async toggleCombineSimilarArtists(options = {}) {
    if (!await this.artistPageSettings.familyPanel.isVisible()) {
      await this.artistPageSettings.familyToggle.click({ noWaitAfter: true, ...options });
    }
    await this.artistPageSettings.combineSimilarArtistsButton.click({ noWaitAfter: true, ...options });
  }

  async waitForCombineState(expectedStateText, options = {}) {
    await expect(this.artistPageSettings.combineSimilarArtistsButton).toHaveAttribute('aria-checked',
      String(String(expectedStateText).toLowerCase() === 'on'), {
      timeout: options.timeout || 10000,
    });
  }

  async openNonAlbumTracks(expectedCount, options = {}) {
    const timeout = options.timeout || 10000;
    await this.open(options);
    await expect(this.artistPageSettings.nonAlbumTracksButton).toBeEnabled({ timeout });
    await this.artistPageSettings.nonAlbumTracksButton.click({ noWaitAfter: true });
    await expect(this.artistPageSettings.nonAlbumTracksModal).toBeVisible({ timeout });
    await expect(this.artistPageSettings.nonAlbumTrackRows).toHaveCount(
      Number(expectedCount),
      { timeout },
    );
  }

  // On web, library-wide Loose Tracks is the Custom Collections tree's All Loose Tracks row (owner NAV-01, the kept
  // view rail): a folded panel's Custom Collections button unfolds onto that tree; an unfolded panel switches to it
  // on its view rail, brought back first when it has hidden itself.
  async revealLibraryWideNonAlbumTracksButton(options = {}) {
    const timeout = options.timeout || 10000;
    const { allLooseTracksTreeItem, customCollectionsModeButton, libraryViewsEdge } = this.artistPageSettings;
    if (await allLooseTracksTreeItem.isVisible()) return;
    // Pointing at the edge can already bring the view rail back over it; the rail's button is then the target.
    await expect(async () => {
      if (await customCollectionsModeButton.isVisible()) return;
      await libraryViewsEdge.click({ timeout: 2000 });
      await expect(customCollectionsModeButton).toBeVisible({ timeout: 2000 });
    }).toPass({ timeout });
    await customCollectionsModeButton.click();
    await expect(allLooseTracksTreeItem).toBeVisible({ timeout });
  }

  async openLibraryWideNonAlbumTracks(options = {}) {
    const timeout = options.timeout || 10000;
    // Library-wide Loose Tracks opens only from the Custom Collections tree (owner NAV-01).
    await this.revealLibraryWideNonAlbumTracksButton({ timeout });
    await this.artistPageSettings.allLooseTracksTreeItem.click({ noWaitAfter: true });
    await expect(this.artistPageSettings.nonAlbumTracksModal).toBeVisible({ timeout });
  }

  // Timed opens split the click from its preparation and its ready wait, so only the click starts the clock. A
  // trial click waits out the button's own entrance (the folded panel or the menu still moving) before timing.
  async prepareLibraryWideNonAlbumTracks(options = {}) {
    await this.revealLibraryWideNonAlbumTracksButton();
    await expect(this.artistPageSettings.libraryWideNonAlbumTracksButton).toBeEnabled({ timeout: options.timeout || 10000 });
    await this.artistPageSettings.libraryWideNonAlbumTracksButton.click({ trial: true });
  }

  async clickLibraryWideNonAlbumTracks() {
    await this.artistPageSettings.libraryWideNonAlbumTracksButton.click({ noWaitAfter: true });
  }

  async prepareArtistNonAlbumTracks(options = {}) {
    await this.open(options);
    await expect(this.artistPageSettings.nonAlbumTracksButton).toBeEnabled({ timeout: options.timeout || 10000 });
    await this.artistPageSettings.nonAlbumTracksButton.click({ trial: true });
  }

  async clickArtistNonAlbumTracks() {
    await this.artistPageSettings.nonAlbumTracksButton.click({ noWaitAfter: true });
  }

  // Ready: the page shows its exact summary and its first row in view; with rowCount, every row too.
  async waitForNonAlbumTracksShown({ summary, rowCount = null, timeout = 120000 } = {}) {
    await expect(this.artistPageSettings.nonAlbumTracksModal).toBeVisible({ timeout });
    await expect(this.artistPageSettings.nonAlbumTracksSubtitle).toHaveText(summary, { timeout });
    await expect(this.artistPageSettings.nonAlbumTrackRows.first()).toBeInViewport({ timeout });
    if (rowCount !== null) await expect(this.artistPageSettings.nonAlbumTrackRows).toHaveCount(rowCount, { timeout });
  }

  // Scrolls the paged Loose Tracks list to its last row until it holds `rowCount` rows. Each page must add rows, and the
  // header keeps naming the whole list (`summary`) while they arrive (owner, 2026-12-11).
  async scrollNonAlbumTracksUntilRows({ summary, rowCount, timeout = 120000 } = {}) {
    const rows = this.artistPageSettings.nonAlbumTrackRows;
    let shown = await rows.count();
    while (shown < rowCount) {
      await expect(this.artistPageSettings.nonAlbumTracksSubtitle).toHaveText(summary);
      await rows.nth(shown - 1).scrollIntoViewIfNeeded();
      const before = shown;
      await expect.poll(() => rows.count(), { timeout, message: `scrolling past row ${before} adds the next page` })
        .toBeGreaterThan(before);
      shown = await rows.count();
    }
    await expect(rows).toHaveCount(rowCount, { timeout });
    await expect(this.artistPageSettings.nonAlbumTracksSubtitle).toHaveText(summary);
  }

  async expectCollapsibleNonAlbumSection(title, trackTitles, options = {}) {
    const timeout = options.timeout || 10000;
    const section = this.artistPageSettings.nonAlbumSectionByTitle(title);
    const summary = this.artistPageSettings.nonAlbumSectionSummaryByTitle(title);
    await expect(section).toHaveCount(1, { timeout });
    await expect(summary).toHaveAttribute('aria-expanded', 'true');
    for (const trackTitle of trackTitles) {
      await expect(section).toContainText(trackTitle, { timeout });
    }
    await summary.click();
    await expect(section).not.toHaveAttribute('open', '');
    await summary.click();
    await expect(section).toHaveAttribute('open', '');
  }

  async readNonAlbumTrackTitles() {
    // parity-check: allow-read-only-measurement-evaluate -- atomically read title text without nested artist subtitles
    return (await this.artistPageSettings.nonAlbumTrackTitles.evaluateAll((elements) => (
      elements.map((element) => element.firstChild?.textContent || '')
    )))
      .map((title) => title.trim())
      .filter(Boolean);
  }

  async expectNonAlbumSectionAndTitles(section, titles) {
    await expect(this.artistPageSettings.nonAlbumTrackSectionTitles).toHaveText([section]);
    await expect(this.artistPageSettings.nonAlbumTrackRows).toHaveCount(titles.length);
    expect((await this.readNonAlbumTrackTitles()).sort()).toEqual([...titles].sort());
  }

  async expectNoNonAlbumTracks() {
    await this.open();
    const initialUrl = this.artistPageSettings.page.url();
    await expect(this.artistPageSettings.nonAlbumTracksButton).toBeDisabled();
    expect(this.artistPageSettings.page.url()).toBe(initialUrl);
    await expect(this.artistPageSettings.nonAlbumTracksModal).toBeHidden();
    await this.artistPageSettings.waitForNonAlbumTracksHydrated();
    await expect(this.artistPageSettings.nonAlbumTracksButton).toBeDisabled();
    await expect(this.artistPageSettings.nonAlbumTracksModal).toBeHidden();
  }

  // Hovers a Loose Tracks row's "!" and returns what its tooltip says.
  async readLooseTrackProblemTooltip(trackTitle) {
    const button = this.artistPageSettings.looseTrackProblemButton(trackTitle);
    await expect(button).toBeVisible();
    await button.hover();
    return String(await button.getAttribute('title') || '');
  }

  async openLooseTrackInProblematicFiles(trackTitle) {
    await this.artistPageSettings.looseTrackProblemButton(trackTitle).click();
  }

  // Records every frame and DOM change from before `action` until `settle` resolves (helpers/looseTracksFrames.js).
  async recordLooseTracksFrames(action, settle = async () => {}) {
    const recording = await startLooseTracksFrameRecording(
      this.artistPageSettings.page, this.artistPageSettings.looseTracksFrameSelectors);
    let samples;
    try {
      await action();
      await settle();
    } finally {
      // Stopping in finally keeps a failed step from leaving the recorder running.
      samples = await finishLooseTracksFrameRecording(recording);
    }
    return samples;
  }

  // LOOSE-SEARCH-CLEAR-01: counts the found-row highlight's blinks as the browser runs them, across any redraw of
  // the row (a redrawn row continues the same animation), from now until read. Two blinks are one
  // animationiteration and one animationend of album-track-table-found. The returned read has a stop() that
  // removes the listeners; call it in a finally.
  async startFoundRowBlinkCount() {
    const { page } = this.artistPageSettings;
    // parity-check: allow-read-only-measurement-evaluate -- listens only; changes nothing on the page
    const counter = await page.evaluateHandle(() => {
      const counts = { iterations: 0, ends: 0 };
      const count = (key) => (event) => {
        if (event.animationName === 'album-track-table-found') counts[key] += 1;
      };
      const onIteration = count('iterations');
      const onEnd = count('ends');
      document.addEventListener('animationiteration', onIteration, true);
      document.addEventListener('animationend', onEnd, true);
      return {
        read: () => ({ ...counts }),
        stop: () => {
          document.removeEventListener('animationiteration', onIteration, true);
          document.removeEventListener('animationend', onEnd, true);
        },
      };
    });
    // parity-check: allow-read-only-measurement-evaluate -- reads the counts recorded above
    const read = () => counter.evaluate((handle) => handle.read());
    read.stop = () => stopPageRecorder(counter);
    return read;
  }

  // A disabled option takes no click: a real pointer click on it leaves the page and URL as they were.
  async expectClickOnDisabledNonAlbumOptionOpensNothing() {
    const { page, nonAlbumTracksButton, nonAlbumTracksModal } = this.artistPageSettings;
    await expect(nonAlbumTracksButton).toBeDisabled();
    const initialUrl = page.url();
    const box = await nonAlbumTracksButton.boundingBox();
    await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
    await expect(nonAlbumTracksModal).toBeHidden();
    expect(page.url()).toBe(initialUrl);
  }

  async readNonAlbumRowGeometry(trackTitle) {
    return this.artistPageSettings.nonAlbumAlbumTrackTable.readRowGeometry(
      this.artistPageSettings.nonAlbumTrackRowByTitle(trackTitle));
  }

  async openNonAlbumTracksFromOpenMenu(expectedCount, options = {}) {
    await this.artistPageSettings.nonAlbumTracksButton.click({ noWaitAfter: true });
    await this.expectNonAlbumTracksOpen(expectedCount, options);
  }

  // The Loose Tracks page as owner-approved: a page (not a dialog) whose header counts its tracks, whose rows are
  // the expected tracks (never loading rows), and whose section headers carry a title and a count but no length.
  async expectLooseTracksPage({ titles, sections }, options = {}) {
    const timeout = options.timeout || 30000;
    const page = this.artistPageSettings;
    await expect(page.nonAlbumTracksModal).toBeVisible({ timeout });
    await expect(page.nonAlbumTrackRows).toHaveCount(titles.length, { timeout });
    await expect(page.nonAlbumLoadingRows).toHaveCount(0);
    await expect(page.nonAlbumBusyTable).toHaveCount(0);
    await expect(page.nonAlbumSubtitle).toHaveText(`${titles.length} ${titles.length === 1 ? 'track' : 'tracks'}`);
    expect((await this.readNonAlbumTrackTitles()).sort()).toEqual([...titles].sort());
    await expect(page.nonAlbumTrackSectionTitles).toHaveText(sections.map(({ title }) => title));
    await expect(page.nonAlbumSectionHeadings).toHaveText(sections.map(({ title, count }) => (
      new RegExp(`^\\s*${title}\\s*${count} tracks?\\s*$`, 'u'))));
  }

  async toggleNonAlbumSection(title) {
    await this.artistPageSettings.nonAlbumSectionSummaryByTitle(title).click();
  }

  async readHeaderGeometry(header) {
    return readHeaderGeometry(header, this.artistPageSettings.headerGeometrySelectors);
  }

  // UI-12: on a phone #, Track and Length stay whole in the table; File path shows only with room.
  async expectPhoneLooseTrackColumns({ pathShown }) {
    const page = this.artistPageSettings;
    const viewport = page.page.viewportSize();
    for (const cell of [page.nonAlbumNumberCells.first(), page.nonAlbumTrackCells.first(), page.nonAlbumDurationCells.first()]) {
      await expect(cell).toBeVisible();
      const box = await cell.boundingBox();
      expect(box.x, 'the column starts on screen').toBeGreaterThanOrEqual(0);
      expect(box.x + box.width, 'the column ends on screen').toBeLessThanOrEqual(viewport.width + 0.5);
    }
    if (pathShown) await expect(page.nonAlbumPathCells.first()).toBeVisible();
    else await expect(page.nonAlbumPathCells.first()).toBeHidden();
  }

  // Plays a loose track from its row and returns its file path (the playback evidence's identity).
  async playNonAlbumTrack(trackTitle) {
    const row = this.artistPageSettings.nonAlbumTrackRowByTitle(trackTitle);
    const path = String(await row.getAttribute('data-track-row-path') || '');
    await row.hover();
    await this.artistPageSettings.nonAlbumPlayButtonByTitle(trackTitle).click();
    return path;
  }

  // Library-wide Loose Tracks on its own route (PERF-LOOSE-URL), as a page (CHAT-25), with its content.
  async expectLibraryWideLooseTracksRoute(content, options = {}) {
    await expect.poll(() => new URL(this.artistPageSettings.page.url()).pathname).toBe('/loose-tracks');
    await this.expectLooseTracksPage(content, options);
    await this.expectLooseTracksIsAPageNotADialog();
  }

  async expectLooseTracksIsAPageNotADialog() {
    await expect(this.artistPageSettings.nonAlbumDialog).toHaveAttribute('role', 'region');
    await expect(this.artistPageSettings.nonAlbumDialog).not.toHaveAttribute('aria-modal', /.*/);
  }

  async closeNonAlbumTracks(options = {}) {
    // The Loose Tracks page has no close button; Escape leaves it like any open surface.
    await this.artistPageSettings.page.keyboard.press('Escape');
    await expect(this.artistPageSettings.nonAlbumTracksModal).toBeHidden({
      timeout: options.timeout || 10000,
    });
  }

  async expectCompactGroupedNonAlbumTable({ sections, tracks }, options = {}) {
    const timeout = options.timeout || 10000;
    await expect(this.artistPageSettings.nonAlbumTrackSectionTitles).toHaveText(
      sections,
      { timeout },
    );
    await expect(this.artistPageSettings.nonAlbumTrackSections).toHaveCount(sections.length);
    await expect(this.artistPageSettings.nonAlbumCompactTables).toHaveCount(sections.length);
    // Owner-approved (2026-11-29): each exception group's table has its own header row. Stars, plays and Love came with
    // the Last.fm import, listens and popularity with its crowd counts.
    await expect(this.artistPageSettings.nonAlbumColumnHeaders).toHaveText(
      sections.flatMap(() => ['#', 'Title', 'Rating', 'My plays', 'Listens', 'Popularity', 'Love', 'File path', 'Length']),
    );
    await expect(this.artistPageSettings.nonAlbumTrackTable).toHaveCount(1);
    await expect(this.artistPageSettings.nonAlbumTrackTotal).toHaveCount(1);
    await expect(this.artistPageSettings.nonAlbumTrackTotal).toContainText('Total Length:');
    await expect(this.artistPageSettings.nonAlbumHeader).toHaveCount(1);
    await expect(this.artistPageSettings.nonAlbumHeaderActions).toHaveCount(1);
    await expect(this.artistPageSettings.nonAlbumHeader.getByRole('button', { name: 'Edit tags', exact: true })).toBeVisible();
    await expect(this.artistPageSettings.nonAlbumTracksModal).toHaveClass(/non-album-modal--page/);
    await expect(this.artistPageSettings.nonAlbumHeaderFolderActions).toHaveCount(0);
    await expect(this.artistPageSettings.nonAlbumPlayCells).toHaveCount(tracks.length);
    await expect(this.artistPageSettings.nonAlbumNumberCells).toHaveCount(tracks.length);
    await expect(this.artistPageSettings.nonAlbumTrackCells).toHaveCount(tracks.length);
    await expect(this.artistPageSettings.nonAlbumPathCells).toHaveCount(tracks.length);
    // Owner rule: the Problematic Files slot exists only when a listed loose track is problematic.
    await expect(this.artistPageSettings.nonAlbumProblemCells)
      .toHaveCount(tracks.some((track) => track.problematic) ? tracks.length : 0);
    await expect(this.artistPageSettings.nonAlbumDurationCells).toHaveCount(tracks.length);

    for (const track of tracks) {
      const row = this.artistPageSettings.nonAlbumTrackRowByTitle(track.title);
      await expect(row).toHaveCount(1);
      await row.hover();
      await expect(row.getByRole('button', { name: 'Play track', exact: true })).toHaveCSS('opacity', '1');
      // Owner-approved (2026-11-30): rows lead with the title; the artist is on the row's second line.
      const escapedArtist = track.artist.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
      await expect(this.artistPageSettings.nonAlbumTrackSecondLineByTitle(track.title))
        .toHaveText(new RegExp(`^${escapedArtist}(?: • .+)?$`, 'u'));
      await expect(this.artistPageSettings.nonAlbumTrackPathByTitle(track.title)).toContainText(track.pathSuffix);
      await expect(this.artistPageSettings.nonAlbumTrackNumberByTitle(track.title)).toHaveText(String(track.number));
    }

    expect(await this.artistPageSettings.readNonAlbumDialogWidth()).toBeGreaterThan(720);
    const firstRow = this.artistPageSettings.nonAlbumTrackRows.first();
    expect(
      await this.artistPageSettings.readNonAlbumPlayToTrackGap(tracks[0].title),
    ).toBeGreaterThanOrEqual(8);
    const headerAlignment = await this.artistPageSettings.readFirstNonAlbumHeaderAlignment();
    expect(headerAlignment).not.toBeNull();
    expect(headerAlignment.trackOffset).toBeLessThanOrEqual(1);
    expect(headerAlignment.pathOffset).toBeLessThanOrEqual(1);
    await expect(firstRow).toHaveClass(/album-track-table__row/);
    await firstRow.hover();
  }

  async expectNonAlbumTracksOpen(expectedCount, options = {}) {
    const timeout = options.timeout || 10000;
    await expect(this.artistPageSettings.nonAlbumTracksModal).toBeVisible({ timeout });
    await expect(this.artistPageSettings.nonAlbumTrackRows).toHaveCount(Number(expectedCount), { timeout });
  }

  async openProblematicFilesForNonAlbumTrack(trackTitle, options = {}) {
    await this.artistPageSettings.problemButtonForNonAlbumTrack(trackTitle).click({
      timeout: options.timeout || 30000,
    });
  }

  async openNonAlbumTracksInTagEditor(options = {}) {
    const timeout = options.timeout || 10000;
    await expect(this.artistPageSettings.nonAlbumTracksEditTagsButton).toBeVisible({ timeout });
    await this.artistPageSettings.nonAlbumTracksEditTagsButton.click();
    // Edit Tags takes the place of the Loose Tracks page (main's behaviour).
    await expect(this.artistPageSettings.tagEditorModal).toBeVisible({ timeout });
    await expect(this.artistPageSettings.nonAlbumTracksModal).toBeHidden({ timeout });
  }
}
