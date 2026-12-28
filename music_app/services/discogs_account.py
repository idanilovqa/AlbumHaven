"""Requests to Discogs made as one user: the OAuth 1.0a sign-in and that user's collection and want list.

Discogs recommends the PLAINTEXT signature over HTTPS: the signature is the application secret, an ampersand and
the token secret. Every request takes one slot of the application's shared per-minute allowance first. Tokens and
secrets never appear in an error, a log line or a return value other than the two sign-in answers.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
import json
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request

from music_app.services.physical_collection_discogs import DiscogsUnavailable

AUTHORIZE_URL = "https://www.discogs.com/oauth/authorize"
_TIMEOUT_SECONDS = 20
_PAGE_SIZE = 100
# App grade code -> the option text Discogs stores for the Media Condition and Sleeve Condition fields.
GRADE_TEXT = {
    "M": "Mint (M)", "NM": "Near Mint (NM or M-)", "VG+": "Very Good Plus (VG+)", "VG": "Very Good (VG)",
    "G+": "Good Plus (G+)", "G": "Good (G)", "F": "Fair (F)", "P": "Poor (P)",
    "generic": "Generic", "not_graded": "Not Graded", "no_cover": "No Cover",
}
GRADE_CODE = {text: code for code, text in GRADE_TEXT.items()}
_FIELD_NAMES = {"media": "media condition", "sleeve": "sleeve condition", "notes": "notes"}
_DEFAULT_FIELD_IDS = {"media": 1, "sleeve": 2, "notes": 3}


class DiscogsRefused(Exception):
    """Discogs answered and said no. `status` is the HTTP status; 401 means the user's approval is gone."""

    def __init__(self, status: int):
        super().__init__(f"discogs_{status}")
        self.status = status


@dataclass(frozen=True)
class DiscogsToken:
    token: str
    secret: str


Sender = Callable[[str, str, dict[str, str], bytes | None], tuple[int, bytes]]


def _send(method: str, url: str, headers: dict[str, str], body: bytes | None) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed https host
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, b""
    except (urllib.error.URLError, TimeoutError, OSError):
        raise DiscogsUnavailable("unreachable") from None


