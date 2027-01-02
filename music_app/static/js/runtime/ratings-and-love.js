// Star ratings and Love: the controls, and saving what a person picks. Every control for the same album or
// song on the page changes at once; a save that fails puts the saved value back.
const LOVE_TIERS = ['off', 'loved', 'obsessed'];
const LOVE_LABELS = {
  off: 'Not loved. Love this song',
  loved: 'Loved. Mark this song as obsessed',
  obsessed: 'Obsessed. Remove love from this song',
};
const LOVE_ICON_SVG = '<svg class="love-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><g class="love-icon__flame" transform="translate(-4 -10.666667) scale(1.333333)"><path d="M12 1c2 4 5 4 4 9 2-1 3-3 3-5 4 5 5 9 2 14-2 3-5 4-9 4S5 22 3 19C0 14 3 10 6 7c-1 3 0 5 2 6-1-5 4-6 4-12Z"/><path class="love-icon__flame-core" d="M12 5c1 4 5 5 3 10 2-1 3-3 3-5 4 6 1 11-6 11-6 0-9-5-5-10 0 3 1 4 3 5-1-4 2-6 2-11Z"/></g><path class="love-icon__heart" d="M20.8 4.8a5.5 5.5 0 0 0-7.8 0L12 5.9l-1.1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21l8.8-8.4a5.5 5.5 0 0 0 0-7.8Z"/><path class="love-icon__half" d="M12 5.9l-1.1-1.1a5.5 5.5 0 0 0-7.8 7.8L12 21Z"/></svg>';

function canManagePreferences(kind) {
  return window.AlbumHavenCapabilities?.allows?.(`library.${kind}_preferences.manage`) === true;
}

function preferenceSelector(attribute, value) {
  return `[${attribute}="${String(value).replace(/["\\]/g, '\\$&')}"]`;
}

// One save at a time for each album or song. Picks made meanwhile are not queued: only the last one is sent.
const preferenceSaves = new Map();
// What was just saved, for a moment after: a page read that began before the save answers after it, with the
// value from before, and must not put that back under the next click.
const PREFERENCE_SETTLE_MS = 8000;
const settledPreferences = new Map();

function latestChosenPreference(key) {
  const running = preferenceSaves.get(key);
  if (running) return running.next;
  const settled = settledPreferences.get(key);
  if (settled && settled.until > Date.now()) return settled.saved;
  settledPreferences.delete(key);
  return null;
}

function savePreference(key, { previous, next, show, send }) {
  show(next);
  const running = preferenceSaves.get(key);
  if (running) {
    running.next = next;
    return running.done;
  }
  const save = { next };
  preferenceSaves.set(key, save);
  save.done = (async () => {
    let saved = previous;
    try {
      while (save.next !== saved) {
        const sending = save.next;
        await send(sending);
        saved = sending;
      }
    } catch (error) {
      show(saved);
      showToast(error?.message || 'The change was not saved.', 'error', 3200);
    } finally {
      preferenceSaves.delete(key);
      settledPreferences.set(key, { saved, until: Date.now() + PREFERENCE_SETTLE_MS });
    }
  })();
  return save.done;
}

function preferenceRequest(body) {
  return { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) };
}

async function requireSaved(request) {
  const response = await request;
  const payload = await response.json().catch(() => null);
  if (!response.ok || payload?.ok !== true) throw new Error(payload?.error || 'The change was not saved.');
}

// --- Songs ---------------------------------------------------------------------------------------------------

// What the page knows about each song it has shown: the preference object its payload holds, so a table drawn
// again from that payload shows the change, and the reference a member saves it by (the owner uses the path).
const trackPreferences = new Map();

function noteTrackPreference(identity, holder, mediaRef = '') {
  const key = String(identity || '');
  if (!key || !holder) return null;
  const preference = holder.track_preference || holder.track_preference_overlay || {};
  if (!holder.track_preference) holder.track_preference = preference;
  // The day Last.fm was found to have dropped a love the song still has here.
  if ('lastfm_love_removed_on' in holder) preference.lastfm_love_removed_on = holder.lastfm_love_removed_on;
  // Last.fm's love of the song also stands for other recordings of its title.
  if ('lastfm_love_shared' in holder) preference.lastfm_love_shared = holder.lastfm_love_shared;
  // A payload read before a save finished must not put the old value back.
  Object.assign(preference, latestChosenPreference(`track:${key}`));
  trackPreferences.set(key, {
    preference,
    mediaRef: String(mediaRef || '') || trackPreferences.get(key)?.mediaRef || '',
  });
  return preference;
}

function trackLoveTier(preference) {
  return LOVE_TIERS.includes(preference?.love_tier) ? preference.love_tier : 'off';
}

// A song loved here whose love was removed on Last.fm: the day that was found, else ''.
function trackLoveDiffers(preference) {
  return trackLoveTier(preference) === 'off' ? '' : String(preference?.lastfm_love_removed_on || '');
}

function trackLoveShared(preference) {
  return trackLoveTier(preference) !== 'off' && !trackLoveDiffers(preference) && Boolean(preference?.lastfm_love_shared);
}

