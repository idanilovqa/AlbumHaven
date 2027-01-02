// Seeds each Delivery 1 composite case after checkpoint restore and before its app starts.
import { execFile } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { resolveIsolatedE2ESetupConnection } from './isolatedPostgresConnection.js';
import { resolvePsqlCommands } from './postgresClientCommand.js';
import { TAG_WARNING_CASES } from './musicbrainzTagWarningsFixture.js';

const PINNED_MATCHER_VERSION = 999;

function literal(value) {
  if (value === null || value === undefined) return 'null';
  return `convert_from(decode('${Buffer.from(String(value)).toString('base64')}','base64'),'UTF8')`;
}

export async function createMusicBrainzIdentityFixture() {
  const connection = resolveIsolatedE2ESetupConnection(process.env.ALBUM_HAVEN_FAKE_E2E_SETUP_DATABASE_URL);
  const env = { ...process.env, PGCLIENTENCODING: 'UTF8' };
  delete env.PGDATABASE;
  if (connection.password) env.PGPASSWORD = connection.password;
  const exec = promisify(execFile);
  const sql = async (statement) => {
    const commands = resolvePsqlCommands(env, process.platform);
    for (let index = 0; index < commands.length; index += 1) {
      try {
        return (await exec(commands[index], ['--no-psqlrc', '--quiet', '--tuples-only', '--no-align',
          `--dbname=${connection.databaseTarget}`, '--set=ON_ERROR_STOP=1', '--command', statement],
        { env, windowsHide: true, encoding: 'utf8' })).stdout.trim();
      } catch (error) {
        if (error.code !== 'ENOENT' || index === commands.length - 1) throw error;
      }
    }
    return '';
  };
  async function localArtist(name) {
    const row = JSON.parse(await sql(`select jsonb_build_object('artist', a.id, 'library', a.library_id)
      from library.local_artists a where a.name = ${literal(name)}
        and exists (select 1 from library.local_albums al where al.artist_id = a.id) order by a.id limit 1`) || 'null');
    if (!row) throw new Error(`No present fixture artist named ${name}`);
    return row;
  }

  async function localAlbum(artistName, albumTitle) {
    const row = JSON.parse(await sql(`select jsonb_build_object('key', al.album_key, 'library', al.library_id)
      from library.local_albums al join library.local_artists a on a.id = al.artist_id
      where a.name = ${literal(artistName)} and al.title = ${literal(albumTitle)} order by al.id limit 1`) || 'null');
    if (!row) throw new Error(`No fixture album ${albumTitle} by ${artistName}`);
    return row;
  }

  async function upsertMusicBrainzArtist({ mbid, name, sortName = name, nativeName = null, aliases = [],
    disambiguation = null, kind = 'Group', country = null, genres = [], discogsArtistId = null }) {
    await sql(`begin;
      insert into integration.musicbrainz_artists (mbid, canonical_name, sort_name, preferred_native_name, disambiguation, artist_kind,
        discogs_artist_id, refreshed_at)
      values ('${mbid}', ${literal(name)}, ${literal(sortName)}, ${literal(nativeName)}, ${literal(disambiguation)}, ${literal(kind)},
        ${discogsArtistId === null ? 'null' : Number(discogsArtistId)}, now())
      on conflict (mbid) do update set canonical_name = excluded.canonical_name, sort_name = excluded.sort_name,
        preferred_native_name = excluded.preferred_native_name, disambiguation = excluded.disambiguation, artist_kind = excluded.artist_kind,
        discogs_artist_id = excluded.discogs_artist_id;
      delete from integration.musicbrainz_artist_aliases where artist_mbid = '${mbid}';
      delete from integration.musicbrainz_artist_countries where artist_mbid = '${mbid}';
      delete from integration.musicbrainz_artist_tags where artist_mbid = '${mbid}';
      ${aliases.map((alias) => `insert into integration.musicbrainz_artist_aliases
        (artist_mbid, alias_name, alias_normalized, sort_name, locale, alias_kind, is_primary_for_locale, provenance, observed_at)
        values ('${mbid}', ${literal(alias.name)}, ${literal(alias.name.toLowerCase())}, ${literal(alias.sortName || alias.name)},
          ${literal(alias.locale || null)}, ${literal(alias.kind || null)}, ${alias.primary ? 'true' : 'false'}, 'musicbrainz', now());`).join('\n')}
      ${country ? `insert into integration.musicbrainz_artist_countries (artist_mbid, country_code, country_name, provenance, observed_at)
        values ('${mbid}', ${literal(country.code)}, ${literal(country.name)}, 'musicbrainz', now());` : ''}
      ${genres.map((genre) => `insert into integration.musicbrainz_artist_tags
        (artist_mbid, tag_name, tag_normalized, vote_count, is_genre, provenance)
        values ('${mbid}', ${literal(genre.name)}, ${literal(genre.name.toLowerCase())},
          ${Number(genre.voteCount)}, ${genre.isGenre === false ? 'false' : 'true'}, 'musicbrainz');`).join('\n')}
      commit;`);
  }

  async function writeMatch(artist, {
    state, mbid = null, creditName = null, decisionSource = 'manual', matcherVersion = PINNED_MATCHER_VERSION,
  }) {
    await sql(`insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, artist_mbid, state,
        decision_source, confidence, evidence_summary, selected_at, matcher_version, credit_name)
      values (${artist.library}, ${artist.artist}, ${mbid ? `'${mbid}'` : 'null'}, '${state}', '${decisionSource}', 1,
        'E2E MusicBrainz identity fixture', now(), ${matcherVersion}, ${literal(creditName)})
      on conflict (library_id, local_artist_id) do update set artist_mbid = excluded.artist_mbid, state = excluded.state,
        decision_source = excluded.decision_source, matcher_version = excluded.matcher_version,
        credit_name = excluded.credit_name`);
  }

  async function writeProblem(artist, reasonCode, candidateCount) {
    await sql(`insert into library.metadata_enrichment_problems (library_id, local_artist_id, reason_code, lifecycle_state,
        safe_display_context, candidate_count, observed_at, first_observed_at, last_observed_at)
      values (${artist.library}, ${artist.artist}, '${reasonCode}', 'active',
        (select name from library.local_artists where id = ${artist.artist}), ${Number(candidateCount)}, now(), now(), now())`);
  }

  async function writeCandidates(artist, candidates) {
    await sql(`delete from library.local_artist_musicbrainz_candidates where local_artist_id = ${artist.artist};
      ${candidates.map((candidate) => `insert into library.local_artist_musicbrainz_candidates
        (library_id, local_artist_id, artist_mbid, candidate_score, evidence_summary, observed_at)
        values (${artist.library}, ${artist.artist}, '${candidate.mbid}', 1,
          ${literal(candidate.evidence || '1 of 1 album agree')}, now());`).join('\n')}`);
  }

  async function renameArtistAlbum(sourceArtist, artistName, albumName) {
    const artist = await localArtist(sourceArtist);
    const album = JSON.parse(await sql(`select jsonb_build_object('key', album_key, 'title', title)
      from library.local_albums where artist_id = ${artist.artist} order by id limit 1`) || 'null');
    if (!album) throw new Error(`No fixture album for ${sourceArtist}`);
    await sql(`begin;
      update library.local_artists set name = ${literal(artistName)} where id = ${artist.artist};
      update library.local_albums set title = ${literal(albumName)}, metadata = metadata
        || jsonb_build_object('album_artist', ${literal(artistName)})
        where library_id = ${artist.library} and album_key = ${literal(album.key)};
      commit;`);
    return artist;
  }

  async function queueJob(artist, {
    state = 'queued', reason, priority = 0, attemptCount = 0, nextAttempt = 'now()', kind = 'musicbrainz_artist_enrichment',
  }) {
    return sql(`insert into ops.metadata_enrichment_jobs (library_id, local_artist_id, target_kind, job_kind, reason,
        state, priority, attempt_count, next_attempt_at, provider_classification, provider_observed_at, created_at, updated_at)
      values (${artist.library}, ${artist.artist}, 'artist', ${literal(kind)}, ${literal(reason)},
        '${state}', ${Number(priority)}, ${attemptCount}, ${nextAttempt}, ${state === 'exhausted' ? "'provider_unavailable'" : 'null'},
        ${state === 'exhausted' ? 'now()' : 'null'}, now(), now()) returning id`);
  }

  return {
    /** A matched artist: MusicBrainz name, country, genres and Discogs link. */
    async matchArtist(name, musicbrainz, { creditName = null } = {}) {
      const artist = await localArtist(name);
      await upsertMusicBrainzArtist(musicbrainz);
      await writeMatch(artist, { state: 'matched', mbid: musicbrainz.mbid, creditName });
    },
    /** Albums of one local name held by several MusicBrainz artists, by album title. */
    async splitArtist(name, owners) {
      const artist = await localArtist(name);
      for (const owner of owners) await upsertMusicBrainzArtist(owner);
      await writeMatch(artist, { state: 'per_album' });
      await this.assignAlbums(artist, owners);
    },
    async notFoundArtist(name) {
      const artist = await localArtist(name);
      await writeMatch(artist, { state: 'not_found' });
      await writeProblem(artist, 'musicbrainz_artist_not_found', 0);
    },
    async readStoredArtist(mbid) {
      return JSON.parse(await sql(`select jsonb_build_object(
          'canonicalName', artist.canonical_name,
          'sortName', artist.sort_name,
          'nativeName', artist.preferred_native_name,
          'aliases', coalesce((select jsonb_agg(alias.alias_name order by alias.alias_name)
            from integration.musicbrainz_artist_aliases alias where alias.artist_mbid = artist.mbid), '[]'::jsonb))
        from integration.musicbrainz_artists artist where artist.mbid = '${mbid}'`) || 'null');
    },
    async multipleArtist(name, candidates) {
      const artist = await localArtist(name);
      for (const candidate of candidates) await upsertMusicBrainzArtist(candidate);
      await writeMatch(artist, { state: 'ambiguous' });
      await writeCandidates(artist, candidates);
      await writeProblem(artist, 'musicbrainz_artist_ambiguous', candidates.length);
    },
    async conflictArtist(name, current, suggestion) {
      const artist = await localArtist(name);
      await upsertMusicBrainzArtist(current);
      await upsertMusicBrainzArtist(suggestion);
      await writeMatch(artist, { state: 'conflict', mbid: current.mbid });
      await writeCandidates(artist, [suggestion]);
      await writeProblem(artist, 'musicbrainz_artist_metadata_conflict', 1);
    },
    async hydrationArtist(sourceArtist, name, album, musicbrainz) {
      const artist = await renameArtistAlbum(sourceArtist, name, album);
      await sql(`update library.local_artists set mbid = '${musicbrainz.mbid}' where id = ${artist.artist}`);
      await upsertMusicBrainzArtist({ mbid: musicbrainz.mbid, name });
      await writeMatch(artist, {
        state: 'matched', mbid: musicbrainz.mbid, decisionSource: 'automatic', matcherVersion: 1,
      });
      await queueJob(artist, { reason: 'stale_refresh', priority: 100 });
    },
    async renamedMatchedArtist(sourceArtist, name, album, musicbrainz, options = {}) {
      const artist = await renameArtistAlbum(sourceArtist, name, album);
      await this.matchArtist(name, musicbrainz, options);
      await this.assignAlbums(artist, [{ ...musicbrainz, albums: [album], tagDiffers: musicbrainz.name !== name }]);
    },
    async providerUnavailableArtist(sourceArtist, name, album, musicbrainz) {
      const artist = await renameArtistAlbum(sourceArtist, name, album);
      await upsertMusicBrainzArtist(musicbrainz);
      await writeMatch(artist, {
        state: 'matched', mbid: musicbrainz.mbid, decisionSource: 'automatic', matcherVersion: PINNED_MATCHER_VERSION,
      });
      await sql(`update library.local_artist_musicbrainz_matches set last_verified_at = now()
        where library_id = ${artist.library} and local_artist_id = ${artist.artist}`);
      const jobId = await queueJob(artist, {
        state: 'exhausted', reason: 'automatic_retry', attemptCount: 8, nextAttempt: "now() + interval '1 minute'",
      });
      await sql(`insert into library.metadata_enrichment_problems (library_id, local_artist_id, reason_code,
          lifecycle_state, safe_display_context, candidate_count, related_job_id, observed_at, first_observed_at, last_observed_at)
        values (${artist.library}, ${artist.artist}, 'musicbrainz_provider_retry_exhausted', 'active', ${literal(name)}, 0,
          ${Number(jobId)}, now(), now(), now())`);
    },
    async ratingMismatch(sourceArtist, artistName, albumName, appRating, fileRating) {
      const artist = await renameArtistAlbum(sourceArtist, artistName, albumName);
      const album = JSON.parse(await sql(`select jsonb_build_object('library', library_id, 'key', album_key)
        from library.local_albums where artist_id = ${artist.artist} order by id limit 1`) || 'null');
      const accountId = await sql(`select owner_account_id from library.libraries
        where id = ${album.library}`);
      await sql(`begin;
        update library.local_albums set cover_path = 'fixture-cover.jpg', metadata = metadata
          || jsonb_build_object('local_cover_width', 1200, 'local_cover_height', 1200, 'tag_album_rating', ${Number(fileRating)})
          where library_id = ${album.library} and album_key = ${literal(album.key)};
        insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
          values (${Number(accountId)}, ${album.library}, ${literal(album.key)}, ${Number(appRating)}, 'user')
          on conflict (account_id, library_id, album_key) do update set rating = excluded.rating, provenance = excluded.provenance;
        commit;`);
    },
    async assignAlbums(artist, owners) {
      for (const owner of owners) {
        const count = await sql(`with inserted as (insert into library.local_album_artist_identities
            (library_id, album_key, artist_mbid, decision_source, evidence, tag_differs, matcher_version)
          select al.library_id, al.album_key, '${owner.mbid}', 'manual', '{}'::jsonb,
            ${owner.tagDiffers ? 'true' : 'false'}, ${PINNED_MATCHER_VERSION}
          from library.local_albums al where al.artist_id = ${artist.artist}
            and al.title = any(array[${owner.albums.map(literal).join(',')}])
          on conflict (library_id, album_key) do update set artist_mbid = excluded.artist_mbid,
            tag_differs = excluded.tag_differs
          returning 1) select count(*) from inserted`);
        if (Number(count) !== owner.albums.length) throw new Error(`Expected ${owner.albums.length} albums for ${owner.name}, got ${count}`);
      }
    },
    /**
     * "MBID: Artist undecided" (row 12): a split name whose album the recordings left
     * undecided, with stored suggestions (0259); ``suggestions`` are {mbid, found, favoured}.
     */
    async undecidedAlbum(sourceArtist, name, album, owners, suggestions) {
      const artist = await renameArtistAlbum(sourceArtist, name, album);
      // A band's "(Sweden)" is read by the artist's key, which follows its name.
      await sql(`update library.local_artists set artist_key = ${literal(name.toLowerCase())} where id = ${artist.artist}`);
      for (const owner of owners) await upsertMusicBrainzArtist(owner);
      await writeMatch(artist, { state: 'per_album' });
      await sql(`insert into library.local_album_artist_suggestions (library_id, album_key, artist_mbid, found_count,
          sampled_count, folder_album, favoured, matcher_version, observed_at)
        select al.library_id, al.album_key, s.mbid::uuid, s.found, 3, null, s.favoured, ${PINNED_MATCHER_VERSION}, now()
        from library.local_albums al
        cross join (values ${suggestions.map((item) => `('${item.mbid}', ${Number(item.found)}, ${item.favoured ? 'true' : 'false'})`).join(', ')})
          as s(mbid, found, favoured)
        where al.artist_id = ${artist.artist} and al.title = ${literal(album)}`);
    },
    /**
     * Renames ``sourceArtist`` to ``artistName`` and its first albums (by id) to ``titles``, and files
     * every one of them under the MusicBrainz artist ``musicbrainz``. Returns each title's album key.
     */
    async infoAlbums(sourceArtist, artistName, titles, musicbrainz) {
      const artist = await localArtist(sourceArtist);
      const keys = JSON.parse(await sql(`select coalesce(jsonb_agg(album_key order by id), '[]'::jsonb) from (
          select id, album_key from library.local_albums where artist_id = ${artist.artist}
          order by id limit ${titles.length}) albums`));
      if (keys.length !== titles.length) throw new Error(`${sourceArtist} has ${keys.length} albums, not ${titles.length}`);
      await upsertMusicBrainzArtist(musicbrainz);
      await writeMatch(artist, { state: 'matched', mbid: musicbrainz.mbid });
      await sql(`begin;
        update library.local_artists set name = ${literal(artistName)} where id = ${artist.artist};
        ${keys.map((key, index) => `update library.local_albums set title = ${literal(titles[index])}, metadata = metadata
            || jsonb_build_object('album_artist', ${literal(artistName)})
          where library_id = ${artist.library} and album_key = ${literal(key)};
          insert into library.local_album_artist_identities (library_id, album_key, artist_mbid, decision_source,
            evidence, tag_differs, matcher_version)
          values (${artist.library}, ${literal(key)}, '${musicbrainz.mbid}', 'automatic', '{}'::jsonb, false,
            ${PINNED_MATCHER_VERSION})
          on conflict (library_id, album_key) do update set artist_mbid = excluded.artist_mbid;`).join('\n')}
        commit;`);
      return { ...artist, keys: Object.fromEntries(titles.map((title, index) => [title, keys[index]])) };
    },
    /** The matcher's automatic release decision for one album, with the group and release it names. */
    async releaseDecision(artist, albumKey, { group, release, title, year, artistMbid }) {
      await sql(`begin;
        insert into integration.musicbrainz_release_groups (mbid, title, primary_type, first_release_date, refreshed_at)
          values ('${group}', ${literal(title)}, 'Album', '${Number(year)}', now()) on conflict (mbid) do nothing;
        insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date, refreshed_at)
          values ('${release}', '${group}', ${literal(title)}, '${Number(year)}', now()) on conflict (mbid) do nothing;
        insert into library.local_album_musicbrainz_releases (library_id, album_key, state, artist_mbid,
            release_group_mbid, release_mbid, signals, decision_source, matcher_version, observed_at)
          values (${artist.library}, ${literal(albumKey)}, 'release', '${artistMbid}', '${group}', '${release}',
            '{track_list,track_count}', 'automatic', ${PINNED_MATCHER_VERSION}, now());
        commit;`);
    },
    /** Every album of the artist without a decision gets an unresolved one, so the release worker's sweep finds
     * nothing due for the artist and never re-decides its albums while a case reads them. */
    async albumsDecided(artist, artistMbid) {
      await sql(`insert into library.local_album_musicbrainz_releases (library_id, album_key, state, artist_mbid,
          diagnostic, decision_source, matcher_version, observed_at)
        select albums.library_id, albums.album_key, 'unresolved', '${artistMbid}', 'no_title_match', 'automatic',
               ${PINNED_MATCHER_VERSION}, now()
        from library.local_albums albums
        where albums.library_id = ${artist.library} and albums.artist_id = ${artist.artist}
        on conflict do nothing;`);
    },
    /** What the look-up by the songs' sound came to for an album (0955): stored as waiting, then finished, as the app
     * does, so the album is marked for its comparison. */
    async soundLookup(artist, albumKey, { result, group = null, title = null, songs, agreeing }) {
      await sql(`begin;
        insert into library.sound_lookups (library_id, album_key, due_at)
          values (${artist.library}, ${literal(albumKey)}, now() + interval '30 days');
        update library.sound_lookups set result = '${result}', release_group_mbid = ${group ? `'${group}'` : 'null'},
            release_group_title = ${literal(title)}, songs = ${Number(songs)}, asked = ${Number(songs)},
            agreeing = ${Number(agreeing)}, finished_at = now()
          where library_id = ${artist.library} and album_key = ${literal(albumKey)};
        commit;`);
    },
    /** MusicBrainz has no release for the album: what the release matcher's comparison records of it. */
    async albumUnknown(artist, albumKey) {
      await sql(`insert into library.musicbrainz_contribution_flags (library_id, target_kind, album_key, source, reason)
        values (${artist.library}, 'album', ${literal(albumKey)}, 'automatic', 'missing_from_musicbrainz')`);
    },
    /** The album was unlinked from MusicBrainz by hand: it keeps no release and no artist of its own, and its unlink
     * is stored. */
    async albumUnlinked(artist, albumKey) {
      await sql(`begin;
        delete from library.local_album_musicbrainz_releases
          where library_id = ${artist.library} and album_key = ${literal(albumKey)};
        delete from library.local_album_artist_identities
          where library_id = ${artist.library} and album_key = ${literal(albumKey)};
        insert into library.local_album_release_unlinks (library_id, album_key, unlinked_at)
          values (${artist.library}, ${literal(albumKey)}, now());
        commit;`);
    },
    /** The artist's albums are not looked up on Discogs again, so the app keeps the seeded answers: its last look-up
     * used up its retries, and rests a week. */
    async discogsLookupsRest(artist) {
      await queueJob(artist, {
        state: 'exhausted', kind: 'album_discogs_lookup', reason: 'album_releases_decided', attemptCount: 8,
        nextAttempt: "now() + interval '7 days'",
      });
    },
    /** MusicBrainz has the album, with no edition of it decided: its release group alone. */
    async releaseGroupDecision(artist, albumKey, { group, title, artistMbid }) {
      await sql(`begin;
        insert into integration.musicbrainz_release_groups (mbid, title, refreshed_at)
          values ('${group}', ${literal(title)}, now()) on conflict (mbid) do nothing;
        insert into library.local_album_musicbrainz_releases (library_id, album_key, state, artist_mbid,
            release_group_mbid, decision_source, matcher_version, observed_at)
          values (${artist.library}, ${literal(albumKey)}, 'release_group', '${artistMbid}', '${group}', 'automatic',
            ${PINNED_MATCHER_VERSION}, now());
        commit;`);
    },
    /** The album's Discogs look-up found an edition MusicBrainz lacks (0452). */
    async discogsEditionMusicBrainzLacks(artistName, albumTitle, releaseId) {
      await this.discogsRelease(releaseId, { title: albumTitle });
      await this.discogsLookupFound(artistName, albumTitle, releaseId);
      await sql(`update library.local_album_discogs_lookups set mb_needs_update = 'discogs_edition'
        where discogs_release_id = ${Number(releaseId)}`);
    },
    /** Brings the next job for the artist's albums still waiting for their search forward; it is queued to run
     * minutes after the one before. One claimed before its albums' copies are told apart again is put back for two
     * minutes (album_copies_wait.py) and is brought forward too. Changes nothing while neither waits. */
    async askWaitingAlbumsNow(name) {
      const artist = await localArtist(name);
      await sql(`update ops.metadata_enrichment_jobs set next_attempt_at = now()
        where library_id = ${artist.library} and local_artist_id = ${artist.artist}
          and reason = 'album_release_continues' and next_attempt_at > now()
          and (state = 'queued'
               or (state = 'retry_wait' and provider_classification = 'copies_out_of_date'));`);
    },
    /** Release groups MusicBrainz Info suggests for an album without a release (0427), best first. */
    async releaseSuggestions(artist, albumKey, suggestions) {
      await sql(`begin;
        ${suggestions.map((item, index) => `insert into integration.musicbrainz_release_groups
            (mbid, title, primary_type, first_release_date, refreshed_at)
          values ('${item.mbid}', ${literal(item.title)}, 'Album', '${Number(item.year)}', now()) on conflict (mbid) do nothing;
          ${item.discogs ? `insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date, refreshed_at)
            values ('${item.release}', '${item.mbid}', ${literal(item.title)}, '${Number(item.year)}', now()) on conflict (mbid) do nothing;
          insert into integration.discogs_release_musicbrainz_releases (discogs_release_id, state, release_mbid, how, checked_at)
            values (${Number(item.discogs)}, 'found', '${item.release}', 'url_relation', now());` : ''}
          insert into library.local_album_musicbrainz_release_suggestions (library_id, album_key, rank, release_group_mbid,
            title_agrees, tracks_agree, track_count, artist_name, release_track_count, matcher_version, observed_at)
          values (${artist.library}, ${literal(albumKey)}, ${index + 1}, '${item.mbid}', ${item.titleAgrees ? 'true' : 'false'},
            ${item.tracksAgree === null ? 'null' : Number(item.tracksAgree)}, ${Number(item.trackCount)}, ${
  item.artist ? literal(item.artist) : 'null'}, ${item.releaseTracks ? Number(item.releaseTracks) : 'null'},
            ${PINNED_MATCHER_VERSION}, now());`).join('\n')}
        commit;`);
    },
    /** Gives an album's tracks, in track order, these [title, seconds] pairs; with no seconds a length stays. */
    async albumTracks(artist, albumKey, tracks) {
      const changed = Number(await sql(`with given (track_number, title, seconds) as (values
          ${tracks.map(([title, seconds], index) => `(${index + 1}, ${literal(title)}, ${
    seconds === null ? 'null::numeric' : Number(seconds)})`).join(', ')}),
        updated as (update library.local_tracks tracks set title = given.title,
            duration_seconds = coalesce(given.seconds, tracks.duration_seconds)
          from given, library.local_albums albums
          where albums.library_id = ${artist.library} and albums.album_key = ${literal(albumKey)}
            and tracks.album_id = albums.id and tracks.track_number = given.track_number returning 1)
        select count(*) from updated`));
      if (changed !== tracks.length) throw new Error(`Expected ${tracks.length} tracks for ${albumKey}, changed ${changed}`);
    },
    /** Leaves the album its first ``count`` songs. */
    async albumKeepsTracks(artist, albumKey, count) {
      const left = Number(await sql(`with gone as (delete from library.local_tracks tracks using library.local_albums albums
          where albums.library_id = ${artist.library} and albums.album_key = ${literal(albumKey)}
            and tracks.album_id = albums.id and tracks.track_number > ${Number(count)} returning 1)
        select (select count(*) from library.local_tracks tracks join library.local_albums albums
                  on albums.id = tracks.album_id
                where albums.library_id = ${artist.library} and albums.album_key = ${literal(albumKey)})
               - (select count(*) from gone)`));
      if (left !== Number(count)) throw new Error(`Expected ${count} songs left for ${albumKey}, found ${left}`);
    },
    /** Gives the artist's album these track titles, in track order; the lengths stay. */
    async albumTitles(artistName, albumTitle, titles) {
      const album = await localAlbum(artistName, albumTitle);
      await this.albumTracks({ library: album.library }, album.key, titles.map((title) => [title, null]));
    },
    /** An Unconfirmed match: one suggested artist and an active Problematic Files problem. */
    async unconfirmedArtist(name, suggestion) {
      const artist = await localArtist(name);
      await upsertMusicBrainzArtist(suggestion);
      await sql(`begin;
        insert into library.local_artist_musicbrainz_matches (library_id, local_artist_id, state, decision_source,
          confidence, evidence_summary, matcher_version)
        values (${artist.library}, ${artist.artist}, 'manual_review', 'automatic', 0,
          'One MusicBrainz artist has this name, but none of your albums confirm it.', ${PINNED_MATCHER_VERSION})
        on conflict (library_id, local_artist_id) do update set state = excluded.state, artist_mbid = null,
          decision_source = 'automatic', matcher_version = excluded.matcher_version, evidence_summary = excluded.evidence_summary;
        delete from library.local_artist_musicbrainz_candidates where local_artist_id = ${artist.artist};
        insert into library.local_artist_musicbrainz_candidates (library_id, local_artist_id, artist_mbid,
          candidate_score, evidence_summary, observed_at)
        values (${artist.library}, ${artist.artist}, '${suggestion.mbid}', 1, '0 of 1 album agree', now());
        commit;`);
      await writeProblem(artist, 'musicbrainz_manual_review_required', 1);
    },
    /** A stored Discogs release: its year, tracklist ([title], track N is position N), genres, styles and
     * formats. ``lengthsOf`` ({ artist, album }) gives each track the length of that local album's track of the
     * same number, as a release of the album has. */
    async discogsRelease(id, { title, year = null, tracks = [], genres = [], styles = [], formats = [], lengthsOf = null }) {
      const tracklist = tracks.map((track, index) => ({ position: String(index + 1), title: track, length: null }));
      await sql(`insert into integration.discogs_releases (id, title, release_year, tracks, genres, styles, genre_pill_names, formats, details_version,
          refreshed_at)
        values (${Number(id)}, ${literal(title)}, ${year === null ? 'null' : Number(year)}, ${literal(JSON.stringify(tracklist))}::jsonb,
          array(select jsonb_array_elements_text(${literal(JSON.stringify(genres))}::jsonb)),
          array(select jsonb_array_elements_text(${literal(JSON.stringify(styles))}::jsonb)),
          integration.discogs_genre_pill_names(array(select jsonb_array_elements_text(${literal(JSON.stringify(genres))}::jsonb)),
            array(select jsonb_array_elements_text(${literal(JSON.stringify(styles))}::jsonb))),
          ${literal(JSON.stringify(formats))}::jsonb, 1, now())
        on conflict (id) do update set title = excluded.title, release_year = excluded.release_year, tracks = excluded.tracks, genres = excluded.genres,
          styles = excluded.styles, genre_pill_names = excluded.genre_pill_names, formats = excluded.formats, details_version = 1, refreshed_at = now()`);
      if (lengthsOf) {
        const album = await localAlbum(lengthsOf.artist, lengthsOf.album);
        await sql(`update integration.discogs_releases release set tracks = (
            select jsonb_agg(track.value || jsonb_build_object('length', round(local.duration_seconds * 1000))
                             order by track.number)
            from jsonb_array_elements(release.tracks) with ordinality as track(value, number)
            join library.local_albums album on album.library_id = ${album.library} and album.album_key = ${literal(album.key)}
            left join library.local_tracks local on local.album_id = album.id and local.track_number = track.number)
          where release.id = ${Number(id)}`);
      }
    },
    /** A per-album Discogs lookup that found ``releaseId`` for the artist's album. */
    async discogsLookupFound(artistName, albumTitle, releaseId) {
      const album = await localAlbum(artistName, albumTitle);
      await sql(`insert into library.local_album_discogs_lookups (library_id, album_key, state, discogs_release_id,
          searched_signature, observed_at)
        values (${album.library}, ${literal(album.key)}, 'found', ${Number(releaseId)}, 'e2e-fixture', now())
        on conflict (library_id, album_key) do update set state = 'found', discogs_release_id = excluded.discogs_release_id`);
    },
    /** The artist fallback's Discogs release for the artist's album. */
    async discogsFallbackRelease(artistName, albumTitle, releaseId) {
      const album = await localAlbum(artistName, albumTitle);
      await sql(`insert into library.local_album_discogs_releases (library_id, album_key, discogs_release_id, observed_at)
        values (${album.library}, ${literal(album.key)}, ${Number(releaseId)}, now())
        on conflict (library_id, album_key) do update set discogs_release_id = excluded.discogs_release_id`);
    },
    /** A certain Discogs identity for an artist MusicBrainz lacks, with its profile's country and top genres. */
    async discogsArtistIdentity(name, { id, country = null, genres = [] }) {
      const artist = await localArtist(name);
      await sql(`begin;
        insert into integration.discogs_artists (id, name, country, profile_read_at, refreshed_at)
        values (${Number(id)}, ${literal(name)}, ${literal(country)}, now(), now())
        on conflict (id) do update set name = excluded.name, country = excluded.country, profile_read_at = now();
        insert into library.local_artist_discogs_identities (library_id, local_artist_id, state, discogs_artist_id,
          source, genres, observed_at)
        values (${artist.library}, ${artist.artist}, 'found', ${Number(id)}, 'discogs_fallback',
          array(select jsonb_array_elements_text(${literal(JSON.stringify(genres))}::jsonb)), now())
        on conflict (library_id, local_artist_id) do update set state = 'found', discogs_artist_id = excluded.discogs_artist_id,
          source = excluded.source, certainty_tier = null, genres = excluded.genres;
        commit;`);
    },
    /** Gives one album its tagged title and edition tag (none when blank), by album key. */
    async albumEdition(artist, albumKey, title, edition = '') {
      await sql(`update library.local_albums set title = ${literal(title)},
          metadata = (metadata - 'edition') || ${edition ? `jsonb_build_object('edition', ${literal(edition)})` : `'{}'::jsonb`}
        where library_id = ${artist.library} and album_key = ${literal(albumKey)}`);
    },
    /** A song's stored credit line ("feat. A; feat. B": each name its own part), by track number. */
    async trackCredit(artist, albumKey, trackNumber, credit) {
      const changed = Number(await sql(`with updated as (update library.local_tracks tracks
          set metadata = coalesce(tracks.metadata, '{}'::jsonb) || jsonb_build_object('secondaryCredit', ${literal(credit)})
          from library.local_albums albums
          where albums.library_id = ${artist.library} and albums.album_key = ${literal(albumKey)}
            and tracks.album_id = albums.id and tracks.track_number = ${Number(trackNumber)} returning 1)
        select count(*) from updated`));
      if (changed !== 1) throw new Error(`Expected one track ${trackNumber} for ${albumKey}, changed ${changed}`);
    },
    /**
     * A certain release for one album, built from the album's own songs in their order, with every song paired:
     * ``discs`` ([[name or null, song count], …]) are the release's media, ``titles`` ({ local number: title }) the
     * songs the release names differently. The application's own compare then stores what the album shows.
     */
    /** An album decided on a release with these discs, and what the matcher stored of how the files fit it: the
     * pairs, the release's tracks no file holds, and whether no edition fits (the labels of Problematic Files). */
    async editionDecision(artist, albumKey, { group, release, title, media, artistMbid, pairing, unpaired = [],
      status = 'Official', noMatchingEdition = false }) {
      await sql(`begin;
        insert into integration.musicbrainz_release_groups (mbid, title, primary_type, refreshed_at)
          values ('${group}', ${literal(title)}, 'Album', now()) on conflict (mbid) do nothing;
        insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, status, media, refreshed_at)
          values ('${release}', '${group}', ${literal(title)}, ${literal(status)}, ${literal(JSON.stringify(media))}::jsonb, now());
        insert into library.local_album_musicbrainz_releases (library_id, album_key, state, artist_mbid,
            release_group_mbid, release_mbid, track_pairing, unpaired_release_positions, no_matching_edition,
            signals, decision_source, matcher_version, observed_at)
          values (${artist.library}, ${literal(albumKey)}, 'release', '${artistMbid}', '${group}', '${release}',
            ${literal(JSON.stringify(pairing))}::jsonb, ${literal(JSON.stringify(unpaired))}::jsonb,
            ${noMatchingEdition ? 'true' : 'false'}, '{track_list,track_count}', 'manual', ${PINNED_MATCHER_VERSION}, now());
        commit;`);
    },
    async certainRelease(artist, albumKey, { group, release, title, year, artistMbid, artistName, discs = null, titles = {} }) {
      const media = discs || [[null, 100000]];
      let first = 1;
      const ranges = media.map(([name, count], index) => {
        const range = { disc: index + 1, name, first, last: first + Number(count) - 1 };
        first += Number(count);
        return range;
      });
      const pick = (value) => `case ${ranges.map((range) => `when tracks.track_number <= ${range.last} then ${value(range)}`).join(' ')} end`;
      const credit = `jsonb_build_array(jsonb_build_object('name', ${literal(artistName)}, 'artist_mbid', '${artistMbid}',
        'artist_name', ${literal(artistName)}, 'join_phrase', ''))`;
      const releaseTitle = Object.keys(titles).length
        ? `case tracks.track_number ${Object.entries(titles).map(([number, name]) => `when ${Number(number)} then ${literal(name)}`).join(' ')} else tracks.title end`
        : 'tracks.title';
      const songs = `songs as (select tracks.track_number as number, ${releaseTitle} as title,
          round(greatest(coalesce(tracks.duration_seconds, 1), 1) * 1000) as length,
          ${pick((range) => range.disc)} as disc, ${pick((range) => `tracks.track_number - ${range.first - 1}`)} as position,
          ${pick((range) => literal(range.name))} as disc_name
        from library.local_tracks tracks join library.local_albums albums on albums.id = tracks.album_id
        where albums.library_id = ${artist.library} and albums.album_key = ${literal(albumKey)})`;
      const named = ranges.filter((range) => range.name).map((range) => ({ position: range.disc, name: range.name }));
      await sql(`begin;
        insert into integration.musicbrainz_release_groups (mbid, title, primary_type, first_release_date, refreshed_at)
          values ('${group}', ${literal(title)}, 'Album', '${Number(year)}', now()) on conflict (mbid) do nothing;
        with ${songs}
        insert into integration.musicbrainz_releases (mbid, release_group_mbid, title, release_date, artist_credit, media, refreshed_at)
          select '${release}', '${group}', ${literal(title)}, '${Number(year)}', ${credit},
            (select jsonb_agg(jsonb_build_object('position', medium.disc, 'title', medium.disc_name,
                'track_count', medium.track_count, 'tracks', medium.tracks) order by medium.disc)
             from (select songs.disc, max(songs.disc_name) as disc_name, count(*) as track_count,
                     jsonb_agg(jsonb_build_object('position', songs.position, 'title', songs.title, 'length', songs.length,
                       'artist_credit', ${credit}) order by songs.position) as tracks
                   from songs group by songs.disc) medium), now();
        with ${songs}
        insert into library.local_album_musicbrainz_releases (library_id, album_key, state, artist_mbid,
            release_group_mbid, release_mbid, match_quality, track_order_differs, track_pairing, disc_names, signals,
            decision_source, matcher_version, observed_at)
          select ${artist.library}, ${literal(albumKey)}, 'release', '${artistMbid}', '${group}', '${release}', 'order_exact', false,
            (select jsonb_agg(jsonb_build_object('disc_number', 1, 'track_number', songs.number,
                'release_disc', songs.disc, 'release_position', songs.position) order by songs.number) from songs),
            ${literal(JSON.stringify(named))}::jsonb, '{track_list,track_count}', 'automatic', ${PINNED_MATCHER_VERSION}, now();
        commit;`);
    },
  };
}

