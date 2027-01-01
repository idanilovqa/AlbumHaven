"""What is known about covers: taken out of one database of a library, and brought into another.

  export FILE  writes every answer of this library to a new JSON-lines file: what was said about a picture, about two
               pictures of an album (covers of other editions), and what a web search for a missing cover found. With them
               goes what was read free of charge: the archive's fronts, other recordings, and the pictures' signatures.
  import FILE  stores the answers of such a file. Nothing is asked, no cover is changed and no album waits because of it:
               when an album's own look comes, it finds the answers and does not pay again. An answer about an album that
               is not here is left out; one about an album with another cover, name or match here is not used, and the
               question is asked anew when its turn comes. The same file twice changes nothing.
               An answer that was made with a picture from Discogs is left out, and counted: the file's own pictures
               say which these are. Their pictures are kept; the questions are asked anew without them.
  look         lets every cover that came with its album wait for its look, which only tells. After an import that settles
               those with an answer without asking anyone; what is left waits for the approval in Admin > Server.
  doubts       reads the stored doubts about covers again, free of charge, and prints counts only. A doubt about a picture
               that is the front cover of the release its album certainly is cannot stand; with --apply such a row is
               kept as "nothing against it", and an album whose shown state was that doubt is told so at once, so its
               label in Problematic Files goes with it. Without --apply nothing is written. Nothing is asked, no cover
               changes and no album is put in line for a look.

Reads ALBUM_HAVEN_APP_DATABASE_URL. Run it only with the owner's approval for the target database.
"""
from __future__ import annotations

import argparse
import json
import os
from collections.abc import Callable
from itertools import islice
from pathlib import Path

from music_app.services.cover_findings_postgres import FINDINGS, export_cover_findings, import_cover_findings
from music_app.services.cover_judgment_postgres import export_cover_answers, import_cover_answers, queue_existing_cover_checks
from music_app.services.cover_stored_doubts import reread_stored_doubts
from music_app.services.picture_signature import same_picture
from music_app.services.pictures_kept_from_ai import kept_from_ai

_KINDS, _PAGE = ("picture", "pair", "web_search"), 500


def main(arguments: list[str] | None = None, *, say: Callable[[str], None] = print) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("export", "import", "look", "doubts"))
    parser.add_argument("file", type=Path, nargs="?")
    parser.add_argument("--library", type=int, help="the library's id, for export and import")
    parser.add_argument("--apply", action="store_true", help="for doubts: write what was found; without it nothing is written")
    args = parser.parse_args(arguments)
    if args.action in ("export", "import") and (args.file is None or args.library is None):
        parser.error("export and import need a file and --library")
    config = {"ALBUM_HAVEN_APP_DATABASE_URL": str(os.environ.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()}
    if not config["ALBUM_HAVEN_APP_DATABASE_URL"]:
        raise SystemExit("ALBUM_HAVEN_APP_DATABASE_URL is required")
    if args.action == "look":
        say(f"{queue_existing_cover_checks(config)} existing covers now wait for their look.")
    elif args.action == "doubts":
        counts = reread_stored_doubts(config, apply=args.apply)
        say(f"Stored doubts looked at: {counts['looked_at']}.")
        say(f"About the certain release's own front cover, {'dropped' if args.apply else 'to drop with --apply'}: {counts['dropped']}.")
        say(f"Albums whose shown state changed with it: {counts['albums_changed']}.")
        say(f"Left: {counts['left']}.")
        say(f"Of those left, resting on words with no front stored for the album's certain release: {counts['words_without_reference']}"
            f" in {counts['albums_with_words_without_reference']} albums.")
    elif args.action == "export":
        with args.file.open("x", encoding="utf-8") as target:
            count = 0
            for kind in (*FINDINGS, *_KINDS):
                read, after = (export_cover_findings, None) if kind in FINDINGS else (export_cover_answers, 0)
                while True:
                    rows, after = read(config, args.library, kind, after=after, limit=_PAGE)
                    if not rows:
                        break
                    target.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
                    count += len(rows)
                    say(f"Wrote {count} answers and findings.")
    else:
        with args.file.open(encoding="utf-8") as source:
            total = sum(1 for line in source if line.strip())
        read = stored = 0
        made_with_discogs = _MadeWithDiscogs(args.file)
        with args.file.open(encoding="utf-8") as source:
            every = (json.loads(line) for line in source if line.strip())
            answers = (row for row in every if not made_with_discogs(row))
            while page := list(islice(answers, _PAGE)):
                read += len(page)
                stored += import_cover_findings(config, args.library, [row for row in page if row["kind"] in FINDINGS])
                stored += import_cover_answers(config, args.library, [row for row in page if row["kind"] not in FINDINGS])
                say(f"Read {read} of {total} answers and findings: {stored} taken over, {read - stored} known here already or about albums that are not here.")
        if left_out := made_with_discogs.count:
            say(f"{left_out} answers made with a picture from Discogs were left out.")
    return 0


class _MadeWithDiscogs:
    """Whether an answer of the file was made with a picture Discogs has: about that picture, about a pair with it, or
    about another picture of an album whose release on Discogs gave a reference. Only those pictures are held."""

    def __init__(self, file: Path) -> None:
        self.count, self._pictures = 0, {}
        with file.open(encoding="utf-8") as source:
            for row in (json.loads(line) for line in source if line.strip()):
                if row["kind"] == "release_picture" and row.get("signature") and kept_from_ai(
                        row.get("source"), row.get("url"), row.get("album_url")):
                    self._pictures.setdefault(row["album_key"], []).append((row["signature"], row.get("by_id") == "discogs_release"))

    def __call__(self, row: dict) -> bool:
        pictures = self._pictures.get(row.get("album_key"), ())
        if row["kind"] == "picture":
            made = any(reference or same_picture(signature, row["signature"]) for signature, reference in pictures)
        elif row["kind"] == "pair":
            made = any(same_picture(signature, row[side]) for signature, _ in pictures for side in ("first_signature", "second_signature"))
        else:
            made = False
        self.count += made
        return made


if __name__ == "__main__":
    raise SystemExit(main())
