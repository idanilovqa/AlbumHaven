const fs = require('node:fs');
const path = require('node:path');

const source = fs.readFileSync(
  path.join(__dirname, '..', '..', '..', 'music_app/static/js/runtime/modal-and-overlay-helpers.js'), 'utf8',
);

// The app's own address builders for a player's cover, for a test that runs a player module by itself.
const playerCoverAddressSource = [
  /const DISPLAY_COVER_MAX_SIZE = \d+;/,
  /const coverSessionVersionTokens = new Map\(\);/,
  /function buildCoverUrl\([\s\S]*?\r?\n\}/,
  /function albumCoverUrlRevision\([\s\S]*?\r?\n\}/,
  /const playerCoverRevisions = new Map\(\);/,
  /function playerCoverUrl\([\s\S]*?\r?\n\}/,
].map((pattern) => source.match(pattern)?.[0] || '').join('\n');

module.exports = { playerCoverAddressSource };
