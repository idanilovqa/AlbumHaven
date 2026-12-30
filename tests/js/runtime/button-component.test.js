const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const repoRoot = path.join(__dirname, '..', '..', '..');
const componentPath = path.join(repoRoot, 'music_app', 'static', 'js', 'button-component.js');

test('shared icon renderer emits normalized decorative SVGs from a fixed registry', () => {
  const button = require(componentPath);
  for (const name of ['play', 'pause', 'edit', 'close', 'more', 'delete', 'previous', 'next', 'refresh', 'bolt']) {
    const html = button.renderIconSvg(name, { className: `ui-icon--${name}` });
    assert.match(html, /^<svg class="ui-icon ui-icon--/);
    assert.match(html, /viewBox="0 0 24 24"/);
    assert.match(html, /aria-hidden="true"/);
    assert.match(html, /focusable="false"/);
    assert.match(html, /<path d="[^"]+"\/>/);
  }
  assert.match(button.renderIconSvg('bolt'), /<path d="m13 2-9 12h7l-1 8 10-13h-7z"\/>/);
  assert.throws(() => button.renderIconSvg('invented'), /Unknown icon/);
  assert.throws(
    () => button.renderIconSvg('play', { className: 'safe\" onclick=\"alert' }),
    /Invalid icon class/,
  );
});

test('shared Button renderer centers safe text and exposes canonical variants and actions', () => {
  const button = require(componentPath);
  const html = button.renderButton({
    label: 'Save <changes>', variant: 'primary', size: 'medium', action: 'save',
    className: 'background-save', attributes: { 'data-background-save': true, disabled: true },
  });
  assert.match(html, /^<button type="button"/);
  assert.match(html, /class="button ui-button ui-button--primary ui-button--medium background-save"/);
  assert.match(html, /data-ui-button-action="save"/);
  assert.match(html, /data-background-save/);
  assert.match(html, / disabled/);
  assert.match(html, /<span class="ui-button__content">Save &lt;changes&gt;<\/span>/);
  assert.throws(() => button.renderButton({ label: 'Bad', variant: 'invented' }), /Unknown Button variant/);
});

test('shared Button renderer exposes a reusable quiet interaction modifier', () => {
  const button = require(componentPath);
  const html = button.renderButton({ label: 'Cancel', variant: 'secondary', quiet: true });
  assert.match(html, /class="button ui-button ui-button--secondary ui-button--medium ui-button--quiet"/);
});

test('a small Button is 26 px on every width: a phone layout never makes it taller', () => {
  const button = require(componentPath);
  assert.match(button.renderButton({ label: 'Undo', size: 'small', touch: true }),
    /class="button ui-button ui-button--secondary ui-button--small"/);
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  assert.match(css, /\.ui-button--small \{[^}]*height: 26px;[^}]*min-height: 26px;/);
  assert.doesNotMatch(css, /ui-button--touch/);
});

