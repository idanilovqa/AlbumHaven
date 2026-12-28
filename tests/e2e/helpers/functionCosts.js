// Which of the page's functions the time went to while `run` ran: Chrome's own sampling profile, for a diagnosis.
export async function functionCosts(page, run, { top = 14 } = {}) {
  const session = await page.context().newCDPSession(page);
  try {
    await session.send('Profiler.enable');
    await session.send('Profiler.setSamplingInterval', { interval: 500 });
    await session.send('Profiler.start');
    await run();
    const { profile } = await session.send('Profiler.stop');
    const nodes = new Map(profile.nodes.map((node) => [node.id, { ...node, own: 0 }]));
    profile.samples.forEach((id, index) => { nodes.get(id).own += (profile.timeDeltas[index] || 0) / 1000; });
    const nameOf = ({ callFrame }) => `${callFrame.functionName || '(anonymous)'}:${callFrame.lineNumber + 1}`;
    const own = new Map();
    const whole = new Map();
    // Each function's own time, and its time with all it called; one that calls itself counts once.
    const visit = (id, above) => {
      const node = nodes.get(id);
      const name = nameOf(node);
      const inside = (node.children || []).reduce((sum, child) => sum + visit(child, new Set([...above, name])), node.own);
      own.set(name, (own.get(name) || 0) + node.own);
      if (!above.has(name)) whole.set(name, (whole.get(name) || 0) + inside);
      return inside;
    };
    visit(profile.nodes[0].id, new Set());
    const list = (times) => [...times].filter(([name]) => !/^\((?:idle|root|program)\)/u.test(name))
      .sort((left, right) => right[1] - left[1]).slice(0, top).map(([name, ms]) => `${name} ${Math.round(ms)}`);
    return { own: list(own), whole: list(whole) };
  } finally {
    await session.detach();
  }
}
