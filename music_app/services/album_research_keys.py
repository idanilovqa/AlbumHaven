"""The API keys the app may use, in order, which model a task asks and what each model costs.

Any feature may ask: a task is only a name, and nothing here knows what it asks about. Each key is named by its
provider and slot ("claude:1"). Settings per task, each with its task's name in capitals at the end:
``ALBUM_HAVEN_RESEARCH_KEY_ORDER_<TASK>`` (by default both Claude keys, then the OpenAI key),
``ALBUM_HAVEN_RESEARCH_CLAUDE_MODEL_<TASK>``, ``ALBUM_HAVEN_RESEARCH_OPENAI_MODEL_<TASK>`` and
``ALBUM_HAVEN_RESEARCH_EFFORT_<TASK>``. ``ALBUM_HAVEN_RESEARCH_OVERFLOW`` ("1") lets the next provider's key take over
once every key of the first one rests; without it that work waits. A key's value is read from its own environment variable, handed to its client
and never logged, stored or shown.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

CLAUDE, OPENAI = "claude", "openai"
PROVIDER_LABELS = {CLAUDE: "Claude", OPENAI: "OpenAI"}
MONTHLY_CAP_USD = Decimal(200)

KEY_SETTINGS = {"claude:1": "ALBUM_HAVEN_CLAUDE_API_KEY_1", "claude:2": "ALBUM_HAVEN_CLAUDE_API_KEY_2",
                "openai:1": "ALBUM_HAVEN_OPENAI_API_KEY_1"}
DEFAULT_KEY_ORDER = tuple(KEY_SETTINGS)
KEY_LABELS = {name: "{} key {}".format(PROVIDER_LABELS[name.split(":")[0]], name.split(":")[1]) for name in KEY_SETTINGS}
KEY_ORDER_SETTING = "ALBUM_HAVEN_RESEARCH_KEY_ORDER_"
MODEL_SETTINGS = {CLAUDE: "ALBUM_HAVEN_RESEARCH_CLAUDE_MODEL_", OPENAI: "ALBUM_HAVEN_RESEARCH_OPENAI_MODEL_"}
EFFORT_SETTING = "ALBUM_HAVEN_RESEARCH_EFFORT_"
OVERFLOW_SETTING = "ALBUM_HAVEN_RESEARCH_OVERFLOW"
EFFORTS = ("low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class ResearchKey:
    provider: str
    slot: int
    secret: str = field(repr=False)

    @property
    def name(self) -> str:
        return f"{self.provider}:{self.slot}"


def configured_keys(config: Mapping[str, object]) -> dict[str, ResearchKey]:
    """The keys that have a value, in the default order."""
    keys = {}
    for name, setting in KEY_SETTINGS.items():
        secret = str(config.get(setting) or "").strip()
        if secret:
            provider, slot = name.split(":")
            keys[name] = ResearchKey(provider, int(slot), secret)
    return keys


def has_claude_key(config: Mapping[str, object]) -> bool:
    return any(key.provider == CLAUDE for key in configured_keys(config).values())


def key_order(config: Mapping[str, object], task: str) -> tuple[ResearchKey, ...]:
    """The usable keys for ``task`` in its order. A name the setting gets wrong is an error, never skipped."""
    names = [name.strip() for name in str(config.get(KEY_ORDER_SETTING + task.upper()) or "").split(",") if name.strip()]
    if unknown := [name for name in names if name not in KEY_SETTINGS]:
        raise ValueError(f"{KEY_ORDER_SETTING}{task.upper()} names no key: {', '.join(unknown)}.")
    keys = configured_keys(config)
    return tuple(keys[name] for name in dict.fromkeys(names or DEFAULT_KEY_ORDER) if name in keys)


def overflows(config: Mapping[str, object]) -> bool:
    """Whether another provider's key takes over while every key of the one before it rests."""
    return str(config.get(OVERFLOW_SETTING) or "").strip().casefold() in ("1", "true", "yes")


def task_model(config: Mapping[str, object], task: str, provider: str, default: str) -> str:
    return str(config.get(MODEL_SETTINGS[provider] + task.upper()) or "").strip() or default


def task_effort(config: Mapping[str, object], task: str, default: str) -> str:
    """How hard the model works on ``task``. A level the setting gets wrong is an error, never sent."""
    effort = str(config.get(EFFORT_SETTING + task.upper()) or "").strip().casefold() or default
    if effort not in EFFORTS:
        raise ValueError(f"{EFFORT_SETTING}{task.upper()} must be one of: {', '.join(EFFORTS)}.")
    return effort


@dataclass(frozen=True)
class Price:
    """USD for a million tokens. A prompt of more than ``long_prompt`` tokens costs its whole call ``long_read`` times
    as much to read and ``long_output`` times to write."""

    input: Decimal
    cache_read: Decimal
    cache_write: Decimal
    output: Decimal
    long_prompt: int | None = None
    long_read: Decimal = Decimal(1)
    long_output: Decimal = Decimal(1)


def _price(*values: str, long: tuple[int, str, str] | None = None) -> Price:
    prompt, read, output = long or (None, "1", "1")
    return Price(*(Decimal(value) for value in values), prompt, Decimal(read), Decimal(output))


_OPENAI_LONG = (272_000, "2", "1.5")


# From the providers' price pages on 2026-12-22. A Claude refusal can be answered by an older model of the same line,
# so those are listed.
PRICES = {
    "claude-opus-5-6": _price("4", "0.20", "5", "20"),
    "claude-opus-5-5": _price("4", "0.20", "5", "20"),
    "claude-opus-5": _price("5", "0.50", "6.25", "25"),
    "claude-opus-4-8": _price("5", "0.50", "6.25", "25"),
    "claude-sonnet-5-6": _price("2", "0.10", "2.50", "10"),
    "claude-sonnet-5-5": _price("2", "0.10", "2.50", "10"),
    "claude-sonnet-5": _price("2", "0.20", "2.50", "10"),
    "claude-haiku-5-5": _price("0.10", "0.01", "0.125", "0.50", long=(100_000, "5", "5")),
    "gpt-6.2-sol": _price("2", "0.10", "2.50", "10", long=_OPENAI_LONG),
    "gpt-6.3-astra": _price("8", "0.40", "10", "40", long=_OPENAI_LONG),
}
# A model with no listed price is charged at more than any listed one, so an unknown one never passes a cap unseen.
_UNLISTED = _price("10", "10", "12.50", "50")
SEARCH_USD = Decimal("0.01")
_MILLION = Decimal(1_000_000)


@dataclass(frozen=True)
class TokenUse:
    """One model's tokens in one call; ``input`` counts only those neither read from nor written to the cache."""

    model: str
    input: int = 0
    cache_read: int = 0
    cache_write: int = 0
    output: int = 0


def price_of(model: str) -> Price:
    return PRICES.get(model, _UNLISTED)


def cost_usd(uses: tuple[TokenUse, ...] | list[TokenUse], searches: int) -> Decimal:
    total = SEARCH_USD * searches
    for use in uses:
        price = price_of(use.model)
        long = price.long_prompt is not None and use.input + use.cache_read + use.cache_write > price.long_prompt
        read = use.input * price.input + use.cache_read * price.cache_read + use.cache_write * price.cache_write
        total += (read * (price.long_read if long else 1) + use.output * price.output * (price.long_output if long else 1)) / _MILLION
    return total.quantize(Decimal("0.000001"))