const LOVE_SHARED_NOTE = 'Loved on Last.fm, which counts all songs with this title as one. Remove it here for this song only.';

function loveDifferenceNote(tier, removedOn) {
  const day = new Date(`${removedOn}T00:00:00`).toLocaleDateString('en-US', { month: 'long', day: 'numeric' });
  return `Love differs from Last.fm. You removed it there by ${day}. It is still ${tier === 'obsessed' ? 'Obsessed' : 'Loved'} here.`;
}

function trackRatingValue(preference) {
  const rating = preference?.rating;
  return Number.isInteger(rating) && rating >= 1 && rating <= 5 ? rating : 0;
}

function trackPreferenceTarget(identity) {
  const mediaRef = trackPreferences.get(identity)?.mediaRef;
  if (mediaRef) return { media_ref: mediaRef };
  return window.AlbumHavenCapabilities?.isCurrentLibraryOwner?.() ? { track_ref: identity } : null;
}

function canChangeTrackPreference(identity) {
  return canManagePreferences('track') && Boolean(identity && trackPreferenceTarget(identity));
}

function buildLoveButtonHtml({ identity, tier = 'off', differs = '', shared = false, className = '' }) {
  const classes = ['love-button', className].filter(Boolean).join(' ');
  if (!canChangeTrackPreference(identity)) {
    const label = { loved: 'Loved', obsessed: 'Obsessed' }[tier];
    return label ? `<span class="${classes}" role="img" aria-label="${label}" data-love-tier="${tier}">${LOVE_ICON_SVG}</span>` : '';
  }
  const note = differs ? loveDifferenceNote(tier, differs) : (shared ? LOVE_SHARED_NOTE : '');
  const label = note ? `${note} ${LOVE_LABELS[tier]}` : LOVE_LABELS[tier];
  const mark = differs ? ` data-love-differs="${escapeHtml(differs)}"` : (shared ? ' data-love-shared' : ` title="${label}"`);
  return `<button class="${classes}" type="button" data-love-track="${escapeHtml(identity)}" data-love-tier="${tier}"${mark} aria-label="${label}">${LOVE_ICON_SVG}</button>`;
}

function buildTrackRatingHtml({ identity, value = 0, title = '' }) {
  return buildGalleryRatingHtml({
    value,
    maximum: 5,
    label: 'Song rating',
    className: 'album-track-table__track-rating',
    interactive: canChangeTrackPreference(identity),
    dataAttributes: { 'rating-track': identity, 'rating-title': title },
  });
}

function showTrackPreference(identity, chosen) {
  const known = trackPreferences.get(identity);
  if (known) {
    Object.assign(known.preference, chosen);
    // Sent to Last.fm again, or turned off: the love no longer differs.
    if (chosen.love_on_lastfm || trackLoveTier(chosen) === 'off') known.preference.lastfm_love_removed_on = null;
    // Turned off for this song only: it no longer shares the title's love.
    if (trackLoveTier(chosen) === 'off') known.preference.lastfm_love_shared = false;
    delete known.preference.love_on_lastfm;
  }
  const differs = trackLoveDiffers(known?.preference);
  const shared = trackLoveShared(known?.preference);
  document.querySelectorAll(preferenceSelector('data-love-track', identity))
    .forEach((button) => paintLoveButton(button, trackLoveTier(chosen), differs, shared));
  document.querySelectorAll(preferenceSelector('data-rating-track', identity))
    .forEach((row) => paintRating(row, trackRatingValue(chosen)));
}

// The server stores a song's stars and love together, so they are saved together: two saves at once could each
// put back what the other changed.
function saveTrackPreference(identity, change) {
  const target = trackPreferenceTarget(identity);
  if (!target) return null;
  const known = trackPreferences.get(identity)?.preference;
  const previous = { rating: trackRatingValue(known) || null, love_tier: trackLoveTier(known) };
  return savePreference(`track:${identity}`, {
    previous,
    next: { ...previous, ...change },
    show: (chosen) => showTrackPreference(identity, chosen),
    send: (chosen) => requireSaved(fetch('/track-preferences', preferenceRequest({ ...target, track_preference: chosen }))),
  });
}

function paintLoveButton(button, tier, differs = '', shared = false) {
  if (button.dataset.loveTier === tier && (button.dataset.loveDiffers || '') === differs
    && 'loveShared' in button.dataset === shared && (button.title || differs || shared)) return;
  button.dataset.loveTier = tier;
  if (differs) button.dataset.loveDiffers = differs;
  else delete button.dataset.loveDiffers;
  button.toggleAttribute('data-love-shared', shared);
  const note = differs ? loveDifferenceNote(tier, differs) : (shared ? LOVE_SHARED_NOTE : '');
  if (note) {
    // The popup with the note replaces the hover title.
    button.removeAttribute('title');
    button.setAttribute('aria-label', `${note} ${LOVE_LABELS[tier]}`);
  } else {
    button.setAttribute('aria-label', LOVE_LABELS[tier]);
    button.title = LOVE_LABELS[tier];
    if (loveDifferencePopup()?.anchor === button) hideLoveDifference();
  }
}

