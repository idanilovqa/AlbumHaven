// The unsaved changes of the section editor (gallery-section-editor.js), with no page state. A draft holds what the
// server sent (`base`) and the changes made since, so a save sends only those and a conflict can put them on a newer
// version. Two drafts share one shape for the editor:
//   lanes()            the groups shown (the types are one, without a title): [{ title, parent, canAdd, lanes: [{ key, name, id, parent, editable, albums }] }]
//   canMove(album, l)  the one rule for a drag, a touch and the Move menu; the server checks it again
//   move(album, lane)  put the album there (in a subsection, with every copy of its release)
//   changed(), problem(), request()  what Save needs

const GALLERY_SUBSECTION_NAME_MAX = 80;
// The server's limit for one artist (artist_sections_asgi.py).
const GALLERY_SUBSECTION_MAX = 100;

function uniqueGalleryAlbums(albums) {
  return [...new Map(albums.map((album) => [getAlbumRequestKey(album), album])).values()];
}

// An artist's subsections. Each lives in one fixed section and holds only albums of that section.
class GallerySubsectionDraft {
  constructor(layout) {
    this.newSections = 0;
    this.start(layout);
  }

  start(layout) {
    this.base = layout;
    this.sections = layout.sections.map((section) => ({ ...section }));
    this.moves = new Map();
  }

  section(id) {
    return this.sections.find((section) => section.id === id) || null;
  }

  // The subsection an album is shown in. One whose type changed after it was placed stands in its new section outside
  // every subsection, as on the page; its place stays stored, so it is back there when the type is changed back.
  placed(album) {
    const key = album.release_key;
    const section = this.section(this.moves.has(key) ? this.moves.get(key) : this.base.albums[key]);
    return section?.parent === galleryAlbumSection(album) ? section : null;
  }

  lanes(albums) {
    const byLane = new Map();
    const parents = new Set(this.sections.map((section) => section.parent));
    albums.forEach((album) => {
      const parent = galleryAlbumSection(album);
      if (!parent || parent === 'unknown') return;
      parents.add(parent);
      const section = this.placed(album);
      const key = `${parent}/${section?.id ?? ''}`;
      if (!byLane.has(key)) byLane.set(key, []);
      byLane.get(key).push(album);
    });
    // Albums placed in a subsection that are not among the given ones (a search narrowed the page, the family is
    // left out): a save names only the moves made, so they keep their place, and their lane says they are there.
    const given = new Set(albums.map((album) => album.release_key));
    const away = new Map();
    Object.entries(this.base.albums).forEach(([key, id]) => {
      if (!given.has(key) && !this.moves.has(key)) away.set(id, (away.get(id) || 0) + 1);
    });
    return GALLERY_ALBUM_SECTIONS.filter(({ key }) => parents.has(key)).map(({ key: parent, title }) => ({
      title, parent, canAdd: this.canAdd(),
      lanes: [{ id: null, name: 'Not in a subsection' }, ...this.sections.filter((section) => section.parent === parent)]
        .map(({ id, name }) => ({
          key: `${parent}/${id ?? ''}`, id, name, parent, editable: id !== null, albums: byLane.get(`${parent}/${id ?? ''}`) || [],
          away: away.get(id) || 0,
        })),
    }));
  }

  // Whether one more subsection may be made, by the button of a section or the Move menu of a card.
  canAdd() {
    return this.sections.length < GALLERY_SUBSECTION_MAX;
  }

  canMove(album, lane) {
    if (!album.release_key || lane.parent !== galleryAlbumSection(album)) return false;
    return (this.placed(album)?.id ?? null) !== lane.id;
  }

  move(album, lane) {
    if (!this.canMove(album, lane)) return false;
    this.assign(album.release_key, lane.id);
    return true;
  }

  assign(releaseKey, id) {
    if ((this.base.albums[releaseKey] ?? null) === id) this.moves.delete(releaseKey);
    else this.moves.set(releaseKey, id);
  }

  dropMoves(releaseKeys) {
    releaseKeys.forEach((key) => this.moves.delete(key));
  }

