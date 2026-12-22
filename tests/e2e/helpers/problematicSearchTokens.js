// Search words chosen from the list the user can see (titles and artist lines), so a scenario names matches it
// can check without knowing the generated library in advance.

const WORD = /[\p{L}\p{N}]{4,}/gu;
// A few rows: all of them fit on one screen of the list, so a partial answer would be seen.
const OFF_PAGE_MAX_ROWS = 10;

function wordsOf(item) {
  return new Set(`${item.title} ${item.meta}`.toLocaleLowerCase().match(WORD) || []);
}

// Index of every word to the list positions of the rows that show it.
function indexWords(items) {
  const positions = new Map();
  items.forEach((item, index) => {
    for (const word of wordsOf(item)) {
      if (!positions.has(word)) positions.set(word, []);
      positions.get(word).push(index);
    }
  });
  return positions;
}

export function rowsShowingWord(items, word) {
  const needle = String(word).toLocaleLowerCase();
  return items.filter((item) => `${item.title} ${item.meta}`.toLocaleLowerCase().includes(needle));
}

// What a user types to find rows by what they show: whole words of one line (its title or its artist line), the
// last one possibly typed only in part ("album 68" while typing "Album 680"). Four characters at least.
function typedPhrases(items) {
  const phrases = new Set();
  for (const item of items) {
    for (const line of [item.title, item.meta]) {
      const words = String(line || '').toLocaleLowerCase().match(/[\p{L}\p{N}]+/gu) || [];
      words.forEach((_, start) => {
        for (let end = start; end < words.length; end += 1) {
          const lead = words.slice(start, end).join(' ');
          for (let typed = 1; typed <= words[end].length; typed += 1) {
            const phrase = `${lead}${lead ? ' ' : ''}${words[end].slice(0, typed)}`;
            if (phrase.length >= 4) phrases.add(phrase);
          }
        }
      });
    }
  }
  return phrases;
}

// offPage: what a user types to find only rows beyond the first page, a few of them (no more than a screenful),
// as late in the list as possible. A library whose single words each name one row or many (generated
// "Album 680"-style names) still has one: a partly typed number names its few neighbours.
// manyPages: the word most rows show, more than one page of them.
export function chooseProblematicSearchWords(items, { pageSize }) {
  const positions = indexWords(items);
  const texts = items.map((item) => `${item.title} ${item.meta}`.toLocaleLowerCase());
  const offPage = [...typedPhrases(items)]
    .map((phrase) => [phrase, texts.flatMap((text, index) => (text.includes(phrase) ? [index] : []))])
    .filter(([, at]) => at.length >= 2 && at.length <= OFF_PAGE_MAX_ROWS && at[0] >= pageSize)
    .sort(([leftPhrase, left], [rightPhrase, right]) => (
      right[0] - left[0] || right.length - left.length || leftPhrase.localeCompare(rightPhrase)))[0]?.[0] || '';
  const manyPages = [...positions.entries()]
    .filter(([, at]) => at.length > pageSize)
    .sort(([, left], [, right]) => right.length - left.length)[0]?.[0] || '';
  return { offPage, manyPages };
}

// A word some rows of a filtered subset show and some rows outside it show too, so a search under the filter
// can only be answered by honouring both.
export function chooseWordAcrossSubset(items, subsetKeys) {
  const subset = new Set(subsetKeys);
  const positions = indexWords(items);
  return [...positions.entries()]
    .map(([word, at]) => ({
      word,
      inside: at.filter((index) => subset.has(items[index].key)).length,
      outside: at.filter((index) => !subset.has(items[index].key)).length,
    }))
    .filter(({ inside, outside }) => inside >= 1 && inside <= 20 && outside >= 1)
    .sort((left, right) => right.inside - left.inside)[0]?.word || '';
}