// --- A love that differs from Last.fm ------------------------------------------------------------------------

// One popup for the page, beside the heart it explains: the note and, for a half heart, the two ways to settle it.
const LOVE_NOTE_HEARTS = 'button[data-love-differs], button[data-love-shared]';

function loveDifferencePopup() {
  return document.getElementById('love-difference');
}

function showLoveDifference(button) {
  const popup = loveDifferencePopup();
  const differs = button.dataset.loveDiffers;
  popup.anchor = button;
  popup.querySelector('.love-difference__note').textContent = differs ? loveDifferenceNote(button.dataset.loveTier, differs) : LOVE_SHARED_NOTE;
  popup.querySelector('.love-difference__actions').hidden = !differs;
  popup.setAttribute('aria-label', differs ? 'Love differs from Last.fm' : 'Loved on Last.fm');
  popup.hidden = false;
  const heart = button.getBoundingClientRect();
  const box = popup.getBoundingClientRect();
  const left = Math.max(8, Math.min(heart.right - box.width, window.innerWidth - box.width - 8));
  const below = heart.bottom + 6 + box.height <= window.innerHeight;
  popup.style.left = `${left}px`;
  popup.style.top = `${below ? heart.bottom + 6 : heart.top - 6 - box.height}px`;
}

let loveNote = { heart: null, timer: null };

function forgetLoveNote() {
  clearTimeout(loveNote.timer);
  loveNote = { heart: null, timer: null };
}

function hideLoveDifference() {
  forgetLoveNote();
  const popup = loveDifferencePopup();
  if (!popup || popup.hidden) return;
  if (popup.contains(document.activeElement)) popup.anchor?.focus?.();
  popup.hidden = true;
  popup.anchor = null;
}

// The pointer or the focus went to the half heart or its popup, or left both. The pointer has to rest on the
// heart for a moment, so a pointer that only passes over opens nothing; the keyboard's focus opens it at once.
function handleLoveDifferenceReach(event) {
  const popup = loveDifferencePopup();
  const reached = event.type.endsWith('out') ? event.relatedTarget : event.target;
  const heart = reached?.closest?.(LOVE_NOTE_HEARTS);
  if (heart && event.type.startsWith('focus')) {
    if (heart.matches(':focus-visible')) showLoveDifference(heart);
  } else if (heart) {
    if (loveNote.heart === heart || (popup.anchor === heart && !popup.hidden)) return;
    hideLoveDifference();
    loveNote = { heart, timer: setTimeout(() => {
      forgetLoveNote();
      // A click in the meantime may have settled the difference or drawn the row again.
      if (heart.isConnected && heart.matches(LOVE_NOTE_HEARTS)) showLoveDifference(heart);
    }, HOVER_NOTE_DELAY_MS) };
  } else if (!popup?.contains(reached)) hideLoveDifference();
}

function chooseLoveDifference(choice) {
  const button = loveDifferencePopup().anchor;
  hideLoveDifference();
  if (!button) return null;
  return saveTrackPreference(button.dataset.loveTrack, choice === 'send'
    ? { love_tier: button.dataset.loveTier, love_on_lastfm: true }
    : { love_tier: 'off' });
}

// Tab goes from the half heart into its popup and back out, since the popup sits at the end of the page.
function handleLoveDifferenceKeydown(event) {
  const popup = loveDifferencePopup();
  if (!popup || popup.hidden) return false;
  if (event.key === 'Escape') {
    hideLoveDifference();
    return true;
  }
  if (event.key !== 'Tab' || popup.querySelector('.love-difference__actions').hidden) return false;
  const buttons = [...popup.querySelectorAll('button')];
  const from = document.activeElement;
  if (!event.shiftKey && from === popup.anchor) buttons[0].focus();
  else if (event.shiftKey ? from === buttons[0] : from === buttons[buttons.length - 1]) popup.anchor.focus();
  else return false;
  if (!event.shiftKey && from !== popup.anchor) {
    // Past the last choice: the heart has the focus again and the popup stays closed until it is reached anew.
    popup.hidden = true;
    popup.anchor = null;
  }
  return true;
}

function cycleTrackLove(button) {
  const tier = LOVE_TIERS[(LOVE_TIERS.indexOf(button.dataset.loveTier) + 1) % LOVE_TIERS.length];
  return saveTrackPreference(button.dataset.loveTrack, { love_tier: tier });
}

