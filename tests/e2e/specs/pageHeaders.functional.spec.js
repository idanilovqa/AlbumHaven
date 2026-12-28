import { expect, test } from '../support/baseFixtures.js';
import { PageHeaders } from '../poms/pageHeaders.js';
import { MobileLayoutPage } from '../poms/mobileLayoutPage.js';

const SETTINGS_PAGES = [['Password', '/account'], ['Users & access', '/admin/members'], ['Server', '/admin/server']];
// Owner (2026-12-01, admin-members mockup v010): desktop Users & access keeps Back to library, where the Gallery
// title starts; the other account and admin pages have no Back on web.
const DESKTOP_BACK_PAGES = new Set(['/admin/members']);
// The hamburger and Back stand level with the title's lowercase letters, 2px under the middle of its line.
const ICON_DROP = 2;
const UTILITY_TABS = ['problematic-files', 'rules', 'loops', 'log-history', 'integrations', 'appearance'];

// Owner (UI-9, ADMIN-HEADERS, NEW-ADMIN-HEADERS-01): the Password, Users & access and Server headers are the
// Gallery header: the same height, title and subtitle sizes, title position and padding, no Back on web, and
// the header stays put while the page body scrolls.
test('FTC-PAGE-HEADERS-001 desktop account and admin page headers are the Gallery header at 1440 px', {
  tag: '@area:settings',
}, async ({ page, galleryActions, stepLogger }) => {
  const headers = new PageHeaders(page);
  await galleryActions.goto('/');
  await galleryActions.waitForGalleryReady();
  await expect(headers.galleryName).toBeVisible();
  const gallery = await headers.readHeader();
  await stepLogger.step('Gallery header subtitle and navigation-tree header', async () => {
    // Owner (UI-SUBTITLE): the gaps on both sides of each "·" in the subtitle are equal.
    const separators = await headers.readSubtitleSeparatorGaps();
    expect(separators.length, 'the Gallery subtitle has its "·" separators').toBeGreaterThan(0);
    for (const gap of separators) expect(Math.abs(gap.before - gap.after), JSON.stringify(separators)).toBeLessThanOrEqual(1);
    // Owner (CHAT-12, NEW-FOLD-ALIGN-01, TREE-HEADER-GAP-01): "Artists" sits on the Gallery title baseline and the
    // fold button is centred with it.
    const tree = await headers.readTreeHeaderAlignment();
    expect(Math.abs(tree.treeBaseline - tree.titleBaseline), JSON.stringify(tree)).toBeLessThanOrEqual(1);
    expect(Math.abs(tree.foldMiddle - tree.treeMiddle), JSON.stringify(tree)).toBeLessThanOrEqual(1);
  });
  for (const [title, path] of SETTINGS_PAGES) {
    await stepLogger.step(`${title} (${path})`, async () => {
      await page.goto(path);
      await expect(headers.settingsPageTitle).toHaveText(title);
      const hasBack = DESKTOP_BACK_PAGES.has(path);
      if (hasBack) await expect(headers.settingsPageBack, `${title}: Back to library on web`).toBeVisible();
      else await expect(headers.settingsPageBack, `${title}: no Back on web`).toBeHidden();
      // Owner (INT-025): the admin and account app bar keeps Settings and Sign Out, without Admin Panel.
      await headers.accountMenuTrigger.click();
      await expect(headers.accountMenu).toBeVisible();
      await expect(headers.accountMenuItems.filter({ visible: true })).toHaveText([/Settings/u, /Sign Out/u]);
      await headers.accountMenuTrigger.click();
      await expect(headers.accountMenu).toBeHidden();
      const header = await headers.readHeader();
      const label = `${title}: ${JSON.stringify({ gallery, header })}`;
      expect(Math.abs(header.header.height - gallery.header.height), label).toBeLessThanOrEqual(1);
      expect(Math.abs(header.header.top - gallery.header.top), label).toBeLessThanOrEqual(1);
      expect(header.title.fontSize, label).toBe(gallery.title.fontSize);
      expect(header.summary.fontSize, label).toBe(gallery.summary.fontSize);
      expect(Math.abs((header.title.run.top - header.header.top) - (gallery.title.run.top - gallery.header.top)), label).toBeLessThanOrEqual(1);
      if (hasBack) {
        expect(Math.abs((header.back.box.left - header.header.left) - (gallery.title.run.left - gallery.header.left)),
          `${label} Back starts where the Gallery title starts`).toBeLessThanOrEqual(1);
        expect(header.title.run.left, `${label} the title follows Back`).toBeGreaterThanOrEqual(header.back.box.right - 0.5);
      } else {
        expect(Math.abs((header.title.run.left - header.header.left) - (gallery.title.run.left - gallery.header.left)), label).toBeLessThanOrEqual(1);
      }
      expect(Math.abs((header.summary.run.top - header.title.run.bottom) - (gallery.summary.run.top - gallery.title.run.bottom)), label)
        .toBeLessThanOrEqual(1);
      await headers.settingsPageScroller.hover();
      await page.mouse.wheel(0, 600);
      expect((await headers.readHeader()).header.top, `${title}: the header stays pinned while the body scrolls`).toBe(header.header.top);
    });
  }
});

