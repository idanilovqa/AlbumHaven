"""Every site the New Releases feature knows, and whether it can be read.

A readable site's state comes from the daily refresh. A site that cannot be read is listed with the reason, so a
member sees why nothing comes from it; the refresh never asks it.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from music_app.services.release_feeds import FEEDS
from music_app.services.release_shops import JUST_FOR_KICKS, SHOPIFY_SHOPS, WOOCOMMERCE_SHOPS

BLOCKED = "The site blocks apps."
FORBIDDEN = "The site's rules do not allow apps to read it."
NO_FEED = "The site has no news feed."
# Checked by hand on 2026-12-28.
UNREADABLE = tuple({"name": name, "url": url, "reason": reason} for name, url, reason in (
    ("Album of the Year", "https://www.albumoftheyear.org", BLOCKED),
    ("All About Jazz", "https://www.allaboutjazz.com", NO_FEED),
    ("Ambient Visions", "https://www.ambientvisions.com", NO_FEED),
    ("ARC Music", "https://www.arcmusic.co.uk", NO_FEED),
    ("BraveWords", "https://bravewords.com", BLOCKED),
    ("BrooklynVegan", "https://www.brooklynvegan.com", FORBIDDEN),
    ("Consequence", "https://consequence.net", FORBIDDEN),
    ("Gramophone", "https://www.gramophone.co.uk", BLOCKED),
    ("Holler", "https://holler.country", NO_FEED),
    ("Invisible Oranges", "https://www.invisibleoranges.com", FORBIDDEN),
    ("Jazzwise", "https://www.jazzwise.com", BLOCKED),
    ("Jonas Reingold", "https://www.reingoldmusic.com", NO_FEED),
    ("Loudwire", "https://loudwire.com", FORBIDDEN),
    ("Martin Schnella", "https://www.martinschnella.de", "The site did not answer."),
    ("Metal Storm", "https://www.metalstorm.net", BLOCKED),
    ("Naxos", "https://www.naxos.com", BLOCKED),
    ("Official Charts", "https://www.officialcharts.com", FORBIDDEN),
    ("Prog Archives", "https://www.progarchives.com", BLOCKED),
    ("Resident Advisor", "https://ra.co", BLOCKED),
    ("smalltape", "https://www.smalltape.de", "The site did not answer."),
    ("Songlines", "https://www.songlines.co.uk", BLOCKED),
    ("Sonic Perspectives", "https://www.sonicperspectives.com", BLOCKED),
    ("The Guardian", "https://www.theguardian.com/music", FORBIDDEN),
    ("Ultimate Classic Rock", "https://ultimateclassicrock.com", FORBIDDEN),
    ("World Circuit", "https://www.worldcircuit.co.uk", "The site's news feed is empty."),
))
_SHOPS = (*SHOPIFY_SHOPS, *WOOCOMMERCE_SHOPS, JUST_FOR_KICKS)


def _site_of(url: str) -> str:
    return "/".join(url.split("/")[:3])


BUILT_IN_HOSTS = frozenset(
    host.removeprefix("www.") for host in (
        url.split("/")[2] for url in (
            *(feed["url"] for feed in FEEDS), *(shop["base"] for shop in _SHOPS), *(site["url"] for site in UNREADABLE),
        )
    )
)


def built_in_source_keys() -> frozenset[str]:
    return frozenset([*(f"feed:{feed['name']}" for feed in FEEDS), *(f"shop:{shop['shop']}" for shop in _SHOPS)])


def member_source(site: Mapping[str, object], switched_off: Iterable[str]) -> dict[str, object]:
    """A site the member added, as the list shows it."""
    key = f"site:{int(site['id'])}"
    checked = site.get("checked_at")
    return {
        "key": key, "id": int(site["id"]), "own": True, "enabled": key not in switched_off, "name": site["name"],
        "kind": site["kind"], "url": site["address"], "status": site["status"], "reason": site["reason"],
        "checked_at": checked.isoformat() if checked else "", "count": 0,
    }


def release_sources(
    states: Mapping[str, Mapping[str, object]], *, switched_off: Iterable[str] = (),
    member_sites: Iterable[Mapping[str, object]] = (),
) -> list[dict[str, object]]:
    """All sites by name. ``states`` is what the last refresh recorded for each source; the rest is the member's."""
    switched_off = set(switched_off)
    def readable(kind: str, key: str, name: str, url: str) -> dict[str, object]:
        state = states.get(key) or {}
        status, reason = {
            "ok": ("ok", ""), "refused": ("unreadable", BLOCKED), "failed": ("unreadable", "The site could not be read last time."),
        }.get(str(state.get("last_status") or ""), ("waiting", ""))
        checked = state.get("last_finished_at")
        return {"key": key, "own": False, "enabled": key not in switched_off,
                "name": name, "kind": kind, "url": url, "status": status, "reason": reason,
                "checked_at": checked.isoformat() if checked else "", "count": int(state.get("item_count") or 0)}

    sources = [readable("news", f"feed:{feed['name']}", feed["name"], _site_of(feed["url"])) for feed in FEEDS]
    sources += [readable("shop", f"shop:{shop['shop']}", shop["shop"], shop["base"]) for shop in _SHOPS]
    sources += [{**site, "key": "", "own": False, "enabled": False, "kind": "news", "status": "unreadable",
                 "checked_at": "", "count": 0} for site in UNREADABLE]
    sources += [member_source(site, switched_off) for site in member_sites]
    return sorted(sources, key=lambda source: (source["kind"], str(source["name"]).casefold()))