// Song rows drawn from a gallery copy get their stars and heart when Album Details arrives.
function applyTrackPreferences(root, trackRows) {
  // One read of the table, not one search of it per song.
  const shown = new Map();
  for (const element of root.querySelectorAll('[data-track-row-path]')) {
    if (!shown.has(element.dataset.trackRowPath)) shown.set(element.dataset.trackRowPath, element);
  }
  for (const row of trackRows) {
    const identity = String(row?.path || row?.track_ref || '');
    const preference = noteTrackPreference(identity, row, row?.preference_ref);
    if (!preference) continue;
    const element = shown.get(identity);
    const love = element?.querySelector('[data-cdt-column="love"]');
    const rating = element?.querySelector('[data-cdt-column="rating"]');
    if (!love || !rating) continue;
    const button = love.querySelector('[data-love-track]');
    if (button) paintLoveButton(button, trackLoveTier(preference), trackLoveDiffers(preference), trackLoveShared(preference));
    else love.innerHTML = buildLoveButtonHtml({ identity, tier: trackLoveTier(preference), differs: trackLoveDiffers(preference), shared: trackLoveShared(preference) });
    const stars = rating.querySelector('.rating-row.is-interactive');
    if (stars) paintRating(stars, trackRatingValue(preference));
    else rating.innerHTML = buildTrackRatingHtml({ identity, value: trackRatingValue(preference), title: row.title });
  }
}

// The player's heart follows the song it shows. A song no table has shown (a restored session) is read once.
function syncPlayerLove(button, track) {
  const identity = String(track?.path || '');
  if (track?.mediaRef && !trackPreferences.has(identity)) noteTrackPreference(identity, {}, track.mediaRef);
  button.hidden = !canChangeTrackPreference(identity);
  if (button.hidden) return;
  if (!button.firstElementChild) button.innerHTML = LOVE_ICON_SVG;
  const preference = trackPreferences.get(identity)?.preference;
  paintLoveButton(button, trackLoveTier(preference), trackLoveDiffers(preference), trackLoveShared(preference));
  if (button.dataset.loveTrack === identity) return;
  button.dataset.loveTrack = identity;
  if (!preference?.love_tier) void loadTrackPreference(identity);
}

const trackPreferenceReads = new Set();
async function loadTrackPreference(identity) {
  // The player's two hearts show one song: one read.
  if (trackPreferenceReads.has(identity)) return;
  trackPreferenceReads.add(identity);
  try {
    const query = new URLSearchParams(trackPreferenceTarget(identity));
    const response = await fetch(`/track-preferences?${query}`, { headers: { Accept: 'application/json' } });
    const payload = response.ok ? await response.json() : null;
    if (!payload?.track_preference) return;
    showTrackPreference(identity, noteTrackPreference(identity, { track_preference: payload.track_preference }));
  } catch (_error) {
    // The heart stays as it is; the next song or a table that lists this one brings the value.
  } finally {
    trackPreferenceReads.delete(identity);
  }
}

// --- Albums --------------------------------------------------------------------------------------------------

function albumRatingKey(album) {
  return String(album?.key || '').trim();
}

function getAlbumCardRating(album) {
  const rating = album?.album_preference?.rating;
  return Number.isInteger(rating) && rating >= 1 && rating <= 10 ? rating : null;
}

function buildAlbumRatingHtml(album, { className = '' } = {}) {
  const value = getAlbumCardRating(album) || 0;
  const albumKey = albumRatingKey(album);
  const interactive = Boolean(albumKey) && canManagePreferences('album');
  return buildGalleryRatingHtml({
    value,
    maximum: 10,
    label: interactive ? 'Album rating' : value ? `Album rating ${value}/10` : 'Album unrated',
    className,
    interactive,
    dataAttributes: interactive ? { 'rating-album': albumKey, 'rating-title': String(album?.display_name || album?.name || '') } : {},
  });
}

function showAlbumRating(albumKey, value) {
  const held = new Set([
    ...flattenVisibleAlbums(),
    ...(state.modalReleases || []),
    getIndexedAlbum(albumKey),
    trackModalHydratedAlbumDetails.get(albumKey),
  ]);
  for (const album of held) {
    if (!album || albumRatingKey(album) !== albumKey) continue;
    album.album_preference = { ...album.album_preference, rating: value || null };
  }
  document.querySelectorAll(preferenceSelector('data-rating-album', albumKey)).forEach((row) => {
    paintRating(row, value);
    // The card already shows the rating: the next refresh keeps it instead of drawing it again.
    const card = row.closest('[data-gallery-card-render-key]');
    const album = card && getIndexedAlbum(albumKey);
    if (album) card.setAttribute('data-gallery-card-render-key', getAlbumCardRenderKey(album));
  });
}

// --- The star control ----------------------------------------------------------------------------------------

function ratingValueText(value, maximum) {
  return value ? `${value} out of ${maximum}` : 'Not rated';
}

function paintRating(row, value) {
  const maximum = Number(row.dataset.ratingMaximum);
  row.dataset.ratingValue = String(value);
  row.querySelectorAll('.star').forEach((star, index) => {
    star.classList.toggle('filled', index < value);
    star.textContent = index < value ? '\u2605' : '\u2606';
  });
  const stars = row.querySelector('.stars');
  stars.setAttribute('aria-valuenow', String(value));
  stars.setAttribute('aria-valuetext', ratingValueText(value, maximum));
  const text = row.querySelector('.rating-text');
  if (text) text.textContent = value ? `${value}/${maximum}` : '';
  const open = row.querySelector('[data-open-rating-sheet]');
  if (open) {
    open.dataset.ratingShort = value ? `${value}/${maximum}` : '\u2606';
    open.setAttribute('aria-label', `Change rating. ${ratingValueText(value, maximum)}`);
  }
}

