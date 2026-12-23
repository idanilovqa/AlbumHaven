"""The rating to keep when an action makes rated copies of an album one: Delete folder on a duplicate copy,
Combine, and an Edit Tags save that joins two albums.

The action asks before it changes anything. Copies with one rating (or one rated copy) need no choice; copies
with different ratings are refused until the request names the copy whose rating stays, under the ref of the
ratings the dialog showed. A ref that no longer matches asks again with the current ratings."""

import base64
import hmac
import json
from collections.abc import Mapping, Sequence
from types import SimpleNamespace

from music_app.services.auth_tokens import keyed_bucket_digest
from music_app.services.log_history_postgres import APPEND_CTE, append_params

MESSAGE = "These copies have different ratings. Choose the rating to keep."


class RatingChoiceRequired(Exception):
    """Refuses the action: ``payload`` lists the copies, their ratings and the ref the choice comes back with."""

    def __init__(self, payload: dict[str, object]):
        super().__init__(MESSAGE)
        self.payload = payload


def _rating(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 10 else None


class RatingChoiceService:
    def __init__(self, config: Mapping[str, object]):
        policy = config["hmac"]
        self._secret = policy["secret"].encode("utf-8")
        self._version = policy["key_version"]

    def _ref(self, library_id: int, album_key: str, copies: Sequence[Mapping[str, object]]) -> str:
        value = json.dumps([library_id, album_key, *[[str(copy["ref"]), _rating(copy.get("rating"))]
                                                      for copy in copies]], separators=(",", ":"))
        digest = keyed_bucket_digest(secret=self._secret, key_version=self._version,
                                     domain="rating-choice-v1", normalized_value=value).digest
        return f"rc1.{self._version}.{base64.urlsafe_b64encode(digest).decode('ascii').rstrip('=')}"

    def decide(self, *, library_id: int, album_key: str, copies: Sequence[Mapping[str, object]],
               choice: object) -> int | None:
        """The rating that stays, or None when the copies carry no more than one rating. Raises
        RatingChoiceRequired when they differ and ``choice`` ({copy_ref, ratings_ref}) names no rated copy of
        exactly these ratings."""
        ratings = {_rating(copy.get("rating")) for copy in copies} - {None}
        if len(ratings) < 2:
            return None
        ref = self._ref(library_id, album_key, copies)
        if isinstance(choice, Mapping) and isinstance(choice.get("ratings_ref"), str) and hmac.compare_digest(
                choice["ratings_ref"], ref):
            chosen = next((_rating(copy.get("rating")) for copy in copies
                           if str(copy["ref"]) == str(choice.get("copy_ref"))), None)
            if chosen is not None:
                return chosen
        raise RatingChoiceRequired({
            "error": "rating_choice_required", "message": MESSAGE, "ratings_ref": ref,
            "copies": [{**copy, "rating": _rating(copy.get("rating"))} for copy in copies]})


# The user's choice is kept as the account's own rating, apart from a rating seeded from tags.
CHOSEN_PROVENANCE = "rating_choice"

_HELD_RATINGS_SQL = """
    select album_key, rating, provenance, created_at, updated_at, metadata from app.album_ratings
    where account_id = %(account_id)s and library_id = %(library_id)s and album_key = any(%(album_keys)s::text[])
    order by album_key for update
"""
_ARTISTS_SQL = """
    select albums.album_key, artists.name as artist from library.local_albums albums
    left join library.local_artists artists on artists.id = albums.artist_id
    where albums.library_id = %(library_id)s and albums.album_key = any(%(album_keys)s::text[])
"""
_WRITE_CHOSEN_SQL = """
    insert into app.album_ratings (account_id, library_id, album_key, rating, provenance)
    select %(account_id)s, %(library_id)s, album_key, %(rating)s, %(provenance)s
    from unnest(%(album_keys)s::text[]) as chosen(album_key)
    on conflict (account_id, library_id, album_key)
    do update set rating = excluded.rating, provenance = excluded.provenance, updated_at = now()
"""
# Only rows that still hold the choice go back: a rating saved since then stays.
_PUT_BACK_SQL = """
    with previous as (
      select * from jsonb_to_recordset(%(previous)s::jsonb) as row(album_key text, rating smallint, provenance text,
        created_at timestamptz, updated_at timestamptz, metadata jsonb)),
    restored as (
      update app.album_ratings ratings set rating = previous.rating, provenance = previous.provenance,
        created_at = previous.created_at, updated_at = previous.updated_at, metadata = previous.metadata
      from previous
      where ratings.account_id = %(account_id)s and ratings.library_id = %(library_id)s
        and ratings.album_key = previous.album_key and ratings.provenance = %(provenance)s
        and ratings.rating = %(rating)s)
    delete from app.album_ratings ratings
    where ratings.account_id = %(account_id)s and ratings.library_id = %(library_id)s
      and ratings.album_key = any(%(added)s::text[]) and ratings.provenance = %(provenance)s
      and ratings.rating = %(rating)s
"""


class AlbumRatingChoice:
    """The choice applied to albums that become one (an edition's albums): their ratings by this account are read
    and held in one transaction, the choice is checked against exactly those ratings, and the chosen rating is
    written on every album, so the join that follows has one rating to carry. ``put_back`` undoes it when the
    action then changes nothing."""

    def __init__(self, config: Mapping[str, object], *, connect=None):
        from music_app.services.postgres_connections import pooled_connection

        self._rule = RatingChoiceService(config)
        self._url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
        self._connect = connect or pooled_connection

    def apply(self, *, library_id: int, account_id: int, album_key: str, title: str,
              albums: Sequence[Mapping[str, object]], choice: object) -> dict[str, object] | None:
        """``albums``: {album_key, album, folder, tracks} each; their artists are read by key. None when no choice
        was needed; otherwise what ``put_back`` needs. Raises RatingChoiceRequired before writing anything. The
        Log History entry naming the ratings it replaced (under ``title``) commits with them."""
        keys = [str(album["album_key"]) for album in albums]
        parameters = {"account_id": int(account_id), "library_id": int(library_id), "album_keys": keys}
        with self._connect(self._url) as connection, connection.transaction():
            held = {row["album_key"]: dict(row) for row in connection.execute(_HELD_RATINGS_SQL, parameters)}
            artists = {row["album_key"]: row["artist"] for row in connection.execute(_ARTISTS_SQL, parameters)}
            copies = [{"ref": key, "rating": (held.get(key) or {}).get("rating"), "album_key": key,
                       "album": album.get("album"), "artist": artists.get(key) or "",
                       "folder": album.get("folder"), "tracks": album.get("tracks")}
                      for key, album in zip(keys, albums)]
            rating = self._rule.decide(library_id=library_id, album_key=album_key, copies=copies, choice=choice)
            if rating is None:
                return None
            replaced = [{"album": copy["album"], "rating": copy["rating"]}
                        for copy in copies if copy["rating"] not in (None, rating)]
            write = {**parameters, "rating": rating, "provenance": CHOSEN_PROVENANCE}
            entry = None
            if replaced:
                entry = append_params(ratings_replaced_history_entry(title, rating, replaced),
                                      scope=SimpleNamespace(library_id=int(library_id)))
                connection.execute(f"with {APPEND_CTE}, written as ({_WRITE_CHOSEN_SQL})"
                                   " select (select count(*) from logged) as logged", {**write, **entry})
            else:
                connection.execute(_WRITE_CHOSEN_SQL, write)
        return {"rating": rating, "previous": list(held.values()), "added": [key for key in keys if key not in held],
                "replaced": replaced, "log_event_id": entry and entry["log_event_id"]}

    def put_back(self, *, library_id: int, account_id: int, applied: Mapping[str, object]) -> None:
        from psycopg.types.json import Jsonb

        previous = [{**row, "created_at": row["created_at"].isoformat(), "updated_at": row["updated_at"].isoformat()}
                    for row in applied["previous"]]
        with self._connect(self._url) as connection, connection.transaction():
            connection.execute(_PUT_BACK_SQL, {
                "account_id": int(account_id), "library_id": int(library_id), "previous": Jsonb(previous),
                "added": list(applied["added"]), "rating": applied["rating"], "provenance": CHOSEN_PROVENANCE})
            # Nothing was replaced after all: the entry that said so goes with it.
            if applied.get("log_event_id"):
                connection.execute("delete from ops.log_history_events where library_id = %s and event_id = %s",
                                   (int(library_id), applied["log_event_id"]))


def ratings_replaced_history_entry(album: str, rating: int, replaced: Sequence[Mapping[str, object]]) -> dict[str, object]:
    """The Log History entry naming the ratings the choice replaced."""
    listed = "; ".join(f"{entry['album']}: {entry['rating']}" for entry in replaced)
    return {"action": "Rating chosen", "event_type": "album_rating_chosen", "source": "combine", "level": "info",
            "album": album, "message": f"Kept rating {rating}; replaced {listed}."}
