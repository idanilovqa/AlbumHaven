// Two albums with spoken bits between their songs, tagged with numbers alone: the first with their own, the second,
// where every other song is one, with their rank among the spoken bits, and with a later edition's year. Their releases
// (isolatedLibraryApp.py, MUSICBRAINZ_SPOKEN_BITS_RELEASES) call each a dialogue, some in Russian. Every song is as
// long as the release says.
const artist = 'Oriel Vantongeren';
export const SPOKEN_BITS = [{
  artist, album: 'The Tollkeeper Broadcast', year: '1998', released: '1998',
  songs: [['[01]', 20], ['Kettle on the Landing', 27], ['[03]', 23], ['Six Umbrellas', 31], ['Switchboard Lullaby', 35]],
  numbers: ['[01]', '[03]'],
}, {
  artist, album: 'Nightwatch Exchange', year: '2006', released: '1998',
  songs: [['[01]', 22], ['Candle for the Ferryman', 28], ['[02]', 19], ['Paper Weathervane', 33], ['[03]', 25],
    ["The Lamplighter's Waltz", 37]],
  numbers: ['[01]', '[02]', '[03]'],
}];