function setRating(row, next) {
  const previous = Number(row.dataset.ratingValue) || 0;
  const albumKey = row.dataset.ratingAlbum;
  if (next === previous) return null;
  if (albumKey) {
    return savePreference(`album:${albumKey}`, {
      previous,
      next,
      show: (value) => showAlbumRating(albumKey, value),
      send: (value) => requireSaved(fetch('/album-ratings', preferenceRequest({ album_key: albumKey, rating: value || null }))),
    });
  }
  return saveTrackPreference(row.dataset.ratingTrack, { rating: next || null });
}

function ratingFromKey(key, value, maximum) {
  if (key === 'ArrowRight' || key === 'ArrowUp') return Math.min(maximum, value + 1);
  if (key === 'ArrowLeft' || key === 'ArrowDown') return Math.max(0, value - 1);
  if (key === 'End') return maximum;
  if (['Home', 'Delete', 'Backspace', '0'].includes(key)) return 0;
  return /^[1-9]$/.test(key) && Number(key) <= maximum ? Number(key) : null;
}

// Back closes the open stars and leaves the page under them as it was.
let ratingSheetHistoryOpen = false;

function handleRatingSheetPopState() {
  if (!ratingSheetHistoryOpen) return false;
  ratingSheetHistoryOpen = false;
  document.getElementById('rating-sheet').close();
  return true;
}

// The browser reports a closing late: by then the sheet may be open again, and that entry is not this one's.
function handleRatingSheetClose(event) {
  if (ratingSheetHistoryOpen && !event.target.open) window.history.back();
}

// Phones have no room for stars a finger can hit, so a rating opens large ones at the bottom of the screen.
// The same sheet offers the narrow track table's one extra field.
function showRatingSheet(title, bodyHtml, actions) {
  let sheet = document.getElementById('rating-sheet');
  if (!sheet) {
    document.body.insertAdjacentHTML('beforeend', '<dialog class="rating-sheet" id="rating-sheet" tabindex="-1" aria-labelledby="rating-sheet-title"><h2 class="rating-sheet__title" id="rating-sheet-title"></h2><div class="rating-sheet__stars"></div><div class="rating-sheet__actions"></div></dialog>');
    sheet = document.getElementById('rating-sheet');
    sheet.addEventListener('close', handleRatingSheetClose);
  }
  sheet.querySelector('.rating-sheet__actions').innerHTML = [
    ...actions, { label: 'Close', attributes: { 'data-close-rating-sheet': '1' } },
  ].map((action) => ButtonComponent.renderButton(action)).join('');
  sheet.querySelector('.rating-sheet__title').textContent = title;
  sheet.querySelector('.rating-sheet__stars').innerHTML = bodyHtml;
  sheet.showModal();
  window.history.pushState({ ...window.history.state, ratingSheet: true }, '');
  ratingSheetHistoryOpen = true;
  sheet.focus();
}

function openRatingSheet(row) {
  const { ratingAlbum, ratingTrack, ratingTitle } = row.dataset;
  showRatingSheet(ratingTitle || (ratingAlbum ? 'Album rating' : 'Song rating'), buildGalleryRatingHtml({
    value: Number(row.dataset.ratingValue) || 0,
    maximum: Number(row.dataset.ratingMaximum),
    label: ratingAlbum ? 'Album rating' : 'Song rating',
    interactive: true,
    dataAttributes: ratingAlbum ? { 'rating-album': ratingAlbum } : { 'rating-track': ratingTrack },
  }), [{ label: 'Clear rating', attributes: { 'data-clear-rating': '1' } }]);
}

// A narrow track table has room for one field between the title and Love; each person picks which.
// Until they do, it is everyone's listens, or their own plays where the listens are switched off.
const TRACK_TABLE_FIELD_STORAGE_KEY = 'albumhaven.trackTableField.v1';
const TRACK_TABLE_FIELDS = [['plays', 'My plays'], ['listens', 'Last.fm listens'], ['popularity', 'Popularity'], ['rating', 'Rating'], ['none', 'Nothing extra']];
// Everyone's Last.fm listens show (songs, albums, artists) unless this device switched them off.
const TRACK_LISTENS_STORAGE_KEY = 'albumhaven.trackTableListens.v1';

function showsTrackListens() {
  return getLocalStorageItem(TRACK_LISTENS_STORAGE_KEY) !== 'off';
}

// The 0-100 popularity is an extra column, off until this device asks for it.
const TRACK_POPULARITY_STORAGE_KEY = 'albumhaven.trackTablePopularity.v1';

function wantsTrackPopularity() {
  return getLocalStorageItem(TRACK_POPULARITY_STORAGE_KEY) === 'on';
}

function showsTrackPopularity() {
  return showsTrackListens() && wantsTrackPopularity();
}

