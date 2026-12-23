"""The rating to keep when an action makes rated copies of an album one: Delete folder on a duplicate copy,
Combine, and an Edit Tags save that joins two albums.

The action asks before it changes anything. Copies with one rating (or one rated copy) need no choice; copies
with different ratings are refused until the request names the copy whose rating stays, under the ref of the
ratings the dialog showed. A ref that no longer matches asks again with the current ratings."""

import base64
import hmac
import json
from collections.abc import Mapping, Sequence

from music_app.services.auth_tokens import keyed_bucket_digest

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
