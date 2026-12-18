// How far an edit goes against MusicBrainz, for each keystroke in Edit Tags (Delivery 2,
// three levels for artist names). The server's answer is musicbrainz_tag_warnings.py;
// tests/fixtures/musicbrainz/tag-warning-cases.json holds the two together. No request, and
// work linear in the length of the one value being typed.
(function (scope) {
  'use strict';

  const MAX_LETTERS = 3;
  const TITLE_EDITS = 2;
  const SUFFIX = /\s*([([][^)\]]*[)\]]|\s-\s.*)$/;

  const comparable = (value) => String(value ?? '').normalize('NFC')
    .replace(/[’‘ʼ`´]/g, "'")
    .replace(/[“”„]/g, '"')
    .replace(/[–—‐‑]/g, '-')
    .replace(/…/g, '...');
  const unaccented = (text) => text.normalize('NFKD').replace(/\p{M}/gu, '');
  const folded = (text) => text.toLowerCase().replace(/ß/g, 'ss');
  const plainLetters = (text) => folded(unaccented(text)).replace(/[^\p{L}\p{N}]+/gu, '');

  // The edits between two texts, or limit + 1 once they are further apart than that.
  function editDistance(left, right, limit) {
    const a = [...left];
    const b = [...right];
    const beyond = limit + 1;
    if (Math.abs(a.length - b.length) > limit) return beyond;
    let previous = new Map();
    for (let column = 0; column <= Math.min(b.length, limit); column += 1) previous.set(column, column);
    for (let row = 1; row <= a.length; row += 1) {
      const current = new Map();
      let best = beyond;
      for (let column = Math.max(0, row - limit); column <= Math.min(b.length, row + limit); column += 1) {
        const cost = column === 0 ? row : Math.min(
          beyond,
          (previous.get(column) ?? beyond) + 1,
          (current.get(column - 1) ?? beyond) + 1,
          (previous.get(column - 1) ?? beyond) + (a[row - 1] === b[column - 1] ? 0 : 1),
        );
        current.set(column, cost);
        best = Math.min(best, cost);
      }
      if (best > limit) return beyond;
      previous = current;
    }
    return previous.get(b.length) ?? beyond;
  }

  function withoutSuffixes(text) {
    let previous = null;
    let result = text;
    while (previous !== result) {
      previous = result;
      result = result.replace(SUFFIX, '').trim();
    }
    return result;
  }

  function titleKind(mine, theirs) {
    if (folded(mine) === folded(theirs) || plainLetters(mine) === plainLetters(theirs)) return 'near';
    const stripped = withoutSuffixes(mine);
    if (stripped && folded(stripped) === folded(withoutSuffixes(theirs))) return 'edition';
    return editDistance(plainLetters(mine), plainLetters(theirs), TITLE_EDITS) <= TITLE_EDITS ? 'near' : 'different';
  }

  // Letters between two artist names that are near; null when they are not.
  function artistLetters(mine, theirs) {
    const left = plainLetters(mine);
    const right = plainLetters(theirs);
    if (left === right) return 0;
    const words = (text) => unaccented(text).split(/\s+/).map(plainLetters).filter(Boolean);
    const myWords = words(mine);
    const theirWords = words(theirs);
    if (myWords.length !== theirWords.length) return null;
    for (let index = 0; index < theirWords.length; index += 1) {
      const allowed = Math.max(1, Math.min(MAX_LETTERS, Math.floor([...theirWords[index]].length / 2)));
      if (editDistance(myWords[index], theirWords[index], allowed) > allowed) return null;
    }
    const letters = editDistance(left, right, MAX_LETTERS);
    return letters <= 1 || (letters <= MAX_LETTERS && letters * 2 <= [...right].length) ? letters : null;
  }

  function assess(field, value, musicbrainz) {
    const mine = comparable(value);
    const theirs = comparable(musicbrainz);
    if (!theirs.trim() || mine === theirs) return { level: 'same', confirm: false };
    // Symbols alone have no letters to be near on.
    if (!plainLetters(mine) && !plainLetters(theirs)) {
      return { level: 'panel', confirm: field === 'album' || field === 'album_artist' };
    }
    if (field === 'album' || field === 'title') {
      const kind = titleKind(mine, theirs);
      return { level: kind === 'near' ? 'hint' : 'panel', confirm: field === 'album' && kind === 'different' };
    }
    const letters = artistLetters(mine, theirs);
    return {
      level: letters === null ? 'panel' : 'hint',
      confirm: field === 'album_artist' && (letters === null || letters > 1),
    };
  }

  const api = Object.freeze({
    assess,
    warningLevel: (field, value, musicbrainz) => assess(field, value, musicbrainz).level,
    asksFirst: (field, value, musicbrainz) => assess(field, value, musicbrainz).confirm,
  });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else scope.AlbumHavenTagWarnings = api;
}(typeof window === 'undefined' ? globalThis : window));
