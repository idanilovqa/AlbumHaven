// Every service icon of a release page link stands out from the panel it is drawn on, in a dark and in a light theme,
// on PC and phone: the known services take the shared external link's icon and contrast, a named web site its own icon.
const fs = require('node:fs');
const path = require('node:path');
const { test, expect } = require('../e2e/helpers/ownedBrowserTest.cjs');

const root = path.resolve(__dirname, '../..');
const staticRoot = path.join(root, 'music_app/static');
const SITE_ICONS = [...new Set([...fs.readFileSync(path.join(root, 'music_app/services/music_sites.py'), 'utf8')
  .matchAll(/"([\w.-]+\.(?:png|svg))"/g)].map((match) => match[1]))];
const LINKS = [
  { provider: 'discogs', url: 'https://www.discogs.com/release/1' }, { provider: 'musicbrainz', url: 'https://musicbrainz.org/release/00000000-0000-4000-8000-000000000001' },
  ...SITE_ICONS.map((icon) => ({ provider: 'web', url: 'https://pages.example/a', name: icon, icon: `/static/images/icons/${icon}` })),
];
const THEMES = { dark: ['', '#0e1b2b', '#f3f6fa'], light: [' data-appearance-mode="light"', '#f4f1ea', '#17202b'] };

for (const [theme, [mode, panel, ink]] of Object.entries(THEMES)) {
  for (const width of [1440, 390]) {
    test(`${theme} at ${width}px: every service icon is readable on the panel`, async ({ page }) => {
      expect(SITE_ICONS.length).toBeGreaterThan(20);
      await page.route('http://icons.test/**', (route) => {
        const name = new URL(route.request().url()).pathname;
        if (name === '/') return route.fulfill({ contentType: 'text/html', body: `<html${mode}><body style="margin:0;background:${panel};color:${ink};--text:${ink}"><div id="links" style="width:${width}px"></div></body></html>` });
        const file = path.join(staticRoot, name.replace(/^\/static\//, ''));
        return fs.existsSync(file) ? route.fulfill({ path: file }) : route.fulfill({ status: 404, body: '' });
      });
      await page.setViewportSize({ width, height: 844 });
      await page.goto('http://icons.test/');
      await page.addScriptTag({ content: 'window.escapeHtml = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;"}[c]));' });
      for (const file of ['button-component.js', 'runtime/gallery-main-components.js', 'runtime/alert-components.js', 'runtime/compact-data-table.js',
        'runtime/album-track-table.js', 'runtime/album-details-components.js']) await page.addScriptTag({ url: `http://icons.test/static/js/${file}` });
      for (const file of ['button-component.css', 'runtime/album-details-components.css']) await page.addStyleTag({ url: `http://icons.test/static/css/${file}` });
      const weak = await page.evaluate(async ([links, backdrop]) => {
        document.getElementById('links').innerHTML = buildAlbumServiceLinksHtml(links);
        const rgb = (colour) => (colour.match(/[\d.]+/g) || []).slice(0, 4).map(Number);
        const hex = (colour) => [1, 3, 5].map((at) => parseInt(colour.slice(at, at + 2), 16));
        const light = ([r, g, b]) => [r, g, b].map((v) => v / 255).map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
          .reduce((sum, v, n) => sum + v * [0.2126, 0.7152, 0.0722][n], 0);
        const ratio = (a, b) => (Math.max(light(a), light(b)) + 0.05) / (Math.min(light(a), light(b)) + 0.05);
        const found = [];
        const icons = [...document.querySelectorAll('.album-details-service-link__icon, .ui-external-link__icon')].filter((node) => node.tagName !== 'svg');
        if (icons.length !== links.length) return [`${icons.length} icons for ${links.length} links`];
        for (const node of icons) {
          const style = getComputedStyle(node);
          const source = node.tagName === 'IMG' ? node.src : (style.backgroundImage.match(/url\("([^"]+)"\)/) || [])[1];
          if (!source) { found.push(`no image: ${node.parentElement.textContent}`); continue; }
          const image = new Image(); image.src = source;
          try { await image.decode(); } catch { found.push(`not loaded: ${source}`); continue; }
          const canvas = Object.assign(document.createElement('canvas'), { width: 32, height: 32 });
          const context = canvas.getContext('2d'); context.filter = style.filter; context.drawImage(image, 0, 0, 32, 32);
          const pixels = context.getImageData(0, 0, 32, 32).data;
          // An image has its own ground only where it is given one (a web site's icon stands on white).
          const own = rgb(style.backgroundColor);
          const ground = node.tagName === 'IMG' && own[3] !== 0 ? own.slice(0, 3) : hex(backdrop);
          const drawn = [];
          for (let at = 0; at < pixels.length; at += 4) if (pixels[at + 3] >= 128) drawn.push([...pixels.slice(at, at + 3)]);
          const clear = drawn.filter((colour) => ratio(colour, ground) >= 3).length;
          // A fifth of what is drawn stands out from the ground. An icon that fills its box covers that ground and brings
          // its own, its commonest colour ("W" on a white tile): there the mark stands out, a twentieth of the box.
          const shades = new Map();
          for (const colour of drawn) { const key = colour.map((v) => v >> 4).join(); shades.set(key, [...(shades.get(key) || []), colour]); }
          const [tile = [0, 0, 0]] = [...shades.values()].sort((a, b) => b.length - a.length)[0] || [];
          const marked = drawn.length >= 0.9 * 32 * 32 ? drawn.filter((colour) => ratio(colour, tile) >= 3).length : 0;
          if (!drawn.length || (clear / drawn.length < 0.2 && marked / drawn.length < 0.05)) {
            found.push(`${source.split('/').pop()}: ${clear} of ${drawn.length} clear, ${marked} on its own tile`);
          }
        }
        return found;
      }, [LINKS, panel]);
      expect(weak).toEqual([]);
    });
  }
}
