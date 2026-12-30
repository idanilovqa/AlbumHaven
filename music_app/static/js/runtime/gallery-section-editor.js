// The section editor, opened from the Album Types menu: "Customize" arranges an artist's own subsections, "Fix"
// gives a type to albums no source has one for. Both are lanes of small gallery cards in the shared dialog, over a
// draft (gallery-section-draft.js) that nothing outside sees until Save.
const GALLERY_LANE_CARD_LIMIT = 48;

const GALLERY_SECTION_EDITORS = Object.freeze({
  sections: {
    title: (view) => `Customize ${view.selected_artist}`,
    description: 'Make your own subsections inside each section. Drag an album into one, or select it to choose where it goes. Albums keep their release order.',
    submitLabel: 'Save',
    draft: (view) => new GallerySubsectionDraft(galleryArtistSections(view)),
    send: (options) => fetch('/api/library/artist-sections', options),
  },
  types: {
    title: () => 'Fix unknown types',
    description: 'No source gives these albums a type. Drag each one to its type, or select it to choose one.',
    submitLabel: 'Save types',
    draft: () => new GalleryAlbumTypeDraft(),
    send: (options) => fetch('/api/library/album-types', options),
  },
});

// Every loaded copy of the view's albums, the filtered-out family groups included.
function loadedGalleryAlbumCopies() {
  const { view, gallery } = state;
  return galleryAlbumsInGroups(
    view.primary_artist_groups, view.family_artist_groups, view.artist_groups,
    view.related_filter_base_primary_groups, view.related_filter_base_family_groups,
    gallery.relatedFilterBasePrimaryGroups, gallery.relatedFilterBaseFamilyGroups,
    gallery.relatedFilterDefaultPrimaryGroups, gallery.relatedFilterDefaultFamilyGroups,
  );
}

// The albums an editor arranges, in the gallery's own (release) order: the artist's, and the family's apart. Albums
// the artist only appears on are listed under Featured On, never in a section.
function gallerySectionEditorAlbums(mode) {
  const { view } = state;
  const own = (groups) => uniqueGalleryAlbums(galleryAlbumsInGroups(groups)
    .filter((album) => mode === 'types' || album.artist_relationship !== 'featured' || isGallerySplitAlbum(album)));
  const grouped = view.primary_artist_groups?.length || view.family_artist_groups?.length;
  return { artist: own(grouped ? view.primary_artist_groups : view.artist_groups), family: own(view.family_artist_groups) };
}

function applySavedGallerySections(mode, body) {
  if (mode === 'types') {
    loadedGalleryAlbumCopies().forEach((album) => {
      const fields = body.albums[getAlbumRequestKey(album)];
      if (!fields) return;
      delete album.type_chosen;
      Object.assign(album, fields);
    });
  } else {
    const saved = body.artist_sections;
    state.view.artist_sections = state.view.artist_sections.map((layout) => (
      layout.artist_id === saved.artist_id ? { artist: layout.artist, ...saved } : layout));
  }
  forgetReusableBrowseViews();
  renderArtistGroups({ preserveScroll: true });
}

class GallerySectionEditor {
  constructor(mode) {
    this.mode = mode;
    this.draft = GALLERY_SECTION_EDITORS[mode].draft(state.view);
    this.albums = gallerySectionEditorAlbums(mode);
    this.familyAlbums = new Set(this.albums.family);
    this.showFamily = true;
    this.shown = new Map();
    this.closed = new AbortController();
    this.conflict = null;
  }

  mount(content, controls) {
    this.content = content;
    this.controls = controls;
    content.innerHTML = `<div class="gallery-lanes gallery-lanes--${this.mode}" data-gallery-lanes></div>
      <div class="album-card-context-menu" role="menu" aria-label="Move to" data-gallery-lane-menu hidden></div>
      <p class="gallery-lanes__status" role="status" data-gallery-lanes-status></p>`;
    this.body = content.querySelector('[data-gallery-lanes]');
    this.menu = content.querySelector('[data-gallery-lane-menu]');
    const { signal } = this.closed;
    bindGalleryLaneDrag(content, {
      signal,
      targets: (card) => this.targets(card),
      drop: (card, lane) => this.move(this.albumOf(card), this.lanes.get(lane.dataset.galleryLane)),
    });
    content.addEventListener('click', (event) => this.click(event), { signal });
    content.addEventListener('input', (event) => this.input(event), { signal });
    this.menu.addEventListener('keydown', (event) => this.menuKey(event), { signal });
    // A press anywhere else closes the menu, the dialog's own header and buttons included.
    document.addEventListener('pointerdown', (event) => { if (!this.menu.contains(event.target)) this.closeMenu(); }, { signal, capture: true });
    // So does a scroll of the lanes or of a list inside them (a scroll does not bubble). A scroll of the lanes from
    // before the click that opened the menu may be reported after it.
    // A long menu scrolls inside itself and stays.
    content.addEventListener('scroll', (event) => {
      if (this.menu.contains(event.target)) return;
      if (event.target !== content || content.scrollTop !== this.menuScrollTop) this.closeMenu();
    }, { signal, capture: true });
    this.render();
  }

