"""What cover checks are expected to cost, for Admin > Server and the comparison script. Assumptions, except
for the pictures of editions, which are measured: a run of ``scripts/compare-cover-judges.py`` shows the real share of pictures left open."""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from music_app.services.album_research_keys import CLAUDE, TokenUse, cost_usd, task_model
from music_app.services.album_research_providers import ResearchRequest
from music_app.services.cover_judgment import (
    ASK_TIMES, FIRST_MODEL, QUESTIONS, SECOND_MODEL, AlbumNames, check_request, longest_names, pair_request)
from music_app.services.cover_other_recordings import MOST_KEPT

_ANSWER_TOKENS = 700  # With its thinking.
# The share of pictures the first model leaves open, and of albums with two right covers.
LEFT_OPEN, TWO_COVERS = Decimal("0.2"), Decimal("0.05")
# Of the questions about existing covers, those whose answer "wrong" is not clear and is asked for once more: 230 of 10,308.
_LOOKED_AT_TWICE = Decimal("0.022")
_SHOWN_TOKENS = 1296  # One 1000 x 1000 picture.
# Different pictures asked about per album: the cover the app took and a few others found.
_PICTURES = 3
# One question about an edition's picture, one to the second model, and the share that needs it, as 498 real ones cost.
_EDITION_FIRST, _EDITION_SECOND, _EDITION_LEFT_OPEN = Decimal("0.00031"), Decimal("0.0069"), Decimal("0.06")
# Fewer answers than this say nothing of how many existing covers are wrong.
_ENOUGH_ANSWERS = 50
# In place of a wrong cover: as many saved covers and as many newly found ones as an album may be asked about beside the
# shown one, and a third picture inside the music files.
_REPLACING = 2 * (QUESTIONS - 1) + 1


@dataclass(frozen=True)
class ExistingCovers:
    """The albums that wait for the check of their existing cover, and what the answers so far say."""

    albums: int = 0
    unread: int = 0  # Still to be compared with its release's own cover, which is free and may settle it.
    unjudged: int = 0  # Without a kept answer about the shown cover.
    unjudged_unproven: int = 0  # Of these, without a certain release's own cover: only questions can prove another.
    wrong: int = 0  # Known to be wrong: only what its replacement needs is still asked.
    wrong_unproven: int = 0
    answered: int = 0  # Of all albums, those with an answer about the cover they came with.
    answered_wrong: int = 0

    @property
    def wrong_share(self) -> Decimal | None:
        """The measured share of wrong covers; None while there are too few answers."""
        return Decimal(self.answered_wrong) / self.answered if self.answered >= _ENOUGH_ANSWERS else None


def text_tokens(request: ResearchRequest) -> int:
    return (len(request.instructions) + len(request.question) + len(json.dumps(request.schema))) // 3


def expected_cost(model: str, text: int, images: int) -> Decimal:
    return cost_usd([TokenUse(model, input=text + images, output=_ANSWER_TOKENS)], 0)


def judging_cost(albums: int | Decimal, pictures: int = _PICTURES) -> tuple[Decimal, Decimal]:
    """Every picture once with one reference by the first model; what is left open, and two covers, by the second."""
    text = text_tokens(check_request(AlbumNames("A" * 20, "B" * 20, 2000), b"", []))
    asked = albums * pictures
    second = asked * LEFT_OPEN + albums * TWO_COVERS
    return (asked * expected_cost(FIRST_MODEL, text, 2 * _SHOWN_TOKENS), second * expected_cost(SECOND_MODEL, text, 2 * _SHOWN_TOKENS))


def existing_cost(covers: int) -> Decimal:
    """Each cover once by the first model, and those it calls wrong, but not clearly, by the second."""
    text = text_tokens(check_request(AlbumNames("A" * 20, "B" * 20, 2000), b"", []))
    return covers * (expected_cost(FIRST_MODEL, text, 2 * _SHOWN_TOKENS) + _LOOKED_AT_TWICE * expected_cost(SECOND_MODEL, text, 2 * _SHOWN_TOKENS))


def edition_cost(pictures: int) -> Decimal:
    """Each different picture of an edition once beside the shown cover; the first model's doubts by the second."""
    return pictures * (_EDITION_FIRST + _EDITION_LEFT_OPEN * _EDITION_SECOND)


def waiting_cost(missing: int, unsettled: int, existing: ExistingCovers = ExistingCovers()) -> Decimal:
    """An existing cover without an answer is one question, or two (``existing_cost``). A wrong one is then judged like an album
    without a cover, unless its certain release has one. Every cover counts as wrong while the share is not measured."""
    share = Decimal(1) if existing.wrong_share is None else existing.wrong_share
    replaced = existing.wrong_unproven + share * existing.unjudged_unproven
    return existing_cost(existing.unjudged) + sum(judging_cost(missing + unsettled + replaced), Decimal(0))


def highest_waiting_cost(config: Mapping[str, object], missing: int, unsettled: int, existing: ExistingCovers = ExistingCovers()) -> Decimal:
    """The most one look at each album can cost: every picture is another one and needs both models, every answer is as
    long as it may be, and the dearest question is repeated until its last try."""
    names = longest_names(MOST_KEPT)
    text, picture = names.title, b""

    def most(request: ResearchRequest, model: str) -> Decimal:
        return request.highest_cost(task_model(config, request.task, CLAUDE, model))

    first = most(check_request(names, picture, (picture, picture), found_on=text, cover_of={"title": text, "year": 2000}), FIRST_MODEL)
    hinted = {"found_on": text, "hint": {"belongs_to": text}}
    first = max(first, most(check_request(names, picture, (picture, picture), **hinted), FIRST_MODEL))
    second = most(check_request(names, picture, (picture, picture), again=True, **hinted), SECOND_MODEL)
    pair = most(pair_request(names, picture, picture, years=(2000, 2001)), SECOND_MODEL)
    repeats, both = (ASK_TIMES - 1) * max(first, second, pair), first + second
    return (missing * (QUESTIONS * both + pair + repeats)
            # The saved covers were among the first pictures; a wrong cover of the app's is then searched for anew.
            + unsettled * ((QUESTIONS + _REPLACING - (QUESTIONS - 1)) * both + pair + repeats)
            + existing.unjudged * ((1 + _REPLACING) * both + repeats) + existing.wrong * (_REPLACING * both + repeats))