// U8: a third band of the name that no local album has is the suggested artist.
async function undecidedHarbourline(fixture) {
  await fixture.undecidedAlbum('Solo Voice', 'Harbourline', 'Harbourline Tides', [
    { mbid: '0e2e0001-0000-4000-8000-000000000019', name: 'Harbourline', disambiguation: 'UK band' },
    { mbid: '0e2e0001-0000-4000-8000-000000000020', name: 'Harbourline', disambiguation: 'Australian duo' },
    { mbid: '0e2e0001-0000-4000-8000-000000000021', name: 'Harbourline', disambiguation: 'Swedish trio',
      country: { code: 'SE', name: 'Sweden' } },
  ], [
    { mbid: '0e2e0001-0000-4000-8000-000000000021', found: 2, favoured: true },
    { mbid: '0e2e0001-0000-4000-8000-000000000019', found: 0, favoured: false },
  ]);
}

// These cases seed or match their album themselves, once the app runs: nothing is seeded before it
// starts. They are listed so their app runs with the MusicBrainz workers on, as every "musicbrainz:" case's does.
const seedsItself = async () => {};

// An undecided band's albums with their suggested releases (FTC-MBID-079), and ``more`` albums of the band besides.
async function releaseCandidateAlbums(fixture, more = []) {
  const { source, band, album, unlabelled, titledAlike, candidates, other } = RELEASE_CANDIDATES;
  const artist = await fixture.infoAlbums(source, band.name, [album, unlabelled, titledAlike.album, ...more], band);
  await fixture.releaseSuggestions(artist, artist.keys[titledAlike.album], [titledAlike.release]);
  await fixture.albumUnknown(artist, artist.keys[titledAlike.album]);
  await fixture.albumTracks(artist, artist.keys[album], MUSICBRAINZ_INFO.pasted.tracks);
  await fixture.discogsRelease(candidates[0].discogs, { title: candidates[0].title });
  await fixture.releaseSuggestions(artist, artist.keys[album], candidates);
  await fixture.albumUnknown(artist, artist.keys[album]);
  await fixture.releaseSuggestions(artist, artist.keys[unlabelled], [other]);
  await fixture.albumsDecided(artist, band.mbid);
  await fixture.discogsLookupsRest(artist);
  return artist;
}

