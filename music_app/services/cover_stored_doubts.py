"""Stored doubts about covers, read again free of charge.

An answer that called a picture wrong, or was not sure of it, cannot stand where that picture is the front cover of the
release the album certainly is: the artwork equals the reference (``cover_judgment.read_as_this_release``). Such a row is
kept as "nothing against it". Only stored data is read: the answer's own picture signature and the signatures of the
release's own fronts. Nothing is asked and no cover changes. An album whose shown state came from that very doubt is
told what the corrected answer means, in the same transaction, so that its label in Problematic Files goes with it
(the state row's own trigger marks the album for the index, 0799); no album is put in line for a look.

Nothing starts this by itself: ``scripts/cover_answers.py doubts`` does, and writes only with ``--apply``.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from music_app.services.cover_judgment import NOT_SURE, WRONG, Verdict
from music_app.services.cover_judgment_processor import _told
from music_app.services.picture_signature import same_picture
from music_app.services.postgres_connections import pooled_connection

BATCH = 500
REASON = "This picture is the front cover of the release this album is matched to, so the earlier doubt about it does not stand."
# A reason that quotes words read off the picture.
_QUOTES_WORDS = re.compile(r'"[^"]{4,200}"')
# One page of doubts by their primary key, each with the fronts stored for the release its album certainly is: a keyed
# read of that album's pictures (album_cover_pictures: library_id, album_key), never one of the library.
_PAGE_SQL = """
    select verdicts.id, verdicts.library_id, verdicts.album_key, verdicts.signature, verdicts.verdict, verdicts.reason,
           array(select pictures.signature from library.album_cover_pictures pictures
                 where pictures.library_id = verdicts.library_id and pictures.album_key = verdicts.album_key
                   and pictures.by_id = 'release' and pictures.entity_id = decision.release_mbid::text
                   and pictures.signature is not null) as own_fronts
    from library.album_cover_verdicts verdicts
    left join library.local_album_musicbrainz_releases decision
      on decision.library_id = verdicts.library_id and decision.album_key = verdicts.album_key and decision.state = 'release'
     and (decision.decision_source <> 'automatic' or decision.certainty_tier is null)
    where verdicts.id > %(after)s and verdicts.verdict in ('wrong', 'not_sure') and not verdicts.nothing_against
    order by verdicts.id
    limit %(limit)s
"""
# Guarded: a row that was answered anew since the page was read stays as it is. No second question is left owing.
_DROP_SQL = """
    update library.album_cover_verdicts
    set verdict = 'not_sure', nothing_against = true, clearly_wrong = false, second_look = null, second_opinion_due = false,
        reason = %(reason)s
    where id = any(%(ids)s) and verdict in ('wrong', 'not_sure') and not nothing_against
    returning id
"""
# A doubt the pass leaves standing is marked as read again: only such an answer, or a newer one, lets the app correct a
# cover by itself. Not one that quotes words off the picture while no front of the album's certain release is stored:
# nothing stored can settle that, and it waits for a new answer.
_STANDS_SQL = """
    update library.album_cover_verdicts set reread_at = now()
    where id = any(%(ids)s) and reread_at is null and verdict in ('wrong', 'not_sure') and not nothing_against
"""
# What the corrected answer means for the album, as a look that read it would tell it (``_told``): each album by its key.
# Only a state that came from that very doubt: it still says what the doubt said, of the cover the album shows now.
# Another recording that was proven, a cover put in for a wrong one, a choice of the user's or a look that is running
# is another reason, and stays. The other cover suggested for the doubted one goes with the doubt.
_STATE_SQL = """
    update library.album_cover_states states
    set reason = %(reason)s, nothing_against = %(nothing_against)s,
        suggested_candidate_id = case when states.suggested_over is not null then null else states.suggested_candidate_id end,
        suggested_over = null, suggested_because = null
    from unnest(%(library_ids)s::bigint[], %(album_keys)s::text[], %(told)s::text[]) as dropped(library_id, album_key, told)
    join library.local_albums albums on albums.library_id = dropped.library_id and albums.album_key = dropped.album_key
    where states.album_id = albums.id and states.state = %(state)s and states.reason = dropped.told
      and states.other_recording is null and states.replaced_cover_path is null and states.lease_owner is null
      and not library.cover_is_chosen(albums.metadata)
      and states.looked_at_cover is not distinct from library.shown_cover_key(albums.cover_path, albums.metadata)
    returning states.album_id
"""


def is_the_releases_own_front(signature: object, own_fronts: object) -> bool:
    return any(same_picture(signature, front) for front in own_fronts or ())


def rests_on_words(reason: object) -> bool:
    return _QUOTES_WORDS.search(str(reason or "")) is not None


def _waits_for_a_new_answer(row: Mapping[str, object]) -> bool:
    return not row["own_fronts"] and rests_on_words(row["reason"])


def reread_stored_doubts(config: Mapping[str, object], *, apply: bool = False, batch: int = BATCH,
                         connect: Callable[[str], Any] = pooled_connection) -> dict[str, int]:
    """Goes through the stored doubts once, a page of ``batch`` at a time: one read a page, and with ``apply`` two
    writes, the answers and the states of their albums. Counts only: ``looked_at``; ``dropped``, the doubts about a
    picture that is the certain release's own front (written only with ``apply``); ``albums_changed``, the albums whose
    shown state was that doubt and now says what the corrected answer means (0 without ``apply``); ``left``; and of
    those left, the ones that quote words off the picture while no front is stored for the album's certain release,
    which nothing stored can settle: ``words_without_reference`` and their ``albums_with_words_without_reference``."""
    url = str(config.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()
    counts = {"looked_at": 0, "dropped": 0, "albums_changed": 0, "left": 0, "words_without_reference": 0}
    corrected = _told(Verdict(NOT_SURE, REASON, nothing_against=True))
    albums: set[tuple[object, object]] = set()
    after = 0
    while True:
        with connect(url) as connection, connection.transaction():
            rows = connection.execute(_PAGE_SQL, {"after": after, "limit": batch}).fetchall()
            dropped = {row["id"] for row in rows if is_the_releases_own_front(row["signature"], row["own_fronts"])}
            if apply and dropped:
                written = {row["id"] for row in connection.execute(_DROP_SQL, {"ids": sorted(dropped), "reason": REASON}).fetchall()}
                # As the doubt was told on its album: the state a look gave for that stored answer.
                was = [(row["library_id"], row["album_key"], _told(Verdict(str(row["verdict"]), str(row["reason"]))).reason)
                       for row in rows if row["id"] in written]
                changed = connection.execute(_STATE_SQL, {
                    "library_ids": [library_id for library_id, _key, _told_as in was], "album_keys": [key for _library, key, _told_as in was],
                    "told": [told_as for _library, _key, told_as in was], "state": corrected.state, "reason": corrected.reason,
                    "nothing_against": corrected.nothing_against}).fetchall() if was else []
                counts["albums_changed"] += len({row["album_id"] for row in changed})
            stands = [row["id"] for row in rows if row["id"] not in dropped and not _waits_for_a_new_answer(row)]
            if apply and stands:
                connection.execute(_STANDS_SQL, {"ids": stands})
        if not rows:
            break
        after = rows[-1]["id"]
        counts["looked_at"] += len(rows)
        counts["dropped"] += len(dropped)
        for row in rows:
            if row["id"] not in dropped and _waits_for_a_new_answer(row):
                counts["words_without_reference"] += 1
                albums.add((row["library_id"], row["album_key"]))
    counts["left"] = counts["looked_at"] - counts["dropped"]
    return {**counts, "albums_with_words_without_reference": len(albums)}
