"""An article about several albums becomes one review per album, and a rating printed in a picture is read."""
import logging
from datetime import date
from io import BytesIO
from types import SimpleNamespace

import pytest
from PIL import Image

from music_app.services import release_refresh
from music_app.services.release_feeds import read_posts
from music_app.services.release_review_banners import _SIGNS, banner_rating, page_banner_rating
from music_app.services.release_review_features import featured_albums

FILLER = "The record moves slowly from one idea to the next and never loses its thread along the way. " * 4


def _banner(rating: str, *, size=(760, 100)) -> bytes:
    """A banner with each sign drawn at its known size and amount of white."""
    image, left = Image.new("RGB", size, (20, 30, 60)), size[0] - 20
    for sign in reversed(rating):
        top, height, width, amount = _SIGNS[sign]
        left -= width + 8
        outline = [(x, 0) for x in range(width + 1)] + [(0, y) for y in range(1, height + 1)]
        inside = [(x, y) for y in range(1, height + 1) for x in range(1, width + 1)]
        for x, y in (outline + inside)[:amount]:
            image.putpixel((left + x, 35 + top + y), (255, 255, 255))
    out = BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def _picture(name: str, size: str) -> str:
    return f'<img data-orig-file="https://site.example/{name}" data-orig-size="{size}" src="https://site.example/{name}?w=700">'


def _part(number: int, text: str) -> str:
    return f'<p>{_picture(f"banner{number}.png", "760,100")}</p><p>{_picture(f"cover{number}.jpg", "1200,1200")}</p><p>{text} {FILLER}</p>'


TRIPLE = '<nav>Lantern Gate</nav><div class="entry-content"><p>Three short ones today.</p>' + "<p>____________</p>".join((
    _part(1, "Lantern Gate are back with a second record called <em>Paper Harbour</em>."),
    # The first title set apart is an earlier album.
    _part(2, "After her 2024 album <em>Old Weather</em>, Ada Quill made an EP called tidewords, and I like it."),
    # The artist is named by the first name only.
    _part(3, "Oskar plays guitar, and I believe <em>Far Shore</em> is his first EP."),
)) + "<p>____________</p><p>Find them online</p></div>"


@pytest.mark.parametrize("rating", ["9.25/10", "8.75/10", "10/10", "6/10", "9.5/10"])
def test_the_rating_in_a_banner_is_read_as_printed(rating):
    assert banner_rating(_banner(rating)) == rating.replace("/", " / ")


def test_a_picture_that_is_no_such_banner_gives_no_rating():
    assert banner_rating(_banner("9/10", size=(760, 140))) == "" and banner_rating(b"no picture") == ""
    assert banner_rating(_banner("9")) == ""
    # A page with several banners has no rating of its own.
    assert page_banner_rating(TRIPLE, lambda _url: _banner("9/10")) == ""


def test_a_triple_feature_is_told_apart_with_its_titles_and_covers():
    albums = featured_albums("Triple Feature – Lantern Gate, Ada Quill, Oskar Venn", TRIPLE)
    assert [(album.artist, album.title, album.image_url[-10:]) for album in albums] == [
        ("Lantern Gate", "Paper Harbour", "cover1.jpg"), ("Ada Quill", "tidewords", "cover2.jpg"),
        ("Oskar Venn", "Far Shore", "cover3.jpg")]
    assert len({album.anchor for album in albums}) == 3


def test_the_site_s_own_footer_and_older_albums_named_first_are_no_review():
    """The Prog Mind: the footer's "Related" was taken for an album, "self-titled 2018 album" and a side remark too."""
    page = '<div class="entry-content">' + "<p>____________</p>".join((
        _part(1, "Oskar is back with <em>Far Shore</em>."),
        _part(2, "Lantern Gate made <em>Paper Harbour</em>, better than their self-titled 2018 album."),
        _part(3, "Ada Quill (hear the recent <em>Old Weather</em>) is here. Her new album <em>Tidewords</em> is out."),
    )) + f'<p>____________</p><div id="jp-post-flair" class="sharedaddy"><em>Related</em> Tags: Oskar Venn {FILLER}</div></div>'
    albums = featured_albums("Triple Feature – Oskar Venn, Lantern Gate, Ada Quill", page)
    assert [(album.artist, album.title) for album in albums] == [
        ("Oskar Venn", "Far Shore"), ("Lantern Gate", "Paper Harbour"), ("Ada Quill", "Tidewords")]


def test_an_article_with_a_heading_for_each_album_is_told_apart_on_any_site():
    page = "<article>" + "".join(
        f"<h3>{name}</h3><p>{FILLER} Rating: {score}/10</p>" for name, score in (("Lantern Gate – Paper Harbour", 8), ("Ada Quill – Tidewords", 7))) + "</article>"
    albums = featured_albums("Album round-up: two for the weekend", page)
    assert [(album.artist, album.title, album.verdict) for album in albums] == [
        ("Lantern Gate", "Paper Harbour", "8 / 10"), ("Ada Quill", "Tidewords", "7 / 10")]
    assert featured_albums("Double Feature – A, B", "<article><p>Nothing to tell apart.</p></article>") == []


def test_the_daily_read_puts_one_review_per_album_in_place_of_the_article(monkeypatch):
    feed = {"name": "A Blog", "url": "https://site.example/feed", "genre": "", "kind": "reviews"}
    rss = ("<rss><channel><item><title>Triple Feature – Lantern Gate, Ada Quill, Oskar Venn</title><link>https://site.example/three</link>"
           "<pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate><description>Three short ones.</description></item></channel></rss>")
    stored = read_posts(feed, rss, date(2026, 12, 30))[2][0]
    assert (stored.artist, stored.title) == ("Several albums", "Lantern Gate, Ada Quill, Oskar Venn")
    split = {}

    class Catalog:
        def reviews_to_check(self, _sources, _limit):
            return [{"id": 5, "url": stored.url, "site_id": None, "artist": stored.artist, "title": stored.title}]

        def split_review(self, review_id, parts): split[review_id] = list(parts)
        near_artists = SimpleNamespace(near=lambda _names: set(), mark_listed=lambda: 0)
        def __getattr__(self, _name): return lambda *_args, **_kwargs: []

    ratings = {"https://site.example/banner1.png": "8.5/10", "https://site.example/banner2.png": "9/10", "https://site.example/banner3.png": "10/10"}
    monkeypatch.setattr(release_refresh, "fetch_remote_cover_bytes", lambda url, **_kwargs: (_banner(ratings[url]), "image/png"))
    release_refresh.refresh_releases(
        {}, logger=logging.getLogger("test"), catalog=Catalog(), fetch=lambda *_args, **_kwargs: {},
        fetch_text=lambda url: TRIPLE if url == stored.url else "<rss/>", today=date(2026, 12, 30), pause=lambda _seconds: None)
    assert [(part["artist"], part["verdict"], part["score"]) for part in split[5]] == [
        ("Lantern Gate", "8.5 / 10", 85), ("Ada Quill", "9 / 10", 90), ("Oskar Venn", "10 / 10", 100)]
    assert split[5][1]["url"] == "https://site.example/three#ada-quill-tidewords"