const CASES = {
  'FTC-MB-SPLIT-001': seedsItself,
  'FTC-MB-SPLIT-002': seedsItself,
  'FTC-MBID-031': seedsItself,
  'FTC-MBID-051': seedsItself,
  'FTC-MBID-052': seedsItself,
  'FTC-MBID-061': seedsItself,
  'FTC-MBID-010': seedsItself,
  'FTC-MBID-017': seedsItself,
  'FTC-MBID-018': seedsItself,
  'FTC-MBID-036': seedsItself,
  'FTC-MBID-055': seedsItself,
  'FTC-MBID-063': seedsItself,
  'FTC-MBID-068': seedsItself,
  'FTC-MBID-078': seedsItself,
  'FTC-MBID-071': seedsItself,
  'FTC-MBID-072': seedsItself,
  'FTC-MBID-077': seedsItself,
  'FTC-MBID-080': seedsItself,
  'FTC-UTIL-PROBLEMS-051': seedsItself,
  'FTC-MBID-043': seedsItself,
  // Delivery 2 tag warnings: each case's album matched to its release.
  ...TAG_WARNING_CASES,
  'FTC-MBID-001': async (fixture) => {
    await fixture.matchArtist('Functional Balance Artist 03', {
      mbid: '0e2e0001-0000-4000-8000-000000000002', name: 'Signal Guest Collective',
    }, { creditName: 'Functional Balance Artist 03' });
    await fixture.matchArtist('Compilation Signal Lead', {
      mbid: '0e2e0001-0000-4000-8000-000000000001', name: 'Compilation Signal Lead',
      country: { code: 'FI', name: 'Finland' },
      genres: [
        // Stored with capitals: every genre label reads in lower case.
        { name: 'Progressive Rock', voteCount: 12 }, { name: 'art rock', voteCount: 8 },
        { name: 'doom metal', voteCount: 4 }, { name: 'folk rock', voteCount: 2 },
        { name: 'melancholy', voteCount: 100, isGenre: false },
      ],
      discogsArtistId: 424242,
    });
    await fixture.matchArtist('ДДТ', {
      mbid: '0e2e0001-0000-4000-8000-000000000011', name: 'ДДТ', sortName: 'DDT', nativeName: 'ДДТ',
      aliases: [{ name: 'DDT', locale: 'en' }],
    });
    await fixture.matchArtist('Ария', {
      mbid: '0e2e0001-0000-4000-8000-000000000012', name: 'Ария', sortName: 'Aria', nativeName: 'Ария',
      aliases: [{ name: 'Aria', locale: 'en' }],
    });
    await fixture.hydrationArtist('Compilation Signal Guest', 'Compilation Signal Guest', 'Compilation Guest Solo', {
      mbid: '0e2e0001-0000-4000-8000-000000000013',
    });
    await fixture.renamedMatchedArtist('Solo Voice', 'Zero Vote Artist', 'Zero Vote Album', {
      mbid: '0e2e0001-0000-4000-8000-000000000016', name: 'Zero Vote Artist',
      country: { code: 'FI', name: 'Finland' }, genres: [
        { name: 'Dark Wave', voteCount: 0 }, { name: 'Ambient', voteCount: 0 },
      ], discogsArtistId: 424242,
    });
    await fixture.renamedMatchedArtist('Onségen Ensemble', 'Quillmere Duo', 'First Embers', {
      mbid: 'd6b3e0a2-7c1d-4f7c-90bc-73c8bd2ac431', name: 'Brackenfold Choir',
      country: { code: 'FI', name: 'Finland' }, genres: [{ name: 'folk metal', voteCount: 10 }],
    }, { creditName: 'Quillmere Duo' });
  },
  'FTC-MBID-002': async (fixture) => {
    await fixture.splitArtist('Compilation Signal Lead', [
      { mbid: '0e2e0001-0000-4000-8000-000000000003', name: 'Compilation Signal Lead', disambiguation: 'UK band', albums: ['Compilation Lead Solo', 'Functional Fixture Album 249'] },
      { mbid: '0e2e0001-0000-4000-8000-000000000004', name: 'Compilation Signal Lead', disambiguation: 'Swedish band', albums: ['Functional Fixture Album 250'] },
    ]);
    // Owner 2026-11-14: a person and their same-named band split like any same-named artists.
    await fixture.splitArtist('Control Signal Lead', [
      { mbid: '0e2e0001-0000-4000-8000-000000000005', name: 'Control Signal Lead', kind: 'Person', albums: ['Control Lead Solo'] },
      { mbid: '0e2e0001-0000-4000-8000-000000000006', name: 'Control Signal Lead', disambiguation: 'the band', albums: ['Functional Fixture Album 266'] },
    ]);
  },
  'FTC-MBID-003': async (fixture) => {
    await fixture.unconfirmedArtist('Album Rating Contract', {
      mbid: '0e2e0001-0000-4000-8000-000000000007', name: 'Album Rating Contract',
      country: { code: 'FI', name: 'Finland' }, disambiguation: 'Finnish band',
    });
    await fixture.notFoundArtist('Functional Balance Artist 03');
    await fixture.multipleArtist('Compilation Signal Guest', [
      { mbid: '0e2e0001-0000-4000-8000-000000000009', name: 'Compilation Signal Guest North', country: { code: 'CA', name: 'Canada' }, disambiguation: 'Canadian studio project' },
      { mbid: '0e2e0001-0000-4000-8000-000000000010', name: 'Compilation Signal Guest South', country: { code: 'FI', name: 'Finland' }, disambiguation: 'Finnish live act' },
    ]);
    await fixture.conflictArtist('Compilation Signal Lead',
      { mbid: '0e2e0001-0000-4000-8000-000000000003', name: 'Compilation Signal Lead', country: { code: 'GB', name: 'United Kingdom' }, disambiguation: 'UK group' },
      { mbid: '0e2e0001-0000-4000-8000-000000000004', name: 'Compilation Signal Lead', country: { code: 'SE', name: 'Sweden' }, disambiguation: 'Swedish group' });
    await fixture.conflictArtist('Control Signal Partner',
      { mbid: '0e2e0001-0000-4000-8000-000000000017', name: 'Control Signal Partner', country: { code: 'CA', name: 'Canada' } },
      { mbid: '0e2e0001-0000-4000-8000-000000000018', name: 'Control Signal Partner', country: { code: 'FI', name: 'Finland' } });
    await fixture.providerUnavailableArtist('Flaming Row', 'Provider Outage Artist', 'Provider Outage Album', {
      mbid: '0e2e0001-0000-4000-8000-000000000014', name: 'Provider Outage Artist',
      country: { code: 'US', name: 'United States' }, genres: [{ name: 'rock', voteCount: 4 }],
    });
    await fixture.ratingMismatch('東京事変', 'Arcade Fire', 'Reflektor', 6, 7);
    await fixture.ratingMismatch('Борис', 'Orphaned Land', 'Mabool: the Story of the Three Sons of Seven', 10, 5);
  },
  'FTC-MBID-004': undecidedHarbourline,
  // The five labels of an album decided on an edition its files do not fit whole (musicbrainzEditionLabels.spec.js).
  'FTC-MBID-028': async (fixture) => {
    const { source, band, albums } = EDITION_LABELS;
    const artist = await fixture.infoAlbums(source, band.name, albums.map((album) => album.title), band);
    for (const [index, album] of albums.entries()) {
      const key = artist.keys[album.title];
      await fixture.albumKeepsTracks(artist, key, album.files.length);
      await fixture.albumTracks(artist, key, album.files);
      await fixture.editionDecision(artist, key, {
        group: `0e2e0001-0000-4000-8000-00000000128${index}`, release: `0e2e0001-0000-4000-8000-00000000228${index}`,
        title: album.title, artistMbid: band.mbid, status: album.status, noMatchingEdition: album.noMatchingEdition,
        media: album.discs.map((tracks, disc) => ({ position: disc + 1, title: null, format: 'CD', track_count: tracks.length,
          tracks: tracks.map(([name, seconds], position) => ({ position: position + 1, title: name, length: seconds * 1000 })) })),
        pairing: album.pairs.map(([track, disc, position, joined = null]) => ({ disc_number: 1, track_number: track,
          release_disc: disc, release_position: position, length_delta_s: 0, joined })),
        unpaired: (album.lacking || []).map(([disc, position]) => ({ release_disc: disc, release_position: position })),
      });
    }
    await fixture.albumsDecided(artist, band.mbid);
    await fixture.discogsLookupsRest(artist);
  },
  // The short tags (musicbrainzShortTags.spec.js): one band's albums MusicBrainz lacks, and an undecided artist.
  'FTC-MBID-066': async (fixture) => {
    const { source, band, onDiscogs, nowhere, knownGroup } = SHORT_TAGS;
    const artist = await fixture.infoAlbums(source, band.name, [onDiscogs.album, nowhere, knownGroup.album], band);
    await fixture.albumUnknown(artist, artist.keys[onDiscogs.album]);
    await fixture.discogsEditionMusicBrainzLacks(band.name, onDiscogs.album, onDiscogs.release);
    await fixture.albumUnknown(artist, artist.keys[nowhere]);
    await fixture.releaseGroupDecision(artist, artist.keys[knownGroup.album],
      { group: knownGroup.group, title: knownGroup.album, artistMbid: band.mbid });
    await fixture.discogsEditionMusicBrainzLacks(band.name, knownGroup.album, knownGroup.release);
    await fixture.albumsDecided(artist, band.mbid);
    await fixture.discogsLookupsRest(artist);
    await undecidedHarbourline(fixture);
  },
  // An album its look-up left undecided between two releases, one it has no label for, and one with nothing but a
  // release titled like it (musicbrainzShortTags.spec.js).
  'FTC-MBID-079': (fixture) => releaseCandidateAlbums(fixture),
  // The pick of a suggested release in Problematic Files starts from FTC-MBID-079's albums, and one more that was
  // unlinked by hand and has the same songs and suggestion.
  'FTC-MBID-083': async (fixture) => {
    const { unlinked, candidates: [first] } = RELEASE_CANDIDATES;
    const artist = await releaseCandidateAlbums(fixture, [unlinked]);
    await fixture.albumTracks(artist, artist.keys[unlinked], MUSICBRAINZ_INFO.pasted.tracks);
    await fixture.releaseSuggestions(artist, artist.keys[unlinked], [{ ...first, discogs: null }]);
    await fixture.albumUnlinked(artist, artist.keys[unlinked]);
  },
  'FTC-MBID-005': async (fixture) => {
    const { artist, album, release } = DISCOGS_STAND_IN.lookup;
    await fixture.discogsRelease(release, { title: album });
    await fixture.discogsLookupFound(artist, album, release);
  },
  'FTC-MBID-006': async (fixture) => {
    const { artist, album, release, genres, styles } = DISCOGS_STAND_IN.details;
    await fixture.discogsRelease(release, {
      title: album, genres, styles, formats: [{ name: 'CD', qty: '1', descriptions: ['Compilation'] }],
    });
    await fixture.discogsFallbackRelease(artist, album, release);
  },
  'FTC-MBID-007': async (fixture) => {
    const { artist, discogsArtist, country, genres } = DISCOGS_STAND_IN.header;
    await fixture.discogsArtistIdentity(artist, { id: discogsArtist, country, genres });
  },
  'FTC-MBID-008': async (fixture) => {
    const { artist, album, release, local, tracks } = DISCOGS_STAND_IN.corrections;
    await fixture.albumTitles(artist, album, local);
    await fixture.discogsRelease(release, { title: album, tracks, lengthsOf: { artist, album } });
    await fixture.discogsFallbackRelease(artist, album, release);
  },
  'FTC-MBID-009': async (fixture) => {
    // MusicBrainz Info: one album per scene, all filed under one band.
    const { scenes, band, stored, discogs } = MUSICBRAINZ_INFO;
    const artist = await fixture.infoAlbums('Soundtrack Signal Guest', band.name, Object.values(scenes), band);
    await fixture.releaseDecision(artist, artist.keys[scenes.stored], { ...stored, artistMbid: band.mbid });
    await fixture.discogsRelease(discogs.stored.id, discogs.stored);
    await fixture.discogsFallbackRelease(band.name, scenes.stored, discogs.stored.id);
    await fixture.releaseSuggestions(artist, artist.keys[scenes.suggested], MUSICBRAINZ_INFO.suggestions);
    await fixture.discogsRelease(discogs.only.id, discogs.only);
    await fixture.discogsFallbackRelease(band.name, scenes.discogs, discogs.only.id);
    const { tracks, misspelt } = MUSICBRAINZ_INFO.pasted;
    await fixture.albumTracks(artist, artist.keys[scenes.pasted],
      tracks.map(([title, seconds]) => [title === misspelt.shown ? misspelt.tag : title, seconds]));
    await fixture.albumsDecided(artist, band.mbid);
  },
  // MusicBrainz Info with a release of the album's own band: the band is the one the stand-in's release credits, and
  // its one undecided album holds exactly that release's songs.
  'FTC-MBID-089': async (fixture) => {
    const { pasted } = MUSICBRAINZ_INFO;
    const artist = await fixture.infoAlbums('Soundtrack Signal Guest', pasted.artist.name, [pasted.title], pasted.artist);
    await fixture.albumTracks(artist, artist.keys[pasted.title], pasted.tracks);
    await fixture.albumsDecided(artist, pasted.artist.mbid);
  },
  // MusicBrainz Info's refusals and a choice taken back (musicbrainzAlbumInfo.spec.js): two undecided albums of one
  // band, one with fewer songs than the release the stand-in serves, one with exactly its songs.
  'FTC-MBID-019': async (fixture) => {
    const { source, band, scenes, shortCount } = MUSICBRAINZ_INFO_EDITS;
    const { tracks } = MUSICBRAINZ_INFO.pasted;
    const artist = await fixture.infoAlbums(source, band.name, Object.values(scenes), band);
    await fixture.albumTracks(artist, artist.keys[scenes.short], tracks.slice(0, shortCount));
    await fixture.albumKeepsTracks(artist, artist.keys[scenes.short], shortCount);
    await fixture.albumTracks(artist, artist.keys[scenes.chosen], tracks);
    await fixture.albumsDecided(artist, band.mbid);
  },
  // Look-ups by sound (soundLookups.spec.js): of three undecided albums of one band, one's songs are on a release, one's
  // on several, and one's on none.
  'FTC-MBID-058': async (fixture) => {
    const { scenes, band, pasted } = MUSICBRAINZ_INFO;
    const artist = await fixture.infoAlbums('Soundtrack Signal Guest', band.name,
      [scenes.pasted, scenes.bare, scenes.suggested], band);
    await fixture.albumTracks(artist, artist.keys[scenes.pasted], pasted.tracks);
    await fixture.albumsDecided(artist, band.mbid);
    await fixture.soundLookup(artist, artist.keys[scenes.pasted], { result: 'suggested', group: pasted.group,
      title: pasted.title, songs: pasted.tracks.length, agreeing: SOUND_AGREEING });
    await fixture.soundLookup(artist, artist.keys[scenes.bare], { result: 'not_found', songs: 18, agreeing: 0 });
    await fixture.soundLookup(artist, artist.keys[scenes.suggested], { result: 'several_releases', songs: 18, agreeing: 0 });
  },
  // Delivery 2, what an album shows (musicbrainzShownAlbums.spec.js): one band, its songs named, and a certain
  // release for each album the application compares by itself after it starts.
  'FTC-MBID-021': async (fixture) => {
    const { discs } = SHOWN_ALBUMS;
    const artist = await shownBand(fixture, [discs.album]);
    await fixture.certainRelease(artist, artist.keys[discs.album], { ...shownRelease(discs),
      discs: discs.names.map((name, index) => [name, discs.counts[index]]) });
    await fixture.albumsDecided(artist, SHOWN_ALBUMS.band.mbid);
  },
  'FTC-MBID-022': async (fixture) => {
    const { placeholder, songs } = SHOWN_ALBUMS;
    const artist = await shownBand(fixture, [placeholder.album]);
    const key = artist.keys[placeholder.album];
    await fixture.albumTracks(artist, key, songs.map((song, index) => [index + 1 === placeholder.number ? placeholder.tag : song, null]));
    await fixture.certainRelease(artist, key, { ...shownRelease(placeholder),
      discs: placeholder.counts.map((count) => [null, count]), titles: { [placeholder.number]: placeholder.title } });
    await fixture.albumsDecided(artist, SHOWN_ALBUMS.band.mbid);
  },
  'FTC-MBID-023': async (fixture) => {
    const { guests } = SHOWN_ALBUMS;
    const artist = await shownBand(fixture, [guests.album]);
    await fixture.trackCredit(artist, artist.keys[guests.album], guests.number,
      [guests.linked, guests.outside].map((name) => `feat. ${name}`).join('; '));
    await fixture.albumsDecided(artist, SHOWN_ALBUMS.band.mbid);
  },
  'FTC-MBID-024': async (fixture) => {
    const { titles, songs } = SHOWN_ALBUMS;
    const artist = await shownBand(fixture, titles.albums.map((album) => album.tag));
    for (const album of titles.albums) {
      const key = artist.keys[album.tag];
      await fixture.albumTracks(artist, key, songs.map((song, index) => [titles.songs[index + 1]?.tag || song, null]));
      await fixture.certainRelease(artist, key, { ...shownRelease(album), title: album.shown,
        titles: Object.fromEntries(Object.entries(titles.songs).map(([number, song]) => [number, song.release])) });
    }
    await fixture.albumsDecided(artist, SHOWN_ALBUMS.band.mbid);
  },
  'FTC-MBID-025': editionAlbums,
  'FTC-MBID-085': editionAlbums,
  'FTC-MBID-086': editionAlbums,
};

