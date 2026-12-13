const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');

const root = path.join(__dirname, '..', '..', '..');
const { cases } = require(path.join(root, 'tests', 'fixtures', 'musicbrainz', 'tag-warning-cases.json'));
const modulePath = path.join(root, 'music_app', 'static', 'js', 'runtime', 'musicbrainz-tag-warnings.js');

for (const { field, value, musicbrainz, level, confirm } of cases) {
  test(`${field}: "${value}" against "${musicbrainz}" is ${level}${confirm ? ' and asks first' : ''}`, () => {
    const warnings = require(modulePath);
    assert.equal(warnings.warningLevel(field, value, musicbrainz), level);
    assert.equal(warnings.asksFirst(field, value, musicbrainz), confirm);
  });
}
