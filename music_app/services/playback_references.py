"""Path-free, bounded media references backed by the current library inventory."""

import base64
from datetime import datetime, timedelta, timezone
import hmac
import json
from pathlib import Path

from music_app.services.auth_tokens import keyed_bucket_digest
from music_app.services.library_roots import resolve_media_path_within_roots
from music_app.services.postgres_connections import pooled_connection

_REFERENCE_DOMAIN = "playback-reference-v1"
# A resume token names one account's track file without expiry, so a native player may persist it
# and later ask for a fresh reference. Every use rechecks it like a reference; it stops working when
# the key version rotates, the account or its membership ends, or the file stops being current.
_RESUME_DOMAIN = "playback-resume-v1"
# A listen owner names the account and library a device's stored listens belong to, without expiry,
# so a replay of them is accepted only from that account's session in that library.
_LISTEN_OWNER_DOMAIN = "listen-owner-v1"


class PlaybackContractError(ValueError):
    """[retry_after], in seconds, names when a refusal ends by itself."""

    def __init__(self, status_code=400, retry_after=None):
        super().__init__("Invalid or unavailable playback request.")
        self.status_code = status_code
        self.retry_after = retry_after


def _sample_rate(value):
    """A rate the inventory recorded (an integer, or its text in scan metadata); None when unknown."""
    try:
        rate = int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None
    return rate if 8_000 <= rate <= 768_000 else None


def playback_scope(actor):
    library_id = actor.current_library_id
    if not actor.is_authenticated or not actor.account_id or not library_id or not any(
        member.library_id == library_id for member in actor.library_relationships
    ):
        raise PlaybackContractError(403)
    return actor.account_id, library_id


def require_playback_membership(connection, actor):
    account_id, library_id = playback_scope(actor)
    row = connection.execute(
        """select m.library_id from library.library_memberships m
           join app.accounts a on a.id = m.account_id
           where m.account_id = %s and m.library_id = %s
             and a.is_active is true and a.disabled_at is null""",
        (account_id, library_id),
    ).fetchone()
    if row is None:
        raise PlaybackContractError(403)
    return account_id, library_id