// The band's albums with an edition: pairs of two editions, and two albums whose one edition has no other beside it.
async function editionAlbums(fixture) {
  const albums = [...SHOWN_ALBUMS.editions, ...SHOWN_ALBUMS.loneEditions];
  // Each album first under a name of its own, then under the title and edition tag its files would give it.
  const artist = await shownBand(fixture, albums.map((_, index) => `Edition Fixture ${index + 1}`));
  for (const [index, album] of albums.entries()) {
    await fixture.albumEdition(artist, artist.keys[`Edition Fixture ${index + 1}`], album.title, album.edition);
  }
  await fixture.albumsDecided(artist, SHOWN_ALBUMS.band.mbid);
}

// The band of the shown-album cases with these albums, each with the eighteen named songs.
async function shownBand(fixture, titles) {
  const { band, songs, source } = SHOWN_ALBUMS;
  const artist = await fixture.infoAlbums(source, band.name, titles, band);
  for (const title of titles) await fixture.albumTracks(artist, artist.keys[title], songs.map((song) => [song, null]));
  return artist;
}

function shownRelease({ album, group, release, year }) {
  const { band } = SHOWN_ALBUMS;
  return { group, release, title: album, year, artistMbid: band.mbid, artistName: band.name };
}

/** What FTC-MBID-028 seeds: one band's five albums, each decided on an edition its files do not fit whole. ``files``
 * are the album's songs with their seconds, ``discs`` the edition's, ``pairs`` file number, disc, position and how
 * joined, ``lacking`` the edition's tracks no file holds. Synthetic names only. */
