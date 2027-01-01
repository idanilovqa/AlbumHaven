"""Reads a site's published list of album pages into the database, so that research looks albums up there first.

    python scripts/load_album_page_list.py musify.club [--pause 10] [--every-file]
    python scripts/load_album_page_list.py musify.club --from-folder <folder with the list's files>
    python scripts/load_album_page_list.py musify.club --off

Works on the database of ALBUM_HAVEN_APP_DATABASE_URL. Until it has run once, albums wait and nothing is asked about them;
``--off`` does without the list. It opens the list's files alone, one after another with a pause, and prints where it is.
Only files that changed are read again. When the site turns it away it stops and says so, and research goes on without.
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from music_app.services.album_linked_pages import LinkedPages  # noqa: E402
from music_app.services.album_page_lists import PAGE_LISTS, ListRefused, ListUnavailable, listed_pages, load_list, file_text  # noqa: E402
from music_app.services.album_page_lists_postgres import AlbumPageListStore  # noqa: E402
from music_app.services.album_research_pages import Page  # noqa: E402

_KINDS = ("application/", "text/")
_SHORTEST_PAUSE = 5.0


def load_folder(site: str, store, folder: Path) -> int:
    """The same from files that were saved before."""
    files = sorted(path for path in folder.iterdir() if path.name.endswith((".xml", ".gz")))
    if not files:
        raise ListUnavailable("The folder holds no .xml or .gz file.")
    was_whole = site in store.loaded_lists()
    store.start_list(site)
    read = 0
    for place, path in enumerate(files, 1):
        pages = listed_pages(PAGE_LISTS[site], file_text(path.read_bytes()))
        store.save_list_file(site, f"saved:{path.name}", None, pages)
        store.list_progress(site, total=len(files), read=place)
        read += len(pages)
        print(f"File {place} of {len(files)}: {len(pages)} addresses.", flush=True)
    store.finish_list(site, gained=bool(read) or not was_whole)
    return read


def reader(linked: LinkedPages):
    """One file by the site's own robots.txt; what that forbids counts as a refusal."""
    def read(url: str) -> Page | None:
        page, again = linked.read(url, _KINDS)
        return page if page is not None or again is not None else Page(url, 403)
    return read


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("site", choices=sorted(PAGE_LISTS))
    parser.add_argument("--pause", type=float, default=10.0, help="seconds between two files (at least 5)")
    parser.add_argument("--every-file", action="store_true", help="also read files that did not change")
    parser.add_argument("--from-folder", type=Path)
    parser.add_argument("--off", action="store_true", help="do without this list")
    options = parser.parse_args(arguments)
    database_url = os.environ.get("ALBUM_HAVEN_APP_DATABASE_URL", "").strip()
    if not database_url:
        parser.error("ALBUM_HAVEN_APP_DATABASE_URL is not set.")
    store = AlbumPageListStore(database_url)
    if options.off:
        store.leave_out(options.site, "off")
        print("The list is left out.")
        return 0
    try:
        if options.from_folder:
            read = load_folder(options.site, store, options.from_folder)
        else:
            read = load_list(options.site, store, reader(LinkedPages(take_turn=store.take_turn)), every_file=options.every_file,
                             wait=lambda: time.sleep(max(_SHORTEST_PAUSE, options.pause)), said=lambda text: print(text, flush=True))
    except ListRefused as refusal:
        print(f"Stopped: {refusal} The site turns this program away: a list that was whole before rests, any other is left out.")
        return 1
    except ListUnavailable as failure:
        print(f"Stopped: {failure} Albums wait for the list until it is loaded, or left out with --off.")
        return 1
    print(f"Done: {read} addresses read.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
