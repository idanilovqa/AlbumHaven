"""What a first look found of an album it could not prove: the track lists, with lengths seen elsewhere, a stronger model decides from,
without a search of its own. The lists stay as the first answer copied them; the decision only names the page it takes."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from music_app.services.album_page_match import TRACK_LIMIT
from music_app.services.album_page_text import PageWords
from music_app.services.album_research_check import SAME, Checked, _line, _readable, _same_address, storable, web_address
from music_app.services.album_research_facts import written_date
from music_app.services.album_research_links import is_of, site_of
from music_app.services.album_research_providers import ResearchReply
from music_app.services.album_research_questions import PAGE_LIMIT
from music_app.services.discogs_metadata import duration_ms

_LENGTH_LIMIT = 60
_NOT_DECIDED = ("replacements", "album_genres", "artist_genres", "facts", "song_lengths", "unread_pages")


def evidence_of(reply: ResearchReply, refused: Sequence[str], read_page: Callable[[str], str | None]) -> dict[str, object] | None:
    """The answer's track lists, with the lengths it saw of single songs, each from an address it really came across; None
    without a list, for lengths alone name no release. A list its page does not write is none, nor is one of a page the
    library owner ``refused``."""
    raw = reply.answer
    if not isinstance(raw, dict):
        return None
    read = _readable(reply, read_page)
    known = {_same_address(url) for url in reply.seen_urls} - {_same_address(url) for url in refused}

    def address(value: object) -> str | None:
        url = web_address(value)
        return url if url and _same_address(url) in known and not is_of(site_of(url) or "", ("musicbrainz.org", "discogs.com")) else None
    pages = []
    for page in raw["pages"][:PAGE_LIMIT]:
        url = address(page["url"])
        if not url or not 0 < len(page["tracks"]) <= TRACK_LIMIT:
            continue
        text = (read(url) or (url, None))[1]
        if text:
            words = PageWords(text)
            if words.refuses(page["tracks"]):
                continue
            # A name the page does not write is not shown as its name.
            page = {**page, **{name: "" for name in ("title", "artist", "label") if not words.writes(page[name])}}
        pages.append({**page, "url": url, "text": _written(page, text) if text else None})
    lengths = [{"title": title, "length": song["length"], "url": url} for song in raw["song_lengths"][:_LENGTH_LIMIT]
               if (url := address(song["url"])) and (title := _line(song["title"], 300)) and duration_ms(song["length"])]
    return storable({"pages": pages, "song_lengths": lengths, "musicbrainz_release": raw["musicbrainz_release"]}) if pages else None


def _written(page: Mapping[str, object], text: str) -> str:
    """Of what the answer took from a page, that which the page writes: it stands for the page, whose text is not kept."""
    words = PageWords(text)
    people = [person[name] for person in [*page["lineup"], *page["credits"]] for name in ("name", "written")]
    named = [value for value in [page["title"], page["artist"], page["label"], page["catalogue_number"], *people] if value and words.writes(value)]
    return "\n".join([*named, written_date(page["date"], text) or "", *(f"{track['title']} {track['length']}" for track in page["tracks"])])


def with_evidence(reply: ResearchReply, evidence: Mapping[str, object], sources: Sequence[Mapping[str, object]]) -> ResearchReply:
    """A decision as the whole answer it stands for: the pages are those it was given, and it came across no other
    address. ``sources``: the first answer's."""
    if not isinstance(reply.answer, dict):
        return reply
    pages = [{name: part for name, part in page.items() if name != "text"} for page in evidence["pages"]]
    return replace(reply, seen_urls=frozenset(str(item["url"]) for item in [*pages, *evidence["song_lengths"], *sources]), answer={
        **{name: [] for name in _NOT_DECIDED}, "pages": pages, "sources": [{"url": page["url"], "title": page["title"] or ""} for page in sources],
        "musicbrainz_release": evidence["musicbrainz_release"], "discogs_release": None, **reply.answer})


def judged(checked: Checked, earlier: Mapping[str, object]) -> Checked:
    """What the decision leaves: the page it took proves the album. Without one the first answer stands, with its pages and
    what could replace the album, for our own comparison had more of the page before it then."""
    if checked.verdict == SAME and (earlier["verdict"] == SAME or any(page.get("decided_by") for page in checked.pages)):
        # The kept text cannot tell whether the page names a file its list leaves out, so such corrections wait.
        return replace(checked, pages=tuple({**page, "pairs_wait": True} if page.get("decided_by") and page["difference"] else page for page in checked.pages))
    return replace(checked, verdict=str(earlier["verdict"]), replacements=tuple(earlier["replacements"]), pages=(), release=None, facts=())


def kept_text(evidence: Mapping[str, object], url: str) -> str | None:
    """What is kept of a page's own text."""
    return next((page["text"] for page in evidence["pages"] if _same_address(page["url"]) == _same_address(url)), None)
