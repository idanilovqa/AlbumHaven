// Run-only: opens Album Details with and without the focus, in turns on one machine. Each album is one title button, so
// no album is opened twice in a pass; the second pass takes each the other way round, from memory.
async function tellOpeningsWithAndWithoutFocus(page, where) {
  const { rounds, albums } = await page.locator('#artist-groups').evaluate(async (groups) => {
    const overlay = document.getElementById('track-modal');
    const frame = () => new Promise(done => requestAnimationFrame(done));
    const until = async (shown, from) => {
      while (!shown()) {
        if (performance.now() - from > 5000) return null;
        await frame();
      }
      return Math.round(performance.now() - from);
    };
    const keys = [...new Set([...groups.querySelectorAll('.album-title-button[data-open-tracklist="1"][data-album-key]')]
      .map(button => button.dataset.albumKey))].slice(0, 60);
    const real = window.takeWindowFocus;
    const made = [];
    for (const pass of ['first', 'again']) {
      for (const [index, key] of keys.entries()) {
        const button = groups.querySelector(`.album-title-button[data-album-key="${CSS.escape(key)}"]`);
        if (!button) continue;
        const cure = (index % 2 === 0) === (pass === 'first');
        window.takeWindowFocus = cure ? real : () => {};
        button.focus({ preventScroll: true });
        const from = performance.now();
        button.click();
        const shell = await until(() => !overlay.hidden, from);
        const songs = await until(() => overlay.querySelector('#track-modal-list button'), from);
        const focused = overlay.contains(document.activeElement);
        const cover = await until(() => {
          const image = overlay.querySelector('#track-modal-cover img');
          return image?.complete && image.naturalWidth > 0;
        }, from);
        overlay.querySelector('[data-close-track-modal]').click();
        await until(() => overlay.hidden, performance.now());
        await new Promise(done => setTimeout(done, 250));
        made.push({ pass, cure, focused, shell, songs, cover });
      }
    }
    window.takeWindowFocus = real;
    return { rounds: made, albums: keys.length };
  });
  console.log(`[window-focus-opening] ${where}: ${albums} albums`);
  for (const pass of ['first', 'again']) {
    for (const cure of [true, false]) {
      const of = rounds.filter(round => round.pass === pass && round.cure === cure);
      const told = ['shell', 'songs', 'cover'].map((what) => {
        const times = of.map(round => round[what]).filter(value => value !== null).sort((a, b) => a - b);
        return `${what} median ${times[Math.floor(times.length / 2)]} of ${times.join(' ')}`;
      });
      console.log(`[window-focus-opening] ${where}, ${pass} pass, ${cure ? 'with' : 'without'} the focus, ${of.length} openings, ${of.filter(round => round.focused).length} focused: ${told.join('; ')}`);
    }
  }
}

module.exports = { tellOpeningsWithAndWithoutFocus };