class PlaybackReferenceService:
    def __init__(self, config, *, clock=None, connect=None):
        self._database_url = config.get("ALBUM_HAVEN_APP_DATABASE_URL")
        self._connect = connect or pooled_connection
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        policy = config.get("hmac", {})
        secret = policy.get("secret")
        self._version = policy.get("key_version")
        if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32 or type(self._version) is not int or self._version < 1:
            raise PlaybackContractError(503)
        self._secret = secret.encode("utf-8")
        previous = policy.get("previous")
        self._previous = PlaybackReferenceService(
            {**config, "hmac": previous}, clock=clock, connect=connect) if previous else None

    def _sign(self, domain, values):
        data = json.dumps(values, separators=(",", ":"))
        encoded = base64.urlsafe_b64encode(data.encode()).decode().rstrip("=")
        return encoded + "." + self._signature(domain, encoded)

    def _signature(self, domain, encoded):
        digest = keyed_bucket_digest(secret=self._secret, key_version=self._version,
            domain=domain, normalized_value=encoded).digest
        return base64.urlsafe_b64encode(digest).decode().rstrip("=")

    def _verified(self, domain, token, length):
        """The integer fields of a token this key signed for [domain]; ValueError otherwise."""
        if self._previous is not None:
            try:
                return self._previous._verified(domain, token, length)
            except ValueError:
                pass
        if not isinstance(token, str) or len(token) > 512:
            raise ValueError()
        encoded, signature = token.split(".")
        if not hmac.compare_digest(signature, self._signature(domain, encoded)):
            raise ValueError()
        data = json.loads(base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True))
        if not isinstance(data, list) or len(data) != length or any(type(value) is not int for value in data):
            raise ValueError()
        if data[0] != 1 or data[1] != self._version:
            raise ValueError()
        return data

    _FILE_ROW_SQL = """select f.id, f.private_path, r.root_path,
                      f.metadata #>> '{scan_cache,file_entry,sample_rate}' as sample_rate
               from library.local_track_files f
               join library.local_tracks t on t.id = f.track_id
               join library.library_roots r on r.id = f.library_root_id
               where t.library_id = %s and r.library_id = t.library_id
                 and r.is_active is true and f.scan_cache_stale is false
                 and """
    # A file row a step replaced: its id names the track that took its songs (0468), whose file plays on.
    _REPLACED_FILE_TRACK_SQL = """select moves.track_id from library.local_track_file_moves moves
               where moves.library_id = %s and moves.old_file_id = %s and moves.expires_at > now()"""

    @classmethod
    def _file_row(cls, connection, library_id, *, path=None, file_id=None, track_id=None):
        """The current inventory row of one track file, without touching the file. A file id whose row a step
        replaced names the track that took its songs, and so does ``track_id``: that track's file."""
        if path is not None:
            row = connection.execute(cls._FILE_ROW_SQL + "f.private_path = %s", (library_id, path)).fetchone()
        elif track_id is None:
            row = connection.execute(cls._FILE_ROW_SQL + "f.id = %s", (library_id, file_id)).fetchone()
            moved = None if row is not None else connection.execute(
                cls._REPLACED_FILE_TRACK_SQL, (library_id, file_id)).fetchone()
            if moved is not None:
                return cls._file_row(connection, library_id, track_id=moved["track_id"])
        else:
            row = connection.execute(cls._FILE_ROW_SQL + "t.id = %s order by f.id limit 1",
                                     (library_id, track_id)).fetchone()
        if row is None:
            raise PlaybackContractError(404)
        return row

    @classmethod
    def _file(cls, connection, library_id, *, path=None, file_id=None, track_id=None):
        row = cls._file_row(connection, library_id, path=path, file_id=file_id, track_id=track_id)
        resolved = resolve_media_path_within_roots(row["private_path"], [Path(row["root_path"])])
        if resolved is None:
            raise PlaybackContractError(404)
        row["media_path"] = Path(resolved)
        return row

    @staticmethod
    def _segment(connection, library_id, *, track_key):
        row = connection.execute(
            """/* cue_issue_segment */
            select s.track_id, s.program_id, s.media_source_id,
                   coalesce((boundary.payload->>'start_frame')::bigint, s.start_frame) as start_frame,
                   coalesce((next_boundary.payload->>'start_frame')::bigint, s.end_frame) as end_frame,
                   m.private_path, m.sample_rate, p.revision_sha256, r.root_path
            from library.cue_track_segments s
            join library.local_tracks t on t.id = s.track_id
            join library.cue_programs p on p.id = s.program_id
            join library.cue_media_sources m on m.id = s.media_source_id
            join library.library_roots r on r.id = m.library_root_id
            left join lateral (
                select c.payload from library.cue_corrections c
                where c.library_id = t.library_id and c.track_id = t.id
                  and c.base_program_id = s.program_id
                  and c.correction_kind = 'boundary' and c.status = 'active'
                order by c.updated_at desc, c.id desc limit 1
            ) boundary on true
            left join library.cue_track_segments next_segment
              on next_segment.program_id = s.program_id
             and next_segment.program_ordinal = s.program_ordinal + 1
            left join lateral (
                select c.payload from library.cue_corrections c
                where c.library_id = t.library_id
                  and c.track_id = next_segment.track_id
                  and c.base_program_id = next_segment.program_id
                  and c.correction_kind = 'boundary' and c.status = 'active'
                order by c.updated_at desc, c.id desc limit 1
            ) next_boundary on true
            where t.library_id = %s and t.track_key = %s
              and p.library_id = t.library_id and p.is_active is true and p.is_valid is true
              and m.library_id = t.library_id and r.library_id = t.library_id and r.is_active is true""",
            (library_id, track_key),
        ).fetchone()
        if row is None:
            raise PlaybackContractError(404)
        resolved = resolve_media_path_within_roots(row["private_path"], [Path(row["root_path"])])
        if resolved is None:
            raise PlaybackContractError(404)
        sample_rate = row["sample_rate"]
        start_frame = row["start_frame"]
        end_frame = row["end_frame"]
        if (
            type(sample_rate) is not int
            or sample_rate < 1
            or type(start_frame) is not int
            or type(end_frame) is not int
            or start_frame < 0
            or end_frame <= start_frame
        ):
            raise PlaybackContractError(404)
        row["start_frame"] = round(start_frame * sample_rate / 75)
        row["end_frame"] = round(end_frame * sample_rate / 75)
        if row["end_frame"] <= row["start_frame"]:
            raise PlaybackContractError(404)
        row["media_path"] = Path(resolved)
        return row

    def issue_batch(self, actor, tracks, *, on_media=None):
        """References for [tracks]; [on_media] hears each track's media path, to prepare its stream."""
        if not isinstance(tracks, list) or not 1 <= len(tracks) <= 100:
            raise PlaybackContractError()
        for track in tracks:
            source_key = "path" if isinstance(track, dict) and "path" in track else "cueSegmentRef"
            if (
                not isinstance(track, dict)
                or set(track) != {"clientKey", source_key}
                or any(
                    not isinstance(track.get(key), str) or not track[key] or len(track[key]) > limit
                    for key, limit in (("clientKey", 128), (source_key, 32768))
                )
            ):
                raise PlaybackContractError()
        expires = self._clock() + timedelta(hours=24)
        results = []
        with self._connect(self._database_url) as connection:
            account_id, library_id = require_playback_membership(connection, actor)
            for track in tracks:
                is_segment = "cueSegmentRef" in track
                row = (
                    self._segment(connection, library_id, track_key=track["cueSegmentRef"])
                    if is_segment
                    else self._file(connection, library_id, path=track["path"])
                )
                if on_media is not None:
                    on_media(row["media_path"])
                result = {
                    "clientKey": track["clientKey"],
                    "playbackRef": (
                        self._segment_reference(library_id, row, expires)
                        if is_segment else self._reference(library_id, row["id"], expires)
                    ),
                }
                # The rate the scan read, so the player opens the stream at it the first time.
                sample_rate = _sample_rate(row.get("sample_rate"))
                if sample_rate:
                    result["sampleRate"] = sample_rate
                if not is_segment:
                    result["resumeToken"] = self._sign(
                        _RESUME_DOMAIN, [1, self._version, account_id, library_id, row["id"]]
                    )
                results.append(result)
        return {"protocol": 1, "expiresAt": expires.isoformat(), "tracks": results}

    def issue_for_listing(self, actor, paths):
        """(expiresAt, {path: {playbackRef, resumeToken}}) for a listing's track files.

        One membership check and one keyed read for every path; no file is opened or resolved, because
        `resolve` rechecks the file when it plays. A path that is not a current track file refuses the
        listing (404), as `issue_batch` does."""
        paths = list(dict.fromkeys(paths))
        expires = self._clock() + timedelta(hours=24)
        with self._connect(self._database_url) as connection:
            account_id, library_id = require_playback_membership(connection, actor)
            rows = connection.execute(
                """select distinct on (f.private_path) f.private_path, f.id from library.local_track_files f
                   join library.local_tracks t on t.id = f.track_id
                   join library.library_roots r on r.id = f.library_root_id
                   where t.library_id = %s and r.library_id = t.library_id
                     and r.is_active is true and f.scan_cache_stale is false
                     and f.private_path = any(%s::text[])
                   order by f.private_path, f.id""",
                (library_id, paths),
            ).fetchall()
        file_ids = {row["private_path"]: row["id"] for row in rows}
        if len(file_ids) != len(paths):
            raise PlaybackContractError(404)
        return expires.isoformat(), {
            path: {
                "playbackRef": self._reference(library_id, file_id, expires),
                "resumeToken": self._sign(_RESUME_DOMAIN, [1, self._version, account_id, library_id, file_id]),
            }
            for path, file_id in file_ids.items()
        }

    def _reference(self, library_id, file_id, expires):
        return self._sign(_REFERENCE_DOMAIN, [1, self._version, library_id, file_id, int(expires.timestamp())])

    def _segment_reference(self, library_id, row, expires):
        return self._sign(_REFERENCE_DOMAIN, [
            1, self._version, library_id, 2, row["track_id"], row["program_id"],
            row["media_source_id"], row["start_frame"], row["end_frame"],
            row["sample_rate"], int(expires.timestamp()),
        ])

    def exchange_resume_tokens(self, actor, tracks, *, include_path=False):
        """Fresh references for tracks a player persisted by resume token.

        A token this key did not sign for this account and library refuses the whole batch (403);
        a track whose file is no longer current answers a null reference, so the others can resume.
        [include_path] also answers each track's library path, which a browser names tracks by in
        memory but never keeps on the device.
        """
        if not isinstance(tracks, list) or not 1 <= len(tracks) <= 100:
            raise PlaybackContractError()
        for track in tracks:
            if not isinstance(track, dict) or set(track) != {"clientKey", "resumeToken"} or any(
                not isinstance(track.get(key), str) or not track[key] or len(track[key]) > limit
                for key, limit in (("clientKey", 128), ("resumeToken", 512))
            ):
                raise PlaybackContractError()
        file_ids = [self._resume_file_id(actor, track["resumeToken"]) for track in tracks]
        expires = self._clock() + timedelta(hours=24)
        results = []
        with self._connect(self._database_url) as connection:
            _, library_id = require_playback_membership(connection, actor)
            for track, file_id in zip(tracks, file_ids):
                try:
                    row = self._file(connection, library_id, file_id=file_id)
                    reference = self._reference(library_id, file_id, expires)
                except PlaybackContractError:
                    row, reference = None, None
                result = {"clientKey": track["clientKey"], "playbackRef": reference}
                if include_path:
                    result["path"] = row["private_path"] if row is not None else None
                results.append(result)
        return {"protocol": 1, "expiresAt": expires.isoformat(), "tracks": results}

    def resolve_resume_library_paths(self, actor, resume_tokens):
        """Resolve a bounded opaque edit batch to current inventory identities."""
        if not isinstance(resume_tokens, list) or not 1 <= len(resume_tokens) <= 100:
            raise PlaybackContractError()
        if any(not isinstance(token, str) or not token or len(token) > 512 for token in resume_tokens):
            raise PlaybackContractError()
        file_ids = [self._resume_file_id(actor, token) for token in resume_tokens]
        with self._connect(self._database_url) as connection:
            _, library_id = require_playback_membership(connection, actor)
            return {
                token: self._file_row(connection, library_id, file_id=file_id)["private_path"]
                for token, file_id in zip(resume_tokens, file_ids)
            }

    def resolve_artwork(self, actor, resume_token):
        """The cover image the web's browse payload names for a resume token's track, rechecked like a reference."""
        file_id = self._resume_file_id(actor, resume_token)
        with self._connect(self._database_url) as connection:
            _, library_id = require_playback_membership(connection, actor)
            row = connection.execute(
                """select coalesce(nullif(btrim(a.cover_path), ''),
                          nullif(btrim(f.metadata #>> '{scan_cache,file_entry,cover_path}'), '')) as cover_path
                   from library.local_track_files f
                   join library.local_tracks t on t.id = f.track_id
                   join library.library_roots r on r.id = f.library_root_id
                   left join library.local_albums a on a.id = t.album_id and a.library_id = t.library_id
                   where t.library_id = %s and r.library_id = t.library_id
                     and r.is_active is true and f.scan_cache_stale is false and f.id = %s""",
                (library_id, file_id),
            ).fetchone()
            roots = [Path(root["root_path"]) for root in connection.execute(
                "select root_path from library.library_roots where library_id = %s and is_active is true",
                (library_id,),
            ).fetchall()]
        if row is None or not row["cover_path"]:
            raise PlaybackContractError(404)
        resolved = resolve_media_path_within_roots(row["cover_path"], roots)
        if resolved is None:
            raise PlaybackContractError(404)
        return Path(resolved)

    def listen_owner(self, account_id, library_id):
        """The token a device stamps on the listens it stores while this account plays this library."""
        return self._sign(_LISTEN_OWNER_DOMAIN, [1, self._version, account_id, library_id])

    def require_listen_owner(self, actor, token):
        """Refuses (403) a replay unless [token] names [actor]'s account and current library, whose
        membership is still active."""
        account_id, library_id = playback_scope(actor)
        try:
            _, _, account, scope = self._verified(_LISTEN_OWNER_DOMAIN, token, 4)
        except (ValueError, TypeError, UnicodeError):
            raise PlaybackContractError(403) from None
        if account != account_id or scope != library_id:
            raise PlaybackContractError(403)
        with self._connect(self._database_url) as connection:
            require_playback_membership(connection, actor)

    def _resume_file_id(self, actor, resume_token):
        account_id, library_id = playback_scope(actor)
        try:
            _, _, account, scope, file_id = self._verified(_RESUME_DOMAIN, resume_token, 5)
            if account != account_id or scope != library_id or file_id < 1:
                raise ValueError()
        except (ValueError, TypeError, UnicodeError):
            raise PlaybackContractError(403) from None
        return file_id

    def resolve(self, actor, playback_ref):
        """The media file a reference names, for decoding."""
        kind, values = self._verified_reference(actor, playback_ref)
        if kind == "segment":
            try:
                return self.resolve_segment(actor, playback_ref)["source_path"]
            except PlaybackContractError as error:
                if error.status_code != 404:
                    raise
            # The segment's CUE image was split into the songs' own files: its track plays on from its file.
            with self._connect(self._database_url) as connection:
                require_playback_membership(connection, actor)
                return self._file(connection, values[2], track_id=values[4])["media_path"]
        return self._resolve_file(actor, playback_ref)["media_path"]

    def resolve_segment(self, actor, playback_ref):
        kind, values = self._verified_reference(actor, playback_ref)
        if kind != "segment":
            raise PlaybackContractError(403)
        (
            _, _, library_id, _, track_id, program_id, media_source_id,
            start_frame, end_frame, sample_rate, _,
        ) = values
        with self._connect(self._database_url) as connection:
            require_playback_membership(connection, actor)
            row = connection.execute(
                """/* cue_resolve_segment */
                select t.id track_id, p.id program_id, m.id media_source_id,
                       m.private_path, m.sample_rate, p.revision_sha256, r.root_path
                from library.local_tracks t
                join library.cue_programs p on p.library_id = t.library_id
                join library.cue_media_sources m on m.library_id = t.library_id
                join library.library_roots r on r.id = m.library_root_id
                where t.library_id = %s and t.id = %s and p.id = %s and m.id = %s
                  and r.library_id = t.library_id and r.is_active is true""",
                (library_id, track_id, program_id, media_source_id),
            ).fetchone()
            if row is None:
                raise PlaybackContractError(404)
            resolved = resolve_media_path_within_roots(row["private_path"], [Path(row["root_path"])])
            if resolved is None:
                raise PlaybackContractError(404)
            return {
                "source_path": Path(resolved),
                "start_frame": start_frame,
                "end_frame": end_frame,
                "sample_rate": sample_rate,
                "revision_sha256": row["revision_sha256"],
                "track_id": track_id,
            }

    def resolve_cue_track_segment(self, actor, track_key):
        """The segment a CUE track's `cue:` key names in the actor's library, as `resolve_segment` answers a
        reference: a player restored after a reload names its CUE track by that key alone. One keyed read."""
        if not isinstance(track_key, str) or not track_key.startswith("cue:") or len(track_key) > 256:
            raise PlaybackContractError(404)
        with self._connect(self._database_url) as connection:
            _, library_id = require_playback_membership(connection, actor)
            row = self._segment(connection, library_id, track_key=track_key)
        return {
            "source_path": row["media_path"],
            "start_frame": row["start_frame"],
            "end_frame": row["end_frame"],
            "sample_rate": row["sample_rate"],
            "revision_sha256": row["revision_sha256"],
            "track_id": row["track_id"],
        }

    def resolve_library_path(self, actor, playback_ref):
        """The inventory path the browser names the same track by, so listen history is identical."""
        return self._resolve_file(actor, playback_ref)["private_path"]

    def resolve_listen_identity(self, actor, playback_ref):
        """The authenticated inventory identity for an ordinary or logical-track listen."""
        kind, _values = self._verified_reference(actor, playback_ref)
        if kind == "segment":
            return {"library_track_id": str(self.resolve_segment(actor, playback_ref)["track_id"])}
        return {"path": self._resolve_file(actor, playback_ref)["private_path"]}
    def resolve_resume_library_path(self, actor, resume_token):
        """The inventory path of a resume token's track: how a replayed native listen, stored for
        longer than a reference lives, names its track."""
        file_id = self._resume_file_id(actor, resume_token)
        with self._connect(self._database_url) as connection:
            _, library_id = require_playback_membership(connection, actor)
            return self._file(connection, library_id, file_id=file_id)["private_path"]

    def _resolve_file(self, actor, playback_ref):
        kind, values = self._verified_reference(actor, playback_ref)
        if kind != "file":
            raise PlaybackContractError(403)
        _, _, library_id, file_id, _expiry = values
        with self._connect(self._database_url) as connection:
            require_playback_membership(connection, actor)
            return self._file(connection, library_id, file_id=file_id)

    def referenced_media(self, library_id, playback_ref):
        """What a reference this key signed for the library plays, without an actor: ("file", file id) or
        ("segment", CUE media source id); None for anything else. Expiry is the holder's to judge."""
        for kind, length in (("segment", 11), ("file", 5)):
            try:
                values = self._verified(_REFERENCE_DOMAIN, playback_ref, length)
            except (ValueError, TypeError, UnicodeError):
                continue
            if values[2] == int(library_id):
                return (kind, int(values[6] if kind == "segment" else values[3]))
        return None

    def _verified_reference(self, actor, playback_ref):
        _, library_id = playback_scope(actor)
        for kind, length in (("segment", 11), ("file", 5)):
            try:
                values = self._verified(_REFERENCE_DOMAIN, playback_ref, length)
            except (ValueError, TypeError, UnicodeError):
                continue
            if values[2] != library_id or values[-1] <= self._clock().timestamp():
                continue
            if (
                kind == "segment"
                and values[3] == 2
                and all(value > 0 for value in values[4:7])
                and values[7] >= 0
                and values[8] > values[7]
                and values[9] > 0
            ):
                return kind, values
            if kind == "file" and values[3] > 0:
                return kind, values
        raise PlaybackContractError(403)
