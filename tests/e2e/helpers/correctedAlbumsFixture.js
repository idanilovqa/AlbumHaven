// Three albums of one artist, each song as long as its release says (isolatedLibraryApp.py,
// MUSICBRAINZ_CORRECTED_RELEASES), so that each match is a certain one. The tags name the artist with the words in
// another order: the same name, so the change needs no approval.
const TAGGED_ARTIST = 'Pellworth Imre';

export const CORRECTED_ALBUMS = {
  artist: { tagged: TAGGED_ARTIST, released: 'Imre Pellworth' },
  // The release has a longer title, and the album first came out earlier than its tags say.
  together: {
    artist: TAGGED_ARTIST, album: 'Harrow Street', released: 'Harrow Street: The Weir Sessions', year: '2002', original: '1987',
    songs: [['Tallow and Twine', 20], ['Eleven Doors Down', 24], ['The Glazier\'s Boy', 28], ['Kerosene Sunday', 22]],
  },
  // A remix, one word of its title misspelt in the tags: each spelling has a word the other lacks.
  remix: {
    artist: TAGGED_ARTIST, album: 'Salt Almenac', released: 'Salt Almanac', year: '2004', original: '1993',
    songs: [['Ropewalk', 21], ['A Tide Table for Two', 27], ['Brinework', 25], ['Signal from Oster Point', 31]],
  },
  // A re-recording: MusicBrainz lists it beside the first recording of 1991, whose songs have other lengths.
  rerecorded: {
    artist: TAGGED_ARTIST, album: 'Winter Ledger', released: 'Winter Ledger', year: '2011',
    songs: [['Frost on the Tally', 23], ['Seventeen Candles Short', 29], ['The Clerk\'s Refrain', 26], ['Carry the One', 33]],
  },
};
