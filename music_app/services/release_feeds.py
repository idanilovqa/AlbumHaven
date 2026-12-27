"""The news feeds the daily refresh reads (owner approved 2026-12-26). A post confirms albums; it never adds one."""
from __future__ import annotations

import xml.etree.ElementTree as ElementTree

from music_app.services.release_mentions import Post, plain_text

# genre: used for an album whose artist has no tags; '' for a feed that covers several genres.
FEEDS = tuple({"name": name, "genre": genre, "url": url} for name, genre, url in (
    ("The Prog Report", "Prog", "https://progreport.com/feed/"),
    ("Kscope", "Prog", "https://kscopemusic.com/feed/"),
    ("The Prog Mind", "Prog", "https://theprogmind.com/category/album-reviews/feed/"),
    ("The Progressive Aspect", "Prog", "https://theprogressiveaspect.net/feed/"),
    ("DPRP", "Prog", "https://www.dprp.net/rss"),
    ("Louder", "", "https://www.loudersound.com/feeds.xml"),
    ("Angry Metal Guy", "Metal", "https://www.angrymetalguy.com/feed/"),
    ("Nuclear Blast", "Metal", "https://www.nuclearblast.com/blogs/news.atom"),
    ("The Metalverse", "Metal", "https://www.themetalverse.net/rss/"),
    ("Transglobal World Music Chart", "World", "https://www.transglobalwmc.com/feed/"),
    ("Real World Records", "World", "https://realworldrecords.com/feed/"),
    ("Glitterbeat", "World", "https://glitterbeat.com/feed/"),
    ("Rhythm Passport", "World", "https://www.rhythmpassport.com/feed/"),
    ("Sounds and Colours", "World", "https://soundsandcolours.com/feed/"),
    ("Six Degrees", "World", "https://www.sixdegreesrecords.com/feed/"),
    ("Putumayo", "World", "https://www.putumayo.com/blog-feed.xml"),
    ("Mr Bongo", "World", "https://mrbongo.com/blogs/news.atom"),
    ("Now-Again", "World", "https://nowagainrecords.com/feed/"),
    ("KLOF", "Folk", "https://klofmag.com/feed/"),
    ("Jazz Journal", "Jazz", "https://jazzjournal.co.uk/feed/"),
    ("Stereofox", "", "https://api.stereofox.com/feed/"),
    ("A Closer Listen", "Electronic", "https://acloserlisten.com/feed/"),
    ("Pitchfork", "", "https://pitchfork.com/feed/rss"),
    ("Drowned in Sound", "", "https://www.drownedinsound.org/rss/"),
))
_TEXT_FIELDS = {"title", "description", "encoded", "summary", "content"}


def feed_posts(feed: dict[str, str], document: str) -> list[Post]:
    if "<!DOCTYPE" in document[:2000] or "<!ENTITY" in document:
        raise ValueError("A feed with its own document type is not read.")
    posts = []
    for element in ElementTree.fromstring(document.lstrip("\ufeff \r\n\t").encode("utf-8")).iter():
        if element.tag.rsplit("}", 1)[-1] not in {"item", "entry"}:
            continue
        fields = [child.text or "" for child in element if child.tag.rsplit("}", 1)[-1] in _TEXT_FIELDS]
        posts.append(Post(feed["name"], plain_text("\n<br>".join(fields)), feed["genre"]))
    return posts
