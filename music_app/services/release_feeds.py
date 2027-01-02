"""The news feeds the daily refresh reads (owner approved 2026-12-26).

A post confirms albums the databases list, announces those they do not list yet (`release_announcements.py`), and
may be an album review (`release_reviews.py`)."""
from __future__ import annotations

import email.utils
import re
import xml.etree.ElementTree as ElementTree
from datetime import date

from music_app.services.release_announcements import Announcement, announced_album
from music_app.services.release_mentions import Post, plain_text
from music_app.services.release_reviews import Review, is_reissue, post_review, review_subject
from music_app.services.release_review_pages import pitchfork_reviews

# genre: used for an album whose artist has no tags; '' for a feed that covers several genres.
FEEDS = tuple({"name": name, "genre": genre, "url": url} for name, genre, url in (
    ("The Prog Report", "Prog", "https://progreport.com/feed/"),
    ("Neal Morse", "Prog", "https://nealmorse.com/feed/"),
    ("Kscope", "Prog", "https://kscopemusic.com/feed/"),
    ("The Prog Mind", "Prog", "https://theprogmind.com/category/album-reviews/feed/"),
    ("The Progressive Aspect", "Prog", "https://theprogressiveaspect.net/feed/"),
    ("DPRP", "Prog", "https://www.dprp.net/rss"),
    ("Louder", "", "https://www.loudersound.com/feeds.xml"),
    ("Angry Metal Guy", "Metal", "https://www.angrymetalguy.com/feed/"),
    ("Nuclear Blast", "Metal", "https://www.nuclearblast.com/blogs/news.atom"),
    ("Metal Injection", "Metal", "https://metalinjection.net/feed"),
    ("The Metalverse", "Metal", "https://www.themetalverse.net/rss/"),
    ("Transglobal World Music Chart", "World", "https://www.transglobalwmc.com/feed/"),
    ("Real World Records", "World", "https://realworldrecords.com/feed/"),
    ("Glitterbeat", "World", "https://glitterbeat.com/feed/"),
    ("Rhythm Passport", "World", "https://www.rhythmpassport.com/feed/"),
    ("Now-Again", "World", "https://nowagainrecords.com/feed/"),
    ("KLOF", "Folk", "https://klofmag.com/feed/"),
    ("Jazz Journal", "Jazz", "https://jazzjournal.co.uk/feed/"),
    ("A Closer Listen", "Electronic", "https://acloserlisten.com/feed/"),
    ("Pitchfork", "", "https://pitchfork.com/feed/rss"),
    ("Pitchfork Album Reviews", "", "https://pitchfork.com/reviews/albums/"),
    ("Drowned in Sound", "", "https://www.drownedinsound.org/rss/"),
    ("Sound Voyager", "Prog", "https://soundvoyager.blogspot.com/feeds/posts/default"),
    ("Blabbermouth", "Metal", "https://blabbermouth.net/feed"),
    ("No Clean Singing", "Metal", "https://www.nocleansinging.com/feed/"),
    ("Echoes and Dust", "", "https://echoesanddust.com/feed/"),
    ("Billboard", "", "https://www.billboard.com/c/music/music-news/feed/"),
    ("Billboard Pop", "Pop", "https://www.billboard.com/c/music/pop/feed/"),
    ("Rolling Stone", "", "https://www.rollingstone.com/music/feed/"),
    ("Rolling Stone Album Reviews", "", "https://www.rollingstone.com/music/music-album-reviews/feed/"),
    ("NME", "", "https://www.nme.com/news/music/feed"),
    ("NME Album Reviews", "", "https://www.nme.com/reviews/album/feed"),
    ("Variety", "", "https://variety.com/v/music/feed/"),
    ("Stereogum", "", "https://www.stereogum.com/feed/"),
    ("Dork", "", "https://readdork.com/feed/"),
    ("Clash Album Reviews", "", "https://www.clashmusic.com/reviews/feed/"),
    ("The Guardian Album Reviews", "", "https://www.theguardian.com/tone/albumreview/rss"),
    ("The Line of Best Fit", "", "https://www.thelineofbestfit.com/feed"),
    ("PopCrush", "Pop", "https://popcrush.com/feed/"),
    ("The FADER", "", "https://www.thefader.com/feed"),
    ("No Depression", "Folk", "https://nodepression.org/tag/album-reviews/rss/"),
    ("At The Barrier", "", "https://atthebarrier.com/category/album-review/feed/"),
    ("New Folk Sounds", "Folk", "https://newfolksounds.nl/feed/"),
    ("Americana Highways", "Folk", "https://americanahighways.org/category/reviews/feed/"),
    ("UK Vibe", "Jazz", "https://ukvibe.org/feed/"),
    ("PopMatters", "", "https://www.popmatters.com/category/music-reviews/feed"),
    ("Stereogum Album Of The Week", "", "https://www.stereogum.com/category/album-of-the-week/feed/"),
    ("Stereogum Premature Evaluation", "", "https://stereogum.com/category/reviews/premature-evaluation/feed"),
))
_TEXT_FIELDS = {"title", "description", "encoded", "summary", "content"}
# Every post of these feeds is an album review.
REVIEW_FEEDS = frozenset({
    "The Prog Mind", "Sound Voyager", "NME Album Reviews", "Rolling Stone Album Reviews", "Clash Album Reviews",
    "No Depression", "At The Barrier", "PopMatters", "Stereogum Album Of The Week", "Stereogum Premature Evaluation",
    "The Guardian Album Reviews",
})
# The app may read these (owner, 2027-01-01), and nothing of theirs is ever sent to Claude: no estimate of a rating
# from the review's words, no question about the cover of an album they name.
NO_CLAUDE_SOURCES = frozenset({"feed:The Guardian Album Reviews"})
# Not a feed: the site's own list of its reviews.
PITCHFORK_LIST = "Pitchfork Album Reviews"
_FIRST_IMAGE = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*["'](https://[^"'\s>]+)""", re.I)


def _posted(fields: dict[str, str], today: date) -> date:
    stated = fields.get("pubDate") or fields.get("published") or fields.get("updated") or ""
    try:
        return date.fromisoformat(stated[:10]) if stated[:4].isdigit() else email.utils.parsedate_to_datetime(stated).date()
    except (TypeError, ValueError):
        return today


def _fields(element) -> dict[str, str]:
    """A post's fields by name, with its own address as "link" and its picture as "image"."""
    fields: dict[str, str] = {}
    for child in element:
        name = child.tag.rsplit("}", 1)[-1]
        if name == "link" and child.get("href"):  # Atom: several links, the post's own is "alternate"
            if (child.get("rel") or "alternate") == "alternate":
                fields["link"] = child.get("href")
            continue
        if name in {"enclosure", "content", "thumbnail"} and child.get("url"):
            if (child.get("type") or child.get("medium") or "image").startswith("image"):
                fields.setdefault("image", child.get("url"))
            if not (child.text or "").strip():
                continue
        if name == "category":
            fields["categories"] = "\n".join(filter(None, [fields.get("categories"), (child.text or child.get("term") or "").strip()]))
        fields[name] = child.text or ""
    return fields


def feed_entries(document: str) -> tuple[str, list[dict[str, str]]]:
    """A feed's own title and its posts. Anything that is not an RSS or Atom document raises ValueError."""
    if "<!DOCTYPE" in document[:2000] or "<!ENTITY" in document:
        raise ValueError("A feed with its own document type is not read.")
    root = ElementTree.fromstring(document.lstrip("\ufeff \r\n\t").encode("utf-8"))
    if root.tag.rsplit("}", 1)[-1] not in {"rss", "feed", "RDF"}:
        raise ValueError("Not a feed.")
    head = next((child for child in root if child.tag.rsplit("}", 1)[-1] == "channel"), root)
    title = next((child.text or "" for child in head if child.tag.rsplit("}", 1)[-1] == "title"), "")
    return title, [_fields(element) for element in root.iter() if element.tag.rsplit("}", 1)[-1] in {"item", "entry"}]


def read_posts(
    feed: dict[str, str], document: str, today: date,
) -> tuple[list[Post], list[Announcement], list[Review]]:
    """``feed["reviews"]``: "all" when every post is a review, "most" to decide that from the headlines."""
    if feed["name"] == PITCHFORK_LIST:
        return [], [], [Review(
            f"feed:{PITCHFORK_LIST}", "Pitchfork", listed["url"], listed["artist"], listed["title"], listed["verdict"],
            listed["image"], _posted({"published": listed["date"]}, today),
        ) for listed in pitchfork_reviews(document) if not is_reissue(listed["title"])]
    entries = feed_entries(document)[1]
    every_post = feed.get("reviews") == "all" or feed["name"] in REVIEW_FEEDS
    if feed.get("reviews") == "most":
        every_post = sum(review_subject(entry.get("title", "")) is not None for entry in entries) * 5 >= len(entries) * 3
    posts, announced, reviews = [], [], []
    for fields in entries:
        posts.append(Post(
            feed["name"], plain_text("\n<br>".join(text for name, text in fields.items() if name in _TEXT_FIELDS)), feed["genre"],
        ))
        body = next((fields[name] for name in ("encoded", "content", "description", "summary") if fields.get(name)), "")
        posted = _posted(fields, today)
        album = announced_album(feed["name"], feed["genre"], fields.get("title", ""), body, posted)
        if album is not None:
            announced.append(album)
        picture = _FIRST_IMAGE.search(body)
        review = post_review(
            feed, {**fields, "image": fields.get("image") or (picture[1] if picture else "")}, body, posted, every_post=every_post,
        )
        if review is not None:
            reviews.append(review)
    return posts, announced, reviews
