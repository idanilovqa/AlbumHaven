// An album's connected resources in Problematic Files: every source it is connected to, the one its tags come from, and
// the field that adds one, by the address of a release or web page or by text pasted from a page ("Paste raw info").
// MusicBrainz Info has the field too. The server reads a page itself; where it finds no track list, Claude reads that one
// page or text, in the server's own queue, and the panel is updated when the answer is there.
const ALBUM_PAGE_POLL_MS = 3000;
const ALBUM_PAGE_POLLS = 200;  // Ten minutes; the server goes on after them.

function buildAlbumLinkFieldHtml({ id, value, attributes, actionHtml, disabled = false, buttonHtml = '' }) {
  const marks = Object.entries(attributes).map(([name, mark]) => ` ${name}="${escapeHtml(mark)}"`).join('');
  return `<label class="musicbrainz-manual-field-label" for="${id}">MusicBrainz release group or release URL or MBID, or a web page</label>
    <div class="musicbrainz-manual-field-row"><div class="search-field musicbrainz-manual-field">
      <div class="search-field-control ui-input-action">
        <input id="${id}" type="search" autocomplete="off" spellcheck="false" placeholder="Paste release group or release URL or MBID, or a web page" value="${escapeHtml(value)}"${marks}${disabled ? ' disabled' : ''}>
        <span class="search-field-action" data-musicbrainz-info-action>${actionHtml}</span>
      </div></div>${buttonHtml}</div>`;
}

const ALBUM_PAGE_FEW_FIT = 'Fewer than half of this album\'s songs are on this page';

function albumPageFewFitText(fit) {
  return `${ALBUM_PAGE_FEW_FIT}: ${albumResearchFits(fit).join(', ')}.`;
}

// Whether the account may connect anything to an album: the page's own word, as for every other action.
function canConnectAlbums() {
  return window.AlbumHavenCapabilities?.allows?.('library.album_identity.edit') !== false;
}

async function readAlbumPage(albumKey) {
  return readMusicBrainzInfoAnswer(await fetch(`/api/musicbrainz/albums/identity/web-page?album_key=${encodeURIComponent(albumKey)}`,
    { headers: { Accept: 'application/json' } }));
}

// The page's state once Claude has answered; null when nobody waits for it any more (``isWanted``) or it takes too long.
async function waitForAlbumPage(albumKey, isWanted) {
  for (let turn = 0; turn < ALBUM_PAGE_POLLS && isWanted(); turn += 1) {
    await new Promise((resolve) => { setTimeout(resolve, ALBUM_PAGE_POLL_MS); });
    const link = isWanted() ? await readAlbumPage(albumKey).catch(() => null) : null;
    if (link && link.state !== 'asking') return link;
  }
  return null;
}

// What a pasted release would make of the album, then the save: with another number of tracks only once confirmed.
async function connectAlbumToRelease(albumKey, reference, confirmed) {
  const verified = await verifyMusicBrainzAlbumInfo(albumKey, reference);
  if (verified.status !== 'ok') return { status: 'failed', message: MUSICBRAINZ_INFO_REFUSALS[verified.status] || MUSICBRAINZ_INFO_REFUSALS.invalid };
  if (verified.artist_line?.case === 'no_artist') return { status: 'failed', message: 'MusicBrainz credits no artist for this release.' };
  if (verified.tracklist?.agrees === false && !confirmed) {
    return { status: 'differs', message: `This album has ${verified.tracklist.local_count} tracks; the release lists ${verified.tracklist.remote_count}.` };
  }
  const { revision } = await readMusicBrainzInfoAnswer(await fetch(`/api/musicbrainz/albums/identity?album_key=${encodeURIComponent(albumKey)}`,
    { headers: { Accept: 'application/json' } }));
  return { status: await saveMusicBrainzAlbumInfo(albumKey, revision, { reference }) };
}

// The panel. ``musicbrainz_link`` is the server's word ({state, url, message, fit, connected}), ``musicbrainz_link_ui`` what
// the open panel adds: the typed value, a running request, and what a pasted release was answered with.
// ``musicbrainz_resources`` is read when the album is opened: undefined until then.
const ALBUM_LINK_NONE = Object.freeze({ state: null, url: null, message: null, fit: null, connected: null });
const ALBUM_RESOURCE_HOLD_MS = 500;
const ALBUM_PASTE_HINT = 'You can paste a track list, the page\'s text or the page\'s source.';
const ALBUM_PASTE_NO_LINK = 'Give the address of the page this text is from, so the app knows its source.';

