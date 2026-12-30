import { expect } from '../helpers/clockExpect.js';
import { acknowledgeSavedNotification, confirmTimedSavedNotification } from '../helpers/savedNotificationDelivery.js';
import { withTrackPaths } from '../helpers/trackReferences.js';

const TAG_EDIT_RUNNING_MESSAGE = /^Updating \d+ tracks? in “.+”\.$/u;
const TAG_EDIT_SAVED_MESSAGE = /^Saved changes to \d+ tracks? in “.+”\.$/u;

// Page-clock timeline from the Edit Tags POST response to the visible saved notification.
function buildPostSaveTimeline(requestTimeline, notificationSamples, viewDataResponses) {
  const post = requestTimeline.find((entry) => (
    new URL(entry.url).pathname === '/utilities/edit-tags'
  ));
  if (!post) return null;
  // A previous save's notice can still be showing when this save is sent.
  const saved = notificationSamples.find((sample) => (
    sample.visible && sample.atMs > post.startMs && TAG_EDIT_SAVED_MESSAGE.test(sample.text)
  ));
  if (!saved) return null;
  const viewData = [...viewDataResponses];
  return {
    responseToSavedMs: saved.atMs - post.endMs,
    requests: requestTimeline
      .filter((entry) => entry.endMs >= post.endMs && entry.startMs <= saved.atMs)
      .map((entry) => {
        const { pathname, search } = new URL(entry.url);
        const index = viewData.findIndex((response) => response.url === entry.url);
        const freshness = pathname === '/view-data' && index >= 0
          ? viewData.splice(index, 1)[0]
          : null;
        return {
          path: `${pathname}${search}`,
          startMs: Math.round(entry.startMs - post.endMs),
          durationMs: Math.round(entry.endMs - entry.startMs),
          ...(freshness ? {
            inventoryMutationRevision: freshness.inventoryMutationRevision,
            projectionStale: freshness.projectionStale,
          } : {}),
        };
      }),
  };
}

export class TagEditorActions {
  constructor(tagEditor) {
    this.tagEditor = tagEditor;
  }

  async waitForOpen(options = {}) {
    const timeout = options.timeout || 30000;
    await expect(this.tagEditor.dialog).toBeVisible({ timeout });
    // The editor paints its shell first, busy and still titled for the album it showed last, then renders
    // this album's tracks and form two frames later (scheduleTagEditorRenderAfterPaint).
    await expect(this.tagEditor.overlay).not.toHaveAttribute('aria-busy', /.*/u, { timeout });
    if (options.expectedTrackCount !== undefined) {
      await expect(this.tagEditor.trackButtons).toHaveCount(
        Number(options.expectedTrackCount),
        { timeout },
      );
    }
  }

  async openForAlbum({
    album,
    artist,
    expectedTrackCount,
    galleryActions,
    trackModalActions,
    year,
  }) {
    await galleryActions.selectAlbumDetailsByIdentity({ artist, album, year });
    await trackModalActions.waitForInteractiveSummary();
    await trackModalActions.openTagEditor();
    await this.waitForOpen({ expectedTrackCount });
  }

  // Marks every track of one album a Non-album rarity through Album Details > Edit Tags and returns the
  // number of tracks marked.
  async markAlbumAsNonAlbumRarities({ artist, album, year, galleryActions, trackModalActions }) {
    await this.openForAlbum({ artist, album, year, galleryActions, trackModalActions });
    await expect(this.tagEditor.trackButtons.first()).toBeVisible();
    const trackCount = await this.tagEditor.trackButtons.count();
    await this.selectAllTracks();
    // Owner rule (2026-11-29): the rarity asks first and clears the tracks' Album tags; they become loose.
    await this.setException('Non-album rarity', { albumRule: 'confirm' });
    await this.applyAndWaitForSavedFiles({
      savedNotificationDelivery: 'where-shown',
      afterSavedNotification: () => trackModalActions.close(),
    });
    await galleryActions.expectAlbumAbsentFromSettledGallery({ artist, album, query: '' });
    return trackCount;
  }

  async readSummary() {
    const alertMessages = await this.tagEditor.repairAlertMessage.allTextContents();
    return {
      subtitle: String(await this.tagEditor.subtitle.textContent() || '').trim(),
      trackFilenames: (await this.tagEditor.trackTitles.allTextContents())
        .map((value) => value.trim())
        .filter(Boolean),
      activeTrackCount: await this.tagEditor.activeTrackButtons.count(),
      exceptionType: String(await this.tagEditor.exceptionSelect.inputValue() || ''),
      customCollectionName: String(
        await this.tagEditor.customCollectionNameInput.inputValue() || '',
      ),
      alertText: String(alertMessages[0] || '').trim(),
    };
  }

  async observeTaskNotificationLifecycleDuring(action, options = {}) {
    const timeout = options.timeout || 60000;
    const observation = await this.tagEditor.startRepairAlertLifecycleObservation();
    try {
      const result = await action();
      await expect(this.tagEditor.repairAlert).toBeHidden({ timeout });
      const samples = await observation.finish();
      const visibleText = samples
        .filter((sample) => sample.visible && sample.text)
        .map((sample) => sample.text)
        .filter((text, index, allText) => index === 0 || text !== allText[index - 1]);
    const runningIndex = visibleText.findIndex((text) => TAG_EDIT_RUNNING_MESSAGE.test(text));
    const successIndexes = visibleText
      .map((text, index) => (TAG_EDIT_SAVED_MESSAGE.test(text) ? index : -1))
        .filter((index) => index >= 0);
      expect(
        runningIndex,
        `Expected task-scoped running notification. Observed: ${JSON.stringify(samples)}`,
      ).toBeGreaterThanOrEqual(0);
      expect(
        successIndexes.length,
        `Expected one success notification state. Observed: ${JSON.stringify(samples)}`,
      ).toBe(1);
      expect(successIndexes[0]).toBeGreaterThan(runningIndex);
      expect(visibleText).not.toContain('Tag changes queued. Finalizing library view...');
      expect(visibleText).not.toContain('Library view updated from saved files.');
      expect(
        samples.filter((sample) => sample.visible && sample.error),
        `A successful filesystem tag edit displayed an error notification: ${JSON.stringify(samples)}`,
      ).toEqual([]);
      expect(samples.at(-1)?.visible).toBe(false);
      return { result, samples };
    } catch (error) {
      const samples = await observation.finish();
      throw new Error(
        `${error.message} Notification lifecycle: ${JSON.stringify(samples)}`,
        { cause: error },
      );
    }
  }

  // The closed editor never reopens on its own, for ``forMs`` from now: no frame paints it.
  async expectEditorStaysClosed({ forMs }) {
    const recording = await this.tagEditor.startVisibilityFrames();
    let shownAt;
    try {
      await this.tagEditor.page.waitForTimeout(forMs);
    } finally {
      shownAt = await this.tagEditor.finishVisibilityFrames(recording);
    }
    expect(shownAt, 'The Edit Tags window reopened by itself (ms after the wait began).').toEqual([]);
  }

  async readTrackPaths() {
    // parity-check: allow-read-only-measurement-evaluate -- atomically read production track-path identity attributes only
    return this.tagEditor.trackButtons.evaluateAll((buttons) => buttons.map(
      (button) => String(button.getAttribute('data-tag-editor-track') || '').trim(),
    ).filter(Boolean));
  }

  async readEditableValues(fields = ['album', 'title', 'genre', 'year']) {
    const inputs = {
      album: this.tagEditor.albumNameInput,
      title: this.tagEditor.trackNameInput,
      genre: this.tagEditor.genreInput,
      year: this.tagEditor.yearInput,
      album_artist: this.tagEditor.albumArtistInput,
      artist: this.tagEditor.artistInput,
      edition: this.tagEditor.editionInput,
      album_type: this.tagEditor.albumTypeInput,
    };
    const values = {};
    for (const field of fields) {
      if (!inputs[field]) {
        throw new Error(`Unsupported editable tag field: ${field}`);
      }
      values[field] = await inputs[field].inputValue();
    }
    return values;
  }

