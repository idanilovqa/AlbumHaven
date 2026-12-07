const fs = require('node:fs');
const path = require('node:path');

const repositoryRoot = path.resolve(__dirname, '../..');
const templatesRoot = path.join(repositoryRoot, 'music_app/templates');
// The app's Jinja loader (music_app/template_loader.py): templates first, then `inline-js/<name>.js` from static/js/inline.
const prefixRoots = { 'inline-js': path.join(repositoryRoot, 'music_app/static/js/inline') };

function templateFile(name) {
  const [prefix, ...rest] = name.split('/');
  const candidates = [path.join(templatesRoot, name)];
  if (rest.length && prefixRoots[prefix]) candidates.push(path.join(prefixRoots[prefix], ...rest));
  const found = candidates.find(file => fs.existsSync(file));
  if (!found) throw new Error(`Template include not found by the app's loader: ${name}`);
  return found;
}

// A template's source with every `{% include %}` expanded the way the app's loader resolves it.
function expandTemplate(name, seen = new Set()) {
  if (seen.has(name)) return '';
  seen.add(name);
  return fs.readFileSync(templateFile(name), 'utf8')
    .replace(/{%\s*include\s+["']([^"']+)["']\s*%}/g, (_, include) => expandTemplate(include, seen));
}

module.exports = { expandTemplate };