  albumsShown() {
    return galleryAlbumsByShownYear(this.showFamily
      ? uniqueGalleryAlbums([...this.albums.artist, ...this.albums.family]) : this.albums.artist);
  }

  albumOf(card) {
    return this.byKey.get(card.dataset.galleryLaneCard);
  }

  laneElement(key) {
    return this.body.querySelector(`[data-gallery-lane="${cssEscape(key)}"]`);
  }

  targets(card) {
    const album = this.albumOf(card);
    const lanes = [...this.lanes.values()].filter((lane) => this.draft.canMove(album, lane));
    if (!lanes.length) this.say('Add a subsection to this section first.');
    return lanes.map((lane) => this.laneElement(lane.key));
  }

  say(message) {
    this.content.querySelector('[data-gallery-lanes-status]').textContent = message;
  }

  move(album, lane) {
    if (!this.draft.move(album, lane)) return;
    this.render();
    // A long lane mounts a page of cards at a time: the one that just moved is always among them.
    const place = this.lanes.get(lane.key).albums.indexOf(album);
    if (place >= (this.shown.get(lane.key) || GALLERY_LANE_CARD_LIMIT)) {
      this.shown.set(lane.key, (Math.floor(place / GALLERY_LANE_CARD_LIMIT) + 1) * GALLERY_LANE_CARD_LIMIT);
      this.render();
    }
    this.focusCard(album);
    this.say(`${galleryAlbumShownTitle(album)} moved to ${lane.name}.`);
  }

  focusCard(album) {
    this.body.querySelector(`[data-gallery-lane-card="${cssEscape(getAlbumRequestKey(album))}"]`)?.focus({ preventScroll: true });
  }

  render() {
    const albums = this.albumsShown();
    const groups = this.draft.lanes(albums);
    this.byKey = new Map(albums.map((album) => [getAlbumRequestKey(album), album]));
    this.lanes = new Map(groups.flatMap((group) => group.lanes).map((lane) => [lane.key, lane]));
    this.body.innerHTML = this.conflictHtml() + this.noticesHtml(albums)
      + groups.map((group) => this.groupHtml(group)).join('');
    this.sync();
  }

  sync() {
    this.controls.setSubmitEnabled(!this.conflict && this.draft.changed());
  }

  conflictHtml() {
    if (!this.conflict) return '';
    return buildOnPageAlertHtml({
      severity: 'warning', title: 'Someone else changed these sections',
      message: 'Your changes are still here. Add them to the newest version, or drop them.',
      actionsHtml: ButtonComponent.renderButton({ label: 'Add my changes', attributes: { 'data-gallery-lanes-conflict': 'keep' } })
        + ButtonComponent.renderButton({ label: 'Drop my changes', quiet: true, attributes: { 'data-gallery-lanes-conflict': 'drop' } }),
    });
  }

  noticesHtml(albums) {
    if (this.mode === 'types') return '';
    const familySwitch = this.albums.family.length ? ButtonComponent.renderSwitch({
      id: 'gallery-lanes-family', label: 'Include Artist Family albums', checked: this.showFamily, inline: true,
    }) : '';
    const isUntyped = (album) => ['', 'unknown'].includes(galleryAlbumSection(album));
    const review = albums.filter((album) => !isUntyped(album) && this.draft.needsReview(album)).length;
    const reviewAlert = review ? buildOnPageAlertHtml({
      severity: 'warning', role: 'status',
      message: `${galleryMainPlural(review, 'album')} changed type and left ${review === 1 ? 'its' : 'their'} subsection. Select ${
        review === 1 ? 'it' : 'one'} to choose where it goes now.`,
    }) : '';
    const untyped = albums.filter(isUntyped).length;
    return familySwitch + reviewAlert + (untyped
      ? `<p class="gallery-lanes__note">${escapeHtml(galleryMainPlural(untyped, 'album'))} without a type ${untyped === 1 ? 'is' : 'are'} not listed here.</p>`
      : '');
  }

  groupHtml({ title, parent, canAdd, lanes }) {
    const add = canAdd ? ButtonComponent.renderButton({
      label: 'Add subsection', ariaLabel: `Add a subsection to ${title}`, attributes: { 'data-gallery-lane-add': parent },
    }) : '';
    return `<section class="gallery-lane-group"><div class="gallery-lane-group__heading"><h4>${escapeHtml(title)}</h4>${add}</div>
      <div class="gallery-lane-group__lanes">${lanes.map((lane) => this.laneHtml(lane)).join('')}</div></section>`;
  }

