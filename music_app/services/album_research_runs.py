"""The research runs the server's owner can approve: what each would ask about, about what it costs, and the least its
limit must be. ``ai_runs`` keeps the approval itself."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from decimal import ROUND_CEILING, Decimal

from music_app.services.ai_first_runs import FIRST_KINDS
from music_app.services.album_page_match import TRACK_LIMIT
from music_app.services.album_research_keys import key_order, task_model
from music_app.services.album_research_ledger_postgres import ResearchLedger
from music_app.services.album_research_postgres import AGAIN_RUNS, AlbumResearchPostgresRepository
from music_app.services.album_research_questions import EVIDENCE_DECISION, GENRE_FILL, OWN_COVER, ROUND_TASKS, TAG_BATCH, TAG_CLASS, album_request, further_look, genre_request, tag_request

ALBUMS, NEW_ALBUMS, DEEP_SEARCH, INDEPENDENT_LOOK, TAGS, GENRES = "albums", "new_albums", "deep_search", "independent_look", "tags", "genres"
# The owner has a group searched again: its albums that were asked about and changed since, or that nothing proves.
GENRES_AGAIN = "again_genres"
_AGAIN = {kind: kind.removeprefix("again_") for kind in (*AGAIN_RUNS, GENRES_AGAIN)}
# The rounds each may ask, and what one round costs in USD until it was asked at least once: a guess.
_ROUNDS = {ALBUMS: (1, 2), NEW_ALBUMS: (1, 2), DEEP_SEARCH: (3,), INDEPENDENT_LOOK: (4,), **dict.fromkeys(AGAIN_RUNS, (1, 2))}
_GUESS = {1: Decimal("0.15"), 2: Decimal("0.35"), 3: Decimal("0.90"), 4: Decimal("0.90")}
_DECISION_GUESS = Decimal("0.05")
_TAG_GUESS = Decimal("0.02")
_GENRE_GUESS = Decimal("0.06")
# One question each, of one task.
_SINGLE = {TAGS: (TAG_CLASS, TAG_BATCH, _TAG_GUESS), GENRES: (GENRE_FILL, 1, _GENRE_GUESS), GENRES_AGAIN: (GENRE_FILL, 1, _GENRE_GUESS)}
KINDS = (*_ROUNDS, *_SINGLE)
# As much as a question about genres holds.
_LONGEST_NAMES = {"artist": "x" * 500, "title": "x" * 500, "genres": ["x" * 100] * 3, "countries": ["XX"] * 3, "lacks_genre": ["album", "artist"]}
# As much as one album's question holds, and more text than its links and names and a matched release's tracks take.
_LARGEST_ALBUM = {"title": "", "tracks": [{"title": "x" * 100, "duration_seconds": 200, "disc_number": 1, "track_number": number}
                                          for number in range(1, TRACK_LIMIT + 1)]}
_LONG_LINKS = ("https://example.org/" + "x" * 60_000,)
_COVERS = ((OWN_COVER, b""), ("", b""))
_NOTHING_TRIED: Mapping[str, object] = {"round": 1, "rounds": [], "tried": [], "searched": []}


def least_limit_usd(kind: str, config: Mapping[str, object]) -> int | None:
    """What the first question of this run can cost at most, in whole USD: with a lower limit it could ask nothing. None:
    no key of a provider that is asked. Only the provider whose key comes first counts: one that takes over ends no run."""
    if kind == TAGS:
        request = tag_request(["x" * 100] * TAG_BATCH)
    elif kind in (GENRES, GENRES_AGAIN):
        request = genre_request(_LONGEST_NAMES)
    else:
        request = replace(album_request(_LARGEST_ALBUM, links=_LONG_LINKS, sites=()), images=_COVERS)
        if (number := _ROUNDS[kind][0]) > 1:
            request = further_look(request, number, _NOTHING_TRIED)
    first = next((key.provider for key in key_order(config, request.task) if key.provider in request.models), None)
    if first is None:
        return None
    return int(request.highest_cost(task_model(config, request.task, first, request.models[first])).to_integral_value(ROUND_CEILING))


def run_plans(settings: Mapping[str, object], ledger: ResearchLedger, config: Mapping[str, object]) -> list[dict[str, object]]:
    """Each kind of run: ``{kind, waiting, low_usd, high_usd, measured, least_limit_usd}``. ``waiting``: what it would
    ask about now; the two costs are for one of them; ``measured``: from what the last questions cost, not guessed;
    ``least_limit_usd`` is None without a key."""
    after = {int(name): int(count) for name, count in settings["open_after"].items()}
    waiting = {ALBUMS: int(settings["albums_waiting"]), NEW_ALBUMS: 0, DEEP_SEARCH: after.get(2, 0),
               INDEPENDENT_LOOK: after.get(3, 0), TAGS: int(settings["tags_waiting"]),
               # Nothing to approve while the switch is off, whatever an earlier look found.
               GENRES: int(settings["genres_waiting"]) if settings["genres"] else 0,
               **{kind: int(settings["groups"][group]["again"]) if settings[group] else 0 for kind, group in _AGAIN.items()}}
    tasks, guesses = (ROUND_TASKS, _GUESS) if settings["second_search"] else ({**ROUND_TASKS, 2: EVIDENCE_DECISION}, {**_GUESS, 2: _DECISION_GUESS})
    costs = ledger.average_costs([*tasks.values(), *(task for task, _batch, _guess in _SINGLE.values())])
    plans = []
    for kind in KINDS:
        if kind in _SINGLE:
            task, batch, guess = _SINGLE[kind]
            low = high = costs[task] / batch if task in costs else guess
            measured = task in costs
        else:
            rounds = [costs.get(tasks[number]) or guesses[number] for number in _ROUNDS[kind]]
            low, high = rounds[0], sum(rounds)
            measured = all(tasks[number] in costs for number in _ROUNDS[kind])
        plans.append({"kind": kind, "waiting": waiting[kind], "low_usd": round(float(low), 3), "high_usd": round(float(high), 3),
                      "measured": measured, "least_limit_usd": least_limit_usd(kind, config)})
    return plans


def payable_groups(config: Mapping[str, object]) -> list[str]:
    """The switches whose first run a key can pay for: it asks what the run for albums, or for genres, asks."""
    return [name for name in FIRST_KINDS if least_limit_usd(GENRES if name == GENRES else ALBUMS, config) is not None]


def run_items(kind: str, repository: AlbumResearchPostgresRepository, group: str | None = None) -> Sequence[tuple[str, Mapping[str, object]]]:
    """What puts the run's items in place when it is approved; nothing for one that takes in albums added later. ``group``:
    the only one a run for albums is about."""
    if kind == NEW_ALBUMS:
        return ()
    if kind == ALBUMS:
        return (repository.add_waiting(group),)
    if kind in AGAIN_RUNS:
        return (repository.add_again(_AGAIN[kind]),)
    if kind == GENRES_AGAIN:
        return (repository.add_genres_again(),)
    if kind in _SINGLE:
        return (repository.add_tags() if kind == TAGS else repository.add_genres(),)
    return (repository.add_open(_ROUNDS[kind][0] - 1),)