function albumLinkOf(album) {
  return album.musicbrainz_link || ALBUM_LINK_NONE;
}

function albumLinkValue(album) {
  const link = albumLinkOf(album);
  return album.musicbrainz_link_ui?.value ?? (link.state ? link.url || '' : '');
}

function albumResourceRow(resource, index, busy, actions = true) {
  const title = `<strong>${albumResearchLinkHtml(resource.url, resource.title)}</strong>`;
  const badge = buildAlbumServiceLinkHtml({ provider: 'web', url: resource.url, name: resource.site, icon: resource.icon })
    || `<small>${escapeHtml(resource.site || '')}</small>`;
  const mark = resource.tag_source ? `<span role="img" aria-label="Tags come from this resource" title="Tags come from this resource, chosen by ${
    resource.tag_source_by === 'you' ? 'you' : 'the app'}">${ButtonComponent.renderIconSvg('check', { className: 'ui-icon--chosen' })}</span>` : '';
  const use = resource.tag_source || !actions ? '' : ButtonComponent.renderActionButton({ icon: 'check', presentation: 'bare', size: 'small', disabled: busy,
    ariaLabel: `Take tags from ${resource.title}`, title: 'Take tags from this resource', attributes: { 'data-album-resource-use': String(index) } });
  const remove = resource.removable && actions ? ButtonComponent.renderActionButton({ icon: 'delete', semantic: 'destructive', presentation: 'bare', size: 'small',
    disabled: busy, ariaLabel: `Remove ${resource.title}`, title: 'Remove', attributes: { 'data-album-resource-remove': String(index) } }) : '';
  return { key: `resource-${index}`, dataAttributes: { 'album-resource': String(index) }, ariaSelected: resource.tag_source === true, cells: {
    resource: `<span class="musicbrainz-identity-line"><span class="musicbrainz-info__line">${mark}${title}</span>${badge}</span>`,
    how: `<span class="musicbrainz-identity-evidence">${escapeHtml(resource.how)}</span>`,
    ...(actions ? { actions: `<span class="musicbrainz-info__line">${use}${remove}</span>` } : {}),
  } };
}

// Every source the album is connected to. Its heading, then the rows or the one line that says there are none.
// ``actions`` off: the list alone, where another surface (MusicBrainz Info) shows what its own form changes.
function buildAlbumResourcesHtml(album, busy, { id = 'problematic-album-resources', actions = true } = {}) {
  const resources = album.musicbrainz_resources;
  const body = resources === undefined
    ? `<p class="musicbrainz-manual-helper" role="status">${album.musicbrainz_resources_unread
      ? 'The connected resources could not be read. Open the album again shortly.' : 'Loading…'}</p>`
    : !resources.length ? '<p class="musicbrainz-info__line">No connected resources yet.</p>'
      : `<div class="utility-detected-table">${buildUtilityCompactTable({
        id, ariaLabel: 'Connected resources', columns: `minmax(0,1.7fr) minmax(0,1fr)${actions ? ' 72px' : ''}`,
        columnsConfig: [{ key: 'resource', label: 'Resource' }, { key: 'how', label: 'How it got here' },
          ...(actions ? [{ key: 'actions', label: 'Actions', header: 'screen-reader', action: true }] : [])],
        headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline',
        rows: resources.map((resource, index) => albumResourceRow(resource, index, busy, actions)),
      })}</div>`;
  return `${buildUtilitySectionHeading('Connected Resources', `${id}-heading`)}${body}`;
}

function albumLinkCanConnect(album) {
  const value = albumLinkValue(album).trim();
  const link = albumLinkOf(album);
  // A bare MBID has no page of its own, and is a release all the same: the server finds out which.
  return Boolean(musicBrainzInfoWebUrl(value) || musicBrainzInfoReferenceUrl(value) || MUSICBRAINZ_ARTIST_MBID_PATTERN.test(value))
    && !(album.musicbrainz_resources || []).some((resource) => resource.url === value)
    && !(link.state === 'asking' && value === link.url);
}

// What the panel was told of the address in the field. A stored answer is about its own address, not another typed since.
function albumLinkAnswer(album) {
  const { state, url, message, fit } = albumLinkOf(album);
  return album.musicbrainz_link_ui?.answer || (albumLinkValue(album).trim() === (url || '') ? { status: state, message, fit } : {});
}

function buildAlbumLinkHtml(album) {
  const content = buildAlbumLinkContentHtml(album);
  return content && `<div class="musicbrainz-manual-resolution musicbrainz-info" data-album-link="${escapeHtml(album.musicbrainz_album_key)}">${content}</div>`;
}