export const EDITION_LABELS = {
  source: 'Soundtrack Signal Guest',
  band: { mbid: '0e2e0001-0000-4000-8000-000000000028', name: 'Quarry Lamp Union', disambiguation: 'hillside trio' },
  albums: [
    { label: 'MBID: Missing tracks', title: 'Slate Roofs', files: [['First Rain', 200], ['Gutter Song', 210]],
      discs: [[['First Rain', 200], ['Gutter Song', 210], ['Chimney Smoke', 220]]],
      pairs: [[1, 1, 1], [2, 1, 2]], lacking: [[1, 3]] },
    { label: 'MBID: Missing CD', title: 'Saltmarsh Radio', files: [['Dial Tone', 200], ['Static Hymn', 210]],
      discs: [[['Dial Tone', 200], ['Static Hymn', 210]], [['Night Band', 200], ['Shipping News', 210], ['Sign Off', 220]]],
      pairs: [[1, 1, 1], [2, 1, 2]], lacking: [[2, 1], [2, 2], [2, 3]] },
    { label: 'MBID: Edition missing on MusicBrainz', title: 'Ferrymen', noMatchingEdition: true,
      files: [['Crossing Out', 300], ['Crossing Back', 310], ['Landing', 200]],
      discs: [[['The Long Crossing', 610], ['Landing', 200]]],
      pairs: [[1, 1, 1, 'merged'], [2, 1, 1, 'merged'], [3, 1, 2]] },
    { label: 'MBID: Rare edition', title: 'Pier Tapes', status: 'Bootleg', files: [['Boardwalk', 200], ['Turnstile', 210]],
      discs: [[['Boardwalk', 200], ['Turnstile', 210]]], pairs: [[1, 1, 1], [2, 1, 2]] },
    { label: 'MBID: Tracks need combining', title: 'Suite for Gulls',
      files: [['Gull Suite I', 300], ['Gull Suite II', 310], ['Coda', 200]],
      discs: [[['Gull Suite', 610], ['Coda', 200]]],
      pairs: [[1, 1, 1, 'merged'], [2, 1, 1, 'merged'], [3, 1, 2]] },
  ],
};
/** What FTC-MBID-021 to 025 seed and their spec expects on the screen. Synthetic names only. */
// One band's albums that MusicBrainz lacks: one Discogs has, one no database has, and one whose release group
// MusicBrainz knows but whose edition it lacks.
export const SHORT_TAGS = {
  source: 'Soundtrack Signal Guest',
  band: { mbid: '0e2e0001-0000-4000-8000-000000000066', name: 'Tarn and Beacon', disambiguation: 'lakeside duo' },
  onDiscogs: { album: 'Tideglass Sessions', release: 9106601 },
  nowhere: 'Ember Quay',
  knownGroup: { album: 'Slate Harbour', release: 9106602, group: '0e2e0001-0000-4000-8000-000000000166' },
  undecided: 'Harbourline Tides',
};
export const SHOWN_ALBUMS = {
  source: 'Soundtrack Signal Guest',
  band: { mbid: '0e2e0001-0000-4000-8000-000000000041', name: 'Wexmoor Lights', disambiguation: 'harbour quartet',
    country: { code: 'SE', name: 'Sweden' } },
  songs: ['Lantern Quay', 'Salt in the Rigging', 'Low Tide Choir', 'The Harbour Clock', 'Gulls over Wexmoor', 'Last Ferry Out',
    'Pilot Light', 'Wexmoor Breakwater', 'Tarred Rope', 'Moorings', 'A Bell in the Fog', 'Customs House',
    "Netmender's Waltz", 'Starboard Lamp', 'The Long Jetty', 'Brine and Cedar', 'Harbourmaster', 'Evening Slack'],
  // One flat list of eighteen songs; the release has two named discs of nine.
  discs: { album: 'Two Shores', year: 2003, group: '0e2e0001-0000-4000-8000-000000000161',
    release: '0e2e0001-0000-4000-8000-000000000261', names: ['Daybreak', 'Nightfall'], counts: [9, 9] },
  // The fourteenth song is tagged "Untitled": the release's second disc names its fifth song.
  placeholder: { album: 'Tide Charts', year: 2005, group: '0e2e0001-0000-4000-8000-000000000162',
    release: '0e2e0001-0000-4000-8000-000000000262', counts: [9, 9], number: 14, disc: 2, position: 5, tag: 'Untitled',
    title: 'Starboard Lamp' },
  // Song 5 credits two guests: one has albums in the library, the other has none.
  guests: { album: 'Harbour Guests', number: 5, linked: 'Solo Voice', outside: 'Nobody Listed' },
  // Abbreviated album titles the release spells out, and songs whose tags end with words the release lacks.
  titles: {
    albums: [
      { tag: 'WL3: Instrumentals', shown: 'Wexmoor Lights 3: Instrumentals', album: 'WL3: Instrumentals', year: 2007,
        group: '0e2e0001-0000-4000-8000-000000000163', release: '0e2e0001-0000-4000-8000-000000000263' },
      { tag: 'WL3', shown: 'Wexmoor Lights 3', album: 'WL3', year: 2006,
        group: '0e2e0001-0000-4000-8000-000000000164', release: '0e2e0001-0000-4000-8000-000000000264' },
    ],
    songs: { 12: { tag: 'Customs House (Wexmoor style)', release: 'Customs House' },
      13: { tag: "Netmender's Waltz (acoustic)", release: "Netmender's Waltz" } },
  },
  // Albums as their files name them: two editions that both say which, a pair where one says none, a long title.
  editions: [
    { title: 'Amber Cedar', edition: 'Northern Version' }, { title: 'Amber Cedar', edition: 'Coastal Version' },
    { title: 'Paper Lamps', edition: 'Mono' }, { title: 'Paper Lamps', edition: '' },
    { title: 'Lanterns Over the Northern Gate and the Slow Cold Sea', edition: 'Deluxe Edition' },
    { title: 'Lanterns Over the Northern Gate and the Slow Cold Sea', edition: 'Anniversary Edition' },
  ],
  // One edition each and no other beside it: a short name, and one wider than a phone's row.
  loneEditions: [
    { title: 'Single Lamp', edition: 'Mono' },
    { title: 'Harbour Ledger', edition: 'Thirtieth Anniversary Super Deluxe Collector Edition Remixed and Expanded' },
  ],
};

