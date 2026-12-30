// The parts every Problematic Files detail shares (and Song info's "Correct the recording"), written once: the
// evidence chips of a suggestion, the list of suggested links to pick from, the field to connect a link by hand,
// the line of searches, and what was looked at. Each is built from the app's own components (status badges, the
// compact data table, the search field, the service links); a detail passes data and never draws these itself.

// What a hand-connected link may be, by kind: the service whose page it opens and the pages a pasted address may name.
const DETAIL_LINK_KINDS = {
  'musicbrainz-album': { service: 'musicbrainz', pages: ['release-group', 'release'] },
  'musicbrainz-recording': { service: 'musicbrainz', pages: ['recording'], bare: 'recording' },
  'musicbrainz-artist': { service: 'musicbrainz', pages: ['artist'], bare: 'artist' },
  'discogs-release': { service: 'discogs', pages: ['release'] },
  'discogs-artist': { service: 'discogs', pages: ['artist'] },
};
const DETAIL_MBID = '[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}';

// The page a typed or pasted value names, as its address, or '' while it names none of the kind's pages. A bare
// MusicBrainz ID names a page only for a kind with one page; an album's may be a release or a release group.
function detailLinkUrl(kind, value) {
  const known = DETAIL_LINK_KINDS[kind];
  const text = String(value || '').trim();
  if (!known || !text) return '';
  if (known.service === 'discogs') {
    const found = text.match(new RegExp(`^(?:https?://(?:www\\.)?discogs\\.com/(?:[a-z]{2}/)?(${known.pages.join('|')})/)([1-9][0-9]{0,11})(?:[-/?#].*)?$`, 'i'));
    return found ? `https://www.discogs.com/${found[1].toLowerCase()}/${found[2]}` : '';
  }
  const page = text.match(new RegExp(`^https?://(?:[a-z0-9-]+\\.)?musicbrainz\\.org/(${known.pages.join('|')})/(${DETAIL_MBID})(?:[/?#].*)?$`, 'i'));
  if (page) return `https://musicbrainz.org/${page[1].toLowerCase()}/${page[2].toLowerCase()}`;
  return known.bare && new RegExp(`^${DETAIL_MBID}$`, 'i').test(text) ? `https://musicbrainz.org/${known.bare}/${text.toLowerCase()}` : '';
}

// The chips that say why a suggestion fits ("All 9 lengths", "Artist", "Year"), under their label.
function buildDetailEvidenceHtml(chips) {
  const shown = (Array.isArray(chips) ? chips : []).map((chip) => String(chip || '').trim()).filter(Boolean);
  if (!shown.length) return '';
  return `<span class="utility-detail-evidence"><span class="utility-detail-evidence__label">Evidence</span>${
    shown.map((label) => buildStatusBadgeHtml({ label, size: 'compact' })).join('')}</span>`;
}

// The suggested links of a detail, to pick one from: the app's selectable table. A row: value (what picking it
// names), name, facts (a muted line), evidence (chips), service and url (its page, opened by the service's badge).
// A row is the table's own choice (a radio drawn as the app's selection check) carrying `data-detail-suggestion`;
// the detail's own action (its solid button) applies the picked one.
function buildDetailSuggestedLinksHtml({ id, ariaLabel, inputName, heading = 'Suggested', rows = [], selected = '' }) {
  if (!rows.length) return '';
  return buildCompactDataTable({
    id, ariaLabel, headers: 'visible', density: 'compact', overflow: 'local', mobile: 'stack', frame: 'outline', selection: 'single',
    columns: 'minmax(0,1.4fr) minmax(0,1fr) 44px', actionTrackWidth: '44px',
    columnsConfig: [{ key: 'target', label: heading }, { key: 'evidence', label: 'Evidence', header: 'screen-reader' },
      { key: 'action', label: 'Actions', action: true, header: 'screen-reader' }],
    rows: rows.map((row) => {
      const picked = String(selected) === String(row.value);
      return { key: String(row.value), ariaSelected: picked, className: picked ? 'is-selected' : '', cells: {
        target: buildCompactDataTableChoice({ name: inputName, value: row.value, checked: picked, attributes: { 'data-detail-suggestion': row.value },
          labelHtml: `<span class="musicbrainz-identity-line"><strong>${escapeHtml(row.name || 'Untitled')}</strong>${
            row.facts ? `<span class="musicbrainz-identity-evidence">${escapeHtml(row.facts)}</span>` : ''}</span>` }),
        evidence: buildDetailEvidenceHtml(row.evidence),
        action: row.url ? ButtonComponent.renderExternalServiceLink({ service: row.service || 'musicbrainz', variant: 'icon', href: row.url,
          subject: row.name || '' }) : '',
      } };
    }),
  });
}

