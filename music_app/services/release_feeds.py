"""The news feeds the daily refresh reads (owner approved 2026-12-26).

A post confirms albums the databases list, and announces those they do not list yet (`release_announcements.py`)."""
from __future__ import annotations

import email.utils
import xml.etree.ElementTree as ElementTree
from datetime import date

from music_app.services.release_announcements import Announcement, announced_album
from music_app.services.release_mentions import Post, plain_text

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
    ("Sound Voyager", "Prog", "https://soundvoyager.blogspot.com/feeds/posts/default"),
    ("Blabbermouth", "Metal", "https://blabbermouth.net/feed"),
    ("MetalSucks", "Metal", "https://www.metalsucks.net/feed/"),
    ("No Clean Singing", "Metal", "https://www.nocleansinging.com/feed/"),
    ("Echoes and Dust", "", "https://echoesanddust.com/feed/"),
    ("Bandcamp Daily", "", "https://daily.bandcamp.com/feed"),
    ("Billboard", "", "https://www.billboard.com/c/music/music-news/feed/"),
    ("Billboard Pop", "Pop", "https://www.billboard.com/c/music/pop/feed/"),
    ("Rolling Stone", "", "https://www.rollingstone.com/music/feed/"),
    ("Rolling Stone Album Reviews", "", "https://www.rollingstone.com/music/music-album-reviews/feed/"),
    ("NME", "", "https://www.nme.com/news/music/feed"),
    ("NME Album Reviews", "", "https://www.nme.com/reviews/album/feed"),
    ("Variety", "", "https://variety.com/v/music/feed/"),
    ("Stereogum", "", "https://www.stereogum.com/feed/"),
    ("Dork", "", "https://readdork.com/feed/"),
    ("Clash", "", "https://www.clashmusic.com/feed/"),
    ("The Line of Best Fit", "", "https://www.thelineofbestfit.com/feed"),
    ("PopCrush", "Pop", "https://popcrush.com/feed/"),
    ("The FADER", "", "https://www.thefader.com/feed"),
    ("Uproxx", "", "https://uproxx.com/music/feed/"),
))
_TEXT_FIELDS = {"title", "description", "encoded", "summary", "content"}


def _posted(fields: dict[str, str], today: date) -> date:
    stated = fields.get("pubDate") or fields.get("published") or fields.get("updated") or ""
    try:
        return date.fromisoformat(stated[:10]) if stated[:4].isdigit() else email.utils.parsedate_to_datetime(stated).date()
    except (TypeError, ValueError):
        return today


def read_posts(feed: dict[str, str], document: str, today: date) -> tuple[list[Post], list[Announcement]]:
    if "<!DOCTYPE" in document[:2000] or "<!ENTITY" in document:
        raise ValueError("A feed with its own document type is not read.")
    posts, announced = [], []
    for element in ElementTree.fromstring(document.lstrip("\ufeff \r\n\t").encode("utf-8")).iter():
        if element.tag.rsplit("}", 1)[-1] not in {"item", "entry"}:
            continue
        fields = {child.tag.rsplit("}", 1)[-1]: child.text or "" for child in element}
        posts.append(Post(
            feed["name"], plain_text("\n<br>".join(text for name, text in fields.items() if name in _TEXT_FIELDS)), feed["genre"],
        ))
        body = next((fields[name] for name in ("encoded", "content", "description", "summary") if fields.get(name)), "")
        album = announced_album(feed["name"], feed["genre"], fields.get("title", ""), body, _posted(fields, today))
        if album is not None:
            announced.append(album)
    return posts, announced