function setTrackPopularityShown(shown) {
  setLocalStorageItem(TRACK_POPULARITY_STORAGE_KEY, shown ? 'on' : 'off');
  showTrackPopularityColumn();
}

function showTrackPopularityColumn() {
  document.querySelectorAll('.album-track-table[data-track-preference-columns]').forEach((table) => {
    table.toggleAttribute('data-track-popularity', showsTrackPopularity());
  });
  showTrackTableField();
}

function setTrackListensShown(shown) {
  setLocalStorageItem(TRACK_LISTENS_STORAGE_KEY, shown ? 'on' : 'off');
  document.querySelectorAll('.album-track-table[data-track-preference-columns]').forEach((table) => {
    table.toggleAttribute('data-track-listens', shown);
  });
  showTrackPopularityColumn();
  document.querySelectorAll('[data-album-listens]').forEach((place) => { place.hidden = !shown; });
  document.querySelectorAll('[data-gallery-listens]').forEach((element) => {
    element.innerHTML = galleryListensText(element.dataset.galleryListens, element.dataset.listensKey);
  });
}

// --- Everyone's listens on album cards and artist headers ------------------------------------------------------

// A card or header draws the number this page already knows, or an empty place and asks: keys asked for within a
// moment go out as one request, after the gallery is drawn. Numbers change daily, so a page keeps what it read.
const GALLERY_LISTENS_DELAY_MS = 150;
const GALLERY_LISTENS_MOST_KEYS = 100;
const galleryListens = { known: new Map(), wanted: new Set(), timer: null, available: true };

function formatShortListens(plays) {
  return Number(plays).toLocaleString('en-US', { notation: 'compact', maximumSignificantDigits: 3 });
}

function galleryListensText(kind, key) {
  if (!key || !galleryListens.available || !showsTrackListens()) return '';
  const id = `${kind}:${key}`;
  if (!galleryListens.known.has(id)) {
    galleryListens.wanted.add(id);
    galleryListens.timer ??= setTimeout(loadGalleryListens, GALLERY_LISTENS_DELAY_MS);
    return '';
  }
  const number = galleryListens.known.get(id);
  if (!number?.plays) return '';
  const about = number.estimated ? '~' : '';
  const note = hoverNoteAttributes(`${about}${Number(number.plays).toLocaleString('en-US')} listens by everyone on Last.fm${number.estimated ? ' (estimated from its songs)' : ''}`);
  const text = `${about}${formatShortListens(number.plays)}<span class="gallery-listens__word"> listens</span>`;
  const pages = kind === 'artist' ? number.pages || [] : [];
  if (!pages.length) return `<span class="gallery-listens__number"${note}>${LASTFM_MARK_HTML}${text}</span>`;
  // An artist's number leads to where it was read: its page on Last.fm, or the list of them when there are several.
  return pages.length === 1
    ? `<a class="gallery-listens__link" href="${lastfmArtistUrl(pages[0])}" target="_blank" rel="noopener noreferrer"${note}>${LASTFM_MARK_HTML}${text}</a>`
    : `<button type="button" class="gallery-listens__link" data-lastfm-pages="${escapeHtml(key)}"${note}>${LASTFM_MARK_HTML}${text}</button>`;
}

// Last.fm writes a name into its address with "+" for a space and everything else encoded.
function lastfmArtistUrl(name) {
  return `https://www.last.fm/music/${encodeURIComponent(name).replace(/%20/g, '+')}`;
}

function openLastfmPages(button) {
  const key = button.getAttribute('data-lastfm-pages');
  const pages = galleryListens.known.get(`artist:${key}`)?.pages || [];
  openFloatingWindow({
    title: `${key} on Last.fm`,
    anchor: button,
    bodyHtml: `<div class="gallery-listens__pages">${pages.map((name) => `<a class="gallery-listens__link" href="${lastfmArtistUrl(name)}" target="_blank" rel="noopener noreferrer">${LASTFM_MARK_HTML}${escapeHtml(name)}</a>`).join('')}</div>`,
  });
}

// Last.fm's numbers of these albums changed: the cards and headers on screen ask again and keep what they show until
// the answer; the open album, when it is one of them, is completed in place.
function refreshLastfmNumbers(albumKeys) {
  galleryListens.known.clear();
  document.querySelectorAll('[data-gallery-listens]').forEach(({ dataset }) => {
    galleryListensText(dataset.galleryListens, dataset.listensKey);
  });
  if (!albumKeys.length) return;
  invalidateAllHydratedTrackModalAlbumDetails(0, albumKeys);
  const open = state.modalReleases?.[state.modalReleaseIndex];
  if (open && albumKeys.includes(String(getAlbumRequestKey(open) || ''))) {
    void refreshOpenTrackModalAfterInventoryMutation().catch((error) => {
      console.error('[AlbumHaven][LiveEvents] Failed to refresh the open album.', error);
    });
  }
}

