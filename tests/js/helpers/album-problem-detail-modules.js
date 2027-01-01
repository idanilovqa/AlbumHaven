// The runtime modules that together draw an album's problem detail (buildMusicBrainzAlbumProblemDetail), in the order of
// the page's bundle. A module a new section of that detail needs is added here, for every test that draws it.
module.exports = ['markup-format-helpers', 'alert-components', 'compact-data-table', 'problematic-album-helpers',
  'utility-list-builders', 'problematic-detail-builders', 'album-research', 'discogs-information', 'album-page-link', 'unmatched-album-detail', 'musicbrainz-album-info'];