  async selectTrackByFilename(filename) {
    const track = this.tagEditor.trackButtonByFilename(filename);
    await expect(track).toHaveCount(1);
    await track.scrollIntoViewIfNeeded();
    await expect(track).toBeVisible();
    await track.click();
    await expect(this.tagEditor.selectionToggleByFilename(filename)).toHaveAttribute('aria-pressed', 'true');
  }

  async openCueStructure() {
    await this.tagEditor.cueStructureTab.click();
    await expect(this.tagEditor.cueStructureTab).toHaveAttribute('aria-selected', 'true');
    await expect(this.tagEditor.cueEndInput).toBeVisible();
  }

  // A CUE track's row is named by its number and title ("02. Title"), never by a file.
  async selectTrackByTitle(title) {
    const track = this.tagEditor.trackButtons.filter({ hasText: title });
    await expect(track).toHaveCount(1);
    await track.click();
    await expect(this.tagEditor.selectionToggleWithin(track)).toHaveAttribute('aria-pressed', 'true');
  }

  // Types a CUE time and commits it with Enter, as the owner does.
  async commitCueTime(input, value) {
    await input.fill(value);
    await input.press('Enter');
  }

  async selectTracksByFilenames(filenames) {
    const expectedFilenames = [...new Set(
      filenames.map((filename) => String(filename || '').trim()).filter(Boolean),
    )];
    if (expectedFilenames.length < 1) {
      throw new Error('At least one filename is required for track selection.');
    }
    for (const [index, filename] of expectedFilenames.entries()) {
      const track = this.tagEditor.trackButtonByFilename(filename);
      await expect(track).toHaveCount(1);
      await track.click(index === 0 ? {} : { modifiers: ['Control'] });
      await expect(this.tagEditor.activeTrackButtons).toHaveCount(index + 1);
    }
    expect(await this.readSelectedTrackFilenames()).toEqual(expectedFilenames);
  }

  async dragSelectTracksByFilenames(filenames) {
    const expectedFilenames = filenames
      .map((filename) => String(filename || '').trim())
      .filter(Boolean);
    if (expectedFilenames.length < 2) {
      throw new Error('A drag-selected track range requires at least two filenames.');
    }
    const firstTrack = this.tagEditor.trackButtonByFilename(expectedFilenames[0]);
    await expect(firstTrack).toHaveCount(1);
    await firstTrack.scrollIntoViewIfNeeded();
    await expect(firstTrack).toBeVisible();
    // A drag that starts on a track of a multi-selection deselects (owner 2026-11-16), so a new
    // range starts from a plain click that leaves only its first track selected.
    await firstTrack.click();
    await expect(this.tagEditor.activeTrackButtons).toHaveCount(1);
    const firstBox = await firstTrack.boundingBox();
    if (!firstBox) {
      throw new Error('The first drag-selected track must be visible.');
    }
    await this.tagEditor.page.mouse.move(
      firstBox.x + firstBox.width / 2,
      firstBox.y + firstBox.height / 2,
    );
    await this.tagEditor.page.mouse.down();
    try {
      for (const filename of expectedFilenames.slice(1)) {
        const track = this.tagEditor.trackButtonByFilename(filename);
        await expect(track).toBeVisible();
        const box = await track.boundingBox();
        if (!box) throw new Error(`The drag-selected track must be visible: ${filename}`);
        await this.tagEditor.page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      }
    } finally {
      await this.tagEditor.page.mouse.up();
    }
    await expect(this.tagEditor.activeTrackButtons).toHaveCount(expectedFilenames.length);
    expect(await this.readSelectedTrackFilenames()).toEqual(expectedFilenames);
  }

  async readSelectedTrackFilenames() {
    return (await this.tagEditor.activeTrackTitles.allTextContents())
      .map((filename) => String(filename || '').trim())
      .filter(Boolean);
  }

  async readFolderPath() {
    await expect(this.tagEditor.folderPath).toBeVisible();
    return String(await this.tagEditor.folderPath.textContent() || '').trim();
  }

  async loadAllFilesFromFolder({ expectedTrackCount, timeout = 30000 } = {}) {
    // INT-011: a text button directly under the folder path, shown only while folder tracks are missing.
    await expect(this.tagEditor.folderLoadButton).toBeVisible({ timeout });
    const [pathBox, buttonBox] = await Promise.all([
      this.tagEditor.folderPath.boundingBox(),
      this.tagEditor.folderLoadButton.boundingBox(),
    ]);
    expect(buttonBox.y).toBeGreaterThanOrEqual(pathBox.y + pathBox.height - 1);
    expect(Math.abs(buttonBox.x - pathBox.x)).toBeLessThanOrEqual(1);
    await this.tagEditor.folderLoadButton.click();
    if (expectedTrackCount !== undefined) {
      await expect(this.tagEditor.trackButtons).toHaveCount(Number(expectedTrackCount), { timeout });
    }
    await expect(this.tagEditor.folderLoadButton).toBeHidden({ timeout });
  }

  async expectFolderFullyLoaded({ timeout = 30000 } = {}) {
    await expect(this.tagEditor.folderPath).toBeVisible({ timeout });
    await expect(this.tagEditor.folderLoadButton).toBeHidden({ timeout });
  }

  async selectTrackWithModifier(filename, modifier) {
    const track = this.tagEditor.trackButtonByFilename(filename);
    await expect(track).toHaveCount(1);
    await track.click({ modifiers: [modifier] });
  }

  async expectSelectedTrackFilenames(filenames) {
    await expect(this.tagEditor.activeTrackButtons).toHaveCount(filenames.length);
    expect(await this.readSelectedTrackFilenames()).toEqual(filenames);
  }

  async dragReorderBefore(filename, beforeFilename) {
    try {
      await this.startNativeReorder(filename);
      await this.moveNativeReorderBefore(beforeFilename);
    } finally {
      await this.tagEditor.page.mouse.up();
    }
  }

  async startNativeReorder(filename) {
    const grip = this.tagEditor.reorderGripByFilename(filename);
    await grip.scrollIntoViewIfNeeded();
    const box = await grip.boundingBox();
    if (!box) throw new Error('The reorder grip must have visible bounds.');
    const x = box.x + box.width / 2;
    const y = box.y + box.height / 2;
    await this.tagEditor.page.mouse.move(x, y);
    await this.tagEditor.page.mouse.down();
    // Start the native drag before scrolling a distant destination into view.
    await this.tagEditor.page.mouse.move(x + 8, y, { steps: 2 });
    await this.tagEditor.page.mouse.move(x + 9, y);
    await expect(this.tagEditor.trackButtonByFilename(filename)).toHaveClass(/is-reorder-dragged/);
  }

  async moveNativeReorderBefore(beforeFilename) {
    const target = this.tagEditor.trackButtonByFilename(beforeFilename);
    await target.scrollIntoViewIfNeeded();
    const targetBox = await target.boundingBox();
    if (!targetBox) throw new Error('The reorder target must have visible bounds.');
    const x = targetBox.x + targetBox.width / 2;
    const y = targetBox.y + targetBox.height / 4;
    await this.tagEditor.page.mouse.move(x, y);
    await this.tagEditor.page.mouse.move(x, y);
    await expect(target).toHaveClass(/is-reorder-before/);
  }

  async dragReorderBelowList(filename) {
    try {
      await this.startNativeReorder(filename);
      await this.tagEditor.trackButtons.last().scrollIntoViewIfNeeded();
      const target = await this.tagEditor.trackList.boundingBox();
      if (!target) throw new Error('The tag editor track list must have visible bounds.');
      const x = target.x + target.width / 2;
      const y = target.y + target.height - 2;
      await this.tagEditor.page.mouse.move(x, y);
      await this.tagEditor.page.mouse.move(x, y);
      await expect(this.tagEditor.trackList).toHaveClass(/is-reorder-end/);
    } finally {
      await this.tagEditor.page.mouse.up();
    }
  }

