// An album the fixture MusicBrainz has only under another title (isolatedLibraryApp.py,
// MUSICBRAINZ_OTHER_TITLE_RELEASES): its songs in their order, but two of the files 8 and 9 seconds longer than the
// release says, so that the match is no certain one. The first title lacks its capitals: a change that needs no
// approval on any match.
export const OTHER_TITLE = {
  artist: 'Corvane Hollow', album: 'Copper Sundial', released: 'Night Ferry Almanac', year: '1998',
  release: '0e2e0001-0000-4000-8000-000000000268',
  misspelt: { tagged: 'lamplighter reel', released: 'Lamplighter Reel' },
  songs: [['lamplighter reel', 20], ['Seven Tin Swallows', 33], ['The Orchard Tide', 30], ['Marrow and Pine', 44],
    ['Widow of the Weir', 28], ['Last Boat to Ansgar', 33]],
};
