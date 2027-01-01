import { expect } from '../helpers/clockExpect.js';

const text = (value) => String(value || '').replace(/\s+/g, ' ').trim();

// MusicBrainz Info from an album card's menu: what it shows, a pasted reference and a save.
export class MusicBrainzInfoActions {
  constructor(galleryActions, musicBrainzInfoDialog) {
    this.galleryActions = galleryActions;
    this.dialog = musicBrainzInfoDialog;
  }

  // Opens MusicBrainz Info through the card's menu item ``label`` and waits for its stored content.
  async open(albumName, label) {
    await this.galleryActions.chooseAlbumContextMenuItem(albumName, label);
    await expect(this.dialog.title).toHaveText('MusicBrainz Info');
    await expect(this.dialog.reference).toBeVisible();
  }

  // Opens it as ``open`` does and gives the key of the album it asked for.
  async openNamingAlbum(albumName, label) {
    const asked = this.dialog.page.waitForRequest((request) => request.method() === 'GET'
      && new URL(request.url()).pathname === '/api/musicbrainz/albums/identity');
    await this.open(albumName, label);
    return new URL((await asked).url()).searchParams.get('album_key');
  }

  // Another session saves ``reference`` for the album and unlinks it again while this window stays open.
  async changeElsewhere(albumKey, reference) {
    expect(await this.dialog.saveAndUnlinkElsewhere(albumKey, reference), 'both saves elsewhere are taken')
      .toEqual([200, 200]);
  }

  // Presses Save and waits for its refusal: the reason shows, the window stays open and nothing says "saved".
  async expectSaveRefused(reason) {
    await expect(this.dialog.save).toBeEnabled();
    await this.dialog.save.click();
    await expect(this.dialog.saveError).toHaveText(reason, { timeout: 30000 });
    await expect(this.dialog.dialog).toBeVisible();
    await expect(this.dialog.savedToast).toHaveCount(0);
  }

  // Empties the field, which the helper says unlinks the album, and saves.
  async unlinkByEmptyField(notice) {
    await this.dialog.reference.fill('');
    await expect(this.dialog.helper).toHaveText(notice);
    await this.saveAndWait();
  }

  async read() {
    return {
      headings: (await this.dialog.headings.allTextContents()).map(text), // the names, not their CSS letter case
      lines: await this.readLines(),
      alerts: (await this.dialog.alerts.allInnerTexts()).map(text),
      candidates: (await this.dialog.candidateRows.allInnerTexts()).map(text),
      reference: await this.dialog.reference.inputValue(),
      helper: text(await this.dialog.helper.innerText()),
      saveEnabled: await this.dialog.save.isEnabled(),
    };
  }

  // Each line's words and links, one space apart however the line lays them out.
  async readLines() {
    const lines = [];
    for (const line of await this.dialog.lines.all()) {
      lines.push(text((await this.dialog.lineParts(line).allInnerTexts()).join(' ')));
    }
    return lines;
  }

  // Pastes ``reference`` and waits until the answer names ``releaseTitle``: the verify is debounced,
  // so neither an idle helper nor an existing line proves it has answered.
  async paste(reference, releaseTitle) {
    await this.dialog.reference.fill(reference);
    await expect(this.dialog.result).toContainText(releaseTitle, { timeout: 30000 });
    await expect(this.dialog.helper).not.toHaveText('Verifying with MusicBrainz…');
  }

  // Picks a suggested release group in the open dialog and waits until it is verified as ``releaseTitle``.
  async chooseCandidate(name, releaseTitle) {
    await this.dialog.candidateChoice(name).check();
    await expect(this.dialog.result).toContainText(releaseTitle, { timeout: 30000 });
    await expect(this.dialog.helper).not.toHaveText('Verifying with MusicBrainz…');
  }

  // Types ``reference`` and waits until it is refused: the helper says ``reason`` as an error, and Save is off.
  async expectRefused(reference, reason) {
    await this.dialog.reference.fill(reference);
    await expect(this.dialog.helper).toHaveText(reason, { timeout: 30000 });
    await expect(this.dialog.helper).toHaveClass(/(?:^|\s)is-error(?:\s|$)/);
    await expect(this.dialog.save).toBeDisabled();
  }

  // The page the field's open action leads to; '' while the action is disabled.
  async openedPage() {
    const action = this.dialog.openPage;
    return (await action.isDisabled()) ? '' : action.getAttribute('data-open-musicbrainz-url');
  }

  // Opens the field's page as a click does, and gives the address its new tab asks for; whether that site answers is
  // not this app's.
  async openPageInNewTab() {
    const context = this.dialog.dialog.page().context();
    const [opened, asked] = await Promise.all([
      context.waitForEvent('page'),
      context.waitForEvent('request', (request) => request.isNavigationRequest()
        && new URL(request.url()).hostname === 'musicbrainz.org'),
      this.dialog.openPage.click(),
    ]);
    await opened.close();
    return asked.url();
  }

  async type(reference) {
    await this.dialog.reference.fill(reference);
  }

  async saveAndWait() {
    await expect(this.dialog.save).toBeEnabled();
    await this.dialog.save.click();
    await expect(this.dialog.savedToast).toBeVisible({ timeout: 30000 });
    await expect(this.dialog.dialog).toBeHidden();
  }

  async closeDialog() {
    await this.dialog.close.click();
    await expect(this.dialog.dialog).toBeHidden();
  }
}
