// The rating to keep when Delete folder or Combine makes differently rated copies of an album one. The server
// answers such a request "rating_choice_required" with the copies and a ref, before it changes anything; the user
// picks a copy and the same request goes again with that choice. Cancel sends nothing.

// The choice dialog: each copy a wide NavigationTree item (its cover, album, artist, its folder after a lead that
// is never cut, and its rating). Resolves to {copy_ref, ratings_ref}, or null when the user cancels.
function chooseRatingToKeep(payload, { album = null } = {}) {
  const copies = Array.isArray(payload?.copies) ? payload.copies : [];
  const ratingsRef = String(payload?.ratings_ref || '');
  if (!copies.length || !ratingsRef || typeof window.NavigationTree?.renderItem !== 'function') return Promise.resolve(null);
  // Copies and folders of one album share its cover. An edition's albums each carry their own (cover_ref), and
  // one without a cover shows the missing-cover box.
  const shared = album ? buildUtilityAlbumArtbox(album, { label: `Cover of ${album.display_title || album.name || ''}` }) : '';
  const artworkFor = copy => {
    if (!Object.prototype.hasOwnProperty.call(copy, 'cover_ref')) return shared;
    const label = `Cover of ${copy.album || ''}`;
    return copy.cover_ref
      ? buildUtilityAlbumArtbox({ name: copy.album, cover_ref: copy.cover_ref }, { label })
      : buildAlbumArtboxHtml({ state: 'missing', label });
  };
  const items = copies.map((copy, index) => {
    const tracks = Number(copy.tracks || 0);
    return window.NavigationTree.renderItem({
      variant: 'wide', action: true, key: String(index), label: String(copy.album || ''),
      subtitle: String(copy.artist || ''), detail: String(copy.folder || ''),
      detailLead: tracks ? `${tracks} ${tracks === 1 ? 'track' : 'tracks'}` : '',
      rating: copy.rating ?? null, artworkHtml: artworkFor(copy),
      attributes: { 'data-rating-choice': String(index) },
    });
  }).join('');
  let chosen = null;
  return showAppFormDialog({
    title: 'Choose which rating to keep',
    contentHtml: `<p class="confirm-modal-text">${escapeHtml(String(payload.message || 'These copies have different ratings. Choose the rating to keep.'))}</p><nav class="navigation-tree navigation-tree--choice" aria-label="Ratings">${items}</nav>`,
    submitLabel: 'Keep rating',
    submitEnabled: false,
    onMount: (content, dialog) => {
      window.NavigationTree.fitPaths?.(content.querySelector('.navigation-tree--choice'));
      content.addEventListener('click', event => {
        const item = event.target.closest?.('[data-rating-choice]');
        if (!item) return;
        event.preventDefault();
        content.querySelectorAll('[data-rating-choice]').forEach(node => window.NavigationTree.setItemSelected(node, node === item));
        chosen = copies[Number(item.getAttribute('data-rating-choice'))] || null;
        dialog?.setSubmitEnabled(Boolean(chosen));
      });
    },
    onSubmit: () => (chosen ? { copy_ref: String(chosen.ref || ''), ratings_ref: ratingsRef } : null),
  }).then(result => (result && typeof result === 'object' && result.copy_ref ? result : null));
}

// Sends ``send(extra)`` and, while the server asks which rating to keep, asks and sends it again with the
// choice; the server asks again when the ratings changed meanwhile. Resolves to {response, payload}, or null
// when the user cancelled (nothing was changed).
async function sendWithRatingChoice(send, options = {}) {
  // `multiple`: one action may join several albums, each asked in turn; every answer goes with the next send.
  const choices = [];
  for (;;) {
    const choice = options.multiple ? choices.slice() : choices[choices.length - 1];
    const response = await send(choices.length ? { rating_choice: choice } : {});
    const payload = await response.json().catch(() => ({}));
    if (response.status !== 409 || payload?.error !== 'rating_choice_required') return { response, payload };
    const answer = await chooseRatingToKeep(payload, options);
    if (!answer) return null;
    choices.push(answer);
  }
}