function buildAlbumLinkContentHtml(album) {
  // An account that may not connect anything has no panel: neither a list that would be empty nor buttons that refuse.
  if (!canConnectAlbums()) return '';
  const link = albumLinkOf(album);
  const ui = album.musicbrainz_link_ui || {};
  const value = albumLinkValue(album);
  const sending = ui.busy === true;
  // The field stays free while Claude reads: another address takes the place of the one being read.
  const asking = !sending && link.state === 'asking' && value.trim() === link.url;
  const busy = asking || sending;
  const told = busy ? {} : albumLinkAnswer(album);
  const isPage = Boolean(musicBrainzInfoWebUrl(value));
  const helper = asking ? `Claude is reading ${link.pasted ? 'the pasted text' : 'this page'}. You can go on working; the answer is shown here.`
    : busy ? (isPage ? 'Reading the page…' : 'Verifying with MusicBrainz…')
      : told.status === 'failed' ? told.message
        : told.status === 'saved' || told.status === 'unchanged' ? 'Connected to this MusicBrainz release.'
        : told.status === 'kept' ? told.message
          : told.status ? '' : `${MUSICBRAINZ_INFO_HINT} Where the app finds no track list on a page, Claude reads it.`;
  const confirm = (label) => `<div class="utility-detected-actions">${ButtonComponent.renderButton({ label, attributes: { 'data-album-link-confirm': '1' } })}</div>`;
  const few = told.status === 'few_fit' && told.fit;
  const warning = few ? `${ALBUM_PAGE_FEW_FIT}.` : told.status === 'differs' ? told.message : '';
  return `
    ${buildAlbumResourcesHtml(album, busy)}
    ${buildAlbumLinkFieldHtml({ id: 'problematic-album-link', value, disabled: sending, attributes: { 'data-album-link-value': '1' },
    actionHtml: musicBrainzInfoFieldActionHtml(value),
    buttonHtml: `${ButtonComponent.renderButton({ label: 'Connect', variant: 'primary', disabled: busy || !albumLinkCanConnect(album),
      attributes: { 'data-album-link-connect': '1', ...(busy ? { 'aria-busy': 'true' } : {}) } })}${
      ButtonComponent.renderButton({ label: 'Paste raw info', disabled: sending, attributes: { 'data-album-link-paste': '1' } })}` })}
    <div class="musicbrainz-manual-helper${told.status === 'failed' ? ' is-error' : ''}" role="status" aria-live="polite" data-album-link-helper>${escapeHtml(helper || '')}</div>
    ${warning ? buildOnPageAlertHtml({ severity: 'warning', role: 'status', message: warning }) : ''}
    ${few ? albumResearchPagesTableHtml([{ ...link, fit: told.fit }], { id: 'problematic-album-link-page', label: 'Your page' }) : ''}
    ${warning ? confirm('Connect anyway') : told.status === 'failed' && isPage && albumLinkCanConnect(album) ? confirm('Keep as a link') : ''}
  `;
}

// Not in a closed Problematic Files: its detail stays in the page, hidden.
function isAlbumLinkShown(albumKey) {
  const { overlay, detail } = getUtilityModalElements();
  return overlay?.hidden !== true && detail?.querySelector?.('[data-album-link]')?.dataset.albumLink === albumKey;
}

function showAlbumLink(album) {
  if (isAlbumLinkShown(album.musicbrainz_album_key)) renderProblematicFiles({ preserveProblematicTree: true });
}

// The server's word replaces what the panel knew; a newly connected page ends the note about the search. ``typed``: another
// address being written meanwhile, which stays in the field. ``said``: what a paste without a track list was answered with.
function applyAlbumLink(album, { resources = [], ...link }, typed, said = '') {
  const before = new Set((album.musicbrainz_resources || []).map((resource) => resource.url));
  const added = album.musicbrainz_resources && resources.find((resource) => resource.removable && !before.has(resource.url));
  album.musicbrainz_link = link;
  album.musicbrainz_resources = resources;
  album.musicbrainz_link_ui = typed === undefined ? (said ? { answer: { status: 'kept', message: said } } : {}) : { value: typed };
  if (!link.state && added && !said) {
    delete album.musicbrainz_research;
    showToast(`Connected to ${added.site}. What it corrects follows in the Edits Queue.`, 'success', 3200);
  }
  showAlbumLink(album);
}