  add(parent) {
    const names = new Set(this.sections.filter((section) => section.parent === parent)
      .map((section) => section.name.toLowerCase()));
    let name = 'New subsection';
    for (let number = 2; names.has(name.toLowerCase()); number += 1) name = `New subsection ${number}`;
    this.newSections += 1;
    const section = { id: `new-${this.newSections}`, parent, name };
    this.sections.push(section);
    return section;
  }

  rename(id, name) {
    this.section(id).name = name;
  }

  remove(id) {
    this.sections = this.sections.filter((section) => section.id !== id);
    [...this.moves].filter(([, target]) => target === id).forEach(([key]) => this.assign(key, null));
  }

  changed() {
    const key = ({ id, name }) => JSON.stringify([id, name]);
    return this.moves.size > 0 || this.sections.map(key).join() !== this.base.sections.map(key).join();
  }

  problem() {
    const seen = new Set();
    for (const { parent, name } of this.sections) {
      const clean = name.trim().replace(/\s+/g, ' ');
      if (!clean) return 'Give every subsection a name.';
      if (clean.length > GALLERY_SUBSECTION_NAME_MAX) return `A subsection's name has up to ${GALLERY_SUBSECTION_NAME_MAX} characters.`;
      const key = `${parent}/${clean.toLowerCase()}`;
      if (seen.has(key)) return `Two subsections of one section are named “${clean}”.`;
      seen.add(key);
    }
    return '';
  }

  request() {
    return {
      artist_id: this.base.artist_id, revision: this.base.revision, sections: this.sections,
      albums: Object.fromEntries(this.moves),
    };
  }

  // The same changes on a newer version of the layout. A subsection removed there takes its changes with it; one
  // added here under a name the newer version also has is that one.
  rebase(latest) {
    const before = new Map(this.base.sections.map((section) => [section.id, section]));
    const mine = new Map(this.sections.map((section) => [section.id, section]));
    const moves = this.moves;
    this.start(latest);
    this.sections = this.sections.filter(({ id }) => !before.has(id) || mine.has(id)).map((section) => {
      const own = mine.get(section.id);
      return own && own.name !== before.get(section.id).name ? { ...section, name: own.name } : section;
    });
    const sameAs = new Map();
    [...mine.values()].filter(({ id }) => typeof id === 'string').forEach((section) => {
      const twin = this.sections.find(({ parent, name }) => parent === section.parent
        && name.toLowerCase() === section.name.trim().toLowerCase());
      if (twin) sameAs.set(section.id, twin.id);
      else this.sections.push(section);
    });
    moves.forEach((target, releaseKey) => {
      const id = sameAs.get(target) ?? target;
      if (id === null || this.section(id)) this.assign(releaseKey, id);
    });
  }
}

// The types of albums no source gives one. Only those albums, and ones the user typed before, are here.
class GalleryAlbumTypeDraft {
  constructor() {
    this.moves = new Map();
  }

  type(album) {
    return this.moves.get(getAlbumRequestKey(album)) ?? album.type_key;
  }

  canAdd() {
    return false;
  }

  lanes(albums) {
    const own = albums.filter((album) => album.type_key === 'unknown' || album.type_chosen);
    const lane = ({ key, label }) => ({
      key, id: key, name: label, parent: '', editable: false, albums: own.filter((album) => this.type(album) === key),
    });
    const types = GALLERY_ALBUM_TYPES.filter(({ key }) => key !== 'unknown');
    return [{ lanes: [GALLERY_ALBUM_TYPES_BY_KEY.get('unknown'), ...types].map(lane) }];
  }

  canMove(album, lane) {
    return this.type(album) !== lane.id;
  }

  move(album, lane) {
    if (!this.canMove(album, lane)) return false;
    if (album.type_key === lane.id) this.moves.delete(getAlbumRequestKey(album));
    else this.moves.set(getAlbumRequestKey(album), lane.id);
    return true;
  }

  changed() {
    return this.moves.size > 0;
  }

  problem() {
    return '';
  }

  request() {
    return { albums: Object.fromEntries([...this.moves].map(([key, type]) => [key, type === 'unknown' ? null : type])) };
  }
}