  laneHtml(lane) {
    const name = lane.editable
      ? `<input class="utility-search-input gallery-lane__name" type="text" maxlength="${GALLERY_SUBSECTION_NAME_MAX}" value="${escapeHtml(lane.name)}" aria-label="Subsection name" data-gallery-lane-name>${
        ButtonComponent.renderActionButton({ icon: 'delete', presentation: 'bare', semantic: 'destructive',
          ariaLabel: `Delete subsection ${lane.name}`, title: 'Delete subsection', attributes: { 'data-gallery-lane-delete': '1' } })}`
      : `<span class="gallery-lane__name">${escapeHtml(lane.name)}</span>`;
    const limit = this.shown.get(lane.key) || GALLERY_LANE_CARD_LIMIT;
    const rest = lane.albums.length - limit;
    const more = rest > 0 ? ButtonComponent.renderButton({ label: `Show ${Math.min(rest, GALLERY_LANE_CARD_LIMIT)} more`, quiet: true,
      attributes: { 'data-gallery-lane-more': '1' } }) : '';
    // A type's narrow lane has room for the bare number only.
    const count = this.mode === 'types' ? lane.albums.length || '' : galleryMainPlural(lane.albums.length, 'album');
    return `<div class="gallery-lane" role="group" aria-label="${escapeHtml(lane.name)}" data-gallery-lane="${escapeHtml(lane.key)}">
      <div class="gallery-lane__heading">${name}<span class="gallery-lane__count">${escapeHtml(count)}</span></div>
      ${lane.albums.length ? `<div class="gallery-lane__cards">${lane.albums.slice(0, limit).map((album) => this.cardHtml(album)).join('')}</div>${more}` : ''}
    </div>`;
  }

  cardHtml(album) {
    const review = this.draft.needsReview(album);
    const title = galleryAlbumShownTitle(album);
    const year = albumShownYear(album);
    // An Artist Family album is another artist's: its card says whose.
    const artist = this.familyAlbums.has(album) ? String(album.album_artist || '') : '';
    return buildGalleryPickCardHtml({
      title, year, artist, artboxHtml: buildUtilityAlbumArtbox(album, { label: '' }),
      badgeHtml: review ? buildStatusBadgeHtml({ label: 'Review', variant: 'warning', size: 'compact' }) : '',
      attributes: `data-gallery-lane-card="${escapeHtml(getAlbumRequestKey(album))}" aria-haspopup="menu" aria-label="${
        escapeHtml(`Move ${[title, year, artist].filter(Boolean).join(', ')}${review ? ', needs review' : ''}`)}"`,
    });
  }

  click(event) {
    const on = (selector) => event.target.closest(selector);
    const item = on('[data-gallery-lane-move]');
    if (item) { this.choose(item.dataset.galleryLaneMove); return; }
    const card = on('[data-gallery-lane-card]');
    if (card) { this.openMenu(card); return; }
    const conflict = on('[data-gallery-lanes-conflict]');
    if (conflict) { this.resolveConflict(conflict.dataset.galleryLanesConflict); return; }
    const add = on('[data-gallery-lane-add]');
    if (add) { this.add(add.dataset.galleryLaneAdd); return; }
    if (on('#gallery-lanes-family')) {
      this.showFamily = !this.showFamily;
      this.render();
      this.body.querySelector('#gallery-lanes-family').focus();
      return;
    }
    const lane = this.lanes.get(on('[data-gallery-lane]')?.dataset.galleryLane);
    if (on('[data-gallery-lane-delete]')) {
      this.draft.remove(lane.id);
      this.render();
      this.body.querySelector(`[data-gallery-lane-add="${lane.parent}"]`)?.focus();
      this.say(`${lane.name} deleted. Its albums are no longer in a subsection.`);
    } else if (on('[data-gallery-lane-more]')) {
      const limit = this.shown.get(lane.key) || GALLERY_LANE_CARD_LIMIT;
      this.shown.set(lane.key, limit + GALLERY_LANE_CARD_LIMIT);
      this.render();
      this.laneElement(lane.key).querySelectorAll('[data-gallery-lane-card]')[limit].focus();
    }
  }

  input(event) {
    if (!event.target.matches('[data-gallery-lane-name]')) return;
    const element = event.target.closest('[data-gallery-lane]');
    const lane = this.lanes.get(element.dataset.galleryLane);
    lane.name = event.target.value;
    this.draft.rename(lane.id, lane.name);
    // What names the lane and its delete button (the name's next sibling) follows the name as it is typed.
    element.setAttribute('aria-label', lane.name);
    event.target.nextElementSibling.setAttribute('aria-label', `Delete subsection ${lane.name}`);
    this.sync();
  }

