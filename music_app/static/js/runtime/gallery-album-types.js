// Album types and the fixed sections of an artist's page (MusicBrainz Delivery 6). The server decides each album's
// type (`type_key`, migration 0600): nothing here guesses one. An album without `type_key` still waits for its
// lookup; 'unknown' is one whose lookup found no type.
const GALLERY_ALBUM_TYPES = Object.freeze([
  { key: 'studio', label: 'Studio', section: 'studio_ep', title: 'Studio Albums' },
  { key: 'ep', label: 'EP', section: 'studio_ep', title: 'EPs' },
  { key: 'live', label: 'Live', title: 'Live Albums' },
  { key: 'demo', label: 'Demo', title: 'Demos' },
  { key: 'compilation', label: 'Compilation', title: 'Compilations' },
  { key: 'single', label: 'Single', title: 'Singles' },
  { key: 'boxset', label: 'Boxset', title: 'Boxsets' },
  { key: 'split', label: 'Split', title: 'Split Albums' },
  { key: 'soundtrack', label: 'Soundtrack', title: 'Soundtracks' },
  { key: 'remix', label: 'Remix', title: 'Remixes' },
  { key: 'dj_mix', label: 'DJ-mix', title: 'DJ-mixes' },
  { key: 'mixtape_street', label: 'Mixtape/Street', title: 'Mixtapes/Street' },
  { key: 'spokenword', label: 'Spokenword', title: 'Spokenword' },
  { key: 'interview', label: 'Interview', title: 'Interviews' },
  { key: 'audiobook', label: 'Audiobook', title: 'Audiobooks' },
  { key: 'broadcast', label: 'Broadcast', title: 'Broadcasts' },
  { key: 'other', label: 'Other', title: 'Other Releases' },
  { key: 'unknown', label: 'Unknown type', title: 'Unknown Type' },
]);
// Always listed in the Album Types menu; the others only while the view holds one.
const GALLERY_CORE_ALBUM_TYPES = Object.freeze(['studio', 'ep', 'live', 'demo', 'compilation', 'single']);
const GALLERY_ALBUM_TYPES_BY_KEY = new Map(GALLERY_ALBUM_TYPES.map((type) => [type.key, type]));
// The fixed sections, in page order. Studio albums and EPs share one.
const GALLERY_ALBUM_SECTIONS = Object.freeze([
  { key: 'studio_ep', title: 'Studio & EP' },
  ...GALLERY_ALBUM_TYPES.filter((type) => !type.section).map((type) => ({ key: type.key, title: type.title })),
]);

function galleryAlbumType(album = {}) {
  return GALLERY_ALBUM_TYPES_BY_KEY.has(album.type_key) ? album.type_key : '';
}

// The name of an album's stored type ("Single"): nothing while it has none, or its lookup found none.
function galleryAlbumTypeLabel(album) {
  const type = GALLERY_ALBUM_TYPES_BY_KEY.get(album?.type_key);
  return type && type.key !== 'unknown' ? type.label : '';
}

function galleryAlbumSection(album = {}) {
  const type = GALLERY_ALBUM_TYPES_BY_KEY.get(album.type_key);
  return type ? type.section || type.key : '';
}

// Every gallery list's order: year, title, edition. Lists outside the sections pass no `yearOf`: the server sorts those
// by the tag's year.
function compareAlbumsWithinGalleryGroup(left, right, yearOf = (album) => Number(album?.year ?? 9999), titleOf = (album) => album?.name) {
  const yearCompare = yearOf(left) - yearOf(right);
  if (yearCompare) return yearCompare;
  const nameCompare = String(titleOf(left) || '').localeCompare(String(titleOf(right) || ''), undefined, { sensitivity: 'base' });
  if (nameCompare) return nameCompare;
  return String(left?.edition || '').localeCompare(String(right?.edition || ''), undefined, { sensitivity: 'base' });
}

// An artist's sections are in the order of the year each album shows (`display_year`: its original year, which may
// differ from the tag's), then of the title it shows, corrected or not. An album without a year is last.
function galleryAlbumsByShownYear(albums) {
  const shownYear = (album) => Number(album.display_year || album.year) || 9999;
  return [...albums].sort((left, right) => compareAlbumsWithinGalleryGroup(left, right, shownYear, galleryAlbumShownTitle));
}
function galleryAlbumShownTitle(album) {
  return album.display_title || album.display_name || album.name;
}

function galleryAlbumsInGroups(...groupLists) {
  return groupLists.flatMap((groups) => (Array.isArray(groups) ? groups : [])).flatMap((group) => group?.albums || []);
}

