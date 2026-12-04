/** Seconds in a displayed length: "m:ss", "h:mm:ss", or the album total's "1h 02m" / "25m 30s" / "45s". */
export function displayedDurationSeconds(text) {
  const value = String(text || '').trim();
  const clock = /^(?:(\d+):)?(\d+):(\d{2})$/u.exec(value);
  if (clock) return Number(clock[1] || 0) * 3600 + Number(clock[2]) * 60 + Number(clock[3]);
  const units = /^(?:(\d+)h)?\s*(?:(\d+)m)?\s*(?:(\d+)s)?$/u.exec(value);
  if (units && value) return Number(units[1] || 0) * 3600 + Number(units[2] || 0) * 60 + Number(units[3] || 0);
  throw new Error(`Unrecognised displayed length: ${JSON.stringify(value)}`);
}

/** The seconds after "<label>: " in a summary line such as "CD 1 Length: 4:00". */
export function summaryLineSeconds(line, label) {
  const prefix = `${label}: `;
  if (!String(line).startsWith(prefix)) throw new Error(`Expected "${line}" to start with "${prefix}"`);
  return displayedDurationSeconds(String(line).slice(prefix.length));
}