  async dragTrackWithoutGrip(filename, beforeFilename) {
    await this.tagEditor.selectionToggleByFilename(filename).dragTo(
      this.tagEditor.selectionToggleByFilename(beforeFilename),
    );
    await expect(this.tagEditor.reorderCueRows).toHaveCount(0);
    await expect(this.tagEditor.trackList).not.toHaveClass(/is-reorder-end/);
  }

  async dropReorderOutsideList(filename) {
    try {
      await this.startNativeReorder(filename);
      const header = await this.tagEditor.subtitle.boundingBox();
      if (!header) throw new Error('The tag editor subtitle must have visible bounds.');
      const x = header.x + header.width / 2;
      const y = header.y + header.height / 2;
      await this.tagEditor.page.mouse.move(x, y);
      await this.tagEditor.page.mouse.move(x, y);
    } finally {
      await this.tagEditor.page.mouse.up();
    }
    await expect(this.tagEditor.reorderCueRows).toHaveCount(0);
    await expect(this.tagEditor.trackList).not.toHaveClass(/is-reorder-end/);
  }

  async reorderWithKeyboard(filename, key) {
    const grip = this.tagEditor.reorderGripByFilename(filename);
    await expect(grip).toBeVisible();
    await grip.focus();
    await grip.press(key);
    await expect(grip).toBeFocused();
  }

  async cancelActiveReorder(filename, beforeFilename) {
    try {
      await this.startNativeReorder(filename);
      await this.moveNativeReorderBefore(beforeFilename);
      await this.tagEditor.page.keyboard.press('Escape');
      await expect(this.tagEditor.trackList).not.toHaveClass(/is-reorder-end/);
      await expect(this.tagEditor.reorderCueRows).toHaveCount(0);
    } finally {
      await this.tagEditor.page.mouse.up();
    }
  }

  async selectAllTracks() {
    const trackCount = await this.tagEditor.trackButtons.count();
    if (trackCount < 1) {
      throw new Error('The tag editor has no tracks to select.');
    }

    const clickTrackButton = async (trackIndex, options = {}) => {
      const trackButton = this.tagEditor.trackButtons.nth(trackIndex);
      await trackButton.click(options);
    };

    await clickTrackButton(0);
    await expect(this.tagEditor.activeTrackButtons).toHaveCount(1);
    for (let trackIndex = 1; trackIndex < trackCount; trackIndex += 1) {
      await clickTrackButton(trackIndex, { modifiers: ['Control'] });
      await expect(this.tagEditor.activeTrackButtons).toHaveCount(trackIndex + 1);
    }
    await expect(this.tagEditor.activeTrackButtons).toHaveCount(trackCount);
  }

  // Owner rule (2026-11-29): a non-empty Album tag and an exception never coexist. The Album is committed
  // (blurred) here; on tracks with an exception the shared confirm asks first: exceptionRule 'confirm'
  // removes the exception, 'cancel' restores the Album; without one no confirm may appear.
  async setAlbumName(albumName, { exceptionRule } = {}) {
    const expectedAlbumName = String(albumName || '').trim();
    if (!expectedAlbumName) {
      throw new Error('Album name cannot be empty.');
    }
    const albumBefore = await this.tagEditor.albumNameInput.inputValue();
    const exceptionBefore = await this.tagEditor.exceptionSelect.inputValue();
    await this.tagEditor.albumNameInput.fill(expectedAlbumName);
    await this.tagEditor.albumNameInput.blur();
    if (!exceptionRule) {
      await expect(this.tagEditor.albumExceptionConfirm).toBeHidden();
      await expect(this.tagEditor.albumNameInput).toHaveValue(expectedAlbumName);
      return;
    }
    await this.answerAlbumExceptionConfirm('Remove the exception?', exceptionRule);
    if (exceptionRule === 'confirm') {
      await expect(this.tagEditor.albumNameInput).toHaveValue(expectedAlbumName);
      await expect(this.tagEditor.exceptionSelect).toHaveValue('');
    } else {
      await expect(this.tagEditor.albumNameInput).toHaveValue(albumBefore);
      await expect(this.tagEditor.exceptionSelect).toHaveValue(exceptionBefore);
    }
  }

  async answerAlbumExceptionConfirm(title, answer) {
    if (!['confirm', 'cancel'].includes(answer)) throw new Error(`Unknown confirm answer: ${answer}`);
    await expect(this.tagEditor.albumExceptionConfirm).toBeVisible();
    await expect(this.tagEditor.albumExceptionConfirmTitle).toHaveText(title);
    await (answer === 'confirm'
      ? this.tagEditor.albumExceptionConfirmAccept
      : this.tagEditor.albumExceptionConfirmCancel).click();
    await expect(this.tagEditor.albumExceptionConfirm).toBeHidden();
  }

  async setArtist(artist) {
    await this.tagEditor.artistInput.fill(String(artist));
    await expect(this.tagEditor.artistInput).toHaveValue(String(artist));
  }

  async setAlbumArtist(albumArtist) {
    await this.tagEditor.albumArtistInput.fill(String(albumArtist));
    await expect(this.tagEditor.albumArtistInput).toHaveValue(String(albumArtist));
  }

  async expectAlbumName(albumName) {
    await expect(this.tagEditor.albumNameInput).toHaveValue(String(albumName || ''));
  }

  async clearAlbumName() {
    await this.tagEditor.albumNameInput.fill('');
    await expect(this.tagEditor.albumNameInput).toBeEmpty();
  }

  async expectBlankAlbumCanApply() {
    await expect(this.tagEditor.albumNameInput).not.toHaveAttribute('aria-invalid');
    await expect(this.tagEditor.albumNameInput).not.toHaveAttribute('aria-describedby');
    await expect(this.tagEditor.applyButton).toBeEnabled();
  }

  async setTrackName(trackName) {
    const expectedTrackName = String(trackName || '').trim();
    if (!expectedTrackName) {
      throw new Error('Track name cannot be empty.');
    }
    await this.tagEditor.trackNameInput.fill(expectedTrackName);
    await expect(this.tagEditor.trackNameInput).toHaveValue(expectedTrackName);
  }

  // The Genre field shows the tag's own spelling, and no style changes its capitals.
  async expectGenreShownAs(genre) {
    await expect(this.tagEditor.genreInput).toHaveValue(genre);
    await expect(this.tagEditor.genreInput).toHaveCSS('text-transform', 'none');
  }

  async setGenre(genre) {
    const expectedGenre = String(genre || '').trim();
    if (!expectedGenre) {
      throw new Error('Genre cannot be empty.');
    }
    await this.tagEditor.genreInput.fill(expectedGenre);
    await expect(this.tagEditor.genreInput).toHaveValue(expectedGenre);
  }

  async setYear(year) {
    const expectedYear = String(year || '').trim();
    if (!expectedYear) {
      throw new Error('Year cannot be empty.');
    }
    await this.tagEditor.yearInput.fill(expectedYear);
    await expect(this.tagEditor.yearInput).toHaveValue(expectedYear);
  }

  async setAlbumRating(rating) {
    await this.tagEditor.albumRatingInput.fill(String(rating));
    await expect(this.tagEditor.albumRatingInput).toHaveValue(String(rating));
  }

  async setAlbumType(albumType) {
    await this.tagEditor.albumTypeInput.fill(albumType);
    await expect(this.tagEditor.albumTypeInput).toHaveValue(albumType);
  }

  // Erases the selected tracks' year.
  async clearYear() {
    await this.tagEditor.yearInput.fill('');
    await expect(this.tagEditor.yearInput).toHaveValue('');
  }

  // UI-LOAD-FOLDER-LINK (owner, 11-14): plain text at the path's size, smaller than the title, brighter than the
  // path, underlined at rest; hovering only glows, never moving or resizing it.
  async expectFolderLinkPresentation() {
    const rest = await this.tagEditor.readFolderLinkPresentation();
    expect(rest.fontSize).toBe(rest.pathFontSize);
    expect(rest.fontSize).toBeLessThan(rest.titleFontSize);
    expect(rest.luminance).toBeGreaterThan(rest.pathLuminance);
    expect(rest.underline).toBe('underline');
    expect(rest.background).toBe('rgba(0, 0, 0, 0)');
    await this.tagEditor.folderLoadButton.hover();
    const hovered = await this.tagEditor.readFolderLinkPresentation();
    expect(hovered.fontSize).toBe(rest.fontSize);
    expect(hovered.underline).toBe('underline');
    for (const side of ['x', 'y', 'width', 'height']) {
      expect(Math.abs(hovered.box[side] - rest.box[side]), `Hovering moved the link's ${side}.`).toBeLessThanOrEqual(0.5);
    }
  }

