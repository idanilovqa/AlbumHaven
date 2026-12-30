// Why each artist is in the Artist Family panel, and the related artists the library has no albums of (Delivery 7).
// The server names them all in view.artist_family; without it there is no family to show.
const FAMILY_SOURCE_NAMES = { musicbrainz: 'MusicBrainz', discogs: 'Discogs', manual: '' };
// A busy musician's reasons are cut in the row; its tooltip names them all.
const FAMILY_REASONS_SHOWN = 3;

function galleryArtistFamily(view = state.view) {
  const family = view?.artist_family;
  // A payload that leaves the family out keeps the last one, which may be another artist's.
  return family && family.artist === String(view.selected_artist || '').trim() ? family : null;
}

// What the family panel compares to know whether to draw again: short, and worked out once per family the server
// sent, not on every update of the page's chrome. A busy musician's family is hundreds of cards.
const galleryArtistFamilySignatures = new WeakMap();

function galleryArtistFamilySignature(family = galleryArtistFamily()) {
  if (!family) return '';
  let signature = galleryArtistFamilySignatures.get(family);
  if (signature === undefined) {
    const text = JSON.stringify(family);
    let hash = 0;
    for (let index = 0; index < text.length; index += 1) hash = (Math.imul(hash, 31) + text.charCodeAt(index)) | 0;
    signature = `${text.length}:${hash}`;
    galleryArtistFamilySignatures.set(family, signature);
  }
  return signature;
}

function familyCardLines(card) {
  const source = FAMILY_SOURCE_NAMES[card.source];
  return {
    reasons: card.reasons || [],
    notes: [
      (card.missing || []).length ? `Incomplete evidence: ${card.missing.join('; ')}` : '',
      source ? `Source: ${source}` : '',
    ].filter(Boolean),
  };
}

function familyCardDetail(card) {
  const { reasons, notes } = familyCardLines(card);
  const more = reasons.length - FAMILY_REASONS_SHOWN;
  return [[...reasons.slice(0, FAMILY_REASONS_SHOWN), more > 0 ? `and ${more} more` : ''].filter(Boolean).join(' · '), ...notes];
}

function familyCardTitle(card) {
  const { reasons, notes } = familyCardLines(card);
  return [familyCardName(card), ...reasons, ...notes].join('\n');
}

function familyCardName(card) {
  return [card.name, card.latin_name ? `(${card.latin_name})` : '', card.disambiguation ? `(${card.disambiguation})` : '']
    .filter(Boolean).join(' ');
}

// What a local artist's pill adds: why it is there. A second spelling of one artist says whose it is.
function galleryFamilyPillConfig(artist) {
  const card = (galleryArtistFamily()?.cards || []).find((item) => item.artists.includes(artist));
  if (!card) return {};
  if (card.artists[0] !== artist) return { detail: [`The same artist as ${card.artists[0]}`] };
  return { detail: familyCardDetail(card), title: familyCardTitle(card) };
}

// The cards without a pill: artists not in the library, and those with no album in this view. Not selectable: the
// gallery shows local albums only. A person who is on albums of the library's bands has a link to those.
function buildGalleryFamilyOtherCardsHtml() {
  const family = galleryArtistFamily();
  if (!family) return '';
  const others = (family.cards || []).filter((card) => !card.artists.length);
  const section = (title, cards) => (cards.length
    ? buildUtilitySectionHeading(title) + cards.map((card) => buildFilterPillHtml({
      label: familyCardName(card),
      title: familyCardTitle(card),
      detail: familyCardDetail(card),
      static: true,
      className: 'artist-family-panel__artist has-reasons',
      partClasses: { label: 'artist-family-panel__name' },
      dataAttributes: { 'gallery-family-other': card.key },
      // A member with no artist of their own is still on albums of the library: their page shows those.
      trailingHtml: (card.albums_page ? ButtonComponent.renderButton({ label: 'Albums', className: 'ui-text-link',
        title: `Show the albums ${card.name} is on`, attributes: { 'data-open-artist': card.name } }) : '')
        + ['musicbrainz', 'discogs'].map((service) => ButtonComponent.renderExternalServiceLink({
        service, href: card[`${service}_url`], subject: card.name, variant: 'icon',
      })).join(''),
    })).join('') : '');
  const notes = [
    family.pending ? 'Some of this family is still being looked up.' : '',
    family.cut ? 'This family is larger than the list. The rest is on MusicBrainz.' : '',
  ].filter(Boolean).map((note) => `<p class="artist-family-panel__note">${escapeHtml(note)}</p>`).join('');
  return section('In your library, no albums in this view', others.filter((card) => card.in_library))
    + section('Not in your library', others.filter((card) => !card.in_library)) + notes;
}
