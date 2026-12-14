import os from 'node:os';
import { Worker } from 'node:worker_threads';

/**
 * Loads the machine as a busy one is (a VM importing photos held the CPU at 100%, which excuses
 * nothing): a busy thread on every core but one, which the app server and the browser
 * compete with, and each page's own CPU slowed `slowdown` times by Chromium's throttling.
 * The server and the browser's own threads fill that core during an interaction, so the machine
 * still runs at 100%. A busy thread on every core gave those threads a far smaller share on a
 * 4-vCPU hosted runner than on a many-core desktop, so the same test was a heavier load on CI.
 */
export async function startCpuLoad(pages, { slowdown = 4, threads = Math.max(1, os.cpus().length - 1) } = {}) {
  const workers = Array.from({ length: threads }, () => new Worker('for (;;) {}', { eval: true }));
  const sessions = [];
  const throttle = async (page) => {
    const session = await page.context().newCDPSession(page);
    await session.send('Emulation.setCPUThrottlingRate', { rate: slowdown });
    sessions.push(session);
  };
  await Promise.all(pages.map(throttle));
  return {
    /** Slows a page opened after the load started as much as the others. */
    throttle,
    async stop() {
      await Promise.all(workers.map((worker) => worker.terminate()));
      await Promise.all(sessions.map((session) => session.detach()));
    },
  };
}
