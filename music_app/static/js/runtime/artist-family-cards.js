// Why each artist is in the Artist Family panel, and the related artists the library has no albums of (Delivery 7).
// The server names them all in view.artist_family; without it there is no family to show.
// A row is the cover, the name and the count, and one line: who connects the artist and how, with the years that
// are known, then, for a band that shows fewer albums than it has, how many. The line is cut when long; the
// HoverLabel shows it whole. The evidence and the source of a link stay with the server; nothing shows them.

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

function familyRowDetail(card) {
  const line = [
    ...(card.reasons || []),
    // The server gives the two counts only for a band that shows fewer albums than it has.
    card.albums_total ? `On ${card.albums_on} of ${card.albums_total} albums` : '',
  ].filter(Boolean).join(' · ');
  return line ? [line] : [];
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
  return { detail: familyRowDetail(card) };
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
      detail: familyRowDetail(card),
      static: true,
      className: 'artist-family-panel__artist',
      clipText: true,
      partClasses: { label: 'artist-family-panel__name' },
      dataAttributes: { 'gallery-family-other': card.key },
      // A member with no artist of their own is still on albums of the library: their page shows those.
      trailingHtml: (card.albums_page ? ButtonComponent.renderButton({ label: 'Albums', className: 'ui-text-link ui-text-link--underlined',
        title: `Show the albums ${card.name} is on`, attributes: { 'data-open-artist': card.name } }) : '')
        + ['musicbrainz', 'discogs'].map((service) => ButtonComponent.renderExternalServiceLink({
        service, href: card[`${service}_url`], subject: card.name, variant: 'icon',
      })).join(''),
    })).join('') : '');
  const notes = [
    family.pending ? 'Some of this family is still being looked up.' : '',
    family.cut ? 'This family is larger than the list. The rest is on MusicBrainz.' : '',
  ].filter(Boolean).map((message) => buildOnPageAlertHtml({ severity: 'info', role: 'status', message })).join('');
  // A band more members connect comes first; the sort keeps the server's order among equals.
  const remote = others.filter((card) => !card.in_library)
    .map((card) => ({ card, connections: (card.reasons || []).length }))
    .sort((left, right) => right.connections - left.connections)
    .map(({ card }) => card);
  return section('In your library, no albums in this view', others.filter((card) => card.in_library))
    + section('Not in your library', remote) + notes;
}
