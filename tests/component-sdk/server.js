const { spawn } = require('node:child_process');
const path = require('node:path');
const readline = require('node:readline');

// One fixture server per Playwright worker, so workers never share mounts or ports.
async function startFixtureServer() {
  const python = String(process.env.COMPONENT_SDK_PYTHON || process.env.PYTHON || 'python').trim();
  const child = spawn(python, [path.join(__dirname, 'fixture_server.py')], { stdio: ['pipe', 'pipe', 'inherit'] });
  const exited = new Promise((resolve) => {
    child.once('exit', resolve);
    child.once('error', resolve);
  });
  const firstLine = await Promise.race([
    new Promise((resolve) => readline.createInterface({ input: child.stdout }).once('line', resolve)),
    exited.then((code) => { throw new Error(`The component fixture server exited (${code}) before listening; it needs ${python} with jinja2.`); }),
  ]);
  return {
    origin: `http://127.0.0.1:${JSON.parse(firstLine).port}`,
    async stop() {
      child.stdin.end();
      await exited;
    },
  };
}

module.exports = { startFixtureServer };