  add(parent, album = null) {
    const section = this.draft.add(parent);
    if (album) this.draft.assign(album.release_key, section.id);
    this.render();
    const name = this.laneElement(`${parent}/${section.id}`)?.querySelector('[data-gallery-lane-name]');
    name?.scrollIntoView({ block: 'nearest' });
    name?.focus();
    name?.select();
  }

  openMenu(card) {
    const album = this.albumOf(card);
    const choice = (key, label) => `<button type="button" class="album-card-context-menu-item" role="menuitem" data-gallery-lane-move="${escapeHtml(key)}">${escapeHtml(label)}</button>`;
    this.menuAlbum = album;
    this.menu.innerHTML = [...this.lanes.values()].filter((lane) => this.draft.canMove(album, lane))
      .map((lane) => choice(lane.key, lane.name)).join('') + (this.draft.canAdd() ? choice('', 'New subsection') : '');
    this.menu.hidden = false;
    this.menuScrollTop = this.content.scrollTop;
    const box = card.getBoundingClientRect();
    placePointerMenu(this.menu, box.left + 12, box.top + Math.min(box.height, 40));
    this.menu.querySelector('button').focus({ preventScroll: true });
  }

  closeMenu() {
    this.menu.hidden = true;
  }

  choose(key) {
    const album = this.menuAlbum;
    this.closeMenu();
    if (key) this.move(album, this.lanes.get(key));
    else this.add(galleryAlbumSection(album), album);
  }

  menuKey(event) {
    const items = [...this.menu.children];
    const at = items.indexOf(document.activeElement);
    const next = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: items.length - 1 }[event.key];
    if (next !== undefined) items.at(next % items.length).focus();
    else if (event.key === 'Escape' || event.key === 'Tab') {
      this.closeMenu();
      this.focusCard(this.menuAlbum);
    } else return;
    event.preventDefault();
    event.stopPropagation();
  }

  resolveConflict(choice) {
    if (choice === 'keep') this.draft.rebase(this.conflict);
    else this.draft.start(this.conflict);
    this.conflict = null;
    this.render();
    // The pressed button went with the alert; focus stays inside the dialog.
    this.body.querySelector('button, input')?.focus({ preventScroll: true });
    this.say(choice === 'keep' ? 'Your changes are on the newest version. Save them when you are ready.' : 'This is the newest version.');
  }

  // A stray click, Escape or the X never drops unsaved changes; Cancel does.
  canDismiss() {
    if (!this.draft.changed()) return true;
    this.say('You have unsaved changes. Save them, or press Cancel to drop them.');
    return false;
  }

  async save() {
    const problem = this.draft.problem();
    if (problem) throw new Error(problem);
    let response;
    let saved;
    // Nothing changes under a save: it would be lost when the dialog closes.
    this.closeMenu();
    this.content.inert = true;
    try {
      response = await GALLERY_SECTION_EDITORS[this.mode].send({
        method: 'PUT', headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
        body: JSON.stringify(this.draft.request()),
      });
      saved = await response.json().catch(() => ({}));
    } finally {
      this.content.inert = false;
    }
    if (response.ok) { applySavedGallerySections(this.mode, saved); return true; }
    if (response.status === 409 && saved.artist_sections) {
      this.conflict = saved.artist_sections;
      this.render();
      this.body.querySelector('[data-gallery-lanes-conflict]').focus();
      throw new Error('Nothing was saved yet.');
    }
    if (response.status === 422 && saved.release_keys?.length) {
      const names = this.albumsShown().filter((album) => saved.release_keys.includes(album.release_key)).map((album) => galleryAlbumShownTitle(album));
      this.draft.dropMoves(saved.release_keys);
      this.render();
      throw new Error(`${names.join(', ') || 'An album'} changed type since this page was opened and stays where it was. Save again to keep your other changes.`);
    }
    throw new Error(typeof saved.detail === 'string' ? saved.detail : 'The change could not be saved. Try again shortly.');
  }
}

function openGallerySectionEditor(mode) {
  const { title, description, submitLabel } = GALLERY_SECTION_EDITORS[mode];
  const editor = new GallerySectionEditor(mode);
  return showAppFormDialog({
    title: title(state.view), description, submitLabel, width: 'wide', phoneSheet: true, submitEnabled: false,
    onMount: (content, controls) => editor.mount(content, controls),
    canDismiss: () => editor.canDismiss(),
    onSubmit: () => editor.save(),
    onClose: () => editor.closed.abort(),
  });
}
