const { spawn } = require('node:child_process');
const path = require('node:path');

// Starts the fixture server (fixture-server.py) on a free port. It ends when its input closes, so a worker that dies
// leaves no server behind.
async function startFixtureServer() {
  const python = String(process.env.PLAYWRIGHT_PYTHON || '').trim() || 'python';
  const server = spawn(python, [path.join(__dirname, 'fixture-server.py')], { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
  let errors = '';
  server.stderr.on('data', chunk => { errors += chunk; });
  const port = await new Promise((resolve, reject) => {
    let output = '';
    const fail = reason => reject(new Error(`The component fixture server did not start (${reason}). It needs Python with jinja2; `
      + `set PLAYWRIGHT_PYTHON to choose the interpreter.\n${errors}`));
    server.on('error', error => fail(error.message));
    server.on('exit', code => fail(`exit code ${code}`)); // no effect once it has started
    server.stdout.on('data', chunk => {
      output += chunk;
      if (output.includes('\n')) resolve(JSON.parse(output).port);
    });
  });
  return {
    // `localhost`, not 127.0.0.1: the app's `__Host-` cookies are secure, which Chrome allows over http there.
    origin: `http://localhost:${port}`,
    // It keeps nothing worth a clean exit, so it is killed rather than waited for.
    stop: () => new Promise(resolve => { server.on('exit', resolve); server.kill(); }),
  };
}

module.exports = { startFixtureServer };
