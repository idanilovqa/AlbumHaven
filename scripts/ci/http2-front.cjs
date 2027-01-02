// An HTTP/2 front before a test server that speaks only HTTP/1.1, as the tunnel stands before the server the phone app
// uses. Over HTTP/1.1 a browser sends at most six requests to a server at once, so with six unanswered nothing
// else, /health included, even leaves the phone; over HTTP/2 it does.
//   node scripts/ci/http2-front.cjs <port> <server port> <folder with ca.pem, server.pem and server.key>
const fs = require('node:fs');
const http2 = require('node:http2');
const https = require('node:https');
const path = require('node:path');
const tls = require('node:tls');

const [port, serverPort, folder] = process.argv.slice(2);
const read = name => fs.readFileSync(path.join(folder, name));
const ca = read('ca.pem');
const target = { host: '127.0.0.1', port: Number(serverPort), ca };
// Headers of one HTTP/1.1 connection, which HTTP/2 refuses.
const CONNECTION_HEADERS = new Set(['connection', 'keep-alive', 'proxy-connection', 'transfer-encoding', 'upgrade']);
const passedOn = headers => Object.fromEntries(
  Object.entries(headers).filter(([name]) => !name.startsWith(':') && !CONNECTION_HEADERS.has(name)),
);

const server = http2.createSecureServer({ cert: read('server.pem'), key: read('server.key'), allowHTTP1: true }, (request, response) => {
  const headers = passedOn(request.headers);
  headers.host ??= request.headers[':authority'];
  const upstream = https.request({ ...target, method: request.method, path: request.url, headers, agent: false }, (answer) => {
    response.writeHead(answer.statusCode, passedOn(answer.headers));
    // Sent at once, also before a stream's first event.
    response.flushHeaders?.();
    answer.on('error', () => response.destroy?.());
    answer.pipe(response);
  });
  upstream.on('error', () => (response.stream ?? response).destroy());
  request.on('error', () => upstream.destroy());
  response.on('error', () => upstream.destroy());
  response.on('close', () => upstream.destroy());
  request.pipe(upstream);
});

// The playback socket comes over HTTP/1.1 and is passed through as it is.
server.on('upgrade', (request, socket, head) => {
  const upstream = tls.connect(target, () => {
    const lines = [];
    for (let index = 0; index < request.rawHeaders.length; index += 2) lines.push(`${request.rawHeaders[index]}: ${request.rawHeaders[index + 1]}`);
    upstream.write(`${request.method} ${request.url} HTTP/1.1\r\n${lines.join('\r\n')}\r\n\r\n`);
    upstream.write(head);
    upstream.pipe(socket).pipe(upstream);
  });
  upstream.on('error', () => socket.destroy());
  upstream.on('close', () => socket.destroy());
  socket.on('error', () => upstream.destroy());
  socket.on('close', () => upstream.destroy());
});
// A phone that cuts its connections ends only those.
server.on('sessionError', () => {});
server.on('tlsClientError', () => {});
server.on('clientError', (_error, socket) => socket.destroy());
server.listen(Number(port), '127.0.0.1');