// Owner (UI-MOBILE-SETTINGS, MOBILE-SETTINGS-HEADER, PHONE-SETTINGS-HEADER, CHAT-34, NEW-PHONE-SETTINGS-HEADER-01,
// NEW-ADMIN-HEADERS-01, PHONE-ONE-HEADER): on a phone every Settings and admin page header has the hamburger in the
// Gallery's place, then Back, then the title, all centred on the title line and never overlapping; the hamburger
// has no outline; the subtext sits close under the title.
test.describe('phone page headers', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true });

  test('FTC-PAGE-HEADERS-002 phone Settings and admin headers keep the Gallery hamburger slot then Back then the title at 360 390 and 412 px', {
    tag: '@area:settings',
  }, async ({ page, galleryActions, stepLogger }) => {
    test.setTimeout(240000);
    const headers = new PageHeaders(page);
    const mobile = new MobileLayoutPage(page);
    for (const width of [360, 390, 412]) {
      await page.setViewportSize({ width, height: 844 });
      await galleryActions.goto('/?surface=albums&artist=Metallica');
      await galleryActions.waitForGalleryReady();
      await expect(mobile.galleryContextName).toHaveText('Metallica');
      const gallery = await headers.readHeader();
      const pages = [
        ...UTILITY_TABS.map(tab => [`Settings ${tab}`, `/?mobile_page=utilities&utility_tab=${tab}`, headers.mobilePageTitle]),
        ...SETTINGS_PAGES.map(([title, path]) => [title, path, headers.settingsPageTitle]),
      ];
      const backs = [];
      for (const [name, path, titleLocator] of pages) {
        await stepLogger.step(`${name} at ${width} px`, async () => {
          await page.goto(path);
          await expect(titleLocator).toBeVisible();
          await expect(titleLocator).not.toBeEmpty();
          const header = await headers.readHeader();
          const label = `${name} @${width}: ${JSON.stringify({ gallery: { menu: gallery.menu, title: gallery.title }, header })}`;
          expect(header.menu, label).not.toBeNull();
          expect(Math.abs(header.menu.box.left - gallery.menu.box.left), `${label} hamburger x`).toBeLessThanOrEqual(1);
          expect(Math.abs(header.menu.icon.middle - gallery.menu.icon.middle), `${label} hamburger y`).toBeLessThanOrEqual(1);
          expect([header.menu.outlineStyle === 'none' || header.menu.outlineWidth === '0px', header.menu.boxShadow, header.menu.borderWidth],
            `${label} hamburger has no outline`).toEqual([true, 'none', '0px']);
          expect(header.title.fontSize, label).toBe(gallery.title.fontSize);
          expect(Math.abs(header.title.run.middle - gallery.title.run.middle), `${label} title on the Gallery title line`).toBeLessThanOrEqual(1);
          expect(Math.abs(header.menu.icon.middle - ICON_DROP - header.title.run.middle), `${label} hamburger level with the title's letters`).toBeLessThanOrEqual(1);
          const lead = header.back || header.menu;
          if (header.back) {
            backs.push(header);
            expect(header.back.box.left, `${label} Back follows the hamburger`).toBeGreaterThanOrEqual(header.menu.box.right - 0.5);
            expect(Math.abs(header.back.icon.middle - ICON_DROP - header.title.run.middle), `${label} Back level with the title's letters`).toBeLessThanOrEqual(1);
            expect(Math.abs(header.back.box.left - backs[0].back.box.left), `${label} Back keeps one place`).toBeLessThanOrEqual(1);
            expect(Math.abs(header.title.run.left - backs[0].title.run.left), `${label} title keeps one place after Back`).toBeLessThanOrEqual(1);
          } else {
            expect(Math.abs(header.title.run.left - gallery.title.run.left), `${label} title in the Gallery title place`).toBeLessThanOrEqual(1);
          }
          expect(header.title.run.left, `${label} the title never overlaps the controls before it`).toBeGreaterThanOrEqual(lead.box.right - 0.5);
          if (header.summary) {
            expect(header.summary.run.top - header.title.run.bottom, `${label} subtext close under the title`).toBeLessThanOrEqual(4);
          }
        });
      }
    }
  });

  // Owner (NEW-PHONE-GALLERY-HEADER-01, PHONE-GALLERY-HEADER, UI-HEADER-ALIGN, UI-MOBILE-HEADER, CHAT-05,
  // ARTIST-HEADER-LABELS): the hamburger, the artist name and its "i" share one centre line with the "i" right after
  // the name; the album count stays under the name, never beside the "i"; the buttons stay on the top line when
  // the name fits; the header is two lines at most.
  test('FTC-PAGE-HEADERS-003 phone artist header centres hamburger name and info on one line with the count under the name', {
    tag: '@area:gallery-search',
  }, async ({ page, galleryActions, stepLogger }) => {
    const headers = new PageHeaders(page);
    const mobile = new MobileLayoutPage(page);
    // Owner (2026-12-01): the artist-header checks use single-artist pages (Neal Morse opens the family header).
    for (const artist of ['Metallica', 'Mastodon']) {
      await stepLogger.step(artist, async () => {
        await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent(artist)}`);
        await galleryActions.waitForGalleryReady();
        await expect(mobile.galleryContextName).toHaveText(artist);
        const header = await headers.readHeader();
        const label = `${artist}: ${JSON.stringify(header)}`;
        expect(header.info, label).not.toBeNull();
        expect(Math.abs(header.info.box.middle - header.title.run.middle), `${label} "i" centred on the name`).toBeLessThanOrEqual(1);
        expect(Math.abs(header.menu.icon.middle - ICON_DROP - header.title.run.middle), `${label} hamburger level with the name's letters`).toBeLessThanOrEqual(1);
        const infoGap = header.info.glyph.left - header.title.run.right;
        expect(infoGap, `${label} "i" sits right after the name`).toBeGreaterThanOrEqual(0);
        expect(infoGap, `${label} "i" sits right after the name`).toBeLessThanOrEqual(12);
        expect(header.summary.run.top, `${label} count under the name`).toBeGreaterThanOrEqual(header.title.run.bottom - 1);
        expect(Math.abs(header.summary.run.left - header.title.run.left), `${label} count under the name, not beside the "i"`).toBeLessThanOrEqual(1);
        expect(header.actions.top, `${label} buttons stay on the top line when the name fits`).toBeLessThan(header.title.run.bottom);
        expect(header.summary.run.bottom - header.title.run.top, `${label} two lines at most`).toBeLessThanOrEqual(2 * 24 + 4);
      });
    }
    await stepLogger.step('the title and the line under it keep one place from screen to screen', async () => {
      const place = ({ title, summary }) => [title.run.top, title.run.height, title.fontSize, summary?.run.top, summary?.run.height, summary?.fontSize];
      const artist = place(await headers.readHeader());
      const expectPlace = async (name) => {
        const header = await headers.readHeader();
        const now = place(header);
        expect(now, `${name}: ${JSON.stringify(header)}`).toEqual(header.summary ? artist : [...artist.slice(0, 3), undefined, undefined, undefined]);
      };
      const expectAlbum = async (name) => {
        await expect(mobile.trackTable).toBeVisible();
        await expect(mobile.pageTitle).toBeVisible();
        await expectPlace(name);
      };
      await headers.startTitleRecording();
      await mobile.openFirstAlbumBody();
      await expectAlbum('album');
      await mobile.scrollRegion('album', 4000);
      await expectPlace('album, scrolled');
      await page.goBack();
      await expect(mobile.galleryContextName).toHaveText('Mastodon');
      await expectPlace('artist, after Back');
      await page.goForward();
      await expectAlbum('album, after Forward');
      const places = await headers.finishTitleRecording();
      expect(places, 'one place in every frame').toHaveLength(1);
      await page.reload();
      await expectAlbum('album, after a reload');
      for (const tab of UTILITY_TABS) {
        await page.goto(`/?mobile_page=utilities&utility_tab=${tab}`);
        await expect(headers.mobilePageTitle).not.toBeEmpty();
        await expectPlace(`Settings ${tab}`);
      }
      await galleryActions.goto('/?surface=albums&q=mastodon');
      await galleryActions.waitForGalleryReady();
      await expectPlace('search results');
    });
    // Owner (2026-12-01): Neal Morse's page is the family header. It has no "i" by design; its hamburger is centred on
    // the family name, the count sits under the name and the buttons keep the title line.
    await stepLogger.step('Neal Morse family header', async () => {
      await galleryActions.goto(`/?surface=albums&artist=${encodeURIComponent('Neal Morse')}`);
      await galleryActions.waitForGalleryReady();
      await expect(mobile.galleryContextName).toHaveText('Neal Morse family');
      const header = await headers.readHeader();
      const label = `Neal Morse family: ${JSON.stringify(header)}`;
      expect(header.info, `${label} the family header has no "i"`).toBeNull();
      expect(Math.abs(header.menu.icon.middle - ICON_DROP - header.title.run.middle), `${label} hamburger level with the family name's letters`).toBeLessThanOrEqual(1);
      expect(header.title.run.left, `${label} the name follows the hamburger`).toBeGreaterThanOrEqual(header.menu.box.right - 0.5);
      expect(header.summary.run.top, `${label} count under the name`).toBeGreaterThanOrEqual(header.title.run.bottom - 1);
      expect(Math.abs(header.summary.run.left - header.title.run.left), `${label} count under the name`).toBeLessThanOrEqual(1);
      expect(header.actions.top, `${label} buttons stay on the title line`).toBeLessThan(header.title.run.bottom);
      expect(header.summary.run.bottom - header.title.run.top, `${label} two lines at most`).toBeLessThanOrEqual(2 * 24 + 4);
    });
  });
});
