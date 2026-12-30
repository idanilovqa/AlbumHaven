import os
import json
import logging
import sys
from enum import Enum
from pathlib import Path

from music_app.services.musicbrainz_http import default_user_agent
from music_app.services.cover_provider_groups import (
    normalize_cover_provider_groups,
    normalize_enabled_music_services,
)
from music_app.services.cover_provider_deadline import (
    DEFAULT_COVER_LOOKUP_PROVIDER_DEADLINE_SECONDS,
)
from music_app.services.library_audio_formats import LIBRARY_AUDIO_EXTENSIONS
from version import RELEASE_VERSION


def build_auth_config(environ: dict[str, str] | None = None):
    """Lazily build auth policy without requiring auth env at module import."""

    from music_app.services.auth_config import build_auth_config as _build

    return _build(os.environ if environ is None else environ)


def build_mail_config(environ: dict[str, str] | None = None):
    """Lazily build SMTP policy without requiring mail env at module import."""

    from music_app.services.mail_config import build_mail_config as _build

    return _build(os.environ if environ is None else environ)

APP_NAME = "Album Haven"
APP_VERSION = RELEASE_VERSION
PERSISTENCE_BACKEND_FILE = "file"
PERSISTENCE_BACKEND_POSTGRES = "postgres"
PERSISTENCE_BACKEND_VALUES = frozenset(
    {PERSISTENCE_BACKEND_FILE, PERSISTENCE_BACKEND_POSTGRES}
)
PERSISTENCE_SEAM_IDS = (
    "library_roots",
    "ignored_versions",
    "ignored_repairs",
    "manual_versions",
    "separate_releases",
    "exception_overrides",
    "lastfm_settings",
    "lastfm_sync_state",
    "listen_history",
    "track_preferences",
    "library_inventory",
    "library_browse",
    "scan_cache",
    "cover_lookup_tasks",
    "saved_loops",
    "discovery_center_preferences",
    "discovery_lookup_snapshots",
)


def _persistence_env_key(seam_id: str) -> str:
    return f"ALBUM_HAVEN_PERSISTENCE_{seam_id.upper()}"


def _normalize_persistence_backend(value: object, *, env_key: str) -> str:
    normalized = str(value or "").strip().lower()
    if normalized not in PERSISTENCE_BACKEND_VALUES:
        allowed = ", ".join(sorted(PERSISTENCE_BACKEND_VALUES))
        raise ValueError(f"{env_key} must be one of: {allowed}.")
    if normalized == PERSISTENCE_BACKEND_FILE:
        raise ValueError(
            f"{env_key}=file is not supported for runtime persistence; "
            "Album Haven runtime persistence is Postgres-only."
        )
    return normalized


def build_persistence_backend_config(environ: dict[str, str] | None = None) -> dict[str, str]:
    env = os.environ if environ is None else environ
    default_backend = _normalize_persistence_backend(
        env.get("ALBUM_HAVEN_PERSISTENCE_DEFAULT", PERSISTENCE_BACKEND_POSTGRES),
        env_key="ALBUM_HAVEN_PERSISTENCE_DEFAULT",
    )
    backends = {seam_id: default_backend for seam_id in PERSISTENCE_SEAM_IDS}
    for seam_id in PERSISTENCE_SEAM_IDS:
        env_key = _persistence_env_key(seam_id)
        if env_key not in env:
            continue
        backends[seam_id] = _normalize_persistence_backend(env.get(env_key), env_key=env_key)
    return backends


def persistence_backend_for(seam_id: str, config: dict[str, object] | None = None) -> str:
    normalized_seam_id = str(seam_id or "").strip()
    if normalized_seam_id not in PERSISTENCE_SEAM_IDS:
        raise ValueError(f"Unknown persistence seam: {normalized_seam_id}")
    source = Config if config is None else config
    backends = (
        source.get("PERSISTENCE_BACKENDS")
        if isinstance(source, dict)
        else getattr(source, "PERSISTENCE_BACKENDS", None)
    )
    if not isinstance(backends, dict):
        backends = build_persistence_backend_config()
    return _normalize_persistence_backend(
        backends.get(normalized_seam_id, PERSISTENCE_BACKEND_POSTGRES),
        env_key=_persistence_env_key(normalized_seam_id),
    )


def runtime_app_database_url_from_env(environ: dict[str, str] | None = None) -> str:
    env = os.environ if environ is None else environ
    return str(env.get("ALBUM_HAVEN_APP_DATABASE_URL") or "").strip()


def _parse_env_value(raw_value: str) -> str:
    value = str(raw_value or "").strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


def load_dotenv_file(dotenv_path: Path) -> None:
    try:
        if not dotenv_path.is_file():
            return
        for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env_key = str(key or "").strip()
            if not env_key or env_key in os.environ:
                continue
            os.environ[env_key] = _parse_env_value(value)
    except Exception:
        pass