  async setTrackNumber(trackNumber) {
    const expectedTrackNumber = String(trackNumber ?? '').trim();
    await this.tagEditor.trackNumberInput.fill(expectedTrackNumber);
    await expect(this.tagEditor.trackNumberInput).toHaveValue(expectedTrackNumber);
  }

  async setDiscNumber(discNumber) {
    const expectedDiscNumber = String(discNumber ?? '').trim();
    await this.tagEditor.discNumberInput.fill(expectedDiscNumber);
    await expect(this.tagEditor.discNumberInput).toHaveValue(expectedDiscNumber);
  }

  async expectAutoNumberSelectedState({ selectedCount, startAt, visible }) {
    await expect(this.tagEditor.activeTrackButtons).toHaveCount(Number(selectedCount));
    await expect(this.tagEditor.autoNumberControls).toHaveCount(1);
    if (visible) {
      await expect(this.tagEditor.autoNumberControls).toBeVisible();
      await expect(this.tagEditor.startAtInput).toBeVisible();
      await expect(this.tagEditor.startAtInput).toHaveValue(String(startAt));
      await expect(this.tagEditor.autoNumberButton).toBeEnabled();
    } else {
      await expect(this.tagEditor.autoNumberControls).toBeHidden();
    }
  }

  async expectApprovedAutoNumberStructure() {
    const fieldLabels = await this.tagEditor.readFormLabelTexts();
    expect(fieldLabels).toEqual([
      'Artist',
      'Album Artist',
      'Album Name',
      'Track Name',
      'Genre',
      'Year',
      'Track Number',
      'Disc Number',
      'Total Discs',
      'Disc Title',
      'Edition',
      'Album Type',
      'Album Rating',
      'Exception',
    ]);
    await expect(this.tagEditor.footer).toContainText(
      /^\s*Start at\s*Auto-number\s*Cancel\s*Apply\s*$/u,
      { useInnerText: true },
    );
    await expect(this.tagEditor.autoNumberControls).toContainText(
      /^\s*Start at\s*Auto-number\s*$/u,
    );
    await expect(this.tagEditor.autoNumberHelp).toHaveCount(0);
    await expect(this.tagEditor.autoNumberStatus).toHaveCount(0);
    await expect(this.tagEditor.cancelButton).toBeVisible();
    await expect(this.tagEditor.applyButton).toBeVisible();
  }

  async setAutoNumberStart(startAt) {
    await this.tagEditor.startAtInput.fill(String(startAt));
    await expect(this.tagEditor.startAtInput).toHaveValue(String(startAt));
  }

  async expectAutoNumberResponsiveLayout() {
    await expect(this.tagEditor.dialog).toBeVisible();
    await expect(this.tagEditor.autoNumberControls).toBeVisible();
    const metrics = await this.tagEditor.readAutoNumberResponsiveMetrics();
    expect(metrics.pageOverflows).toBe(false);
    for (const item of [metrics.controls, metrics.cancel, metrics.apply]) {
      expect(item.left).toBeGreaterThanOrEqual(metrics.footer.left - 1);
      expect(item.right).toBeLessThanOrEqual(metrics.footer.right + 1);
      expect(item.top).toBeGreaterThanOrEqual(metrics.footer.top - 1);
      expect(item.bottom).toBeLessThanOrEqual(metrics.footer.bottom + 1);
    }
    expect(metrics.footer.left).toBeGreaterThanOrEqual(metrics.dialog.left - 1);
    expect(metrics.footer.right).toBeLessThanOrEqual(metrics.dialog.right + 1);
  }

  async autoNumber() {
    await expect(this.tagEditor.autoNumberButton).toBeEnabled();
    await this.tagEditor.autoNumberButton.click();
  }

  async expectAutoNumberStartRejected(startAt) {
    await this.setAutoNumberStart(startAt);
    await this.autoNumber();
    await this.expectAutoNumberToggleState(false);
    await this.expectPendingChanges([]);
  }

  async expectAutoNumberToggleState(active) {
    await expect(this.tagEditor.autoNumberButton).toHaveAttribute(
      'aria-pressed',
      active ? 'true' : 'false',
    );
    // parity-check: allow-read-only-measurement-evaluate -- compare the rendered neutral and selected button treatments
    return this.tagEditor.autoNumberButton.evaluate(
      (button) => window.getComputedStyle(button).backgroundColor,
    );
  }

  async expectPendingChanges(filenames) {
    const expectedFilenames = new Set(filenames);
    for (const filename of await this.tagEditor.trackTitles.allTextContents()) {
      const normalizedFilename = String(filename || '').trim();
      await expect(this.tagEditor.pendingMarkerForTrack(normalizedFilename)).toHaveCount(
        expectedFilenames.has(normalizedFilename) ? 1 : 0,
      );
    }
    if (expectedFilenames.size > 0) {
      await expect(this.tagEditor.applyButton).toBeEnabled();
      await expect(this.tagEditor.applyButton).toHaveCSS('cursor', 'pointer');
      await expect(this.tagEditor.applyButton).toHaveCSS('opacity', '1');
    } else {
      await expect(this.tagEditor.applyButton).toBeDisabled();
      await expect(this.tagEditor.applyButton).toHaveCSS('cursor', 'not-allowed');
      // Ordinary Button consumers retain their approved disabled surface and ink.
      await expect(this.tagEditor.applyButton).toHaveCSS('opacity', '0.55');
      await expect(this.tagEditor.applyButton).toHaveCSS('background-color', 'rgb(55, 65, 81)');
      await expect(this.tagEditor.applyButton).toHaveCSS('color', 'rgb(148, 163, 184)');
      await expect(this.tagEditor.applyButton).toHaveCSS('border-top-color', 'rgb(75, 85, 99)');
    }
    await expect(this.tagEditor.applyButton).toHaveAttribute('data-ui-button-action', 'primary');
    await expect(this.tagEditor.applyButton).toHaveAttribute('data-editor-footer-action', 'primary');
  }

  async readTrackNumberAndDiscByFilename(filename) {
    await this.selectTrackByFilename(filename);
    return {
      discNumber: String(await this.tagEditor.discNumberInput.inputValue()).trim(),
      trackNumber: String(await this.tagEditor.trackNumberInput.inputValue()).trim(),
    };
  }

  // The Exception field is a read-only dropdown: open it and pick the option, as clearException does.
  // Owner rule (2026-11-29): on tracks with a non-empty Album tag the shared confirm asks first: albumRule
  // 'confirm' clears the Album tag and sets the exception, 'cancel' changes nothing; without one no confirm
  // may appear.
  async setException(exceptionType, { albumRule } = {}) {
    const label = String(exceptionType || '').trim();
    const albumBefore = await this.tagEditor.albumNameInput.inputValue();
    const exceptionBefore = await this.tagEditor.exceptionSelect.inputValue();
    await this.tagEditor.exceptionSelect.click();
    await expect(this.tagEditor.exceptionMenu).toBeVisible();
    const option = this.tagEditor.exceptionOptions.filter({
      hasText: new RegExp(`^\\s*${label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*$`, 'u'),
    });
    await expect(option).toHaveCount(1);
    await option.click();
    if (!albumRule) {
      await expect(this.tagEditor.albumExceptionConfirm).toBeHidden();
      await expect(this.tagEditor.exceptionSelect).toHaveValue(label);
      return;
    }
    await this.answerAlbumExceptionConfirm('Clear the Album tag?', albumRule);
    if (albumRule === 'confirm') {
      await expect(this.tagEditor.exceptionSelect).toHaveValue(label);
      await expect(this.tagEditor.albumNameInput).toHaveValue('');
    } else {
      await expect(this.tagEditor.exceptionSelect).toHaveValue(exceptionBefore);
      await expect(this.tagEditor.albumNameInput).toHaveValue(albumBefore);
    }
  }