// The artist or album just opened is brought up to date from Last.fm in the background; its new numbers arrive as a live
// event. Drawing the same place again is no visit.
const lastfmVisits = { artist: '', album_id: 0 };
// Said once the place is drawn, and not at all when it was left before that: the visit never competes with the
// requests that open it.
const LASTFM_VISIT_NOTE_MS = 1500;
const lastfmVisitTimers = {};

function noteLastfmVisit(kind, value) {
  if (lastfmVisits[kind] === value) return;
  lastfmVisits[kind] = value;
  clearTimeout(lastfmVisitTimers[kind]);
  // An album also has your own plays and loves, whatever else is shown.
  if (!value || (kind !== 'album_id' && (!galleryListens.available || !showsTrackListens()))) return;
  // Without an answer the stored numbers stay; the background schedule reads the artist in its turn.
  lastfmVisitTimers[kind] = setTimeout(() => {
    fetch('/lastfm-listens/visit', preferenceRequest({ [kind]: value })).catch(() => {});
  }, LASTFM_VISIT_NOTE_MS);
}

// The app was opened, or is looked at again: your new plays and loves are read now, not at the next five-minute turn.
// The server reads at most once in half a minute, however often this asks.
function noteAppOpened() {
  if (document.visibilityState === 'hidden') return;
  fetch('/lastfm-listens/visit', preferenceRequest({ app: true })).catch(() => {});
}

// Never at the moment the app opens or comes back: the page first shows what plays now.
const APP_OPENED_NOTE_MS = 5000;
let appOpenedTimer = null;
function noteAppOpenedSoon() {
  clearTimeout(appOpenedTimer);
  appOpenedTimer = document.visibilityState === 'hidden' ? null : setTimeout(noteAppOpened, APP_OPENED_NOTE_MS);
}

// A reconnect does not say which numbers changed while the page was away: all are read again, once the return is drawn.
let staleNumbersTimer = null;
function refreshLastfmNumbersSoon() {
  clearTimeout(staleNumbersTimer);
  staleNumbersTimer = setTimeout(() => refreshLastfmNumbers([]), APP_OPENED_NOTE_MS);
}

async function loadGalleryListens() {
  galleryListens.timer = null;
  const asked = [...galleryListens.wanted].slice(0, GALLERY_LISTENS_MOST_KEYS);
  asked.forEach((id) => galleryListens.wanted.delete(id));
  if (!asked.length) return;
  const query = new URLSearchParams();
  for (const id of asked) query.append(id.slice(0, id.indexOf(':')), id.slice(id.indexOf(':') + 1));
  try {
    const response = await fetch(`/lastfm-listens?${query}`, { headers: { Accept: 'application/json' } });
    if (!response.ok) return;
    const answer = await response.json();
    galleryListens.available = answer.available !== false;
    for (const id of asked) {
      const kind = id.slice(0, id.indexOf(':'));
      galleryListens.known.set(id, answer[`${kind}s`]?.[id.slice(kind.length + 1)] || null);
    }
  } catch (_error) {
    // The places stay empty; a card or header drawn later asks again.
    return;
  }
  const read = new Set(asked);
  document.querySelectorAll('[data-gallery-listens]').forEach((element) => {
    const { galleryListens: kind, listensKey } = element.dataset;
    if (read.has(`${kind}:${listensKey}`)) element.innerHTML = galleryListensText(kind, listensKey);
  });
  if (galleryListens.wanted.size) galleryListens.timer ??= setTimeout(loadGalleryListens, GALLERY_LISTENS_DELAY_MS);
}

function shownTrackTableFields() {
  const shown = { listens: showsTrackListens(), popularity: showsTrackPopularity() };
  return TRACK_TABLE_FIELDS.filter(([field]) => shown[field] !== false);
}

function trackTableField() {
  const saved = getLocalStorageItem(TRACK_TABLE_FIELD_STORAGE_KEY);
  if (shownTrackTableFields().some(([field]) => field === saved)) return saved;
  return showsTrackListens() ? 'listens' : 'plays';
}

function trackTableFieldLabel() {
  return TRACK_TABLE_FIELDS.find(([field]) => field === trackTableField())[1];
}

// The shared dropdown: its field above the table, its menu anchored under the field.
const TRACK_FIELD_MENU_ID = 'track-field-menu';

function buildTrackFieldButtonHtml() {
  return `<div class="ui-dropdown-control ui-dropdown-control--small album-track-table__field"><input type="text" value="${escapeHtml(trackTableFieldLabel())}" readonly role="combobox" aria-label="Show in the track list" aria-haspopup="menu" aria-controls="${TRACK_FIELD_MENU_ID}" aria-expanded="false" autocomplete="off" data-open-track-field-menu></div>`;
}

function openTrackFieldMenu(anchor) {
  let menu = document.getElementById(TRACK_FIELD_MENU_ID);
  if (!menu) {
    menu = document.createElement('div');
    menu.id = TRACK_FIELD_MENU_ID;
    menu.className = 'gallery-anchored-menu';
    menu.setAttribute('role', 'menu');
    menu.setAttribute('aria-label', 'Show in the track list');
    menu.hidden = true;
    document.body.append(menu);
  }
  const chosen = trackTableField();
  menu.innerHTML = shownTrackTableFields().map(([field, label]) => `<button class="gallery-menu-action" type="button" role="menuitemradio" aria-checked="${field === chosen}" data-track-field-choice="${field}">${escapeHtml(label)}</button>`).join('');
  openGalleryMainSurface('track-field', anchor, menu);
}

