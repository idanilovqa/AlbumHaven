// Pure checks over frames recorded by the NavigationFrames POM.

const same = (left, right) => JSON.stringify(left) === JSON.stringify(right);

// Frames whose Artist Tree is none of the allowed lists (a partial or reordered tree).
export function framesWithTreeOutside(frames, allowedTrees) {
  return frames.filter(frame => !allowedTrees.some(tree => same(frame.tree, tree)))
    .map(({ at, tree }) => ({ at, tree }));
}

// True when `subset` keeps the order the full list gives its members.
export function keepsOrderOf(subset, fullList) {
  const position = new Map(fullList.map((name, index) => [name, index]));
  const indexes = subset.map(name => position.get(name));
  return indexes.every(index => index !== undefined)
    && indexes.every((index, at) => at === 0 || indexes[at - 1] < index);
}

// The first frame that shows album cards, and every later frame that hides the gallery, shows the
// loader, drops a card that first frame painted, or paints one of its albums again as a new card.
// Cards appended after it (a later section or page) are not a repaint.
export function repaintsAfterFirstPopulatedFrame(frames) {
  const firstIndex = frames.findIndex(frame => frame.cardNodes.length > 0);
  if (firstIndex < 0) return { first: null, repaints: [] };
  const first = frames[firstIndex];
  const nodeByTitle = new Map(first.cardTitles.map((title, index) => [title, first.cardNodes[index]]));
  const repaints = frames.slice(firstIndex + 1).filter(frame => frame.loaderVisible
    || !frame.galleryVisible
    || first.cardNodes.some(node => !frame.cardNodes.includes(node))
    || frame.cardTitles.some((title, index) => nodeByTitle.has(title) && !first.cardNodes.includes(frame.cardNodes[index])))
    .map(({ at, loaderVisible, galleryVisible, cardNodes, cardTitles }) => ({
      at, loaderVisible, galleryVisible, cards: cardNodes.length, cardTitles: cardTitles.slice(0, 6),
    }));
  return { first, repaints };
}

// The artist's section: the one under their name, or the page's only section when it has no header
// (an artist without a family is named by the Gallery bar alone).
export function artistSectionOf(frame, artist) {
  return frame.sections.find(section => section.name === artist)
    || (frame.sections.length === 1 && !frame.sections[0].name ? frame.sections[0] : undefined);
}

// Album titles of the named subsection ("Featured On") and of the artist's own section, per frame.
export function featuredOnViolations(frames, artist, featuredAlbums) {
  const violations = [];
  for (const frame of frames) {
    const section = artistSectionOf(frame, artist);
    if (!section) continue;
    const featuredBlocks = section.blocks.filter(block => block.title === 'Featured On');
    const owned = section.blocks.filter(block => block.title !== 'Featured On').flatMap(block => block.albums);
    const misplaced = owned.filter(album => featuredAlbums.includes(album));
    if (featuredBlocks.length > 1 || misplaced.length) {
      violations.push({ at: frame.at, featuredHeadings: featuredBlocks.length, misplaced });
    }
  }
  return violations;
}