/**
 * FTC-MBID-009's data. The pasted release is the isolated app's fake provider answer
 * (isolatedLibraryApp.py, MUSICBRAINZ_INFO_*): its ids, credit and tracks must stay equal.
 */
export const MUSICBRAINZ_INFO = {
  band: { mbid: '0e2e0001-0000-4000-8000-000000000032', name: 'Harbourline', disambiguation: 'Swedish trio',
    country: { code: 'SE', name: 'Sweden' } },
  scenes: { stored: 'Harbour Lights', bare: 'Breakwater Sessions', suggested: 'Night Harbour',
    discogs: 'Fog Signals', pasted: 'Lanterns on the Quay' },
  stored: { group: '0e2e0001-0000-4000-8000-000000000141', release: '0e2e0001-0000-4000-8000-000000000241',
    title: 'Harbour Lights', year: 1998 },
  discogs: {
    stored: { id: 9100901, title: 'Harbour Lights', year: 1998 },
    only: { id: 9100902, title: 'Fog Signals', year: 2004 },
  },
  suggestions: [
    { mbid: '0e2e0001-0000-4000-8000-000000000151', title: 'Night Harbour', year: 2001, titleAgrees: true, tracksAgree: 18, trackCount: 18 },
    { mbid: '0e2e0001-0000-4000-8000-000000000152', title: 'Night Harbour (Live)', year: 2003, titleAgrees: false, tracksAgree: 14, trackCount: 18 },
    { mbid: '0e2e0001-0000-4000-8000-000000000153', title: 'Harbour at Night', year: 2006, titleAgrees: false, tracksAgree: 9, trackCount: 18 },
  ],
  pasted: {
    artist: { mbid: '0e2e0001-0000-4000-8000-000000000031', name: 'Tidewater Signal' },
    group: '0e2e0001-0000-4000-8000-000000000131', release: '0e2e0001-0000-4000-8000-000000000231',
    title: 'Lanterns on the Quay', year: 1998,
    tracks: [
      ['Lantern Quay', 201], ['Salt in the Rigging', 247], ['Low Tide Choir', 188],
      ['The Harbour Clock', 263], ['Gulls over Wexmoor', 219], ['Last Ferry Out', 305],
      ['Pilot Light', 194], ['Wexmoor Breakwater', 231], ['Tarred Rope', 176],
      ['Moorings', 242], ['A Bell in the Fog', 288], ['Customs House', 207],
      ["Netmender's Waltz", 223], ['Starboard Lamp', 199], ['The Long Jetty', 274],
      ['Brine and Cedar', 215], ['Harbourmaster', 236], ['Lanterns on the Quay', 331],
    ],
    // One song's tag as the files have it: the Edits Queue lists it once the release is saved.
    misspelt: { tag: 'Last ferry Out', shown: 'Last Ferry Out' },
  },
};

