"""Compares the two models that judge covers on a labelled set, and estimates what a whole library costs.

    python scripts/compare-cover-judges.py covers.json              the estimate only; nothing is sent
    python scripts/compare-cover-judges.py covers.json --approve 40 2    asks both models about its 40
                                                                    pictures, at most $2 (costs money)
    python scripts/compare-cover-judges.py --library 5000 --pictures 3    the estimate for a library

``covers.json`` is a list; paths are relative to it, and every kind of cover should have several entries, among them
covers without text and with lettering that is not Latin:

    [{"artist": "...", "title": "...", "year": 1993, "picture": "a.jpg", "references": ["b.jpg"],
      "label": "right", "group": "no text"}]

``label`` is "right" or "wrong". The wrong-accept rate is the share of wrong covers judged right: the number to decide
by, because a wrong cover does more harm than one left "not sure". Keys and the monthly limit are the application's own.

The set must hold no picture taken from Discogs: its pictures are not given to a model, and a file does not say
where it came from.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from decimal import Decimal
from io import BytesIO
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from music_app.services.album_research_keys import TokenUse, cost_usd  # noqa: E402
from music_app.services.cover_judgment import (  # noqa: E402
    FIRST_MODEL, NOT_SURE, RIGHT, SECOND_MODEL, WRONG, AlbumNames, check_request, check_verdict, sent_picture)
from music_app.services.cover_judgment_cost import LEFT_OPEN, expected_cost, judging_cost, text_tokens  # noqa: E402


class Paused(Exception):
    """The keys rest or the monthly limit is reached: the answers so far are paid for, and reported."""


def picture_tokens(picture: bytes) -> int:
    from PIL import Image

    with Image.open(BytesIO(picture)) as image:
        width, height = image.size
    return -(-width // 28) * -(-height // 28)


def load(path: Path) -> list[dict[str, object]]:
    entries = json.loads(path.read_text(encoding="utf-8"))
    loaded = []
    for number, entry in enumerate(entries, 1):
        if entry.get("label") not in (RIGHT, WRONG):
            raise SystemExit(f"Entry {number}: the label must be right or wrong.")
        pictures = [sent_picture((path.parent / name).read_bytes()) for name in (entry["picture"], *entry.get("references", [])[:2])]
        if None in pictures:
            raise SystemExit(f"Entry {number}: a picture cannot be read.")
        loaded.append({"label": entry["label"], "group": str(entry.get("group") or "all"), "picture": pictures[0],
                       "references": pictures[1:], "names": AlbumNames(entry["artist"], entry["title"], entry.get("year"))})
    return loaded


def requests_of(entry: Mapping[str, object]):
    return {FIRST_MODEL: check_request(entry["names"], entry["picture"], entry["references"]),
            SECOND_MODEL: check_request(entry["names"], entry["picture"], entry["references"], again=True)}


def estimate(entries: Sequence[Mapping[str, object]]) -> dict[str, Decimal]:
    costs: dict[str, Decimal] = defaultdict(Decimal)
    for entry in entries:
        for model, request in requests_of(entry).items():
            costs[model] += expected_cost(model, text_tokens(request), sum(picture_tokens(image) for _label, image in request.images))
    return dict(costs)


def compare(entries: Sequence[Mapping[str, object]], ask: Callable) -> dict[str, dict[str, object]]:
    """Each model's verdicts by label and group, up to a ``Paused``. ``ask``: a request's answer, or None for a refused or unusable one."""
    counted: dict[str, dict[str, Counter]] = {}
    for model in (FIRST_MODEL, SECOND_MODEL):
        counts = counted[model] = defaultdict(Counter)
        for entry in entries:
            try:
                answer = ask(requests_of(entry)[model])
            except Paused:
                return _all_rates(counted)
            verdict = check_verdict(answer, references=len(entry["references"])) if answer else None
            said = verdict.verdict if verdict else NOT_SURE
            for group in {"all", entry["group"]}:
                counts[group][entry["label"], said] += 1
    return _all_rates(counted)


def _all_rates(counted: Mapping[str, Mapping[str, Counter]]) -> dict[str, dict[str, object]]:
    return {model: {group: rates(count) for group, count in counts.items()} for model, counts in counted.items()}


def rates(count: Counter) -> dict[str, object]:
    def share(label, said):
        total = sum(number for (labelled, _said), number in count.items() if labelled == label)
        return f"{count[label, said]} of {total}" + (f" ({100 * count[label, said] / total:.1f}%)" if total else "")
    return {"wrong covers accepted": share(WRONG, RIGHT), "right covers rejected": share(RIGHT, WRONG),
            "wrong covers not sure": share(WRONG, NOT_SURE), "right covers not sure": share(RIGHT, NOT_SURE)}


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("covers", nargs="?", type=Path)
    parser.add_argument("--approve", nargs=2, type=Decimal, metavar=("PICTURES", "USD"),
                        help="ask both models about this many pictures, up to this cost; this costs money")
    parser.add_argument("--library", type=int, default=5000, help="albums, for the library estimate")
    parser.add_argument("--pictures", type=int, default=3, help="different pictures asked about per album")
    options = parser.parse_args(arguments)
    first, second = judging_cost(options.library, options.pictures)
    print(f"Whole library, {options.library} albums with {options.pictures} pictures each: about ${first + second:.2f}"
          f" ({FIRST_MODEL} ${first:.2f}, {SECOND_MODEL} ${second:.2f}, assuming {LEFT_OPEN:.0%} of pictures stay open).")
    if options.covers is None:
        return 0
    entries = load(options.covers)
    for model, cost in estimate(entries).items():
        print(f"{model}: {len(entries)} pictures, about ${cost:.4f}.")
    if options.approve is None:
        print(f"Nothing was sent. To ask both models: --approve {len(entries)} and the most it may cost in dollars.")
        return 0
    pictures, limit = options.approve
    if pictures != len(entries):
        raise SystemExit(f"Nothing was sent: {pictures} pictures were approved, and the list has {len(entries)}.")
    from config import Config
    from music_app.services.ai_runs import ENABLED_SQL, NotApproved
    from music_app.services.album_research_calls import KeysPaused, NoAnswer, ResearchCalls, TryLater
    from music_app.services.album_research_ledger_postgres import ResearchLedger

    class Ledger(ResearchLedger):
        """``--approve`` stands in place of an AI run's approval; AI must be on all the same."""

        def _approve(self, connection, _scope, _amount) -> None:
            if not connection.execute(f"select {ENABLED_SQL} as enabled").fetchone()["enabled"]:
                raise NotApproved("AI is switched off.")

    config = {name: getattr(Config, name) for name in dir(Config) if name.isupper()}
    calls = ResearchCalls(config, ledger=Ledger(config))
    uses: list[TokenUse] = []
    spent = Decimal(0)

    def ask(request):
        nonlocal spent
        # A task of its own: the application's approval of cover checks does not pay for it.
        request = replace(request, task="cover_compare")
        # What it holds counts even when no answer comes back.
        spent += (most := max(request.highest_cost(model) for model in request.models.values()))
        if spent > limit:
            print("Stopped at the approved cost; the figures cover the answers so far.")
            raise Paused
        try:
            _key, answered = calls.ask_providers(request)
        except NoAnswer:
            return None
        except (KeysPaused, NotApproved, TryLater) as pause:
            print(f"Stopped early ({type(pause).__name__}); the figures cover the answers so far.")
            raise Paused from None
        uses.extend(answered.uses)
        spent += cost_usd(answered.uses, 0) - most
        return answered.answer
    results = compare(entries, ask)
    for model, groups in results.items():
        for group, figures in sorted(groups.items(), key=lambda item: item[0] != "all"):
            print(f"{model}, {group}: " + "; ".join(f"{name} {figure}" for name, figure in figures.items()))
    print(f"Spent: ${cost_usd(uses, 0)}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