// What the panel alone shows needs no new detail around it. ``before``: what the panel was drawn with.
function showAlbumResources(album, before) {
  const { detail } = getUtilityModalElements();
  const panel = isAlbumLinkShown(album.musicbrainz_album_key) && detail.querySelector('[data-album-link]');
  if (!panel) return;
  const field = panel.contains(document.activeElement) && document.activeElement.matches('[data-album-link-value]') ? document.activeElement : null;
  const cursor = field && [field.selectionStart, field.selectionEnd];
  const after = buildAlbumLinkContentHtml(album);
  panel.innerHTML = after;
  panel.hidden = !after;
  keepProblematicDetailShown(detail, before, after);
  if (field) {
    const shown = document.getElementById(field.id);
    shown?.focus({ preventScroll: true });
    shown?.setSelectionRange(...cursor);
  }
  followAlbumLink(album);
}

// The album's resources, read once when its panel opens.
const loadedAlbumResources = new Set();
const ALBUM_RESOURCE_READ_AGAIN_MS = 30000;
function loadAlbumResources(album) {
  const albumKey = album?.musicbrainz_album_key;
  if (!albumKey || !canConnectAlbums() || album.musicbrainz_resources !== undefined || loadedAlbumResources.has(albumKey)) return;
  // A read that failed is made again when the album is drawn after a while, not at once and not by a timer.
  if (Date.now() - (album.musicbrainz_resources_unread || 0) < ALBUM_RESOURCE_READ_AGAIN_MS) return;
  loadedAlbumResources.add(albumKey);
  void readAlbumPage(albumKey).then(({ resources = [], ...link }) => {
    const shown = isAlbumLinkShown(albumKey) ? selectedProblematicItem() : null;
    const target = shown?.musicbrainz_album_key === albumKey ? shown : album;
    const before = buildAlbumLinkContentHtml(target);
    target.musicbrainz_resources = resources;
    target.musicbrainz_resources_unread = undefined;
    target.musicbrainz_link = link;
    showAlbumResources(target, before);
  }).catch(() => {
    const before = buildAlbumLinkContentHtml(album);
    album.musicbrainz_resources_unread = Date.now();  // Not "none": the album may have some.
    showAlbumResources(album, before);
  }).finally(() => loadedAlbumResources.delete(albumKey));
}

// "Paste raw info": text copied from a page the app cannot open, with the page's address, which says where it is from.
async function pasteAlbumInfo(album) {
  const albumKey = album.musicbrainz_album_key;
  const typed = musicBrainzInfoWebUrl(albumLinkValue(album).trim());
  const read = (content) => ({ url: musicBrainzInfoWebUrl(content.querySelector('[name="url"]').value), text: content.querySelector('[name="text"]').value });
  const answer = await showAppFormDialog({
    title: 'Paste raw info', submitLabel: 'Apply', submitEnabled: false, phoneSheet: true,
    contentHtml: `<label class="app-form-field"><span>Page this text is from</span><input type="url" name="url" autocomplete="off" spellcheck="false" placeholder="https://…" value="${escapeHtml(typed)}"></label>
      <label class="app-form-field"><span>Text copied from the page</span><textarea name="text" spellcheck="false" maxlength="2000000" aria-describedby="album-paste-hint"></textarea>
      <small id="album-paste-hint">${escapeHtml(ALBUM_PASTE_HINT)}</small></label>
      <p class="musicbrainz-manual-helper" role="status" aria-live="polite" data-album-paste-why></p>`,
    onMount: (content, dialog) => {
      const sync = () => {
        const { url, text } = read(content);
        dialog.setSubmitEnabled(Boolean(url && text.trim()));
        content.querySelector('[data-album-paste-why]').textContent = url ? '' : ALBUM_PASTE_NO_LINK;
      };
      content.addEventListener('input', sync);
      sync();
    },
    onSubmit: async (content) => {
      const pasted = read(content);
      let told = await sendAlbumPaste(albumKey, pasted);
      if (told.status === 'few_fit' && await showAppConfirmDialog({ title: 'Connect anyway?', acceptLabel: 'Connect anyway', cancelLabel: 'Cancel',
        message: `${albumPageFewFitText(told.fit)} ${albumResearchMisfits(told.fit).join('. ')}.` })) {
        told = await sendAlbumPaste(albumKey, { ...pasted, confirmed: true });
      }
      if (told.status === 'failed') throw new Error(told.message);
      return told;
    },
  });
  if (!answer) return;
  const shown = selectedProblematicItem();
  await showAlbumAfterWrite(shown?.musicbrainz_album_key === albumKey ? shown : album, undefined, answer.status === 'saved' ? answer.message || '' : '');
}