  async clearException() {
    await this.tagEditor.exceptionSelect.click();
    await expect(this.tagEditor.exceptionNoneOption).toBeVisible();
    await this.tagEditor.exceptionNoneOption.click();
    await expect(this.tagEditor.exceptionSelect).toHaveValue('');
  }

  async setCustomCollectionName(collectionName) {
    await expect(this.tagEditor.customCollectionNameInput).toBeVisible();
    await this.tagEditor.customCollectionNameInput.fill(collectionName);
    await this.tagEditor.customCollectionNameInput.blur();
    await expect(this.tagEditor.customCollectionNameInput).toHaveValue(collectionName);
  }

  async expectApplyDisabledForMissingCollectionName() {
    await expect(this.tagEditor.customCollectionNameInput).toBeVisible();
    await expect(this.tagEditor.customCollectionNameInput).toHaveValue('');
    await expect(this.tagEditor.applyButton).toBeDisabled();
  }

  async expectNonAlbumRarityConfirmationThenCancel() {
    let editRequestCount = 0;
    const observeEditRequest = (request) => {
      if (
        request.method() === 'POST'
        && new URL(request.url()).pathname === '/utilities/edit-tags'
      ) editRequestCount += 1;
    };
    this.tagEditor.page.on('request', observeEditRequest);
    try {
      await this.tagEditor.applyButton.click();
      await expect(this.tagEditor.confirmDialog).toBeVisible();
      await expect(this.tagEditor.nonAlbumRarityWarningText).toHaveText(
        'Applying non-album rarity exception to this track will remove it from the album. You sure?',
      );
      await expect(this.tagEditor.nonAlbumRarityWarningIconSvg).toBeVisible();
      await expect(this.tagEditor.nonAlbumRarityWarning).toHaveAttribute('data-on-page-alert', 'warning');
      expect(editRequestCount).toBe(0);
      await this.tagEditor.confirmCancelButton.click();
      await expect(this.tagEditor.confirmOverlay).toBeHidden();
      await expect(this.tagEditor.overlay).toBeVisible();
    } finally {
      this.tagEditor.page.off('request', observeEditRequest);
    }
  }

  async close(options = {}) {
    const timeout = options.timeout || 30000;
    await this.tagEditor.cancelButton.click();
    await expect(this.tagEditor.overlay).toBeHidden({ timeout });
  }

  async closeIfOpen(options = {}) {
    if (await this.tagEditor.overlay.isVisible()) {
      await this.close(options);
    }
  }

  async dismissTopmostOverlayWithEscape() {
    await this.tagEditor.page.keyboard.press('Escape');
  }

  async gestureOnBackdrop() {
    await expect(this.tagEditor.overlay).toBeVisible();
    const point = await this.tagEditor.readBackdropGesturePoint();
    await this.tagEditor.page.mouse.move(point.x, point.y);
    await this.tagEditor.page.mouse.down();
    await this.tagEditor.page.mouse.up();
  }

  async waitForClosed(options = {}) {
    await expect(this.tagEditor.overlay).toBeHidden({
      timeout: options.timeout || 30000,
    });
  }

