// Search words chosen from the list the user can see (titles and artist lines), so a scenario names matches it
// can check without knowing the generated library in advance.

const WORD = /[\p{L}\p{N}]{4,}/gu;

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

// offPage: a word only rows beyond the first page show, a few of them, as late in the list as possible.
// manyPages: the word most rows show, more than one page of them.
export function chooseProblematicSearchWords(items, { pageSize }) {
  const positions = indexWords(items);
  const offPage = [...positions.entries()]
    .filter(([, at]) => at.length >= 2 && at.length <= 8 && Math.min(...at) >= pageSize)
    .sort(([, left], [, right]) => Math.min(...right) - Math.min(...left))[0]?.[0] || '';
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