load_dotenv_file(Path(__file__).resolve().with_name(".env"))


def _resolved_path(path: Path) -> Path:
    return path.expanduser().resolve(strict=False)


def _repo_local_data_dir() -> Path:
    return Path(__file__).resolve().with_name(".localappdata") / APP_NAME


def _warn_path_fallback(kind: str, preferred_path: Path, fallback_path: Path, exc: Exception) -> None:
    print(
        (
            f"{APP_NAME} {kind} path fallback: "
            f"{preferred_path!s} -> {fallback_path!s} "
            f"because {exc!r}"
        ),
        file=sys.stderr,
    )


def _ensure_usable_directory(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if not path.is_dir():
        raise NotADirectoryError(path)
    probe_path = path / ".album_haven_write_probe"
    probe_path.write_text("ok", encoding="utf-8")
    probe_path.unlink()
    return path


def _resolve_data_dir(preferred_path: Path) -> Path:
    resolved_preferred = _resolved_path(preferred_path)
    try:
        return _ensure_usable_directory(resolved_preferred)
    except (FileExistsError, PermissionError, OSError) as exc:
        fallback_path = _resolved_path(_repo_local_data_dir())
        _warn_path_fallback("data", resolved_preferred, fallback_path, exc)
        return _ensure_usable_directory(fallback_path)


def get_default_data_dir() -> Path:
    if sys.platform.startswith("win"):
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata:
            return Path(local_appdata) / APP_NAME
    xdg_data_home = os.environ.get("XDG_DATA_HOME")
    if xdg_data_home:
        return Path(xdg_data_home) / APP_NAME.lower()
    return Path.home() / ".local" / "share" / APP_NAME.lower()


class DataDirectory(Enum):
    """The subdirectories of DATA_DIR, by kind, with their folder names. Media and key material
    only: app data lives in Postgres rows, never in a file under DATA_DIR."""

    PREVIEWS = "previews"
    COVER_VARIANTS = "cover_variants"
    DISPLAY_COVER_CACHE = "display-cover-cache"
    LOOPS = "loops"
    LOOP_PREVIEWS = "loop_previews"
    TLS = "tls"
    LOGS = "logs"


def data_directory(kind: DataDirectory, *, data_dir: object) -> Path:
    """The one place a DATA_DIR subdirectory is named. ``data_dir`` is the running app's DATA_DIR."""
    if not isinstance(kind, DataDirectory):
        raise TypeError(f"data directory kind must be a DataDirectory, not {kind!r}")
    return Path(str(data_dir)) / kind.value

def _hsts_seconds() -> int:
    value = os.environ.get("ALBUM_HAVEN_HSTS_SECONDS", "").strip() or "0"
    if not value.isascii() or not value.isdigit():
        raise ValueError("ALBUM_HAVEN_HSTS_SECONDS must be a whole number of seconds.")
    return int(value)


def _secrets_key() -> str:
    value = os.environ.get("ALBUM_HAVEN_SECRETS_KEY", "").strip()
    if value and len(value.encode("utf-8")) < 32:
        raise ValueError("ALBUM_HAVEN_SECRETS_KEY must contain at least 32 UTF-8 bytes.")
    return value


def _library_browse_bases():
    try:
        value = json.loads(os.environ.get("ALBUM_HAVEN_LIBRARY_BROWSE_BASES", "[]"))
        if isinstance(value, list) and all(isinstance(path, str) and path.strip() for path in value):
            return value
    except (TypeError, ValueError):
        pass
    logging.getLogger(__name__).warning(
        "ALBUM_HAVEN_LIBRARY_BROWSE_BASES is invalid; library browsing is disabled."
    )
    return []


class Config:
    ALBUM_HAVEN_DEPLOYMENT_MODE = os.environ.get("ALBUM_HAVEN_DEPLOYMENT_MODE", "self_hosted")
    ALBUM_HAVEN_LIBRARY_BROWSE_BASES = _library_browse_bases()
    ALBUM_HAVEN_HSTS_SECONDS = _hsts_seconds()
    ALBUM_HAVEN_SECRETS_KEY = _secrets_key()
    _configured_music_dir = str(os.environ.get("MUSIC_DIR") or "").strip()
    MUSIC_DIR = _resolved_path(Path(_configured_music_dir)) if _configured_music_dir else None
    DATA_DIR = _resolve_data_dir(Path(os.environ.get("MUSIC_APP_DATA_DIR", str(get_default_data_dir()))))
    BULK_COVER_NEGATIVE_CACHE_TTL_SECONDS = max(
        0.0,
        float(os.environ.get("MUSIC_BULK_COVER_NEGATIVE_CACHE_TTL_SECONDS", str(60 * 60 * 12))),
    )
    BULK_COVER_JOB_WORKERS = max(
        1,
        int(os.environ.get("MUSIC_BULK_COVER_JOB_WORKERS", "3")),
    )
    CACHE_MAX_AGE_SECONDS = int(os.environ.get("MUSIC_CACHE_MAX_AGE_SECONDS", "0"))
    SUPPORTED_EXTENSIONS = set(LIBRARY_AUDIO_EXTENSIONS)
    CUE_EXTENSIONS = {".cue"}
    CUE_MAX_BYTES = 1024 * 1024
    IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
    COVER_PROVIDER_GROUPS = normalize_cover_provider_groups(
        os.environ.get("ALBUM_HAVEN_COVER_PROVIDER_GROUPS")
    )
    COVER_LOOKUP_PROVIDER_DEADLINE_SECONDS = float(
        os.environ.get(
            "COVER_LOOKUP_PROVIDER_DEADLINE_SECONDS",
            str(DEFAULT_COVER_LOOKUP_PROVIDER_DEADLINE_SECONDS),
        )
    )
    ENABLED_MUSIC_SERVICES = normalize_enabled_music_services(
        os.environ.get("ALBUM_HAVEN_ENABLED_MUSIC_SERVICES")
    )
    MUSICBRAINZ_ENABLED = os.environ.get("MUSICBRAINZ_ENABLED", "1").strip().lower() not in {"0", "false", "no"}
    MUSICBRAINZ_ENRICHMENT_ENABLED = (
        os.environ.get("MUSICBRAINZ_ENRICHMENT_ENABLED", "0").strip().lower()
        not in {"0", "false", "no"}
    )
    MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED = os.environ.get(
        "MUSICBRAINZ_ENRICHMENT_WORKER_ENABLED",
        "1" if MUSICBRAINZ_ENRICHMENT_ENABLED else "0",
    ).strip().lower() not in {"0", "false", "no"}
    # Whether a cover two answers show to be another release's gives way without a person. Off, the other one is suggested.
    ALBUM_HAVEN_REPLACE_COVERS_TWO_ANSWERS_CALL_WRONG = os.environ.get(
        "ALBUM_HAVEN_REPLACE_COVERS_TWO_ANSWERS_CALL_WRONG", "0").strip().lower() in {"1", "true", "yes"}
    # Rollback switch of track identity: set to 0 and no album's tracks are looked up and no song page is served.
    # Stored recordings, works and manual choices stay.
    MUSICBRAINZ_TRACK_IDENTITY_ENABLED = (
        os.environ.get("MUSICBRAINZ_TRACK_IDENTITY_ENABLED", "1").strip().lower() not in {"0", "false", "no"}
    )
    # Album research asks these keys about albums MusicBrainz lookups left open, each up to its monthly cap. No key,
    # no research. Only these names are read. The order is a list per task, such as "claude:1,claude:2,openai:1".
    ALBUM_HAVEN_CLAUDE_API_KEY_1 = os.environ.get("ALBUM_HAVEN_CLAUDE_API_KEY_1", "").strip()
    ALBUM_HAVEN_CLAUDE_API_KEY_2 = os.environ.get("ALBUM_HAVEN_CLAUDE_API_KEY_2", "").strip()
    ALBUM_HAVEN_OPENAI_API_KEY_1 = os.environ.get("ALBUM_HAVEN_OPENAI_API_KEY_1", "").strip()
    # The official YouTube Data API, asked last about an album everything else left open. No key, no YouTube.
    ALBUM_HAVEN_YOUTUBE_API_KEY = os.environ.get("ALBUM_HAVEN_YOUTUBE_API_KEY", "").strip()
    # The key order, models and effort of any task (album_research_keys names them): one setting per task.
    vars().update({name: value.strip() for name, value in os.environ.items() if name.startswith("ALBUM_HAVEN_RESEARCH_")})
    # Whether AI research may start by itself: an hour after a switch is turned on, and for new albums. Off, only a run
    # approved with its limits asks anything.
    ALBUM_HAVEN_AI_AUTOMATIC_RUNS_ENABLED = (
        os.environ.get("ALBUM_HAVEN_AI_AUTOMATIC_RUNS_ENABLED", "0").strip().lower() in {"1", "true", "yes"}
    )
    # Write to files and the hourly Auto submit in the Edits Queue write MusicBrainz corrections into music
    # files. Off unless the operator turns it on.
    ALBUM_HAVEN_MB_FILE_WRITES_ENABLED = (
        os.environ.get("ALBUM_HAVEN_MB_FILE_WRITES_ENABLED", "0").strip().lower() in {"1", "true", "yes"}
    )
    # A file the app takes out of the library (a broken file, a split's original) goes to the Windows Recycle Bin.
    # Off: it stays in its folder, ignored by the library (a server whose account's Recycle Bin nobody opens).
    ALBUM_HAVEN_RECYCLE_BIN_ENABLED = (
        os.environ.get("ALBUM_HAVEN_RECYCLE_BIN_ENABLED", "1").strip().lower() in {"1", "true", "yes"}
    )
    # Artists resolved at once by the enrichment worker (1-8). Each lane claims
    # its own jobs; claims skip locked rows and writes lock per artist.
    MUSICBRAINZ_ENRICHMENT_CONCURRENCY = max(1, min(8, int(
        os.environ.get("MUSICBRAINZ_ENRICHMENT_CONCURRENCY", "1").strip() or "1"
    )))
    MUSICBRAINZ_CONTACT_EMAIL = os.environ.get("MUSICBRAINZ_CONTACT_EMAIL", "albumhaven@example.com").strip()
    MUSICBRAINZ_USER_AGENT = os.environ.get(
        "MUSICBRAINZ_USER_AGENT",
        default_user_agent(APP_NAME, APP_VERSION, MUSICBRAINZ_CONTACT_EMAIL),
    ).strip()
    APPLE_API_BASE_URL = os.environ.get("APPLE_API_BASE_URL", "https://itunes.apple.com").strip().rstrip("/")
    DUCKDUCKGO_SEARCH_BASE_URL = os.environ.get(
        "DUCKDUCKGO_SEARCH_BASE_URL",
        "https://duckduckgo.com/html/",
    ).strip()
    BING_SEARCH_BASE_URL = os.environ.get(
        "BING_SEARCH_BASE_URL",
        "https://www.bing.com/search",
    ).strip()
    MUSICBRAINZ_BASE_URL = os.environ.get(
        "MUSICBRAINZ_BASE_URL",
        "https://musicbrainz.org/ws/2",
    ).strip().rstrip("/")
    COVER_ART_ARCHIVE_BASE_URL = os.environ.get(
        "COVER_ART_ARCHIVE_BASE_URL",
        "https://coverartarchive.org",
    ).strip().rstrip("/")
    DISCOGS_API_BASE_URL = os.environ.get(
        "DISCOGS_API_BASE_URL",
        "https://api.discogs.com",
    ).strip().rstrip("/")
    DISCOGS_CONSUMER_KEY = os.environ.get("DISCOGS_CONSUMER_KEY", "").strip()
    DISCOGS_CONSUMER_SECRET = os.environ.get("DISCOGS_CONSUMER_SECRET", "").strip()
    DISCOGS_AUTH_ENABLED = bool(DISCOGS_CONSUMER_KEY and DISCOGS_CONSUMER_SECRET)
    ACOUSTID_APP_KEY = os.environ.get("ACOUSTID_APP_KEY", "").strip()
    ACOUSTID_USER_KEY = os.environ.get("ACOUSTID_USER_KEY", "").strip()
    SPOTIFY_CLIENT_ID = os.environ.get("SPOTIFY_CLIENT_ID", "").strip()
    SPOTIFY_CLIENT_SECRET = os.environ.get("SPOTIFY_CLIENT_SECRET", "").strip()
    SPOTIFY_MARKET = os.environ.get("SPOTIFY_MARKET", "US").strip().upper() or "US"
    SPOTIFY_API_ENABLED = bool(SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET)
    LASTFM_API_KEY = os.environ.get("LASTFM_API_KEY", "").strip()
    LASTFM_API_SECRET = os.environ.get("LASTFM_API_SECRET", "").strip()
    LASTFM_API_ROOT = os.environ.get("LASTFM_API_ROOT", "https://ws.audioscrobbler.com/2.0/").strip()
    LASTFM_API_ENABLED = bool(LASTFM_API_KEY and LASTFM_API_SECRET)
    ALBUM_HAVEN_UTILITY_PROJECTION_PREWARM_ENABLED = (
        os.environ.get("ALBUM_HAVEN_UTILITY_PROJECTION_PREWARM_ENABLED", "0")
        .strip()
        .lower()
        not in {"0", "false", "no"}
    )
    # On by default. Test launchers turn it off for libraries of database rows without files,
    # where any catch-up would correctly mark every album missing.
    ALBUM_HAVEN_LIBRARY_CHANGE_CATCH_UP = (
        os.environ.get("ALBUM_HAVEN_LIBRARY_CHANGE_CATCH_UP", "1").strip().lower()
        not in {"0", "false", "no", "off"}
    )
    ALBUM_HAVEN_APP_DATABASE_URL = runtime_app_database_url_from_env()
    PERSISTENCE_BACKENDS = build_persistence_backend_config()