test('shared Button CSS centers content on both axes and EditorFooter composes the renderer', () => {
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  const editor = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'js', 'editor-page.js'), 'utf8');
  const bootstrap = fs.readFileSync(path.join(repoRoot, 'music_app', 'templates', 'partials', 'appearance-bootstrap.html'), 'utf8');
  assert.match(css, /\.ui-button\s*\{[^}]*display:\s*inline-flex[^}]*align-items:\s*center[^}]*justify-content:\s*center[^}]*line-height:\s*1/s);
  assert.match(css, /\.ui-button\[hidden\]\s*\{[^}]*display:\s*none\s*!important/s);
  assert.match(css, /\.ui-button--medium\s*\{[^}]*box-sizing:\s*border-box[^}]*height:\s*34px[^}]*padding:\s*0 12px/s);
  assert.match(css, /\.ui-button\s*\{[^}]*outline:\s*1px solid transparent[^}]*outline-offset:\s*-1px[^}]*transition:[^;}]*outline-color 150ms ease/s);
  assert.match(css, /\.ui-button:hover:not\(:disabled\):not\(\[aria-disabled='true'\]\)\s*\{[^}]*border-color:\s*var\(--appearance-item-action-hover-border,[^}]*background:\s*var\(--appearance-item-action-hover-background,/s);
  assert.match(css, /\.ui-button:active:not\(:disabled\):not\(\[aria-disabled='true'\]\)\s*\{[^}]*background:\s*var\(--appearance-item-action-pressed,/s);
  assert.match(css, /\.ui-button:focus-visible\s*\{[^}]*outline-color:\s*var\(--appearance-interaction-outline,/s);
  assert.match(css, /:root \.ui-button\.ui-button--quiet\s*\{[^}]*border-color:\s*var\(--appearance-line,[^}]*background:\s*transparent/s);
  assert.match(css, /:root \.ui-button\.ui-button--quiet:hover:not\(:disabled\):not\(\[aria-disabled='true'\]\)\s*\{[^}]*background:\s*transparent/s);
  assert.match(css, /:root \.ui-button\.ui-button--quiet:active:not\(:disabled\):not\(\[aria-disabled='true'\]\)\s*\{[^}]*background:\s*var\(--appearance-item-action-pressed,/s);
  assert.match(editor, /ButtonComponent\.renderButton/);
  assert.match(editor, /label:\s*secondary\.label \|\| 'Cancel'[\s\S]*quiet:\s*true/);
  assert.doesNotMatch(editor, /<button/);
  assert.ok(bootstrap.indexOf('button-component.js') < bootstrap.indexOf('editor-page.js'));
  assert.match(bootstrap, /button-component\.css/);
});

test('Jinja Button macro shares the component contract and supports text and icon content', () => {
  const macro = fs.readFileSync(path.join(repoRoot, 'music_app', 'templates', 'partials', 'button.html'), 'utf8');
  assert.match(macro, /macro ui_button\([^)]*quiet=false/);
  assert.match(macro, /ui-button--\{\{ variant \}\}/);
  assert.match(macro, /\{% if quiet %\} ui-button--quiet\{% endif %\}/);
  assert.match(macro, /data-ui-button-action/);
  assert.match(macro, /ui-button__content/);
  assert.match(macro, /caller\(\)/);
});

test('ActionButton renderer owns the approved icon-button geometry and safe native states', () => {
  const button = require(componentPath);
  const html = button.renderActionButton({
    ariaLabel: 'Edit album tags',
    title: 'Edit album tags',
    className: 'track-modal-edit-tags album-details-header__action',
    iconClass: 'album-details-header__action-icon album-details-header__action-icon--edit',
    attributes: { id: 'track-modal-edit-tags', 'data-open-track-modal-editor': '1' },
  });

  assert.match(html, /^<button type="button"/);
  assert.match(html, /class="button ui-button ui-button--icon ui-button--medium action-button track-modal-edit-tags album-details-header__action"/);
  assert.match(html, /id="track-modal-edit-tags"/);
  assert.match(html, /data-open-track-modal-editor="1"/);
  assert.match(html, /aria-label="Edit album tags"/);
  assert.match(html, /title="Edit album tags"/);
  assert.match(html, /<span class="ui-button__content action-button__content"><span class="action-button__icon album-details-header__action-icon album-details-header__action-icon--edit" aria-hidden="true"><\/span><\/span>/);
  assert.throws(() => button.renderActionButton({ iconClass: 'icon' }), /accessible label/i);
});

test('ActionButton exposes native disabled state and rejects unsafe icon classes', () => {
  const button = require(componentPath);
  const html = button.renderActionButton({
    ariaLabel: 'Unavailable',
    disabled: true,
    iconClass: 'album-details-header__action-icon',
  });

  assert.match(html, / disabled/);
  assert.match(html, /aria-disabled="true"/);
  assert.throws(
    () => button.renderActionButton({ ariaLabel: 'Unsafe', iconClass: 'safe\" onclick=\"alert(1)' }),
    /Invalid ActionButton icon class/,
  );
});

test('ActionButton supports shared round and destructive specializations with a centered SVG', () => {
  const button = require(componentPath);
  const html = button.renderActionButton({
    ariaLabel: 'Remove loop',
    icon: 'delete',
    shape: 'round',
    semantic: 'destructive',
  });

  assert.match(html, /action-button action-button--round action-button--destructive/);
  assert.match(html, /<svg class="ui-icon action-button__icon ui-icon--delete"/);
  assert.match(html, /aria-hidden="true" focusable="false"/);
  assert.throws(
    () => button.renderActionButton({ ariaLabel: 'Wrong shape', shape: 'triangle' }),
    /Unknown ActionButton shape/,
  );
  assert.throws(
    () => button.renderActionButton({ ariaLabel: 'Wrong semantic', semantic: 'celebratory' }),
    /Unknown ActionButton semantic/,
  );
});

test('ActionButton has a small size for an icon beside a label without changing its height', () => {
  const button = require(componentPath);
  const html = button.renderActionButton({ ariaLabel: 'Open Copy 1 folder', icon: 'folder', size: 'small', presentation: 'bare' });
  assert.match(html, /class="button ui-button ui-button--icon ui-button--medium action-button action-button--small action-button--bare"/);
  assert.doesNotMatch(button.renderActionButton({ ariaLabel: 'Default', icon: 'folder' }), /action-button--small/);
  assert.throws(() => button.renderActionButton({ ariaLabel: 'Wrong size', size: 'huge' }), /Unknown ActionButton size/);
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  assert.match(css, /\.action-button--small \{[^}]*height: 18px;/);
});

test('ActionButton accepts the shared bare presentation and rejects unknown presentations', () => {
  const button = require(componentPath);
  const html = button.renderActionButton({ ariaLabel: 'Fold artists', icon: 'previous', presentation: 'bare' });
  assert.match(html, /action-button action-button--bare/);
  assert.throws(
    () => button.renderActionButton({ ariaLabel: 'Wrong presentation', presentation: 'floating' }),
    /Unknown ActionButton presentation/,
  );
});

test('ActionButton CSS owns one 34px theme-aware surface and inert disabled treatment', () => {
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  assert.match(css, /\.action-button\s*\{[^}]*width:\s*34px[^}]*height:\s*34px[^}]*min-width:\s*34px[^}]*min-height:\s*34px/s);
  assert.match(css, /\.action-button\s*\{[^}]*border-radius:\s*8px[^}]*background:\s*var\(--appearance-neutral-button-background,\s*var\(--appearance-control,/s);
  assert.match(css, /\.action-button:hover:not\(:disabled\):not\(\[aria-disabled='true'\]\)\s*\{[^}]*border-color:\s*var\(--appearance-item-action-hover-border,/s);
  assert.match(css, /\.action-button\s*\{[^}]*outline:\s*1px solid transparent[^}]*outline-offset:\s*1px[^}]*transition:[^;}]*outline-color 150ms ease/s);
  assert.doesNotMatch(css, /\.action-button:hover:not\(:disabled\):not\(\[aria-disabled='true'\]\)\s*\{[^}]*outline-color:/s);
  assert.match(css, /\.action-button:focus-visible\s*\{[^}]*outline-color:\s*var\(--appearance-interaction-outline,/s);
  assert.match(css, /\.action-button:disabled,[^{]*\.action-button\[aria-disabled='true'\](?:,[^{]*)?\s*\{[^}]*opacity:[^;}]+;[^}]*cursor:\s*not-allowed/s);
  assert.match(css, /\.action-button--round\s*\{[^}]*border-radius:\s*50%/s);
  assert.match(css, /\.action-button__icon\.ui-icon\s*\{[^}]*display:\s*block[^}]*stroke:\s*currentColor[^}]*fill:\s*none/s);
  // The component owns its keyframes: they keep the centring transform while rotating (eea310882).
  assert.match(css, /\.action-button\[aria-busy='true'\][^{]*::before\s*\{[^}]*animation:\s*action-button-spin/s);
  assert.match(css, /@keyframes action-button-spin\s*\{\s*to\s*\{[^}]*translate\(-50%, -50%\) rotate\(360deg\)/s);
  assert.match(css, /\.action-button--destructive:hover:not\(:disabled\):not\(\[aria-disabled='true'\]\)[^{]*\{[^}]*border-color:\s*var\(--alert-error-edge[^}]*outline-color:\s*var\(--alert-error-focus/s);
  assert.match(css, /\.action-button--destructive:focus-visible\s*\{[^}]*outline-color:\s*var\(--alert-error-focus/s);
});

test('Jinja ActionButton macro shares the JavaScript contract and accepts structured attributes', () => {
  const macro = fs.readFileSync(path.join(repoRoot, 'music_app', 'templates', 'partials', 'button.html'), 'utf8');
  assert.match(macro, /macro action_button\([^)]*shape='default'[^)]*semantic='default'/);
  assert.match(macro, /ui-button--icon ui-button--medium action-button/);
  assert.match(macro, /action-button--\{\{ shape \}\}/);
  assert.match(macro, /action-button--\{\{ semantic \}\}/);
  assert.match(macro, /aria-label="\{\{ aria_label \}\}"/);
  assert.match(macro, /for attribute_name, attribute_value in attributes\.items\(\)/);
  assert.match(macro, /action-button__content/);
  assert.match(macro, /caller\(\)/);
});

test('shared Button state changes update both native and accessible disabled state', () => {
  const { setDisabled } = require(componentPath);
  const attributes = new Map([['aria-disabled', 'true']]);
  const element = { disabled: true, setAttribute(name, value) { attributes.set(name, value); } };
  assert.equal(typeof setDisabled, 'function');
  setDisabled(element, false);
  assert.equal(element.disabled, false);
  assert.equal(attributes.get('aria-disabled'), 'false');
  setDisabled(element, true);
  assert.equal(element.disabled, true);
  assert.equal(attributes.get('aria-disabled'), 'true');
});

test('a busy shared Button is disabled and marked busy until its action finishes', () => {
  // Owner (11-10): a click always shows a reaction; the shared CSS draws a spinner for aria-busy.
  const { setBusy } = require(componentPath);
  const attributes = new Map();
  const element = {
    disabled: false,
    setAttribute(name, value) { attributes.set(name, value); },
    removeAttribute(name) { attributes.delete(name); },
  };
  setBusy(element, true);
  assert.equal(element.disabled, true);
  assert.equal(attributes.get('aria-busy'), 'true');
  setBusy(element, false);
  assert.equal(element.disabled, false);
  assert.equal(attributes.has('aria-busy'), false);
});

test('external service links render safe plain anchors with a decorative icon slot', () => {
  const button = require(componentPath);
  const mbid = 'c0926f5d-098c-4f29-a463-5489b43a273a';
  assert.equal(
    button.renderExternalServiceLink({ service: 'musicbrainz', href: `https://musicbrainz.org/artist/${mbid}`, subject: 'Neal Morse' }),
    `<a class="ui-external-link ui-external-link--musicbrainz" href="https://musicbrainz.org/artist/${mbid}" target="_blank" rel="noopener noreferrer" aria-label="Open Neal Morse on MusicBrainz">`
      + '<span class="ui-external-link__icon" aria-hidden="true"></span><span class="ui-external-link__text">MusicBrainz</span></a>',
  );
  assert.match(button.renderExternalServiceLink({ service: 'discogs', href: 'https://www.discogs.com/artist/309345' }),
    /^<a class="ui-external-link ui-external-link--discogs" href="https:\/\/www\.discogs\.com\/artist\/309345"[^>]*aria-label="Open on Discogs">/);
  assert.equal(button.renderExternalServiceLink({ service: 'discogs', href: 'https://evil.example/artist/1' }), '');
  // Release pages, and the icon-only variant: no visible text, the name as aria-label and tooltip.
  assert.equal(
    button.renderExternalServiceLink({ service: 'musicbrainz', href: `https://musicbrainz.org/release/${mbid}`, subject: 'this release', variant: 'icon' }),
    `<a class="ui-external-link ui-external-link--musicbrainz ui-external-link--icon-only" href="https://musicbrainz.org/release/${mbid}" target="_blank" rel="noopener noreferrer" aria-label="Open this release on MusicBrainz" title="MusicBrainz">`
      + '<span class="ui-external-link__icon" aria-hidden="true"></span></a>',
  );
  // The text-only variant: the name alone, still naming the service to a screen reader.
  const named = button.renderExternalServiceLink({ service: 'musicbrainz', href: `https://musicbrainz.org/release/${mbid}`, subject: 'Harbour', text: 'Harbour', variant: 'text' });
  assert.match(named, /aria-label="Open Harbour on MusicBrainz"><span class="ui-external-link__text">Harbour<\/span><\/a>$/);
  assert.match(button.renderExternalServiceLink({ service: 'discogs', href: 'https://www.discogs.com/release/4401', variant: 'icon' }),
    /ui-external-link--icon-only[^>]*title="Discogs"><span class="ui-external-link__icon" aria-hidden="true"><\/span><\/a>$/);
  // A label page (an album's label line); other Discogs shapes render nothing.
  assert.match(button.renderExternalServiceLink({ service: 'discogs', href: 'https://www.discogs.com/label/4401', text: 'Quiet Label' }),
    /href="https:\/\/www\.discogs\.com\/label\/4401"[^>]*>.*<span class="ui-external-link__text">Quiet Label<\/span><\/a>$/);
  for (const href of ['https://www.discogs.com/user/4401', 'https://www.discogs.com/label/x', 'https://www.discogs.com/label/4401/edit']) {
    assert.equal(button.renderExternalServiceLink({ service: 'discogs', href }), '', href);
  }
  // A MusicBrainz series page, for a series' info panel; other MusicBrainz shapes render nothing.
  assert.match(button.renderExternalServiceLink({ service: 'musicbrainz', href: `https://musicbrainz.org/series/${mbid}`, subject: 'Berlin Trilogy' }),
    new RegExp(`^<a class="ui-external-link ui-external-link--musicbrainz" href="https://musicbrainz\\.org/series/${mbid}"[^>]*aria-label="Open Berlin Trilogy on MusicBrainz">`));
  for (const href of [`https://musicbrainz.org/label/${mbid}`, `https://musicbrainz.org/series/${mbid}/edit`, 'https://musicbrainz.org/series/x']) {
    assert.equal(button.renderExternalServiceLink({ service: 'musicbrainz', href }), '', href);
  }
  assert.throws(() => button.renderExternalServiceLink({ service: 'invented', href: 'https://example.com' }), /Unknown external service/);
});

test('a Wikipedia article link has its icon, for any Wikipedia language; other hosts and shapes render nothing', () => {
  const button = require(componentPath);
  assert.equal(button.renderExternalServiceLink({ service: 'wikipedia', href: 'https://en.wikipedia.org/wiki/Halo_(series)' }),
    '<a class="ui-external-link ui-external-link--wikipedia" href="https://en.wikipedia.org/wiki/Halo_(series)" target="_blank" rel="noopener noreferrer" aria-label="Open on Wikipedia">'
      + '<span class="ui-external-link__icon" aria-hidden="true"></span><span class="ui-external-link__text">Wikipedia</span></a>');
  assert.match(button.renderExternalServiceLink({ service: 'wikipedia', href: 'https://ja.wikipedia.org/wiki/%E5%A4%A9%E9%96%80' }), /href="https:\/\/ja\.wikipedia\.org\/wiki\//);
  for (const href of ['https://en.wikipedia.org.evil.example/wiki/X', 'http://en.wikipedia.org/wiki/X', 'https://en.wikipedia.org/w/index.php?title=X',
    'https://en.wikipedia.org/wiki/X" onclick="x', 'https://en.wikiquote.org/wiki/X', '', undefined]) {
    assert.equal(button.renderExternalServiceLink({ service: 'wikipedia', href }), '', String(href));
  }
});

test('external service link CSS uses panel text, a non-colour cue and the real service favicons', () => {
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  const rules = new Map([...css.replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .map(([, selector, body]) => [selector.trim(), body]));
  const rule = (selector) => {
    assert.ok(rules.has(selector), `missing rule ${selector}`);
    return rules.get(selector);
  };
  assert.match(rule('.ui-external-link'), /color:\s*inherit;/, 'link text uses the surrounding text colour, not the link accent');
  assert.match(rule('.ui-external-link'), /text-decoration:\s*none;/);
  assert.match(rule('.ui-external-link:not(.ui-external-link--icon-only):hover'), /text-decoration:\s*underline/);
  assert.match(rule('.ui-external-link:focus-visible'), /text-decoration:\s*underline;\s*text-decoration-thickness:\s*2px/,
    'keyboard focus shows a thicker underline');
  assert.match(rule('.ui-external-link'), /outline:\s*none/, 'no outline box in any state, including the browser focus ring');
  assert.match(rule('.ui-external-link-list'), /display:\s*flex;\s*flex-wrap:\s*wrap;\s*align-items:\s*center;\s*justify-content:\s*flex-start;\s*gap:\s*8px 16px/,
    'links share one left-aligned row with a normal inline gap');
  assert.doesNotMatch(rule('.ui-external-link-list'), /flex-direction:\s*column/);

  const icon = rule('.ui-external-link__icon');
  assert.match(icon, /width:\s*16px;/);
  assert.match(icon, /height:\s*16px;/);
  assert.match(icon, /background:\s*var\(--ui-external-link-icon\) center \/ 16px 16px no-repeat/);
  const externalLinkRules = [...rules].filter(([selector]) => selector.includes('.ui-external-link'));
  assert.ok(externalLinkRules.length >= 6);
  for (const [selector, body] of externalLinkRules) {
    assert.doesNotMatch(body, /mask/, `${selector}: icons keep their own colours instead of a single-colour mask`);
    assert.doesNotMatch(body, /outline:(?!\s*none)|box-shadow|border:/, `${selector}: no outline box in any state`);
  }

  const icons = path.join(repoRoot, 'music_app', 'static', 'images', 'icons');
  for (const service of ['musicbrainz', 'discogs', 'wikipedia']) {
    assert.ok(rule(`.ui-external-link--${service}`).includes(`url("/static/images/icons/${service}-favicon-32.png")`));
    const png = fs.readFileSync(path.join(icons, `${service}-favicon-32.png`));
    assert.equal(png.subarray(1, 4).toString('ascii'), 'PNG');
    assert.deepEqual([png.readUInt32BE(16), png.readUInt32BE(20)], [32, 32], `${service} favicon is a 32 px PNG drawn at 16 px`);
  }
  assert.ok(fs.existsSync(path.join(icons, 'SERVICE-FAVICONS-NOTICE.txt')), 'the trademark and licence note stays next to the icons');
  assert.ok(!fs.existsSync(path.join(icons, 'simple-icons-musicbrainz.svg')) && !fs.existsSync(path.join(icons, 'simple-icons-discogs.svg')));

  assert.match(rule(":root:not([data-appearance-mode='light']) .ui-external-link--discogs .ui-external-link__icon"), /^\s*filter:\s*invert\(1\);\s*$/,
    'dark themes, including the default, show the Discogs record in white');
  assert.equal((css.match(/invert\(/g) || []).length, 1, 'only the dark Discogs icon is inverted; the white Wikipedia tile shows on every theme');
  for (const [selector, body] of externalLinkRules.filter(([selector]) => selector.includes('--musicbrainz'))) {
    assert.doesNotMatch(body, /filter/, `${selector}: the MusicBrainz hexagon is never recoloured`);
  }
});

test('tonal Button is a catalog variant for the half-hollow choice between quiet and primary', () => {
  const button = require(componentPath);
  const html = button.renderButton({ label: 'Continue', variant: 'tonal' });
  assert.match(html, /class="button ui-button ui-button--tonal ui-button--medium"/);
  assert.match(html, /<span class="ui-button__content">Continue<\/span>/);
});

test('the indicator dot is one solid fill with no ring and leaves an open trigger its own pseudo-element', () => {
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  const dotRule = css.match(/\[data-indicator='dot'\]:not\(\[aria-expanded='true'\], \.trigger-anchor-open\)::before \{([^}]*)\}/);
  assert.ok(dotRule, 'the dot is drawn only while its button holds no open menu or field');
  assert.match(dotRule[1], /background: var\(--appearance-info, #64a8ff\);/);
  assert.doesNotMatch(dotRule[1], /box-shadow|border(?!-radius)|outline/, 'the dot has no ring or outline');
  assert.doesNotMatch(css, /\[data-indicator='dot'\][^{]*\[aria-expanded='true'\]::before/,
    'an open trigger keeps the open-anchor interior it draws with ::before');
  const mobileCss = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'mobile-layout.css'), 'utf8');
  assert.doesNotMatch(mobileCss, /#mobile-search-button::before/, 'no page-local copy of the dot rule');
});

test('a text link reads as the text around it and is underlined, with a pointer, only on hover', () => {
  // Clickable names are never blue, underlined or hover-filled at rest; hover adds an underline
  // and the pointer, nothing else; keyboard focus keeps a visible ring.
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'button-component.css'), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, '');
  const rules = new Map([...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map(([, selector, body]) => [selector.trim(), body]));
  const rest = rules.get('.ui-text-link');
  assert.match(rest, /color:\s*inherit;/);
  assert.match(rest, /font:\s*inherit;/);
  assert.match(rest, /text-decoration:\s*none;/);
  assert.match(rest, /background:\s*transparent;/);
  const hover = rules.get('.ui-text-link:hover:not(:disabled)');
  assert.ok(hover, 'a hover rule of its own');
  assert.match(hover, /text-decoration-line:\s*underline;/);
  assert.match(hover, /cursor:\s*pointer;/);
  assert.doesNotMatch(hover, /color|background|box-shadow/, 'hover changes nothing but the underline and cursor');
  const focus = rules.get('.ui-text-link:focus-visible:not(:disabled)');
  assert.ok(focus, 'a keyboard focus rule of its own');
  assert.match(focus, /outline:\s*2px solid/);
  assert.doesNotMatch(focus, /text-decoration-line/);
  for (const [selector, body] of rules) {
    if (selector.includes('.ui-text-link')) assert.doesNotMatch(body, /color:\s*var\(--text/, `${selector}: no colour change`);
  }
});

test('a full text switch renders the state it is given', () => {
  const button = require(componentPath);
  const html = button.renderTextSwitch({ label: 'View', attribute: 'data-view', onLabel: 'Grouped', offLabel: 'Flat',
    onValue: 'grouped', offValue: 'flat', on: false });
  assert.match(html, /data-view="grouped" aria-pressed="false">Grouped/);
  assert.match(html, /data-view="flat" aria-pressed="true">Flat/);
  assert.match(button.renderTextSwitch({ label: 'View', attribute: 'data-view' }), /data-view="on" aria-pressed="false"/);
});

test('an external link may name the linked band or release, and MusicBrainz release group pages are accepted', () => {
  const button = require(componentPath);
  const mbid = '11111111-1111-4111-8111-111111111111';
  const html = button.renderExternalServiceLink({
    service: 'musicbrainz', href: `https://musicbrainz.org/release-group/${mbid}`, subject: 'Harbour Lights', text: 'Harbour Lights (1998)' });
  assert.match(html, /aria-label="Open Harbour Lights on MusicBrainz"/);
  assert.match(html, /<span class="ui-external-link__text">Harbour Lights \(1998\)<\/span><\/a>$/);
  assert.match(button.renderExternalServiceLink({ service: 'musicbrainz', href: `https://musicbrainz.org/artist/${mbid}`, text: '<b>' }),
    /&lt;b&gt;/, 'the text is escaped');
});

test('only a choice text switch is marked as a pair of peer options', () => {
  const button = require(componentPath);
  assert.match(button.renderTextSwitch({ label: 'View', attribute: 'data-view', choice: true }),
    /class="ui-text-switch ui-text-switch--full ui-text-switch--choice"/);
  assert.doesNotMatch(button.renderTextSwitch({ label: 'View', attribute: 'data-view' }), /--choice/);
});

test('a service badge (icon-only external link) shows no underline or fill on hover; only keyboard focus marks it', () => {
  const css = fs.readFileSync(path.join(repoRoot, 'music_app', 'static', 'css', 'button-component.css'), 'utf8');
  const hoverRules = [...css.matchAll(/([^{}]*\.ui-external-link[^{}]*:hover[^{}]*)\{([^}]*)\}/g)];
  assert.ok(hoverRules.length > 0);
  for (const [, selector, body] of hoverRules) {
    if (/--icon-only/.test(selector.replace(/:not\([^)]*\)/g, ''))) assert.fail(`icon-only hover rule: ${selector.trim()}`);
    if (/text-decoration\s*:\s*underline/.test(body)) {
      assert.match(selector, /:not\(\.ui-external-link--icon-only\)/, `${selector.trim()} underlines a badge`);
    }
    assert.doesNotMatch(body, /background(-color)?\s*:/, `${selector.trim()} fills on hover`);
  }
  assert.match(css, /\.ui-external-link--icon-only:focus-visible\s*\{[^}]*background-size:\s*100% 2px/);
});

test('a search link opens the service\u2019s own search for the query, and nothing without one', () => {
  const button = require(componentPath);
  const link = (service, type) => button.renderExternalSearchLink({ service, query: 'Harbourline On <Stage> & more', type, size: 'large' });
  assert.match(link('musicbrainz'), /^<a class="ui-external-link ui-external-link--musicbrainz ui-external-link--search ui-external-link--large" href="https:\/\/musicbrainz\.org\/search\?query=Harbourline%20On%20%3CStage%3E%20%26%20more&amp;type=release_group&amp;method=indexed" target="_blank" rel="noopener noreferrer" aria-label="Search MusicBrainz for Harbourline On &lt;Stage&gt; &amp; more"><span class="ui-external-link__icon" aria-hidden="true"><\/span><span class="ui-external-link__text">MusicBrainz<\/span><\/a>$/);
  assert.match(link('musicbrainz', 'recording'), /&amp;type=recording&amp;/);
  assert.match(link('discogs', 'artist'), /href="https:\/\/www\.discogs\.com\/search\/\?q=Harbourline%20On%20%3CStage%3E%20%26%20more&amp;type=artist"/);
  assert.match(link('google'), /href="https:\/\/www\.google\.com\/search\?q=Harbourline%20On%20%3CStage%3E%20%26%20more"[^>]*><span class="ui-external-link__icon" aria-hidden="true"><\/span><span class="ui-external-link__text">Google</);
  assert.match(link('yandex'), /href="https:\/\/yandex\.com\/search\/\?text=Harbourline%20On%20%3CStage%3E%20%26%20more"/);
  assert.equal(button.renderExternalSearchLink({ service: 'google', query: '  ' }), '');
  assert.throws(() => button.renderExternalSearchLink({ service: 'elsewhere', query: 'x' }), /Unknown search service/);
});