// What was saved is shown as the server has it; where that cannot be read just now, the panel reads it again.
async function showAlbumAfterWrite(album, value, note) {
  const page = await readAlbumPage(album.musicbrainz_album_key).catch(() => null);
  if (page) return applyAlbumLink(album, page, value, note);
  album.musicbrainz_resources = undefined;
  return showAlbumLink(album);
}

async function sendAlbumPaste(albumKey, pasted) {
  return readMusicBrainzInfoAnswer(await fetch('/api/musicbrainz/albums/identity/web-page/paste',
    musicBrainzInfoJson('POST', { album_key: albumKey, ...pasted })));
}

// "Sync up with this resource?": the album's tags are then corrected from it. One that does not fully match says how;
// one without a track list cannot be chosen and says so.
async function chooseAlbumTagSource(album, resource) {
  const albumKey = album.musicbrainz_album_key;
  const query = `album_key=${encodeURIComponent(albumKey)}&source=${encodeURIComponent(resource.source)}&reference=${encodeURIComponent(resource.reference)}`;
  let source;
  try {
    source = await readMusicBrainzInfoAnswer(await fetch(`/api/musicbrainz/albums/identity/web-page/tag-source?${query}`, { headers: { Accept: 'application/json' } }));
  } catch (error) {
    showToast(error?.message || 'This resource could not be read. Try again shortly.', 'error', 3200);
    return;
  }
  const differs = source.can ? (source.fit ? albumResearchMisfits(source.fit) : ['None of this album\'s songs are on it']) : [];
  const saved = await showAppFormDialog({
    title: 'Sync up with this resource?', submitLabel: 'Yes', cancelLabel: 'No', mode: source.can ? undefined : 'reading',
    contentHtml: `<p class="musicbrainz-info__line">${albumResearchLinkHtml(resource.url, resource.title)}</p>${
      !source.can ? `<p class="musicbrainz-info__line">${escapeHtml(source.reason)}</p>`
        : differs.length ? `<p class="musicbrainz-info__line">The release on this resource does not fully match because:</p><ul class="musicbrainz-info__list">${
          differs.map((line) => `<li>${escapeHtml(line)}</li>`).join('')}</ul>` : ''}`,
    onSubmit: async () => readMusicBrainzInfoAnswer(await fetch('/api/musicbrainz/albums/identity/web-page/tag-source',
      musicBrainzInfoJson('PUT', { album_key: albumKey, source: resource.source, reference: resource.reference }))),
  });
  if (!saved || saved === true) return;
  const shown = selectedProblematicItem();
  await showAlbumAfterWrite(shown?.musicbrainz_album_key === albumKey ? shown : album, albumLinkValue(album) || undefined);
  showToast(`Tags now come from ${resource.site || 'this resource'}. Each change can be undone in the Edits Queue.`, 'success', 3600);
}

async function connectAlbumLink(album, confirmed = false) {
  const albumKey = album.musicbrainz_album_key;
  const value = albumLinkValue(album).trim();
  if (album.musicbrainz_link_ui?.busy || !albumLinkCanConnect(album)) return;
  album.musicbrainz_link_ui = { value, busy: true };
  showAlbumLink(album);
  try {
    if (musicBrainzInfoWebUrl(value)) {
      await saveMusicBrainzAlbumWebPage(albumKey, { url: value, ...(confirmed ? { confirmed: true } : {}) });
      applyAlbumLink(album, await readAlbumPage(albumKey));
      return;
    }
    const answer = await connectAlbumToRelease(albumKey, value, confirmed);
    album.musicbrainz_link_ui = { value, answer };
    if (answer.status === 'saved' || answer.status === 'unchanged') {
      delete album.musicbrainz_research;
      showToast('Connected to this MusicBrainz release.', 'success', 2400);
    }
  } catch (error) {
    album.musicbrainz_link_ui = { value, answer: { status: 'failed', message: error?.message || 'The page could not be connected. Try again shortly.' } };
  }
  showAlbumLink(album);
}

async function removeAlbumLink(album, resource) {
  if (!resource?.removable || album.musicbrainz_link_ui?.busy) return;
  album.musicbrainz_link_ui = { value: '', busy: true };
  showAlbumLink(album);
  try {
    await saveMusicBrainzAlbumWebPage(album.musicbrainz_album_key, { refuse: resource.url });
    applyAlbumLink(album, await readAlbumPage(album.musicbrainz_album_key));
  } catch (error) {
    album.musicbrainz_link_ui = { answer: { status: 'failed', message: error?.message || 'The page could not be removed. Try again shortly.' } };
    showAlbumLink(album);
  }
}