// FTC-MBID-019: an album with fewer songs than the stand-in's release, one with exactly its songs, and an ID the
// stand-in does not know.
export const MUSICBRAINZ_INFO_EDITS = {
  source: 'Soundtrack Signal Guest', band: MUSICBRAINZ_INFO.band,
  scenes: { short: 'Breakwater Sessions', chosen: 'Lanterns on the Quay' },
  shortCount: 12,
  unknown: '0e2e0001-0000-4000-8000-0000000009f9',
};

// FTC-MBID-079: the first candidate is the release the app's MusicBrainz stand-in serves (MUSICBRAINZ_INFO.pasted).
// The second shares only a title with the album, as stored before a release needed the album's songs: never listed.
export const RELEASE_CANDIDATES = {
  source: 'Soundtrack Signal Guest',
  // Unlinked by hand, with the first candidate suggested for it (FTC-MBID-083 only).
  unlinked: 'Harbour Ledger',
  band: { mbid: '0e2e0001-0000-4000-8000-000000000076', name: 'Cinder Wharf', disambiguation: 'estuary quintet' },
  album: MUSICBRAINZ_INFO.pasted.title,
  unlabelled: 'Quarry Lamps',
  candidates: [
    { mbid: MUSICBRAINZ_INFO.pasted.group, release: MUSICBRAINZ_INFO.pasted.release, title: MUSICBRAINZ_INFO.pasted.title,
      year: MUSICBRAINZ_INFO.pasted.year, artist: MUSICBRAINZ_INFO.pasted.artist.name, releaseTracks: 18, titleAgrees: true,
      tracksAgree: 17, trackCount: 18, discogs: 9107601 },
    { mbid: '0e2e0001-0000-4000-8000-000000000177', title: 'Lanterns on the Quay (Live)', year: 2003, titleAgrees: false,
      tracksAgree: null, trackCount: 18 },
  ],
  other: { mbid: '0e2e0001-0000-4000-8000-000000000178', title: 'Quarry Lamps', year: 1991, artist: 'Slate Choir',
    releaseTracks: 12, titleAgrees: true, tracksAgree: 11, trackCount: 18 },
  // An album with nothing but a release titled like it.
  titledAlike: { album: 'Chalk Pit Radio', release: { mbid: '0e2e0001-0000-4000-8000-000000000179',
    title: 'Chalk Pit Radio', year: 1987, titleAgrees: true, tracksAgree: null, trackCount: 18 } },
};

