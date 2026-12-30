// The one source a track is named by: the player compares sources to tell which song sounds, so the
// track table, the queue, a saved player and a takeover all take it from here (FTC-PLAYER-031: a CUE
// track named `/track?path=cue%3A...` by its button and `/track?cue=...` by its queue kept the old
// song's title while it played). A CUE track's path is its segment reference (`cue:`), no file.
function playerTrackSource({ path = '', mediaRef = '', cueSegmentRef = '' } = {}) {
  const trackPath = String(path || '');
  const segment = String(cueSegmentRef || '') || (trackPath.startsWith('cue:') ? trackPath : '');
  if (trackPath && trackPath !== segment) return `/track?path=${encodeURIComponent(trackPath)}`;
  if (mediaRef) return `/track?ref=${encodeURIComponent(String(mediaRef))}`;
  return `/track?cue=${encodeURIComponent(segment)}`;
}