function chooseTrackTableField(field) {
  setLocalStorageItem(TRACK_TABLE_FIELD_STORAGE_KEY, field);
  showTrackTableField();
}

function showTrackTableField() {
  const field = trackTableField();
  document.querySelectorAll('.album-track-table[data-track-field]').forEach((table) => {
    table.dataset.trackField = field;
  });
  document.querySelectorAll('[data-open-track-field-menu]').forEach((input) => {
    input.value = trackTableFieldLabel();
  });
}

// Capture phase: a pick must not also open the album, play the song or select its row.
function handlePreferenceClick(event) {
  const target = event.target;
  const pages = target.closest?.('[data-lastfm-pages]');
  if (pages) { openLastfmPages(pages); return; }
  const sorts = target.closest?.('.album-track-table[data-track-preference-columns] [role="columnheader"]');
  if (sorts) { sortAlbumTrackTable(sorts); return; }
  const love = target.closest?.('button[data-love-track]');
  const star = target.closest?.('.rating-row.is-interactive [data-rating-choice]');
  const open = target.closest?.('[data-open-rating-sheet]');
  const sheet = target.closest?.('#rating-sheet');
  const row = (star || open)?.closest('.rating-row');
  const fields = target.closest?.('[data-open-track-field-menu]');
  const field = target.closest?.('[data-track-field-choice]');
  const difference = target.closest?.('[data-love-difference]');
  if (!love && !difference) hideLoveDifference();
  if (!love && !row && !sheet && !fields && !field && !difference) return;
  event.preventDefault();
  event.stopPropagation();
  if (difference) {
    chooseLoveDifference(difference.dataset.loveDifference);
  } else if (love) {
    cycleTrackLove(love);
  } else if (fields) {
    openTrackFieldMenu(fields);
  } else if (field) {
    chooseTrackTableField(field.dataset.trackFieldChoice);
    closeGalleryMainSurface(true);
  } else if (open || (star && !sheet && usesMobilePageLayout())) {
    openRatingSheet(row);
  } else if (star) {
    const choice = Number(star.dataset.ratingChoice);
    setRating(row, choice === Number(row.dataset.ratingValue) ? 0 : choice);
    sheet?.close();
  } else if (target.closest('[data-clear-rating]')) {
    setRating(sheet.querySelector('.rating-row'), 0);
    sheet.close();
  } else if (target === sheet || target.closest('[data-close-rating-sheet]')) {
    sheet.close();
  }
}

function handlePreferenceDoubleClick(event) {
  if (event.target.closest?.('.rating-row.is-interactive, [data-love-track]')) event.stopPropagation();
}

function handlePreferenceKeydown(event) {
  if (event.ctrlKey || event.metaKey || event.altKey) return;
  if (handleLoveDifferenceKeydown(event)) {
    event.preventDefault();
    event.stopPropagation();
    return;
  }
  const row = event.target.closest?.('.stars[role="slider"]')?.closest('.rating-row');
  if (!row) return;
  const next = ratingFromKey(event.key, Number(row.dataset.ratingValue) || 0, Number(row.dataset.ratingMaximum));
  if (next === null) return;
  event.preventDefault();
  event.stopPropagation();
  setRating(row, next);
}

function initRatingsAndLove() {
  document.addEventListener('click', handlePreferenceClick, true);
  document.addEventListener('dblclick', handlePreferenceDoubleClick, true);
  document.addEventListener('keydown', handlePreferenceKeydown, true);
  // Hover and focus open the note of a love that differs from Last.fm; a long press does on a touch screen.
  for (const type of ['mouseover', 'mouseout', 'focusin', 'focusout']) {
    document.addEventListener(type, handleLoveDifferenceReach);
  }
  document.addEventListener('contextmenu', (event) => {
    const heart = event.target.closest?.(LOVE_NOTE_HEARTS);
    if (!heart) return;
    event.preventDefault();
    showLoveDifference(heart);
  });
  document.addEventListener('scroll', hideLoveDifference, true);
  document.addEventListener('visibilitychange', noteAppOpenedSoon);
  noteAppOpenedSoon();
  // Made once, so showing it on hover only fills and places it.
  document.body.insertAdjacentHTML('beforeend', `<div class="love-difference" id="love-difference" role="group" aria-label="Love differs from Last.fm" hidden><p class="love-difference__note"></p><div class="love-difference__actions">${
      ButtonComponent.renderButton({ label: 'Love back on Last.fm', size: 'small', attributes: { 'data-love-difference': 'send' } })
    }${ButtonComponent.renderButton({ label: 'Unlove here', size: 'small', attributes: { 'data-love-difference': 'off' } })}</div></div>`);
}