// How many songs of FTC-MBID-058's album are on the release found by their sound.
export const SOUND_AGREEING = 15;

// Discogs stands in for MusicBrainz (Delivery 2): synthetic releases and identities only.
const RARITY = 'E2E Rarity Artist';
// The compared album's own song titles: names, not a numbered series (which is compared as one suite's parts).
const STAND_IN_SONGS = ['Lantern Keeper', 'Remain Ashore', 'Tide Table', 'Salt Road', 'Quiet Pier', 'North Light',
  'Rope And Anchor', 'Low Water', 'Gull Harbour', 'Winter Quay', 'Driftwood Fire', 'Morning Ferry', 'Open Channel',
  'Breakwater', 'Signal Flags', 'Evening Slack', 'Net Menders', 'Last Mooring'];
export const DISCOGS_STAND_IN = Object.freeze({
  lookup: { artist: RARITY, album: 'Two Track Rarity Fixture', release: 9100501 },
  details: { artist: RARITY, album: 'Sparse Genre Edit Fixture', release: 9100601, genres: ['Rock'], styles: ['Folk Rock', 'IDM'],
    // The genre its files and their stored rows carry (this album's do): Edit Tags shows it with its capitals.
    fileGenre: 'Fixture Progressive', file: '01 - Sparse Genre Track 1.mp3' },
  header: { artist: 'Playback Start Signals', discogsArtist: 9100701, country: 'SE', genres: ['IDM', 'Folk Rock'] },
  corrections: {
    artist: RARITY, album: 'Sparse Title Edit Fixture', release: 9100801,
    // Track 1's tag lacks the capitals its language writes (applies by itself); track 2 is a new title (waits for
    // approval); track 3's capitals are Discogs's own slip (nothing is proposed).
    local: ['lantern keeper', ...STAND_IN_SONGS.slice(1)],
    tracks: ['Lantern Keeper', 'Harbour Lantern Song', 'tide table', ...STAND_IN_SONGS.slice(3)],
  },
});

/** The FTC ids this file seeds before their app starts. */
export const MUSICBRAINZ_FIXTURE_CASES = Object.freeze(Object.keys(CASES));

export async function seedMusicBrainzIdentityFixture(caseName) {
  const entry = Object.entries(CASES).find(([prefix]) => caseName.startsWith(prefix));
  if (!entry) throw new Error(`Unsupported MusicBrainz fixture case: ${caseName}`);
  await entry[1](await createMusicBrainzIdentityFixture());
}

if (process.argv[1] && fileURLToPath(import.meta.url) === path.resolve(process.argv[1])) {
  const caseName = process.argv.find((argument) => argument.startsWith('--case='))?.slice('--case='.length) || '';
  await seedMusicBrainzIdentityFixture(caseName);
}