class DiscogsUserApi:
    def __init__(self, *, consumer_key: str, consumer_secret: str, user_agent: str, api_base_url: str,
                 reserve: Callable[[], None], send: Sender = _send):
        self._key, self._secret, self._agent = consumer_key, consumer_secret, user_agent
        self._base = api_base_url.rstrip("/")
        self._reserve, self._send = reserve, send

    def _call(self, method: str, path: str, *, token: DiscogsToken | None, oauth: dict[str, str] | None = None,
              params: dict[str, object] | None = None, body: dict[str, object] | None = None) -> bytes:
        self._reserve()
        fields = {
            "oauth_consumer_key": self._key, "oauth_nonce": secrets.token_hex(16),
            "oauth_signature": f"{self._secret}&{token.secret if token else ''}", "oauth_signature_method": "PLAINTEXT",
            "oauth_timestamp": str(int(time.time())), **({"oauth_token": token.token} if token and token.token else {}), **(oauth or {}),
        }
        header = "OAuth " + ", ".join(f'{name}="{urllib.parse.quote(value, safe="")}"' for name, value in fields.items())
        query = urllib.parse.urlencode({name: value for name, value in (params or {}).items() if value is not None})
        status, body = self._send(method, f"{self._base}{path}{'?' + query if query else ''}", {
            "Authorization": header, "User-Agent": self._agent, "Accept": "application/json",
            "Content-Type": "application/json" if body is not None else "application/x-www-form-urlencoded",
        }, json.dumps(body).encode("utf-8") if body is not None else b"" if method in {"POST", "PUT"} else None)
        if status == 429 or status >= 500:
            raise DiscogsUnavailable("busy" if status == 429 else "unreachable")
        if status >= 400:
            raise DiscogsRefused(status)
        return body

    def _json(self, method: str, path: str, token: DiscogsToken, params: dict[str, object] | None = None,
              body: dict[str, object] | None = None) -> dict:
        answer = self._call(method, path, token=token, params=params, body=body)
        if not answer:
            return {}
        try:
            payload = json.loads(answer)
        except ValueError:
            raise DiscogsUnavailable("unreachable") from None
        return payload if isinstance(payload, dict) else {}

    # Sign-in.
    def request_token(self, callback_url: str) -> DiscogsToken:
        return self._token_answer(self._call("GET", "/oauth/request_token", token=None, oauth={"oauth_callback": callback_url}))

    def access_token(self, request: DiscogsToken, verifier: str) -> DiscogsToken:
        return self._token_answer(self._call("POST", "/oauth/access_token", token=request, oauth={"oauth_verifier": verifier}))

    @staticmethod
    def _token_answer(body: bytes) -> DiscogsToken:
        answer = urllib.parse.parse_qs(body.decode("utf-8", "replace"))
        token, secret = (answer.get("oauth_token") or [""])[0], (answer.get("oauth_token_secret") or [""])[0]
        if not token or not secret:
            raise DiscogsUnavailable("unreachable")
        return DiscogsToken(token, secret)

    def username(self, token: DiscogsToken) -> str:
        name = str(self._json("GET", "/oauth/identity", token).get("username") or "").strip()
        if not name:
            raise DiscogsUnavailable("unreachable")
        return name

    # Collection.
    @staticmethod
    def _user(username: str) -> str:
        return f"/users/{urllib.parse.quote(username, safe='')}"

    def field_ids(self, token: DiscogsToken, username: str) -> dict[str, int]:
        """The user's ids of the three fields the app mirrors; the Discogs defaults where a name is not found."""
        found = dict(_DEFAULT_FIELD_IDS)
        for field in self._json("GET", f"{self._user(username)}/collection/fields", token).get("fields") or []:
            for name, wanted in _FIELD_NAMES.items():
                if isinstance(field, dict) and str(field.get("name") or "").strip().casefold() == wanted and isinstance(field.get("id"), int):
                    found[name] = field["id"]
        return found

    def collection_page(self, token: DiscogsToken, username: str, page: int = 1) -> dict:
        """One page of every copy, newest first; `pagination.items` is the total."""
        return self._json("GET", f"{self._user(username)}/collection/folders/0/releases", token,
                          {"page": page, "per_page": _PAGE_SIZE, "sort": "added", "sort_order": "desc"})

    def collection(self, token: DiscogsToken, username: str) -> Iterator[dict]:
        yield from self._pages(lambda page: self.collection_page(token, username, page), "releases")

    def wants_page(self, token: DiscogsToken, username: str, page: int = 1) -> dict:
        return self._json("GET", f"{self._user(username)}/wants", token, {"page": page, "per_page": _PAGE_SIZE})

    def wants(self, token: DiscogsToken, username: str) -> Iterator[dict]:
        yield from self._pages(lambda page: self.wants_page(token, username, page), "wants")

    @staticmethod
    def _pages(read: Callable[[int], dict], key: str) -> Iterator[dict]:
        page = 1
        while True:
            payload = read(page)
            yield from (item for item in payload.get(key) or [] if isinstance(item, dict))
            pages = (payload.get("pagination") or {}).get("pages")
            if not isinstance(pages, int) or page >= pages:
                return
            page += 1

    def copies_of(self, token: DiscogsToken, username: str, release_id: int) -> list[dict]:
        payload = self._json("GET", f"{self._user(username)}/collection/releases/{int(release_id)}", token)
        return [item for item in payload.get("releases") or [] if isinstance(item, dict)]

    def folders(self, token: DiscogsToken, username: str) -> list[dict]:
        """The user's own folders with their record counts: not "All" (0), which is no folder, nor "Uncategorized" (1)."""
        found = self._json("GET", f"{self._user(username)}/collection/folders", token).get("folders") or []
        return [folder for folder in found if isinstance(folder, dict) and isinstance(folder.get("id"), int) and folder["id"] > 1
                and str(folder.get("name") or "").strip()]

    def create_folder(self, token: DiscogsToken, username: str, name: str) -> int:
        folder = self._json("POST", f"{self._user(username)}/collection/folders", token, body={"name": name}).get("id")
        if not isinstance(folder, int):
            raise DiscogsUnavailable("unreachable")
        return folder

    def rename_folder(self, token: DiscogsToken, username: str, folder_id: int, name: str) -> None:
        self._call("POST", f"{self._user(username)}/collection/folders/{int(folder_id)}", token=token, body={"name": name})

    def delete_folder(self, token: DiscogsToken, username: str, folder_id: int) -> None:
        """Discogs deletes an empty folder only."""
        self._call("DELETE", f"{self._user(username)}/collection/folders/{int(folder_id)}", token=token)

    def folder_copies(self, token: DiscogsToken, username: str, folder_id: int) -> list[dict]:
        return list(self._pages(lambda page: self._json(
            "GET", f"{self._user(username)}/collection/folders/{int(folder_id)}/releases", token, {"page": page, "per_page": _PAGE_SIZE}), "releases"))

    def move_copy(self, token: DiscogsToken, username: str, *, folder_id: int, release_id: int, instance_id: int, to_folder_id: int) -> None:
        self._call("POST", f"{self._user(username)}/collection/folders/{int(folder_id)}/releases/{int(release_id)}"
                   f"/instances/{int(instance_id)}", token=token, body={"folder_id": int(to_folder_id)})

    def rate_copy(self, token: DiscogsToken, username: str, *, folder_id: int, release_id: int, instance_id: int, rating: int) -> None:
        """1 to 5 stars; 0 takes the rating away. The same address moves a copy, so its folder is named to keep it there."""
        self._call("POST", f"{self._user(username)}/collection/folders/{int(folder_id)}/releases/{int(release_id)}"
                   f"/instances/{int(instance_id)}", token=token, body={"folder_id": int(folder_id), "rating": int(rating)})

    def add_copy(self, token: DiscogsToken, username: str, release_id: int, folder_id: int = 1) -> int:
        """Adds to a folder (1 is Uncategorized) and returns the new copy's instance id. Sending it twice makes two copies."""
        instance = self._json("POST", f"{self._user(username)}/collection/folders/{int(folder_id)}/releases/{int(release_id)}", token).get("instance_id")
        if not isinstance(instance, int):
            raise DiscogsUnavailable("unreachable")
        return instance

    def set_field(self, token: DiscogsToken, username: str, *, folder_id: int, release_id: int, instance_id: int, field_id: int, value: str) -> None:
        self._call("POST", f"{self._user(username)}/collection/folders/{int(folder_id)}/releases/{int(release_id)}"
                   f"/instances/{int(instance_id)}/fields/{int(field_id)}", token=token, params={"value": value})

    def remove_copy(self, token: DiscogsToken, username: str, *, folder_id: int, release_id: int, instance_id: int) -> None:
        self._call("DELETE", f"{self._user(username)}/collection/folders/{int(folder_id)}/releases/{int(release_id)}"
                   f"/instances/{int(instance_id)}", token=token)

    def add_want(self, token: DiscogsToken, username: str, release_id: int) -> None:
        self._call("PUT", f"{self._user(username)}/wants/{int(release_id)}", token=token)

    def remove_want(self, token: DiscogsToken, username: str, release_id: int) -> None:
        self._call("DELETE", f"{self._user(username)}/wants/{int(release_id)}", token=token)


def shared_discogs_user_api() -> DiscogsUserApi:
    from config import Config
    from music_app.services.physical_collection_discogs import shared_discogs_editions

    return DiscogsUserApi(
        consumer_key=Config.DISCOGS_CONSUMER_KEY, consumer_secret=Config.DISCOGS_CONSUMER_SECRET,
        user_agent=Config.MUSICBRAINZ_USER_AGENT, api_base_url=Config.DISCOGS_API_BASE_URL or "https://api.discogs.com",
        reserve=shared_discogs_editions().reserve,
    )
