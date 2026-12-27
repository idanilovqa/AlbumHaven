"""Music newsletters from one mailbox, read only: registered senders alone, each mail once, no body kept.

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
_MAIL_BYTES = 2_000_000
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


def parse_mail(raw: bytes) -> Mail | None:
    message = email.message_from_bytes(raw, policy=email.policy.default)
    source = registered_sender(message.get("From", ""))
    message_id = str(message.get("Message-ID") or "").strip()
    if source is None or not message_id:
        return None
    parts = [message.get_body(preferencelist=(kind,)) for kind in ("html", "plain")]
    bodies = [plain_text(part.get_content()) for part in parts if part is not None]
    try:
        received = email.utils.parsedate_to_datetime(str(message.get("Date")))
    except (TypeError, ValueError):
        received = None
    text = f"{message.get('Subject') or ''}\n{max(bodies, key=len, default='')}"
    text = _SURNAME_FIRST.sub(r"\2 \1", text)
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
    """The registered senders' mails not processed before (``unread_of`` keeps the new Message-IDs)."""
    host, user, password = mailbox
    since = (today - timedelta(days=MAIL_DAYS)).strftime("%d-%b-%Y")
    client = connect(host, timeout=30)
    try:
        client.login(user, password)
        client.select("INBOX", readonly=True)
        headers: dict[str, bytes] = {}
        for sender in SENDERS:
            _status, found = client.uid("search", None, "SINCE", since, "FROM", f'"{sender}"')
            for uid in (found[0] or b"").split():
                _status, data = client.uid("fetch", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
                header = email.message_from_bytes(_literal(data), policy=email.policy.default)
                if header.get("Message-ID"):
                    headers[str(header["Message-ID"]).strip()] = uid
        new = unread_of(headers)
        mails = []
        for message_id in [known for known in headers if known in new][:MAILS_PER_RUN]:
            _status, data = client.uid("fetch", headers[message_id], f"(BODY.PEEK[]<0.{_MAIL_BYTES}>)")
            mail = parse_mail(_literal(data))
            if mail is not None:
                mails.append(mail)
        return mails
    finally:
        try:
            client.logout()
        except (OSError, imaplib.IMAP4.error):
            pass


def _literal(data) -> bytes:
    return next((part[1] for part in data or [] if isinstance(part, tuple)), b"")
