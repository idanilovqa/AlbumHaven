import net from 'node:net';
import { Transform } from 'node:stream';

/**
 * A loopback TCP relay in front of the app, so a test can lose the network for real: `stall()`
 * refuses new connections and freezes the open ones without closing them, as Wi-Fi going off
 * does, and `restore()` accepts and resumes them again. Nothing in the page is intercepted or mocked: the browser simply reaches the
 * app through this port. Cookies are per host, not per port, so the signed-in session carries over.
 *
 * `playbackBytesPerSecond` caps what the playback socket (`/playback/pcm`) delivers, as a slow
 * mobile network does, so only part of a song has arrived when the network goes.
 *
 * Behind a tunnel whose server stopped, `hang()` takes every connection and answers none, and
 * `gateway(status)` answers every request with the tunnel's own error page.
 *
 * With `holdsRequests`, `holdRequests(start)` keeps the requests that start so from the app until
 * `releaseRequests()`. Meanwhile the app does not learn that a page left either: its side of a closed
 * connection stays open, and nothing more reaches it on the playback sockets open by then.
 */
export async function startNetworkRelay(targetPort, { playbackBytesPerSecond = 0, holdsRequests = false } = {}) {
  const sockets = new Set();
  // Every pipe between them. A paused stream is resumed by a pipe whose destination drains, so a
  // frozen connection must be unpiped, or a request sent in the outage is still answered.
  const links = new Set();
  const frozenLinks = new Set();
  const link = (source, destination) => {
    const entry = { source, destination };
    links.add(entry);
    for (const stream of [source, destination]) stream.once('close', () => links.delete(entry));
    return source.pipe(destination);
  };
  let server = null;
  let port = 0;
  // The status a tunnel answers every request with while its server is away (0: it is there).
  let tunnelStatus = 0;
  let stalled = false;
  // Connections taken while the server holds them, each waiting to reach the app once it answers.
  let hanging = false;
  const held = new Set();
  // The start of the requests held back from the app ('': none), and what goes on once they are released.
  let heldStart = '';
  const heldSteps = new Set();
  const playbackGates = new Set();
  const whenReleased = (step) => (heldStart ? heldSteps.add(step) : step());
  // Between a connection and the app. A held request reaches it later, also when its page has gone by then.
  const requestGate = (client) => {
    const gate = new Transform({
      transform(chunk, _encoding, done) {
        const text = chunk.toString('latin1', 0, 64);
        if (text.startsWith('GET /playback/pcm')) playbackGates.add(gate);
        if (heldStart && (gate.holdsAll || text.startsWith(heldStart))) heldSteps.add(() => done(null, chunk));
        else done(null, chunk);
      },
    });
    gate.on('error', () => {});
    client.once('close', () => whenReleased(() => {
      playbackGates.delete(gate);
      gate.end();
    }));
    return gate;
  };
  // Connections whose other side broke while the network was gone: they are reset once it is back.
  const brokenInOutage = new Set();
  // Connections left dead by a network that returned as another one: nothing reaches the page on
  // them again, a close or reset from the app included.
  const orphaned = new WeakSet();
  // Diagnostics only (FTC-PLAYBACK-OFFLINE-003): what each playback connection delivered to the page and when.
  // The page plays every song over one WebSocket, so a song's stream opens by a message on it, not a request:
  // `playbackSnapshot` reads what the relay holds at a moment the case names, and samples it from then on.
  const connectionRecords = [];
  const snapshots = [];
  const timeline = [];
  const TIMELINE_STEP_MS = 250;
  const TIMELINE_LIMIT = 60;
  let timelineTimer = null;

  const reset = (socket) => (socket.resetAndDestroy ? socket.resetAndDestroy() : socket.destroy());
  // As on a real network, a side that errors or closes without ending resets the other one: a
  // keep-alive connection the app dropped during an outage dies when the network returns, instead of
  // swallowing the next request.
  const pair = (client, upstream) => {
    for (const [socket, peer] of [[client, upstream], [upstream, client]]) {
      let ended = false;
      socket.once('end', () => { ended = true; });
      const broke = () => {
        if (ended || peer.destroyed || orphaned.has(socket)) return;
        if (stalled) brokenInOutage.add(peer);
        else reset(peer);
      };
      socket.once('error', broke);
      socket.once('close', broke);
    }
  };

  // Passes a connection's answers on unchanged until [limit.on] is set, then at the playback rate.
  const throttle = (limit) => {
    let allowance = playbackBytesPerSecond;
    let last = Date.now();
    const limiter = new Transform({
      transform(chunk, _encoding, done) {
        if (!limit.on || !playbackBytesPerSecond) {
          last = Date.now();
          done(null, chunk);
          return;
        }
        const forward = (offset) => {
          // The chunk counts in writableLength until done: what of it already went out is not queued.
          limiter.sentOfChunk = offset;
          if (!playbackBytesPerSecond) {
            limiter.sentOfChunk = 0;
            done(null, chunk.subarray(offset));
            return;
          }
          const now = Date.now();
          allowance = Math.min(playbackBytesPerSecond, allowance + ((now - last) / 1000) * playbackBytesPerSecond);
          last = now;
          const size = Math.min(chunk.length - offset, Math.max(0, Math.floor(allowance)));
          if (size > 0) {
            this.push(chunk.subarray(offset, offset + size));
            allowance -= size;
          }
          if (offset + size >= chunk.length) {
            limiter.sentOfChunk = 0;
            done();
          } else setTimeout(() => forward(offset + size), 50);
        };
        forward(0);
      },
    });
    limiter.sentOfChunk = 0;
    return limiter;
  };
  // What the relay holds for one playback connection: in its limiter, and written to the page's socket but not flushed.
  const queuedBytes = ({ limiter, client }) => (
    (limiter.destroyed ? 0 : limiter.writableLength - limiter.sentOfChunk + limiter.readableLength)
    + (client.destroyed ? 0 : client.writableLength)
  );

  // Cloudflare's answers while its tunnel has no server: an HTML error page with status 530 when no
  // connector is there, 502 when the connector cannot reach the server behind it.
  const tunnelPages = {
    502: ['HTTP/1.1 502 Bad Gateway', '<!DOCTYPE html><title>502 Bad gateway</title><h1>Bad gateway</h1>'],
    530: ['HTTP/1.1 530 <none>', '<!DOCTYPE html><title>Error 1033</title><h1>Cloudflare Tunnel error</h1>'],
  };
  const answerTunnelDown = (client) => {
    const [statusLine, page] = tunnelPages[tunnelStatus];
    client.on('error', () => {});
    client.once('data', () => client.end([
      statusLine, 'Content-Type: text/html; charset=UTF-8', 'Connection: close', '', page,
    ].join('\r\n')));
  };
  // Holds [client] unread until the server answers again.
  const hold = (client) => {
    client.on('error', () => {});
    held.add(client);
    client.once('close', () => held.delete(client));
  };
  // Freezes every open connection without closing it: nothing more is delivered either way.
  const freeze = () => {
    stalled = true;
    for (const entry of links) {
      entry.source.unpipe(entry.destination);
      frozenLinks.add(entry);
    }
    for (const socket of sockets) socket.pause?.();
  };

  const accept = (client) => {
    if (tunnelStatus) return answerTunnelDown(client);
    if (hanging) return hold(client);
    const upstream = net.connect(targetPort, '127.0.0.1');
    for (const socket of [client, upstream]) {
      sockets.add(socket);
      socket.on('close', () => sockets.delete(socket));
      socket.on('error', () => {});
    }
    if (holdsRequests) {
      client.pipe(requestGate(client), { end: false }).pipe(upstream);
      upstream.once('close', () => client.destroy());
    } else {
      pair(client, upstream);
      link(client, upstream);
    }
    if (!playbackBytesPerSecond) {
      link(upstream, client);
      return;
    }
    // A request line says when this connection becomes the playback socket: the browser may open it
    // on a keep-alive connection that served other requests first.
    const limit = { on: false };
    const limiter = throttle(limit);
    const record = {
      id: connectionRecords.length + 1, openedAt: Date.now(), playbackAt: [], bytes: 0, firstByteAt: 0, lastByteAt: 0,
    };
    connectionRecords.push(record);
    Object.defineProperties(record, { limiter: { value: limiter }, client: { value: client } });
    client.on('data', (chunk) => {
      if (!/^GET \S*\/playback\/pcm/u.test(chunk.toString('latin1', 0, 64))) return;
      limit.on = true;
      record.playbackAt.push(Date.now());
    });
    limiter.on('data', (chunk) => {
      const at = Date.now();
      record.bytes += chunk.length;
      record.firstByteAt ||= at;
      record.lastByteAt = at;
    });
    limiter.on('error', () => {});
    sockets.add(limiter);
    link(link(upstream, limiter), client);
  };

  const listen = () => new Promise((resolve, reject) => {
    server = net.createServer(accept);
    server.once('error', reject);
    server.listen(port, '127.0.0.1', () => {
      port = server.address().port;
      resolve();
    });
  });
  await listen();

  const relay = {
    get origin() { return `http://127.0.0.1:${port}`; },
    /**
     * Diagnostics for a missed budget: each playback connection's delivered and queued bytes and first and
     * last byte times, the `playbackSnapshot` readings, and the 250 ms timeline since the last one. Ends the sampling.
     */
    playbackDiagnostics() {
      clearInterval(timelineTimer);
      timelineTimer = null;
      return {
        connections: connectionRecords.filter((record) => record.playbackAt.length).map((record) => ({
          ...record, playbackAt: [...record.playbackAt], queuedBytes: queuedBytes(record),
        })),
        snapshots: snapshots.map((snapshot) => ({ ...snapshot })),
        timeline: timeline.map((sample) => ({ ...sample })),
      };
    },
    /**
     * Diagnostics: records, under [label], the delivered and queued bytes of every open playback connection,
     * then samples them every 250 ms (at most 60 times) until `playbackDiagnostics()` is read.
     */
    playbackSnapshot(label) {
      const read = () => connectionRecords
        .filter((record) => record.playbackAt.length && !record.client.destroyed)
        .map((record) => ({ connection: record.id, bytes: record.bytes, queuedBytes: queuedBytes(record) }));
      snapshots.push({ label, at: Date.now(), connections: read() });
      clearInterval(timelineTimer);
      timeline.length = 0;
      timelineTimer = setInterval(() => {
        timeline.push({ at: Date.now(), connections: read() });
        if (timeline.length >= TIMELINE_LIMIT) {
          clearInterval(timelineTimer);
          timelineTimer = null;
        }
      }, TIMELINE_STEP_MS);
    },
    /** The slow network gives way to a good one: the playback socket is no longer throttled. */
    fullSpeed() {
      playbackBytesPerSecond = 0;
    },
    /**
     * The connection weakens or recovers: the playback socket delivers [bytesPerSecond] from now on.
     * Only a relay started with a `playbackBytesPerSecond` throttles its playback socket.
     */
    setPlaybackBytesPerSecond(bytesPerSecond) {
      playbackBytesPerSecond = bytesPerSecond;
    },
    /**
     * Refuses new connections and freezes the open ones without closing them, as a laptop's Wi-Fi
     * going off does: the page sees no close, its sockets just stop delivering.
     */
    stall() {
      server?.close();
      server = null;
      freeze();
    },
    /**
     * The tunnel holds every connection for its stopped server: new ones are taken and never
     * answered, open ones freeze without closing. `restore()` lets each held request reach the app,
     * as the tunnel passes them on once the server is back.
     */
    hang: async () => {
      hanging = true;
      freeze();
      if (!server) await listen();
    },
    /**
     * The tunnel answers every request with its [status] error page, as Cloudflare does for a stopped
     * server: the connections open to the server break, so each request after this gets the page.
     * `restore()` ends it.
     */
    gateway: async (status) => {
      if (!tunnelPages[status]) throw new Error(`no tunnel page for status ${status}`);
      tunnelStatus = status;
      relay.dropConnections();
      if (!server) await listen();
    },
    /** From now on a request that starts with [start] (`DELETE /playback/state`, say) waits here, unanswered. */
    holdRequests(start) {
      if (!holdsRequests) throw new Error('this relay was started without holdsRequests');
      heldStart = start;
      for (const gate of playbackGates) gate.holdsAll = true;
    },
    /** The held requests reach the app now, and it learns of the connections that closed meanwhile. */
    releaseRequests() {
      heldStart = '';
      for (const gate of playbackGates) gate.holdsAll = false;
      const steps = [...heldSteps];
      heldSteps.clear();
      for (const step of steps) step();
    },
    /**
     * Resets every open connection, as the end of a server process does: what it had sent but the
     * relay had not yet delivered (a throttled song, say) is lost, as it would be on the wire.
     */
    dropConnections() {
      for (const socket of [...sockets]) reset(socket);
    },
    /**
     * Accepts connections again on the same port. Stalled ones carry on where they stopped (one whose
     * other side broke meanwhile is reset), or,
     * with `revive: false`, stay dead without closing, as connections do when the network that
     * returns is not the one they were made on: only new connections work.
     */
    restore: async ({ revive = true } = {}) => {
      tunnelStatus = 0;
      stalled = false;
      hanging = false;
      const paused = [...sockets];
      const frozen = [...frozenLinks];
      const broken = [...brokenInOutage];
      frozenLinks.clear();
      brokenInOutage.clear();
      if (!server) await listen();
      for (const client of [...held]) {
        held.delete(client);
        if (!client.destroyed) accept(client);
      }
      if (!revive) {
        for (const socket of paused) orphaned.add(socket);
        return;
      }
      for (const socket of broken) if (!socket.destroyed) reset(socket);
      for (const { source, destination } of frozen) {
        if (!source.destroyed && !destination.destroyed) source.pipe(destination);
      }
      for (const socket of paused) socket.resume?.();
    },
    /**
     * The network is back but the server is not: every NEW connection, the playback socket's included,
     * is answered with Cloudflare's 530 error page, as a tunnel does for about a minute after the
     * laptop that serves it gets its Wi-Fi back. Connections already open are left as they are: after
     * `stall()` they stay frozen, otherwise they still reach the server. For "the server is gone",
     * which breaks open connections too, use `gateway(530)`. `restore()` ends it.
     */
    tunnelPageForNewConnections: async () => {
      tunnelStatus = 530;
      if (!server) await listen();
    },
    close() {
      clearInterval(timelineTimer);
      timelineTimer = null;
      server?.close();
      server = null;
      for (const socket of [...sockets, ...held]) socket.destroy();
      sockets.clear();
      held.clear();
    },
  };
  return relay;
}