// The menu's rows: the core types, any other type the view holds or the user turned off, and "Unknown type" last. A
// type the view does not hold cannot be turned off. "Unknown type" carries Fix, so it also stays while the view holds a
// type the user chose: Fix is where that choice is changed or taken back. Split albums have their own control in the
// same menu (Split Albums: show, separate, hide), so their type is no row here.
function galleryAlbumTypeRows(albums, hiddenTypes = []) {
  const held = new Set(albums.map(galleryAlbumType));
  const listed = new Set([...GALLERY_CORE_ALBUM_TYPES, ...held, ...hiddenTypes]);
  if (albums.some((album) => album.type_chosen)) listed.add('unknown');
  listed.delete('split');
  return GALLERY_ALBUM_TYPES
    .filter(({ key }) => listed.has(key))
    .map(({ key, label }) => ({
      key, label, selected: !hiddenTypes.includes(key), disabled: !held.has(key) && !hiddenTypes.includes(key),
    }));
}

function buildGalleryAlbumTypeRowsHtml(rows) {
  return rows.map(({ key, label, selected, disabled }) => {
    const choice = `<button class="gallery-type-choice" type="button" data-gallery-album-type="${key}" aria-pressed="${selected}"${
      disabled ? ' disabled aria-disabled="true"' : ''}><span aria-hidden="true">✓</span>${escapeHtml(label)}</button>`;
    if (key !== 'unknown') return choice;
    return `<div class="gallery-type-row">${choice}${ButtonComponent.renderButton({
      label: 'Fix', size: 'small', ariaLabel: 'Fix unknown types', attributes: { 'data-gallery-fix-types': '1' },
    })}</div>`;
  }).join('');
}

// Rows are rebuilt only when the list of types changes, so a pressed row keeps its focus.
function syncGalleryAlbumTypeRows(list, albums, hiddenTypes) {
  const rows = galleryAlbumTypeRows(albums, hiddenTypes);
  const keys = rows.map((row) => row.key).join(' ');
  if (list.dataset.galleryAlbumTypeKeys !== keys) {
    list.innerHTML = buildGalleryAlbumTypeRowsHtml(rows);
    list.dataset.galleryAlbumTypeKeys = keys;
    return;
  }
  rows.forEach(({ key, selected, disabled }) => {
    const button = list.querySelector(`[data-gallery-album-type="${key}"]`);
    button.setAttribute('aria-pressed', String(selected));
    button.disabled = disabled;
    if (disabled) button.setAttribute('aria-disabled', 'true');
    else button.removeAttribute('aria-disabled');
  });
}

// The selected artist's own layout. A page may open a listed artist without a new view, so it is found by name.
function galleryArtistSections(view = {}) {
  const artist = String(view.selected_artist || '').trim();
  return (Array.isArray(view.artist_sections) ? view.artist_sections : []).find((layout) => layout.artist === artist) || null;
}

// The subsection an album is shown in: the one its release is assigned to, while both are in one fixed section.
function gallerySubsectionOf(album, layout, subsectionsById) {
  const subsection = subsectionsById.get(layout?.albums?.[album.release_key]);
  return subsection && subsection.parent === galleryAlbumSection(album) ? subsection : null;
}

function gallerySubsectionsById(layout) {
  return new Map((layout?.sections || []).map((section) => [section.id, section]));
}

// Albums in fixed sections, each followed by its own subsections that hold an album. Every list keeps the order it
// came in (galleryAlbumsByShownYear). [{ title, albums, subsections: [{ title, albums }] }]
function groupGalleryAlbumsBySection(albums, layout = null) {
  const subsectionsById = gallerySubsectionsById(layout);
  const bySection = new Map();
  albums.forEach((album) => {
    const key = galleryAlbumSection(album);
    if (!bySection.has(key)) bySection.set(key, { types: new Set(), albums: [], bySubsection: new Map() });
    const section = bySection.get(key);
    section.types.add(album.type_key);
    const subsection = gallerySubsectionOf(album, layout, subsectionsById);
    if (!subsection) { section.albums.push(album); return; }
    if (!section.bySubsection.has(subsection.id)) section.bySubsection.set(subsection.id, []);
    section.bySubsection.get(subsection.id).push(album);
  });
  return [...GALLERY_ALBUM_SECTIONS, { key: '', title: 'Type Not Looked Up Yet' }]
    .filter(({ key }) => bySection.has(key))
    .map(({ key, title }) => {
      const section = bySection.get(key);
      const only = section.types.size === 1 ? GALLERY_ALBUM_TYPES_BY_KEY.get([...section.types][0]) : null;
      return {
        title: only ? only.title : title,
        albums: section.albums,
        subsections: (layout?.sections || []).filter(({ id }) => section.bySubsection.has(id))
          .map(({ id, name }) => ({ title: name, albums: section.bySubsection.get(id) })),
      };
    });
}

// Wherever one artist is shown it is sectioned, whatever led there (a search that found the artist included); the
// library, a search without a chosen artist and the chronological view stay one run of albums.
function showsGalleryAlbumSections(view = {}) {
  return Boolean(String(view.selected_artist || '').trim())
    && String(view.selected_artist_family_display_mode ?? view.artist_page?.family_display_mode ?? 'grouped') !== 'chronological';
}
