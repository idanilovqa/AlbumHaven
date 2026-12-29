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

  // The page the field's open action leads to; '' while the action is disabled.
  async openedPage() {
    const action = this.dialog.openPage;
    return (await action.isDisabled()) ? '' : action.getAttribute('data-open-musicbrainz-url');
  }

  // Opens the field's page as a click does, and gives the address of the tab it opened.
  async openPageInNewTab() {
    const page = this.dialog.dialog.page();
    await page.context().route(/^https:\/\/musicbrainz\.org\//, (route) => route.fulfill({ status: 200, body: 'ok' }));
    const [opened] = await Promise.all([page.context().waitForEvent('page'), this.dialog.openPage.click()]);
    await opened.waitForURL(/^https:\/\/musicbrainz\.org\//);
    const address = opened.url();
    await opened.close();
    return address;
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