// The badge that opens the page a field's value names, in a new tab; nothing while the value names no page.
function detailLinkFieldOpenHtml(kind, value) {
  const url = detailLinkUrl(kind, value);
  return url ? ButtonComponent.renderExternalServiceLink({ service: DETAIL_LINK_KINDS[kind].service, variant: 'icon', href: url, subject: 'the pasted page' }) : '';
}

// "Connect it yourself": the app's link input. `attribute` (a data-* name) marks the input for the detail's own
// handler; the field carries its kind, so syncDetailLinkField can show the open badge once a page is pasted.
function buildDetailLinkFieldHtml({ id, kind, label, placeholder = 'Paste an ID or a link', value = '', attribute, helper = '', error = false, disabled = false }) {
  if (!DETAIL_LINK_KINDS[kind]) throw new TypeError('Unknown link kind.');
  if (!/^data-[a-z][a-z0-9-]*$/.test(String(attribute || ''))) throw new TypeError('Invalid link field attribute.');
  return `<div class="utility-detail-link-field" data-detail-link-field="${escapeHtml(kind)}">
    <label class="musicbrainz-manual-field-label" for="${escapeHtml(id)}">${escapeHtml(label)}</label>
    <div class="search-field musicbrainz-manual-field"><div class="search-field-control ui-input-action">
      <input id="${escapeHtml(id)}" type="search" autocomplete="off" spellcheck="false" placeholder="${escapeHtml(placeholder)}" value="${escapeHtml(value)}" ${attribute}="1"${disabled ? ' disabled' : ''}>
      <span class="search-field-action" data-detail-link-open>${detailLinkFieldOpenHtml(kind, value)}</span>
    </div></div>
    <div class="musicbrainz-manual-helper${error ? ' is-error' : ''}" role="status" aria-live="polite" data-detail-link-helper>${escapeHtml(helper)}</div>
  </div>`;
}

// After a paste or a keystroke in a link field: its open badge follows what the value names now.
function syncDetailLinkField(input) {
  const field = input?.closest?.('[data-detail-link-field]');
  const open = field?.querySelector?.('[data-detail-link-open]');
  if (!open) return false;
  open.innerHTML = detailLinkFieldOpenHtml(field.getAttribute('data-detail-link-field'), input.value);
  return true;
}

// One query for every search of a detail: the artist and the title, never a year or a file name.
function detailSearchQuery({ artist = '', title = '' } = {}) {
  return [artist, title].map((part) => String(part || '').trim()).filter(Boolean).join(' ');
}

// "Search for it": one click to each service's own search for the artist and title. `type`: what MusicBrainz and
// Discogs search for (an album by default).
function buildDetailSearchLinksHtml({ artist = '', title = '', type = 'album', services = ['musicbrainz', 'discogs', 'google', 'yandex'] } = {}) {
  const query = detailSearchQuery({ artist, title });
  if (!query) return '';
  const links = services.map((service) => ButtonComponent.renderExternalSearchLink({ service, query, type, size: 'large' })).filter(Boolean);
  return links.length ? `<p class="utility-detail-search"><span class="utility-detail-search__label">Search for it:</span><span class="ui-external-link-list">${links.join('')}</span></p>` : '';
}

// "What was looked at": the sources a finding was checked against, in the app's folding section, folded until asked
// for (`open` draws it expanded). An item: label, and optionally detail (a muted line), service and url (its page).
function buildDetailLookedAtHtml(items, { open = false } = {}) {
  const shown = (Array.isArray(items) ? items : []).filter((item) => String(item?.label || '').trim());
  if (!shown.length) return '';
  // Drawn as the app's other folded lists are ("Other editions that fit (3)").
  return buildCompactDataTableDisclosure({ className: 'musicbrainz-info__more utility-detail-looked-at', open,
    summaryHtml: `What was looked at (${shown.length})`,
    contentHtml: `<ul>${shown.map((item) => `<li>${item.url ? ButtonComponent.renderExternalServiceLink({ service: item.service || 'musicbrainz', variant: 'icon', href: item.url, subject: item.label }) : ''}<span>${
      escapeHtml(item.label)}</span>${item.detail ? `<span class="utility-detail-looked-at__detail">${escapeHtml(item.detail)}</span>` : ''}</li>`).join('')}</ul>` });
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = { detailLinkUrl, detailSearchQuery, buildDetailEvidenceHtml, buildDetailSuggestedLinksHtml, buildDetailLinkFieldHtml,
    syncDetailLinkField, buildDetailSearchLinksHtml, buildDetailLookedAtHtml };
}
