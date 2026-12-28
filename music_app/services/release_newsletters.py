"""Music newsletters from one mailbox, read only: found by the app itself, no body kept.

Owner (2026-12-27): the app looks through the mailbox and finds the music newsletters; nobody lists the senders. A mail
sent to a mailing list says so in its headers; any other mail (account mail, a person's letter) is never opened. An
opened mail that is not about music asks nothing of MusicBrainz.

The mailbox is a Gmail one the operator signed in to once with Google (scripts/connect_release_mailbox.py), for
reading only. Without that sign-in the refresh runs as before.
"""
from __future__ import annotations

import base64
import email
import email.message
import email.policy
import email.utils
import json
import re
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from music_app.services.release_mentions import Post, plain_text

# What the app knows about some senders beforehand; every other newsletter is read as well.
# sender address or domain -> (name, genre for an album whose artist has no tags, artist when it is one artist's own)
SENDERS = {
    "thebandwagonusa.com": ("The Band Wagon USA", "Prog", ""),
    "justforkicks.de": ("Just For Kicks", "Prog", ""),
    "mascotlabelgroup.com": ("Mascot Label Group", "Rock", ""),
    "radiantrecords.com": ("Radiant Records", "Prog", "Neal Morse"),
    # M-Theory Audio mails through its shop host, so only this exact address and name.
    "noreply@sitezoogle.com": ("M-Theory Audio", "Metal", ""),
}
MAIL_DAYS = 45
MAILS_PER_RUN = 60
GMAIL_API = "https://gmail.googleapis.com/gmail/v1/users/me"
_LIST_HEADERS = ("From", "List-Unsubscribe", "List-Id")
_RESPONSE_BYTES = 40_000_000  # Gmail's largest mail, encoded
_ABOUT_MUSIC = re.compile(r"\b(?:albums?|vinyl|LPs?|EPs?|discograph\w+|track ?list\w*|(?:new|debut) (?:single|record))\b", re.I)
# The word a newsletter uses most is the genre of its albums that MusicBrainz has no tags for.
_GENRE_WORDS = tuple((name, re.compile(rf"\b(?:{words})\b", re.I)) for name, words in (
    ("Prog", r"prog|progressive|prog-rock"), ("Metal", r"\w*metal"), ("World", r"world music|afrobeat|cumbia"),
    ("Jazz", r"jazz"), ("Folk", r"folk"), ("Electronic", r"electronic|electronica|techno|ambient"),
    ("Rock", r"rock"), ("Pop", r"pop"),
))
_SURNAME_FIRST = re.compile(r"^([^\W\d_a-z][^,\na-z]*), ([^\W\d_a-z][^,\na-z]*)$", re.M)  # a line "HACKETT, STEVE"


@dataclass(frozen=True)
class Mail:
    message_id: str
    sender: str
    received_at: datetime | None
    post: Post


def registered_sender(from_header: str) -> tuple[str, str, str] | None:
    name, address = email.utils.parseaddr(str(from_header or ""))
    address = address.lower()
    if address in SENDERS:
        return SENDERS[address] if SENDERS[address][0].lower() == name.strip().lower() else None
    domain = address.rpartition("@")[2]
    return next((SENDERS[known] for known in SENDERS if "@" not in known
                 and (domain == known or domain.endswith("." + known))), None)


def _is_newsletter(message) -> bool:
    return bool(message.get("List-Unsubscribe") or message.get("List-Id")) or registered_sender(message.get("From", "")) is not None


def _genre_of(text: str) -> str:
    counts = {name: len(words.findall(text)) for name, words in _GENRE_WORDS}
    most = max(counts, key=counts.get)
    return most if counts[most] else ""


def parse_mail(raw: bytes, message_id: str) -> Mail | None:
    message = email.message_from_bytes(raw, policy=email.policy.default)
    if not _is_newsletter(message):
        return None
    parts = [message.get_body(preferencelist=(kind,)) for kind in ("html", "plain")]
    bodies = [plain_text(part.get_content()) for part in parts if part is not None]
    try:
        received = email.utils.parsedate_to_datetime(str(message.get("Date")))
    except (TypeError, ValueError):
        received = None
    text = f"{message.get('Subject') or ''}\n{max(bodies, key=len, default='')}"
    text = _SURNAME_FIRST.sub(r"\2 \1", text)
    source = registered_sender(message.get("From", ""))
    if source is None:
        name, address = email.utils.parseaddr(str(message.get("From", "")))
        # Not about music: kept without its text, so it is recorded as read and names nothing.
        text = text if _ABOUT_MUSIC.search(text) else ""
        source = (name.strip() or address.rpartition("@")[2], _genre_of(f"{name}\n{text}"), "")
    return Mail(message_id, source[0], received, Post(source[0], text, *source[1:]))


def google_json(url: str, access_token: str = "", *, form: Mapping[str, str] | None = None) -> dict[str, object]:
    request = urllib.request.Request(
        url, data=urllib.parse.urlencode(form).encode() if form else None,
        headers={"Authorization": f"Bearer {access_token}"} if access_token else {},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read(_RESPONSE_BYTES))


def google_token(**form: str) -> dict[str, object]:
    return google_json("https://oauth2.googleapis.com/token", form=form)


def newsletter_mailbox(config: Mapping[str, object]) -> dict[str, str] | None:
    """What the one-time Google sign-in left in the settings (scripts/connect_release_mailbox.py); None before it."""
    access = {
        field: str(config.get(f"ALBUM_HAVEN_RELEASE_MAIL_GOOGLE_{field.upper()}") or "").strip()
        for field in ("client_id", "client_secret", "refresh_token")
    }
    return access if all(access.values()) else None


def read_new_mail(
    mailbox: Mapping[str, str], *, unread_of: Callable[[Iterable[str]], set[str]], today: date,
    token: Callable[..., Mapping[str, object]] = google_token, read: Callable[..., Mapping[str, object]] = google_json,
) -> list[Mail]:
    """The mailbox's newsletters not processed before, newest first (``unread_of`` keeps the new mails' names)."""
    access = str(token(grant_type="refresh_token", **mailbox)["access_token"])

    def gmail(path: str, **query: object) -> Mapping[str, object]:
        return read(f"{GMAIL_API}/{path}?{urllib.parse.urlencode(query, doseq=True)}", access)

    names: list[str] = []
    page = ""
    while True:
        # Gmail lists the newest first and leaves out spam and the bin.
        listed = gmail("messages", q=f"after:{today - timedelta(days=MAIL_DAYS):%Y/%m/%d}", maxResults=500,
                       **({"pageToken": page} if page else {}))
        names += [f"gmail:{message['id']}" for message in listed.get("messages") or []]
        page = str(listed.get("nextPageToken") or "")
        if not page:
            break
    new = unread_of(names)
    mails: list[Mail] = []
    for name in names:
        if len(mails) == MAILS_PER_RUN:
            break
        if name not in new:
            continue
        path = f"messages/{name.removeprefix('gmail:')}"
        header = email.message.EmailMessage()
        for item in (gmail(path, format="metadata", metadataHeaders=_LIST_HEADERS).get("payload") or {}).get("headers") or []:
            header[item["name"]] = " ".join(str(item["value"]).split())
        if not _is_newsletter(header):
            continue
        mail = parse_mail(base64.urlsafe_b64decode(str(gmail(path, format="raw")["raw"]) + "=="), name)
        if mail is not None:
            mails.append(mail)
    return mails