// While Claude reads the open album's page, its panel asks how that stands; one wait at a time for an album.
const followedAlbumLinks = new Set();
function followAlbumLink(album) {
  loadAlbumResources(album);
  bindAlbumResourceHold(getUtilityModalElements().detail);
  const albumKey = album?.musicbrainz_link?.state === 'asking' ? album.musicbrainz_album_key : '';
  if (!albumKey || followedAlbumLinks.has(albumKey) || album.musicbrainz_link_ui?.waited) return;
  followedAlbumLinks.add(albumKey);
  void waitForAlbumPage(albumKey, () => isAlbumLinkShown(albumKey)).then((link) => {
    followedAlbumLinks.delete(albumKey);
    // The list may have been read anew meanwhile.
    const shown = isAlbumLinkShown(albumKey) ? selectedProblematicItem() : null;
    if (!shown || shown.musicbrainz_album_key !== albumKey) return;
    const typed = albumLinkValue(shown);
    if (link) applyAlbumLink(shown, link, typed.trim() === shown.musicbrainz_link.url ? undefined : typed);
    else shown.musicbrainz_link_ui = { ...shown.musicbrainz_link_ui, waited: true };
  });
}

// A long press on a resource's row asks to take the album's tags from it, as the row's button does: a touch held in
// place. The browser ends the hold itself (pointercancel) when the touch becomes a scroll.
let heldAlbumResource = 0;
let albumResourceHeldAt = 0;
const albumResourceHoldHosts = new WeakSet();
function bindAlbumResourceHold(host) {
  if (!host?.addEventListener || albumResourceHoldHosts.has(host)) return;
  albumResourceHoldHosts.add(host);
  const cancel = () => { clearTimeout(heldAlbumResource); heldAlbumResource = 0; };
  host.addEventListener('pointerdown', (event) => {
    cancel();
    const row = event.pointerType === 'touch' && !event.target.closest('button') ? event.target.closest('[data-album-link] [data-album-resource]') : null;
    const album = row && selectedProblematicItem();
    const resource = album?.musicbrainz_resources?.[Number(row.dataset.albumResource)];
    if (!resource || resource.tag_source) return;
    heldAlbumResource = setTimeout(() => {
      heldAlbumResource = 0;
      albumResourceHeldAt = Date.now();
      void chooseAlbumTagSource(album, resource);
    }, ALBUM_RESOURCE_HOLD_MS);
  });
  host.addEventListener('pointerup', cancel);
  host.addEventListener('pointercancel', cancel);
  // The browser's own menu for a held link would cover the question.
  host.addEventListener('contextmenu', (event) => {
    if ((heldAlbumResource || Date.now() - albumResourceHeldAt < 1000) && event.target.closest('[data-album-resource]')) event.preventDefault();
  });
}

function handleAlbumLinkEvent(event) {
  const panel = event.target?.closest?.('[data-album-link]');
  const album = panel && selectedProblematicItem();
  if (!album?.musicbrainz_album_key) return false;
  if (event.type === 'input' && event.target.matches?.('[data-album-link-value]')) {
    const ui = { value: event.target.value };
    album.musicbrainz_link_ui = ui;
    panel.querySelector('[data-musicbrainz-info-action]').innerHTML = musicBrainzInfoFieldActionHtml(ui.value);
    ButtonComponent.setDisabled(panel.querySelector('[data-album-link-connect]'), !albumLinkCanConnect(album));
    return true;
  }
  if (event.type !== 'click') return false;
  const pressed = (name) => event.target.closest(`[data-${name}]`);
  if (pressed('album-link-connect')) void connectAlbumLink(album);
  else if (pressed('album-link-confirm')) void connectAlbumLink(album, Boolean(albumLinkAnswer(album).status));
  else if (pressed('album-link-paste')) void pasteAlbumInfo(album);
  else if (pressed('album-resource-remove')) void removeAlbumLink(album, album.musicbrainz_resources?.[Number(pressed('album-resource-remove').dataset.albumResourceRemove)]);
  else if (pressed('album-resource-use')) {
    const resource = album.musicbrainz_resources?.[Number(pressed('album-resource-use').dataset.albumResourceUse)];
    if (resource) void chooseAlbumTagSource(album, resource);
  } else return false;
  event.preventDefault();
  return true;
}
