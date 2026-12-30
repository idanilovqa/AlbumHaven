// An artist's stored biography in the Artist info panel (Delivery 7), always with its source, licence and date.
// Read when the panel opens; the server asks no provider for it.
let artistBiography = { artist: '', biography: null };
let artistBiographyAsked = '';
// The request under way: a panel opened again before the answer asks once.
let artistBiographyRequest = { artist: '', answer: null };

function storedArtistBiography(artist) {
  return artistBiography.artist === artist ? artistBiography.biography : null;
}

function buildArtistBiographySourceHtml(artist) {
  const biography = storedArtistBiography(artist);
  if (!biography) return '';
  const link = ButtonComponent.renderExternalServiceLink({
    service: biography.source, href: biography.url, subject: biography.title,
    text: `${biography.title}${biography.source === 'wikipedia' ? ' on Wikipedia' : ' on Discogs'}`,
  });
  const license = /^https:\/\/creativecommons\.org\/[a-z0-9./-]+$/.test(biography.license_url)
    ? `<a class="ui-text-link ui-text-link--underlined" href="${escapeHtml(biography.license_url)}" target="_blank" rel="noopener noreferrer license">${escapeHtml(biography.license)}</a>`
    : escapeHtml(biography.license);
  const read = new Date(biography.read_at);
  const date = Number.isNaN(read.getTime()) ? ''
    : ` · read ${escapeHtml(read.toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' }))}`;
  return `<p class="artist-info-overlay__source ui-external-link-list" data-artist-biography-source><span>Biography:</span>${link}<span>${license}${date}</span></p>`;
}

// Resolves to whether there is something new to show; a failure leaves the panel as it is and is asked again.
function loadArtistBiography(artist) {
  if (!artist) return Promise.resolve(false);
  artistBiographyAsked = artist;
  // An artist without a text is asked again: the text may have been stored since.
  if (artistBiography.artist === artist && artistBiography.biography) return Promise.resolve(false);
  if (artistBiographyRequest.artist === artist) return artistBiographyRequest.answer;
  const answer = fetchArtistBiography(artist).finally(() => {
    if (artistBiographyRequest.answer === answer) artistBiographyRequest = { artist: '', answer: null };
  });
  artistBiographyRequest = { artist, answer };
  return answer;
}

async function fetchArtistBiography(artist) {
  try {
    const response = await fetch(`/api/artists/biography?artist=${encodeURIComponent(artist)}`,
      { headers: { Accept: 'application/json' } });
    if (!response.ok) return false;
    const { biography } = await response.json();
    // A panel opened meanwhile owns the biography; this late answer must not replace it.
    if (artistBiographyAsked !== artist) return false;
    artistBiography = { artist, biography };
  } catch {
    return false;
  }
  return Boolean(artistBiography.biography);
}