  async applyAndWaitForFailure(options = {}) {
    const timeout = options.timeout || 60000;
    const editResponsePromise = this.tagEditor.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/edit-tags'
    ), { timeout });
    await this.tagEditor.applyButton.click();
    await expect(this.tagEditor.confirmDialog).toBeVisible({ timeout });
    if (options.expectNonAlbumRarityWarning === true) {
      await expect(this.tagEditor.nonAlbumRarityWarningText).toHaveText(
        'Applying non-album rarity exception to this track will remove it from the album. You sure?',
        { timeout },
      );
      await expect(this.tagEditor.nonAlbumRarityWarningIconSvg).toBeVisible();
      await expect(this.tagEditor.nonAlbumRarityWarning).toHaveAttribute('data-on-page-alert', 'warning');
    }
    await this.tagEditor.confirmButton.click();
    const response = await editResponsePromise;
    const payload = await response.json();
    expect(response.ok()).toBe(false);
    expect(payload?.ok).not.toBe(true);
    await expect(this.tagEditor.overlay).toBeHidden({ timeout });
    await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout });
    await expect(this.tagEditor.repairAlert).toBeVisible({ timeout });
    await expect(this.tagEditor.repairAlert).toHaveClass(/has-log-history-link/u, { timeout });
    await expect(this.tagEditor.repairAlertLogHistory).toBeVisible({ timeout });
    const alertText = String(await this.tagEditor.repairAlertMessage.textContent() || '').trim();
    if (options.expectedErrorPattern) {
      expect(alertText).toMatch(options.expectedErrorPattern);
    }
    return { alertText, payload, status: response.status() };
  }

  // Applies the edit and waits for the alert it ends with: its severity (the on-page alert's
  // data-on-page-alert) and its exact text. beforeConfirm runs with the confirm dialog open.
  async applyAndWaitForEditAlert({ severity, message, beforeConfirm, timeout = 60000 }) {
    const editResponsePromise = this.tagEditor.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/edit-tags'
    ), { timeout });
    await this.tagEditor.applyButton.click();
    await expect(this.tagEditor.confirmDialog).toBeVisible({ timeout });
    if (typeof beforeConfirm === 'function') await beforeConfirm();
    await this.tagEditor.confirmButton.click();
    const response = await editResponsePromise;
    const payload = await response.json();
    await expect(this.tagEditor.repairAlertMessage).toHaveText(message, { timeout });
    await expect(this.tagEditor.repairAlertSeverity).toHaveAttribute('data-on-page-alert', severity, { timeout });
    return { payload, status: response.status() };
  }

  // Confirms a save the server never answers (beforeConfirm takes the device off the network): the editor closes and
  // the save is kept on the device, which the toast says.
  async applyWithoutServerAnswer({ beforeConfirm, timeout = 60000 }) {
    await this.tagEditor.applyButton.click();
    await expect(this.tagEditor.confirmDialog).toBeVisible({ timeout });
    await beforeConfirm();
    await this.tagEditor.confirmButton.click();
    await expect(this.tagEditor.keptSaveNotice).toBeVisible({ timeout });
    await expect(this.tagEditor.overlay).toBeHidden({ timeout });
  }

  async readFailureAlertPresentation() {
    const selectors = {
      link: this.tagEditor.repairAlertLogHistorySelector,
      message: this.tagEditor.repairAlertMessageSelector,
    };
    // parity-check: allow-read-only-measurement-evaluate -- inspect computed alert presentation only
    return this.tagEditor.repairAlert.evaluate((alert, ownedSelectors) => {
      const message = alert.querySelector(ownedSelectors.message);
      const link = alert.querySelector(ownedSelectors.link);
      const alertRect = alert.getBoundingClientRect();
      const viewportWidth = document.documentElement.clientWidth;
      const style = getComputedStyle(message);
      return {
        alertCenterOffsetPx: Math.abs((alertRect.left + (alertRect.width / 2)) - (viewportWidth / 2)),
        alertTopPx: alertRect.top,
        alertText: String(alert.textContent || '').trim(),
        linkText: String(link?.textContent || '').trim(),
        overflow: style.overflow,
        textOverflow: style.textOverflow,
        whiteSpace: style.whiteSpace,
      };
    }, selectors);
  }

  async openLogHistoryFromFailure(options = {}) {
    await expect(this.tagEditor.repairAlertLogHistory).toBeVisible({
      timeout: options.timeout || 30000,
    });
    await this.tagEditor.repairAlertLogHistory.click();
  }

  async applyAndWaitForAsyncFailure(options = {}) {
    const timeout = options.timeout || 60000;
    const saveTaskStatuses = new Map();
    const observeSaveTask = async (response) => {
      const responseUrl = new URL(response.url());
      const match = responseUrl.pathname.match(/^\/utilities\/save-task\/([^/]+)$/);
      if (!match || response.request().method() !== 'GET') return;
      try {
        saveTaskStatuses.set(decodeURIComponent(match[1]), await response.json());
      } catch (error) {
        saveTaskStatuses.set(decodeURIComponent(match[1]), {
          status: 'invalid-response',
          error: error?.message || String(error),
        });
      }
    };
    this.tagEditor.page.on('response', observeSaveTask);
    try {
      const editResponsePromise = this.tagEditor.page.waitForResponse((response) => (
        response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/edit-tags'
      ), { timeout });
      await this.tagEditor.applyButton.click();
      await expect(this.tagEditor.confirmDialog).toBeVisible({ timeout });
      await this.tagEditor.confirmButton.click();
      const response = await editResponsePromise;
      const payload = await response.json();
      if (!response.ok() || payload?.ok !== true) {
        return this.readTerminalEditFailure({ payload, response, timeout });
      }
      const saveTaskId = String(payload.save_task_id || '').trim();
      if (!saveTaskId) {
        throw new Error('Accepted tag edit did not return a save_task_id.');
      }
      let failedTask = null;
      await expect.poll(() => {
        const task = saveTaskStatuses.get(saveTaskId) || null;
        if (task?.status === 'invalid-response') {
          throw new Error(
            `Save task ${saveTaskId} returned invalid JSON: ${task.error || 'unknown error'}`,
          );
        }
        if (task?.status === 'completed') {
          throw new Error(`Expected save task ${saveTaskId} to fail, but it completed.`);
        }
        if (task?.status === 'failed') failedTask = task;
        return task?.status || '';
      }, {
        message: `Expected save task ${saveTaskId} to fail through the production poller.`,
        timeout,
        intervals: [250, 500, 750, 1000],
      }).toBe('failed');
      await expect(this.tagEditor.overlay).toBeVisible({ timeout });
      await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout });
      await expect(this.tagEditor.repairAlert).toBeVisible({ timeout });
      const failedTaskError = String(failedTask?.error || '').trim();
      if (!failedTaskError) {
        throw new Error(`Failed save task ${saveTaskId} did not include an error.`);
      }
      await expect(this.tagEditor.repairAlertMessage).toContainText(
        failedTaskError,
        { timeout },
      );
      return {
        alertText: String(
          await this.tagEditor.repairAlertMessage.textContent() || '',
        ).trim(),
        editPayload: payload,
        task: failedTask,
      };
    } finally {
      this.tagEditor.page.off('response', observeSaveTask);
    }
  }

  async readTerminalEditFailure({ payload, response, timeout }) {
    const saveTaskId = String(payload?.save_task_id || '').trim();
    const failureError = String(payload?.error || '').trim();
    if (
      payload?.save_task_status !== 'failed'
      || !saveTaskId
      || !failureError
    ) {
      throw new Error(
        `Tag edit was not terminally failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    // Owner decision (2026-11-15): a failed save keeps the editor closed, even when fully rolled back.
    await expect(this.tagEditor.overlay).toBeHidden({ timeout });
    await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout });
    await expect(this.tagEditor.repairAlert).toBeVisible({ timeout });
    await expect(this.tagEditor.repairAlertMessage).toContainText(
      failureError,
      { timeout },
    );
    return {
      alertText: String(
        await this.tagEditor.repairAlertMessage.textContent() || '',
      ).trim(),
      editPayload: payload,
      task: {
        error: failureError,
        id: saveTaskId,
        status: 'failed',
      },
    };
  }

  // Apply for an album a CUE sheet plays: saved without the confirm of a file album, the editor staying open.
  async applyCueTagsAndWaitForSave({ timeout = 60000 } = {}) {
    const saved = this.tagEditor.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/cue-corrections'
    ), { timeout });
    await this.tagEditor.applyButton.click();
    const response = await saved;
    expect(await response.json(), 'the CUE album is saved').toMatchObject({ ok: true });
    await expect(this.tagEditor.cueAlert).not.toContainText('CUE change not applied');
    await expect(this.tagEditor.applyButton).toBeDisabled({ timeout });
  }

  async applyAndWaitForSavedFiles(options = {}) {
    const timeout = options.timeout || 60000;
    if (options.savedNotificationDelivery && !['current-view', 'where-shown'].includes(options.savedNotificationDelivery)) {
      throw new Error('Unknown saved notification delivery flow');
    }
    if (options.savedNotificationDelivery && options.terminalAlertDismissalTimeout) {
      throw new Error('Explicit delivery cannot replace automatic notification dismissal coverage');
    }
    const saveTaskStatuses = new Map();
    let savedNotificationPresentations = null;
    let operationError;
    let editRequestCount = 0;
    const observeEditRequest = (request) => {
      if (
        request.method() === 'POST'
        && new URL(request.url()).pathname === '/utilities/edit-tags'
      ) {
        editRequestCount += 1;
      }
    };
    const observeSaveTask = async (response) => {
      const responseUrl = new URL(response.url());
      const match = responseUrl.pathname.match(/^\/utilities\/save-task\/([^/]+)$/);
      if (!match || response.request().method() !== 'GET') return;
      try {
        saveTaskStatuses.set(decodeURIComponent(match[1]), await response.json());
      } catch (error) {
        saveTaskStatuses.set(decodeURIComponent(match[1]), {
          status: 'invalid-response',
          error: error?.message || String(error),
        });
      }
    };
    this.tagEditor.page.on('request', observeEditRequest);
    this.tagEditor.page.on('response', observeSaveTask);
    try {
      const editResponsePromise = this.tagEditor.page.waitForResponse((response) => (
        response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/edit-tags'
      ), { timeout });
      // A MusicBrainz question (rows 7–8, row 11) is answered by its own button in place of the plain confirm;
      // ``alreadyApplied`` answers a question already on screen.
      if (options.alreadyApplied !== true) await this.tagEditor.applyButton.click();
      await expect(options.confirmButton || this.tagEditor.confirmDialog).toBeVisible({ timeout });
      if (options.expectNonAlbumRarityWarning === true) {
        await expect(this.tagEditor.nonAlbumRarityWarningText).toHaveText(
          'Applying non-album rarity exception to this track will remove it from the album. You sure?',
          { timeout },
        );
        await expect(this.tagEditor.nonAlbumRarityWarningIconSvg).toBeVisible();
        await expect(this.tagEditor.nonAlbumRarityWarning).toHaveAttribute('data-on-page-alert', 'warning');
        if (editRequestCount !== 0) {
          throw new Error(
            `Expected the non-album rarity confirmation to send no edit request before acceptance; observed ${editRequestCount}.`,
          );
        }
      }
      if (options.savedNotificationDelivery === 'where-shown') {
        savedNotificationPresentations = await this.tagEditor.recordRepairAlertPresentations();
      }
      await (options.confirmButton || this.tagEditor.confirmButton).click();
      const response = await editResponsePromise;
      const payload = await response.json();
      if (!response.ok() || payload?.ok !== true) {
        throw new Error(
          `Tag edit failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
        );
      }
      const saveTaskId = String(payload.save_task_id || '').trim();
      if (options.savedNotificationDelivery) expect(saveTaskId).not.toBe('');
      if (options.terminalAlertDismissalTimeout) {
        expect(saveTaskId).not.toBe('');
        expect(payload.save_task_status).toBe('completed');
      }
      if (saveTaskId) {
        const responseTaskCompleted = String(payload.save_task_status || '') === 'completed';
        if (!responseTaskCompleted) {
          await expect.poll(() => {
            const task = saveTaskStatuses.get(saveTaskId) || null;
            if (task?.status === 'failed') {
              throw new Error(task.error || `Save task ${saveTaskId} failed.`);
            }
            if (task?.status === 'invalid-response') {
              throw new Error(
                `Save task ${saveTaskId} returned invalid JSON: ${task.error || 'unknown error'}`,
              );
            }
            return task?.status || '';
          }, {
            message: `Expected save task ${saveTaskId} to finish through the production poller.`,
            timeout,
            intervals: [250, 500, 750, 1000],
          }).toBe('completed');
        }
        if (typeof options.onSaveTaskCompleted === 'function') {
          await options.onSaveTaskCompleted({
            editPayload: payload,
            saveTaskId,
            task: responseTaskCompleted ? payload : saveTaskStatuses.get(saveTaskId),
          });
        }
      const expectedCompletionMessage = responseTaskCompleted
        ? TAG_EDIT_SAVED_MESSAGE
        : 'Library view updated from saved files.';
      await expect(this.tagEditor.repairAlertMessage).toHaveText(expectedCompletionMessage, { timeout });
      const deliveredCompletionMessage = responseTaskCompleted
        ? String(await this.tagEditor.repairAlertMessage.textContent() || '').trim()
        : expectedCompletionMessage;
      if (options.savedNotificationDelivery === 'where-shown') {
        await confirmTimedSavedNotification(this.tagEditor, savedNotificationPresentations,
          deliveredCompletionMessage, { timeout });
        await expect(this.tagEditor.overlay).toBeHidden({ timeout });
        await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout });
        await this.tagEditor.waitForPostSaveViewRequestFinished({ timeout });
        await options.afterSavedNotification?.();
      } else if (options.savedNotificationDelivery === 'current-view') {
        await acknowledgeSavedNotification(this.tagEditor,
          deliveredCompletionMessage, { timeout });
        } else {
          await expect(this.tagEditor.repairAlert).toBeVisible({ timeout });
        }
        if (options.terminalAlertDismissalTimeout) {
          await expect(this.tagEditor.repairAlert).toBeHidden({
            timeout: Number(options.terminalAlertDismissalTimeout),
          });
        }
      }
      await expect(this.tagEditor.overlay).toBeHidden({ timeout });
      await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout });
      return payload;
    } catch (error) {
      operationError = error;
      throw error;
    } finally {
      this.tagEditor.page.off('request', observeEditRequest);
      this.tagEditor.page.off('response', observeSaveTask);
      if (savedNotificationPresentations) {
        try {
          await this.tagEditor.stopRecordingRepairAlertPresentations(savedNotificationPresentations);
        } catch (cleanupError) {
          if (operationError) {
            throw new AggregateError(
              [operationError, cleanupError],
              'Tag edit and saved notification recorder cleanup failed',
            );
          }
          throw cleanupError;
        }
      }
    }
  }

  async applyAndReturnAcceptedEdit(options = {}) {
    const timeout = options.timeout || 60000;
    const editResponsePromise = this.tagEditor.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/edit-tags'
    ), { timeout });
    await this.tagEditor.applyButton.click();
    await expect(this.tagEditor.confirmDialog).toBeVisible({ timeout });
    const confirmationClickedAt = performance.now();
    const confirmClickPromise = this.tagEditor.confirmButton.click();
    const beforeResponsePromise = typeof options.onBeforeResponse === 'function'
      ? options.onBeforeResponse({ confirmationClickedAt })
      : Promise.resolve();
    await confirmClickPromise;
    await beforeResponsePromise;
    const response = await editResponsePromise;
    const payload = await response.json();
    if (!response.ok() || payload?.ok !== true) {
      throw new Error(
        `Tag edit failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
      );
    }
    const saveTaskId = String(payload.save_task_id || '').trim();
    expect(saveTaskId).not.toBe('');
    expect(payload.save_task_status).toBe('completed');
    await expect(this.tagEditor.overlay).toBeHidden({ timeout });
    await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout });
    const acceptedAt = performance.now();
    const terminalSavedAlert = this.tagEditor.repairAlertMessage;
    return {
      acceptedAt,
      clickToAcceptedMs: acceptedAt - confirmationClickedAt,
      payload,
      saveTaskId,
      waitForCompletion: async (waitOptions = {}) => {
        const completionTimeout = waitOptions.timeout || timeout;
          await expect(terminalSavedAlert).toHaveText(
            TAG_EDIT_SAVED_MESSAGE,
            { timeout: completionTimeout },
          );
        await expect(this.tagEditor.overlay).toBeHidden({ timeout: completionTimeout });
        await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout: completionTimeout });
        return payload;
      },
    };
  }

  // A completed save's timed notification closes on its own; once it is gone the save has settled on screen.
  async waitForSavedNotificationClosed(options = {}) {
    await expect(this.tagEditor.repairAlert).toBeHidden({ timeout: options.timeout || 10000 });
  }

  // Owner (2026-11-23): the files are written, so the save has succeeded; the library is still catching up.
  async applyAndReturnFinishingEdit(options = {}) {
    const timeout = options.timeout || 90000;
    const editResponsePromise = this.tagEditor.page.waitForResponse((response) => (
      response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/utilities/edit-tags'
    ), { timeout });
    await this.tagEditor.applyButton.click();
    await expect(this.tagEditor.confirmDialog).toBeVisible({ timeout });
    const confirmClick = this.tagEditor.confirmButton.click();
    const beforeResponse = typeof options.onBeforeResponse === 'function'
      ? (async () => { await confirmClick; await options.onBeforeResponse(); })()
      : confirmClick;
    await confirmClick;
    await beforeResponse;
    const response = await editResponsePromise;
    const payload = await response.json();
    expect(response.status(), JSON.stringify(payload)).toBe(202);
    expect(payload.ok).toBe(true);
    expect(payload.save_task_status).toBe('finishing');
    await expect(this.tagEditor.overlay).toBeHidden({ timeout });
    await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout });
    return { payload, saveTaskId: String(payload.save_task_id || '').trim() };
  }

  async applyAndWaitForTerminalSavedResponse(options = {}) {
    const timeout = options.timeout || 35000;
    let saveTaskPollCount = 0;
    let postSettled = false;
    const observesNotificationLifecycle = (
      typeof this.tagEditor.startRepairAlertLifecycleObservation === 'function'
    );
    let notificationObservation = observesNotificationLifecycle
      ? await this.tagEditor.startRepairAlertLifecycleObservation()
      : { async finish() { return []; } };
    const observeSaveTaskPoll = (request) => {
      if (
        request.method() === 'GET'
        && /^\/utilities\/save-task(?:\/|$)/.test(new URL(request.url()).pathname)
      ) {
        saveTaskPollCount += 1;
      }
    };
    const viewDataResponses = [];
    const observeViewDataResponse = (response) => {
      if (new URL(response.url()).pathname !== '/view-data') return;
      viewDataResponses.push(response.json().then((data) => ({
        url: response.url(),
        inventoryMutationRevision: data?.inventory_mutation_revision ?? null,
        projectionStale: data?.gallery_page?.projection_stale === true,
      }), () => ({ url: response.url(), unreadable: true })));
    };
    const requestTimelineObservation = await this.tagEditor.startRequestTimelineObservation();
    this.tagEditor.page.on('request', observeSaveTaskPoll);
    this.tagEditor.page.on('response', observeViewDataResponse);
    try {
      const editResponsePromise = this.tagEditor.page.waitForResponse((response) => (
        response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/edit-tags'
      ), { timeout }).finally(() => { postSettled = true; });
      await this.tagEditor.applyButton.click();
      await expect(this.tagEditor.confirmDialog).toBeVisible({ timeout });
      await this.tagEditor.confirmButton.click();
      // A save can answer while the confirm click's own handler still draws the optimistic Gallery, so the
      // running notice may already be replaced when the click returns (FTC-TAGS-026P, heavy run 48737705019).
      // The lifecycle samples below prove it was shown; only a save held in flight is read on screen here.
      if (typeof options.whilePostInFlight === 'function') {
        await expect(this.tagEditor.repairAlertMessage).toHaveText(
          TAG_EDIT_RUNNING_MESSAGE,
          { timeout },
        );
        await expect(this.tagEditor.repairAlert).toBeVisible({ timeout });
        expect(postSettled).toBe(false);
        await options.whilePostInFlight({ isPostSettled: () => postSettled });
      }
      const response = await editResponsePromise;
      const payload = await response.json();
      if (!response.ok() || payload?.ok !== true) {
        throw new Error(
          `Tag edit failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
        );
      }
      const saveTaskId = String(payload.save_task_id || '').trim();
      expect(saveTaskId).not.toBe('');
      expect(payload.save_task_status).toBe('completed');

      await expect(this.tagEditor.overlay).toBeHidden({ timeout });
      await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout });
      await expect(this.tagEditor.repairAlertMessage).toHaveText(TAG_EDIT_SAVED_MESSAGE, { timeout });
      // The saved toast is timed and can close before a visibility read: the lifecycle
      // samples below must show it on screen instead.
      await expect.poll(() => this.tagEditor.readRepairAlertPresentationSettled(), { timeout }).toBe(true);
      const requestTimeline = await requestTimelineObservation.finish();
      const notificationSamples = await notificationObservation.finish();
      notificationObservation = null;
      const postSaveTimeline = buildPostSaveTimeline(
        requestTimeline,
        notificationSamples,
        await Promise.all(viewDataResponses),
      );
      const visibleSamples = notificationSamples.filter((sample) => sample.visible);
      expect(visibleSamples.some((sample) => (
      TAG_EDIT_RUNNING_MESSAGE.test(sample.text)
      ))).toBe(true);
      expect(visibleSamples.filter((sample) => sample.error)).toEqual([]);
      expect(visibleSamples.some((sample) => (
        sample.text === 'Tag changes queued. Finalizing library view...'
        || sample.text === 'Library view updated from saved files.'
      ))).toBe(false);
      expect(visibleSamples.some((sample) => sample.shown && TAG_EDIT_SAVED_MESSAGE.test(sample.text))).toBe(true);
      expect(saveTaskPollCount).toBe(0);
      return { notificationSamples, payload, postSaveTimeline, saveTaskId };
    } finally {
      this.tagEditor.page.off('request', observeSaveTaskPoll);
      this.tagEditor.page.off('response', observeViewDataResponse);
      await requestTimelineObservation.finish();
      if (notificationObservation) await notificationObservation.finish();
    }
  }

  async applyAndObserveOptimisticState(options = {}) {
    const timeout = options.timeout || 60000;
    const expectedField = String(options.expectedField || '').trim();
    const expectedValue = String(options.expectedValue || '').trim();
    const expectedFilenames = (
      Array.isArray(options.expectedFilenames)
        ? options.expectedFilenames
        : [options.expectedFilename]
    ).map((filename) => String(filename || '').trim()).filter(Boolean);
    if (!expectedField || !expectedValue || !expectedFilenames.length) {
      throw new Error(
        'Optimistic tag-edit observation requires expectedField, expectedValue, and expected filename(s).',
      );
    }
    if (typeof options.readOptimisticState !== 'function') {
      throw new Error('Optimistic tag-edit observation requires readOptimisticState.');
    }

    let saveTaskPollCount = 0;
    const observesNotificationLifecycle = (
      typeof this.tagEditor.startRepairAlertLifecycleObservation === 'function'
    );
    let notificationObservation = observesNotificationLifecycle
      ? await this.tagEditor.startRepairAlertLifecycleObservation()
      : { async finish() { return []; } };
    const observeSaveTaskPoll = (request) => {
      if (
        request.method() === 'GET'
        && /^\/utilities\/save-task(?:\/|$)/.test(new URL(request.url()).pathname)
      ) {
        saveTaskPollCount += 1;
      }
    };
    this.tagEditor.page.on('request', observeSaveTaskPoll);
    try {
      const editRequestPromise = this.tagEditor.page.waitForRequest((request) => (
        request.method() === 'POST'
        && new URL(request.url()).pathname === '/utilities/edit-tags'
      ), { timeout });
      const editResponsePromise = this.tagEditor.page.waitForResponse((response) => (
        response.request().method() === 'POST'
        && new URL(response.url()).pathname === '/utilities/edit-tags'
      ), { timeout });
      await this.tagEditor.applyButton.click();
      await expect(this.tagEditor.confirmDialog).toBeVisible({ timeout });
      const confirmationClickedAt = performance.now();
      await this.tagEditor.confirmButton.click();
      const terminalResponseOutcomePromise = editResponsePromise
        .then(async (response) => {
          const payload = await response.json();
          if (!response.ok() || payload?.ok !== true) {
            throw new Error(
              `Tag edit failed with HTTP ${response.status()}: ${JSON.stringify(payload)}`,
            );
          }
          const saveTaskId = String(payload.save_task_id || '').trim();
          expect(saveTaskId).not.toBe('');
          expect(payload.save_task_status).toBe('completed');
          const retainedOptimisticState = await options.readOptimisticState(
            'after-terminal-response',
          );
          return { payload, retainedOptimisticState, saveTaskId };
        })
        .then(
          (value) => ({ error: null, value }),
          (error) => ({ error, value: null }),
        );
      const optimisticState = await options.readOptimisticState(
        'before-edit-response',
      );
      // Runs once, right after the optimistic state is read and before the edit's response is awaited.
      if (typeof options.whileEditInFlight === 'function') await options.whileEditInFlight();
      const optimisticObservedAt = performance.now();
      const request = await editRequestPromise;
      const requestBody = request.postDataJSON();
      expect(Object.keys(requestBody || {}).sort()).toEqual([
        'album',
        'client_request_id',
        'confirmed',
        'updates',
      ]);
      expect(requestBody.confirmed).toBe(true);
      // Owner (2026-11-17): every save carries its own id so a save without an answer can be sent again safely.
      expect(requestBody.client_request_id).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
      // The client names each file by reference; each is compared as the fixture file it names.
      const updateEntries = Object.entries(await withTrackPaths(requestBody.updates || {}));
      expect(updateEntries).toHaveLength(expectedFilenames.length);
      const expectedFilenameSet = new Set(expectedFilenames);
      for (const [editedPath, sparseUpdates] of updateEntries) {
        const normalizedEditedPath = editedPath.replaceAll('\\', '/');
        const matchingFilename = expectedFilenames.find(
          (filename) => normalizedEditedPath.endsWith(`/${filename}`),
        );
        expect(matchingFilename).toBeDefined();
        expectedFilenameSet.delete(matchingFilename);
        expect(sparseUpdates).toEqual({ [expectedField]: expectedValue });
      }
      expect(expectedFilenameSet.size).toBe(0);

      const terminalResponseOutcome = await terminalResponseOutcomePromise;
      if (terminalResponseOutcome.error) {
        throw terminalResponseOutcome.error;
      }
      const { payload, retainedOptimisticState } = terminalResponseOutcome.value;
      await expect(this.tagEditor.repairAlertMessage).toHaveText(
        TAG_EDIT_SAVED_MESSAGE,
        { timeout },
      );
      await expect(this.tagEditor.overlay).toBeHidden({ timeout });
      await expect(this.tagEditor.confirmOverlay).toBeHidden({ timeout });
      const notificationSamples = await notificationObservation.finish();
      notificationObservation = null;
      const visibleSamples = notificationSamples.filter((sample) => sample.visible);
      const legacyLibraryRefreshAlert = [
        'Library view updated',
        'from saved files.',
      ].join(' ');
      if (observesNotificationLifecycle) {
    expect(visibleSamples.some((sample) => TAG_EDIT_RUNNING_MESSAGE.test(sample.text))).toBe(true);
        expect(visibleSamples.some((sample) => TAG_EDIT_SAVED_MESSAGE.test(sample.text))).toBe(true);
        expect(visibleSamples.filter((sample) => sample.error)).toEqual([]);
        expect(visibleSamples.some((sample) => (
          sample.text === 'Tag changes queued. Finalizing library view...'
          || sample.text === legacyLibraryRefreshAlert
        ))).toBe(false);
      }
      expect(saveTaskPollCount).toBe(0);
      const completedState = typeof options.readCompletedState === 'function'
        ? await options.readCompletedState('after-save-completion')
        : null;
      return {
        clickToOptimisticMs: optimisticObservedAt - confirmationClickedAt,
        completedState,
        optimisticState,
        retainedOptimisticState,
        notificationSamples,
        payload,
        requestBody,
      };
    } finally {
      this.tagEditor.page.off('request', observeSaveTaskPoll);
      if (notificationObservation) await notificationObservation.finish();
    }
  }
}
