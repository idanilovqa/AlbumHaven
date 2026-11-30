import { expect } from '@playwright/test';

export class ArtistPageSettingsActions {
  async expectNonAlbumTrackPaths(paths) {
    for (const trackPath of paths) {
      await expect(this.artistPageSettings.nonAlbumTrackRowByPath(trackPath)).toHaveCount(1);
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

  // On web, library-wide Loose Tracks is the side-bar button under Artist Tree (shown while the tree is folded).
  async revealLibraryWideNonAlbumTracksButton() {
    const foldTree = this.artistPageSettings.page.getByRole('button', { name: 'Collapse Artist Tree', exact: true });
    if (!(await this.artistPageSettings.libraryWideNonAlbumTracksButton.count()) && await foldTree.isVisible()) {
      await foldTree.click();
    }
  }

  async openLibraryWideNonAlbumTracks(options = {}) {
    const timeout = options.timeout || 10000;
    await this.revealLibraryWideNonAlbumTracksButton();
    await expect(this.artistPageSettings.libraryWideNonAlbumTracksButton).toBeEnabled({ timeout });
    await this.artistPageSettings.libraryWideNonAlbumTracksButton.click({ noWaitAfter: true });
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
    await expect(this.artistPageSettings.nonAlbumColumnHeaders).toHaveText(
      ['#', 'Track', 'File path', 'Length'],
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
      // Rows read "Artist / Title": the artist is the title's prefix.
      await expect(this.artistPageSettings.nonAlbumTrackTitleByTitle(track.title)).toHaveAttribute('data-title-prefix', `${track.artist} / `);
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
    await expect(this.artistPageSettings.nonAlbumTracksModal).toBeHidden({ timeout });
  }
}
