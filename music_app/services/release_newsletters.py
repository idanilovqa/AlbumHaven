"""Music newsletters from one mailbox, read only: found by the app itself, no body kept.

Owner (2026-12-27): the app looks through the mailbox and finds the music newsletters; nobody lists the senders. A mail
sent to a mailing list says so in its headers; any other mail (account mail, a person's letter) is never opened. An
opened mail that is not about music asks nothing of MusicBrainz.

The mailbox is the operator's setting (address and app password, both from the environment). Without it the
refresh runs as before.
"""
from __future__ import annotations

import email
import email.policy
import email.utils
import imaplib
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from music_app.services.release_mentions import Post, plain_text

# What the app knows about some senders beforehand; every other newsletter is read as well.
# sender domain -> (name, genre for an album whose artist has no tags, artist when it is one artist's own)
SENDERS = {
    "thebandwagonusa.com": ("The Band Wagon USA", "Prog", ""),
    "justforkicks.de": ("Just For Kicks", "Prog", ""),
    "mascotlabelgroup.com": ("Mascot Label Group", "Rock", ""),
    "radiantrecords.com": ("Radiant Records", "Prog", "Neal Morse"),
}
MAIL_DAYS = 45
MAILS_PER_RUN = 60
_MAIL_BYTES = 2_000_000
_HEADERS_PER_FETCH = 200
_HEADERS = "(UID BODY.PEEK[HEADER.FIELDS (MESSAGE-ID FROM LIST-UNSUBSCRIBE LIST-ID)])"
_UID = re.compile(rb"\bUID (\d+)")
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
    domain = email.utils.parseaddr(str(from_header or ""))[1].lower().rpartition("@")[2]
    return next((SENDERS[known] for known in SENDERS if domain == known or domain.endswith("." + known)), None)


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


def newsletter_mailbox(config: Mapping[str, object]) -> tuple[str, str, str] | None:
    host, user, password = (
        str(config.get(f"ALBUM_HAVEN_RELEASE_MAIL_{field}") or "").strip() for field in ("HOST", "USER", "PASSWORD")
    )
    return (host or "imap.gmail.com", user, password) if user and password else None


def read_new_mail(
    mailbox: tuple[str, str, str], *, unread_of: Callable[[Iterable[str]], set[str]], today: date,
    connect: Callable[..., imaplib.IMAP4] = imaplib.IMAP4_SSL,
) -> list[Mail]:
    """The mailbox's newsletters not processed before, newest first (``unread_of`` keeps the new Message-IDs)."""
    host, user, password = mailbox
    client = connect(host, timeout=30)
    try:
        client.login(user, password)
        client.select("INBOX", readonly=True)
        _status, found = client.uid("search", None, "SINCE", f"{today - timedelta(days=MAIL_DAYS):%d-%b-%Y}")
        uids = (found[0] or b"").split()[::-1]
        newsletters: dict[str, bytes] = {}
        for start in range(0, len(uids), _HEADERS_PER_FETCH):
            _status, data = client.uid("fetch", b",".join(uids[start:start + _HEADERS_PER_FETCH]), _HEADERS)
            for answer in data or []:
                uid = _UID.search(answer[0]) if isinstance(answer, tuple) else None
                header = email.message_from_bytes(answer[1], policy=email.policy.default) if uid else None
                if header is not None and header.get("Message-ID") and _is_newsletter(header):
                    newsletters[str(header["Message-ID"]).strip()] = uid[1]
        new = unread_of(newsletters)
        mails = []
        for message_id in sorted(new, key=lambda known: int(newsletters[known]), reverse=True)[:MAILS_PER_RUN]:
            _status, data = client.uid("fetch", newsletters[message_id], f"(BODY.PEEK[]<0.{_MAIL_BYTES}>)")
            raw = next((answer[1] for answer in data or [] if isinstance(answer, tuple)), b"")
            mail = parse_mail(raw, message_id)
            if mail is not None:
                mails.append(mail)
        return mails
    finally:
        try:
            client.logout()
        except (OSError, imaplib.IMAP4.error):
            pass
