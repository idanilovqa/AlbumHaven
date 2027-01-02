"""Production perimeter that keeps the explicit authentication entrypoints public."""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import hmac
import logging
import re
from urllib.parse import parse_qsl

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.datastructures import QueryParams
from starlette.responses import Response

from music_app.services.current_actor_asgi import current_actor_from_request
from music_app.services.foreground_requests import mark_request_step
from music_app.services.policy_asgi import require_action
from music_app.services.policy import ResourceScope
from music_app.services.route_templates import matched_route_path
from music_app.services.auth_session_csrf import issue_session_csrf, matches_session_csrf


_PUBLIC_AUTH_PATHS = frozenset(
    {"/login", "/forgot-password", "/reset-password", "/accept-invitation"}
)
_LOGGER = logging.getLogger(__name__)
_READ_METHODS = frozenset({"GET", "HEAD"})
_SESSION_COOKIE = "__Host-album_haven_session"
_SESSION_CSRF_COOKIE = "__Host-album_haven_csrf"
_SESSION_CSRF_HEADER = "x-album-haven-csrf"
_PRIVATE_ROUTE_ACTIONS = {
    ("WEBSOCKET", "/playback/pcm"): "library.media.read",
    ("POST", "/logout"): "auth.session.logout",
    ("POST", "/admin/accounts"): "accounts.create",
    ("GET", "/admin/members"): "accounts.read",
    ("GET", "/admin/accounts/new"): "accounts.create",
    ("GET", "/admin/accounts/{account_id}"): "accounts.read",
    ("PATCH", "/admin/accounts/{account_id}"): "accounts.manage",
    ("POST", "/admin/accounts/{account_id}/sessions/revoke"): "accounts.sessions.revoke",
    ("POST", "/admin/accounts/{account_id}/welcome"): "accounts.welcome.send",
    ("POST", "/admin/accounts/{account_id}/password-reset"): "accounts.password_reset.send",
    ("POST", "/admin/accounts/{account_id}/invitation/copy"): "accounts.invitation.copy",
    ("POST", "/admin/accounts/{account_id}/invitation/send"): "accounts.invitation.send",
    ("POST", "/admin/reauthenticate"): "accounts.reauthenticate",
    ("GET", "/admin/server"): "system.preview_storage.read",
    ("GET", "/admin/server/preview-storage"): "system.preview_storage.read",
    ("PUT", "/admin/server/preview-storage"): "system.preview_storage.manage",
    ("POST", "/admin/server/preview-storage/cancel"): "system.preview_storage.cancel",
    ("POST", "/admin/server/preview-storage/retry"): "system.preview_storage.retry",
    ("GET", "/admin/server/album-research"): "system.preview_storage.read",
    ("GET", "/admin/server/cover-checks"): "system.preview_storage.read",
    ("PUT", "/admin/server/cover-checks"): "system.preview_storage.manage",
    ("GET", "/admin/server/edition-covers"): "system.preview_storage.read",
    ("PUT", "/admin/server/edition-covers"): "system.preview_storage.manage",
    ("GET", "/admin/server/title-translations"): "system.preview_storage.read",
    ("PUT", "/admin/server/title-translations"): "system.preview_storage.manage",
    ("PUT", "/admin/server/title-translations/languages"): "system.preview_storage.manage",
    ("GET", "/admin/server/album-research/steps"): "system.preview_storage.read",
    ("PUT", "/admin/server/album-research"): "system.preview_storage.manage",
    ("POST", "/admin/server/album-research/free-steps"): "system.preview_storage.manage",
    ("POST", "/admin/server/album-research/page-lists/try-again"): "system.preview_storage.manage",
    ("POST", "/admin/server/ai-runs"): "system.preview_storage.manage",
    ("POST", "/admin/server/ai-first-runs"): "system.preview_storage.manage",
    ("POST", "/admin/server/ai-runs/stop"): "system.preview_storage.manage",
    ("POST", "/admin/server/ai-notices/seen"): "system.preview_storage.read",
    ("GET", "/admin/server/library-watch-recovery"): "system.library_watch_recovery.read",
    ("PUT", "/admin/server/library-watch-recovery"): "system.library_watch_recovery.manage",
    ("GET", "/account"): "account.self.read",
    ("GET", "/account/appearance"): "account.self.appearance.read",
    ("GET", "/account/layout-preferences"): "account.self.appearance.read",
    ("PUT", "/account/layout-preferences"): "account.self.appearance.write",
    ("PUT", "/account/appearance"): "account.self.appearance.write",
    ("GET", "/api/account/appearance/selection-accent"): "account.self.appearance.selection_accent.read",
    ("PUT", "/api/account/appearance/selection-accent"): "account.self.appearance.selection_accent.update",
    ("POST", "/account/password"): "account.self.password.change",
    ("POST", "/account/password-suggestion/dismiss"): "account.self.password_suggestion.dismiss",
    ("GET", "/"): "app.shell.read",
    # Same app shell as "/"; reloading a gallery or Loose Tracks address must not need more.
    ("GET", "/albums"): "app.shell.read",
    ("GET", "/loose-tracks"): "app.shell.read",
    ("GET", "/news"): "app.shell.read",
    ("GET", "/bootstrap-data"): "app.bootstrap.read",
    ("GET", "/app-copy/account"): "app.shell.read",
    ("GET", "/status"): "app.status.read",
    ("POST", "/account/library-warning/dismiss"): "account.self.library_warning.dismiss",
    ("GET", "/view-data"): "library.browse.read",
    ("GET", "/series-tree"): "library.browse.read",
    ("GET", "/api/discogs/artists/relationships"): "library.browse.read",
    ("POST", "/api/discogs/albums/not-on-discogs"): "library.metadata_matches.review",
    ("GET", "/api/artists/biography"): "library.browse.read",
    ("GET", "/api/live/library-events"): "library.browse.read",
    ("GET", "/library/loose-tracks"): "library.browse.read",
    ("GET", "/library/list-search"): "library.browse.read",
    ("GET", "/playlists"): "library.browse.read",
    ("GET", "/playlists/{playlist_ref}/songs"): "library.browse.read",
    ("GET", "/album-tops"): "library.browse.read",
    ("GET", "/album-tops/{album_top_ref}/albums"): "library.browse.read",
    ("GET", "/library/artist-tree"): "library.browse.read",
    ("GET", "/library/custom-collections"): "library.browse.read",
    ("POST", "/search/highlights"): "library.browse.read",
    ("GET", "/api/custom-collections/artwork"): "library.browse.read",
    ("GET", "/api/custom-collections/artwork/image"): "library.browse.read",
    ("GET", "/utilities/cue-editor"): "library.files.edit_tags",
    ("GET", "/utilities/problematic-files/duplicate-copy-preview"): "library.inventory.manage",
    ("POST", "/utilities/problematic-files/duplicate-copy-remove"): "library.inventory.manage",
    ("POST", "/utilities/problematic-files/album-combine"): "library.files.move",
    ("GET", "/utilities/album-combine-tags/{job_id}"): "library.files.move",
    ("GET", "/home-data"): "library.browse.read",
    ("GET", "/home/recent-albums"): "library.browse.read",
    ("GET", "/album-covers"): "library.browse.read",
    ("GET", "/album-details"): "library.browse.read",
    ("GET", "/utilities/problematic-files"): "library.problems.read",
    ("GET", "/utilities/problematic-files/detail"): "library.problems.read",
    ("GET", "/utilities/problematic-files/{album_key:path}"): "library.problems.read",
    ("GET", "/api/musicbrainz/artists/review"): "library.problems.read",
    ("GET", "/api/musicbrainz/artists/status"): "library.problems.read",
    ("GET", "/api/musicbrainz/artists/{local_artist_id}"): "library.problems.read",
    (
        "POST",
        "/api/musicbrainz/artists/sync",
    ): "catalogue.enrichment.request",
    ("GET", "/api/musicbrainz/artists/sync"): "catalogue.enrichment.request",
    (
        "POST",
        "/api/musicbrainz/artists/{local_artist_id}/retry",
    ): "catalogue.enrichment.request",
    (
        "POST",
        "/api/musicbrainz/artists/{local_artist_id}/validate",
    ): "library.metadata_matches.review",
    (
        "PUT",
        "/api/musicbrainz/artists/{local_artist_id}/match",
    ): "library.metadata_matches.review",
    ("POST", "/api/musicbrainz/lookups"): "catalogue.enrichment.request",
    ("GET", "/api/musicbrainz/lookups"): "library.problems.read",
    ("GET", "/api/musicbrainz/lookups/target"): "library.problems.read",
    ("GET", "/api/musicbrainz/lookups/batches/{batch_id}"): "library.problems.read",
    ("POST", "/api/musicbrainz/lookups/batches/{batch_id}/dismiss"): "catalogue.enrichment.request",
    ("GET", "/api/musicbrainz/corrections"): "library.problems.read",
    ("GET", "/api/musicbrainz/corrections/albums"): "library.problems.read",
    ("GET", "/api/musicbrainz/corrections/edits"): "library.problems.read",
    ("GET", "/api/musicbrainz/corrections/edits/filter"): "library.problems.read",
    ("GET", "/api/musicbrainz/corrections/edits/{kind}"): "library.problems.read",
    ("GET", "/api/musicbrainz/corrections/flat"): "library.problems.read",
    ("POST", "/api/musicbrainz/corrections/rows/{action}"): "library.metadata_matches.review",
    ("GET", "/api/musicbrainz/corrections/rows/run"): "library.problems.read",
    ("POST", "/api/musicbrainz/corrections/clear-applied"): "library.metadata_matches.review",
    ("PUT", "/api/musicbrainz/corrections/settings"): "library.metadata_matches.review",
    ("PUT", "/api/musicbrainz/corrections/move-target"): "library.files.move",
    ("POST", "/api/musicbrainz/corrections/written-cue/undo"): "library.files.edit_tags",
    # Undo from Log History: the handler also needs Edit tags, or Move for moved files, as the write it undoes.
    ("GET", "/api/musicbrainz/corrections/history/undo"): "library.problems.read",
    ("POST", "/api/musicbrainz/corrections/history/undo"): "library.metadata_matches.review",
    ("GET", "/api/musicbrainz/corrections/split-plan"): "library.problems.read",
    ("GET", "/api/musicbrainz/corrections/convert-plan"): "library.problems.read",
    ("POST", "/api/musicbrainz/corrections/write"): "library.files.edit_tags",
    ("GET", "/api/musicbrainz/corrections/write"): "library.problems.read",
    ("POST", "/api/musicbrainz/corrections/write/{run_id}/dismiss"): "library.files.edit_tags",
    ("POST", "/api/musicbrainz/corrections/notice/dismiss"): "library.metadata_matches.review",
    ("PUT", "/api/musicbrainz/series/{mbid}/kind"): "library.metadata_matches.review",
    ("PUT", "/api/musicbrainz/albums/artist"): "library.metadata_matches.review",
    ("GET", "/api/songs/{track_id}"): "library.browse.read",
    ("POST", "/api/songs/{track_id}/lookup"): "catalogue.enrichment.request",
    ("PUT", "/api/songs/{track_id}/recording"): "library.metadata_matches.review",
    ("GET", "/api/musicbrainz/albums/identity"): "library.album_identity.edit",
    ("POST", "/api/musicbrainz/albums/identity/verify"): "library.album_identity.edit",
    ("POST", "/api/musicbrainz/albums/identity/web-page/verify"): "library.album_identity.edit",
    ("GET", "/api/musicbrainz/albums/identity/web-page"): "library.album_identity.edit",
    ("PUT", "/api/musicbrainz/albums/identity/web-page"): "library.album_identity.edit",
    ("POST", "/api/musicbrainz/albums/identity/web-page/paste"): "library.album_identity.edit",
    ("GET", "/api/musicbrainz/albums/identity/web-page/tag-source"): "library.album_identity.edit",
    ("PUT", "/api/musicbrainz/albums/identity/web-page/tag-source"): "library.album_identity.edit",
    ("PUT", "/api/musicbrainz/albums/identity"): "library.album_identity.edit",
    ("PUT", "/api/library/artist-sections"): "library.artist_subsections.manage",
    ("PUT", "/api/library/album-types"): "library.artist_subsections.manage",
    ("GET", "/api/contributions"): "library.musicbrainz_contributions.manage",
    ("GET", "/api/contributions/about"): "library.musicbrainz_contributions.manage",
    ("GET", "/api/contributions/{item_id}"): "library.musicbrainz_contributions.manage",
    ("GET", "/api/contributions/{item_id}/returned/{return_key}"): "library.musicbrainz_contributions.manage",
    ("PUT", "/api/contributions/{item_id}/state"): "library.musicbrainz_contributions.manage",
    ("GET", "/api/musicbrainz/albums/new-album-check"): "library.files.edit_tags",
    ("GET", "/utilities/rules"): "library.rules.read",
    ("GET", "/utilities/log-history"): "library.logs.read",
    ("POST", "/utilities/log-history/export"): "library.logs.export",
    ("GET", "/utilities/loops"): "library.loops.read",
    ("GET", "/utilities/integrations"): "integration.settings.read",
    ("GET", "/utilities/integrations/lastfm/scrobbles"): "integration.settings.read",
    ("GET", "/utilities/integrations/lastfm/history-import"): "integration.settings.read",
    ("GET", "/utilities/integrations/foobar/help"): "integration.foobar.read",
    ("GET", "/utilities/integrations/foobar/source"): "integration.foobar.read",
    ("GET", "/utilities/integrations/foobar/source/missing"): "integration.foobar.read",
    ("GET", "/utilities/integrations/foobar/assets/{asset_key}"): "integration.foobar.read",
    ("GET", "/album-opinions/{album_ref}/crowd"): "library.opinions.read",
    ("GET", "/people/{person_ref}"): "library.resources.read",
    ("GET", "/works/{work_ref}"): "library.resources.read",
    ("GET", "/soundtracks/{soundtrack_ref}"): "library.resources.read",
    ("GET", "/companies/{company_ref}"): "library.resources.read",
    ("GET", "/news-center/summary"): "library.discovery.read",
    ("GET", "/news-center/entries"): "library.discovery.read",
    ("GET", "/news-center/insights"): "library.discovery.read",
    ("GET", "/news-center/preferences"): "library.discovery.read",
    ("GET", "/discovery-lookups/recent"): "library.discovery.read",
    ("GET", "/discovery-lookups/{lookup_ref}"): "library.discovery.read",
    ("GET", "/virtual-artists/search"): "library.virtual_discography.read",
    ("GET", "/virtual-artists/recent"): "library.virtual_discography.read",
    ("GET", "/virtual-artists/{virtual_artist_ref}"): "library.virtual_discography.read",
    ("GET", "/virtual-releases/{virtual_release_ref}"): "library.virtual_discography.read",
    ("GET", "/track"): "library.media.read",
    ("GET", "/cover"): "library.artwork.read",
    ("GET", "/cover/{reference}"): "library.artwork.read",
    ("GET", "/loops/media/{loop_id}"): "library.loops.media.read",
    ("GET", "/loops/pitch-preview/{preview_id}"): "library.loops.media.read",
    ("GET", "/utilities/cover-lookup/remote-image"): "library.covers.remote.read",
    ("GET", "/playback/waveform"): "library.media.read",
    ("POST", "/playback/refs"): "library.media.read",
    ("POST", "/playback/refs/resume"): "library.media.read",
    ("GET", "/playback/artwork/{resume_token}"): "library.artwork.read",
    ("GET", "/playback/state"): "library.media.read",
    ("PUT", "/playback/state"): "library.media.read",
    ("DELETE", "/playback/state"): "library.media.read",
    ("POST", "/playback/state/handoff"): "app.access",
    # Self-service for any active account (no capability); the manifest and APK exchange
    # also need an attested device key.
    ("POST", "/artifacts/android/challenge"): "account.self.android_updates",
    ("POST", "/artifacts/android/attest"): "account.self.android_updates",
    ("GET", "/artifacts/android/{channel}/manifest.json"): "account.self.android_updates",
    ("POST", "/artifacts/android/{channel}/{name}"): "account.self.android_updates",
    ("GET", "/artifacts/android/sandbox/index.json"): "account.self.android_updates",
    # The owner only: dispatches a CI rebuild of a sandbox's build (also signed by an attested key).
    ("POST", "/artifacts/android/sandbox/rebuild/{sandbox}"): "system.android_sandbox_rebuild",
    # Self-service for any active account (no capability); the route also runs the linked
    # download route's own authorization, then and whenever the link is fetched.
    ("POST", "/downloads/links"): "account.self.downloads",
    ("POST", "/refresh-api"): "library.refresh",
    (
        "POST",
        "/api/library/albums/{album_key:path}/confirm-removal",
    ): "library.inventory.manage",
    ("POST", "/api/library/albums/{album_key:path}/rescan"): "library.inventory.manage",
    ("GET", "/api/library/albums/{album_key:path}/rescan"): "library.inventory.manage",
    ("POST", "/api/library/albums/{album_key:path}/keep-missing"): "library.inventory.manage",
    ("POST", "/cancel-refresh-api"): "library.refresh.cancel",
    ("POST", "/library/relations/retry"): "library.relations.retry",
    ("GET", "/library-settings"): "library.settings.read",
    ("GET", "/library-settings/browse"): "library.filesystem.browse",
    ("POST", "/library-settings"): "library.settings.manage",
    ("POST", "/utilities/rules/version-exceptions/revert"): "library.rules.manage",
    ("POST", "/utilities/rules/problem-ignores/revert"): "library.rules.manage",
    ("POST", "/utilities/rules/problem-ignores"): "library.rules.manage",
    ("POST", "/versions/ignore"): "library.versions.manage",
    ("POST", "/versions/mark"): "library.versions.manage",
    ("POST", "/versions/unmark"): "library.versions.manage",
    ("POST", "/utilities/move-album"): "library.albums.move",
    ("GET", "/utilities/save-task/{task_id}"): "library.tasks.read",
    ("POST", "/open-album-location"): "library.files.open_location",
    ("POST", "/utilities/repair-album"): "library.files.repair",
    ("POST", "/utilities/edit-tags"): "library.files.edit_tags",
    ("POST", "/utilities/cue-corrections"): "library.files.edit_tags",
    ("POST", "/utilities/edit-tags/requests/status"): "library.files.edit_tags",
    ("POST", "/utilities/tag-editor/folder-files"): "library.files.edit_tags",
    ("POST", "/utilities/tag-editor/fold-decision"): "library.files.edit_tags",
    ("GET", "/utilities/cover-lookup/tasks"): "library.covers.tasks.read",
    ("GET", "/utilities/cover-lookup/tasks/counts"): "library.covers.tasks.read",
    ("POST", "/utilities/cover-lookup/tasks/clear-completed"): "library.covers.tasks.manage",
    ("POST", "/utilities/cover-lookup/task/{task_id}/clear"): "library.covers.tasks.manage",
    ("POST", "/utilities/cover-lookup/task/{task_id}/mark-action-taken"): "library.covers.tasks.manage",
    ("POST", "/utilities/cover-lookup/gallery"): "library.covers.lookup",
    ("POST", "/utilities/cover-lookup/gallery/listing-version"): "library.covers.lookup",
    ("POST", "/utilities/cover-lookup/check"): "library.covers.write",
    ("GET", "/utilities/cover-lookup/changes"): "library.problems.read",
    ("POST", "/utilities/cover-lookup/gallery/mark-seen"): "library.covers.tasks.manage",
    ("POST", "/utilities/cover-lookup/start"): "library.covers.lookup",
    ("POST", "/utilities/cover-lookup/task/{task_id}/cancel"): "library.covers.lookup.cancel",
    ("PUT", "/albums/{album_ref}/selected-covers"): "library.covers.write",
    ("GET", "/albums/{album_ref}/selected-covers"): "library.covers.lookup",
    ("POST", "/utilities/cover-lookup/local-select"): "library.covers.write",
    ("POST", "/utilities/cover-lookup/local-delete"): "library.covers.delete",
    ("POST", "/utilities/cover-lookup/pasted-image-save"): "library.covers.upload",
    ("POST", "/utilities/cover-lookup/pasted-images/list"): "library.covers.upload",
    ("POST", "/utilities/cover-lookup/pasted-images"): "library.covers.upload",
    ("POST", "/utilities/cover-lookup/pasted-images/delete"): "library.covers.upload",
    ("GET", "/utilities/cover-lookup/pasted-images/{album_id}/{image_id}"): "library.covers.upload",
    ("POST", "/utilities/cover-lookup/save-remote"): "library.covers.write",
    ("POST", "/utilities/cover-lookup/additional-artwork"): "library.covers.write",
    ("POST", "/utilities/cover-lookup/additional-artwork/remove"): "library.covers.write",
    ("POST", "/utilities/cover-lookup/add-remote"): "library.covers.link",
    ("POST", "/api/custom-collections/artwork"): "library.covers.upload",
    ("POST", "/api/custom-collections/artwork/extract"): "library.covers.link",
    ("POST", "/api/custom-collections/artwork/remote"): "library.covers.link",
    ("DELETE", "/api/custom-collections/artwork"): "library.covers.delete",
    ("POST", "/utilities/fetch-cover"): "library.covers.fetch",
    ("POST", "/utilities/fetch-covers-unsuccessful"): "library.covers.fetch",
    ("POST", "/utilities/cancel-cover-scan"): "library.covers.fetch.cancel",
    ("POST", "/utilities/imports/local-playlists/analyze"): "integration.local_playlists.analyze",
    ("GET", "/utilities/imports/local-playlists/entries"): "integration.local_playlists.analyze",
    ("POST", "/utilities/imports/local-playlists/import"): "integration.local_playlists.import",
    ("POST", "/utilities/integrations/lastfm"): "integration.lastfm.manage",
    ("POST", "/utilities/integrations/lastfm/scrobbles/submit"): "integration.lastfm.scrobbles.submit",
    ("POST", "/utilities/integrations/lastfm/history-import"): "integration.lastfm.history.import",
    ("POST", "/utilities/integrations/foobar/source"): "integration.foobar.manage",
    ("POST", "/utilities/integrations/foobar/source/locate"): "integration.foobar.manage",
    ("PUT", "/utilities/integrations/foobar/source/upload"): "integration.foobar.manage",
    ("POST", "/utilities/integrations/foobar/source/import"): "integration.foobar.manage",
    ("POST", "/utilities/integrations/foobar/source/sync"): "integration.foobar.manage",
    ("POST", "/utilities/integrations/foobar/source/remove"): "integration.foobar.manage",
    ("POST", "/playback/session/now-playing"): "integration.lastfm.now_playing",
    ("POST", "/playback/session/scrobble"): "integration.lastfm.scrobble",
    ("POST", "/playback/session/complete"): "integration.lastfm.complete",
    ("POST", "/loops/create"): "library.loops.create",
    ("POST", "/loops/pitch-preview"): "library.loops.preview",
    ("POST", "/loops/delete"): "library.loops.delete",
    ("POST", "/loops/reorder"): "library.loops.reorder",
    ("POST", "/album-notes"): "library.notes.manage",
    ("PATCH", "/album-notes/{note_ref}"): "library.notes.manage",
    ("DELETE", "/album-notes/{note_ref}"): "library.notes.manage",
    ("POST", "/album-note-replies"): "library.notes.manage",
    ("PATCH", "/album-note-replies/{reply_ref}"): "library.notes.manage",
    ("DELETE", "/album-note-replies/{reply_ref}"): "library.notes.manage",
    ("POST", "/news-center/preferences"): "library.discovery.preferences.manage",
    ("POST", "/discovery-lookups"): "library.discovery.lookup",
    ("POST", "/virtual-artists"): "library.virtual_discography.create",
    ("POST", "/playlists"): "library.playlists.create",
    ("POST", "/playlists/derived-popular-tracks"): "library.playlists.create",
    ("PATCH", "/playlists/{playlist_ref}"): "library.playlists.manage",
    ("DELETE", "/playlists/{playlist_ref}"): "library.playlists.manage",
    ("POST", "/playlists/{playlist_ref}/items"): "library.playlists.items.manage",
    ("PATCH", "/playlists/{playlist_ref}/items/{playlist_item_ref}"): "library.playlists.items.manage",
    ("DELETE", "/playlists/{playlist_ref}/items"): "library.playlists.items.manage",
    ("POST", "/album-tops"): "library.album_tops.create",
    ("PATCH", "/album-tops/{album_top_ref}"): "library.album_tops.manage",
    ("DELETE", "/album-tops/{album_top_ref}"): "library.album_tops.manage",
    ("POST", "/album-tops/{album_top_ref}/items"): "library.album_tops.items.manage",
    ("DELETE", "/album-tops/{album_top_ref}/items"): "library.album_tops.items.manage",
    ("POST", "/playlists/{playlist_ref}/items/reorder"): "library.playlists.items.manage",
    ("PUT", "/playlists/{playlist_ref}/cover"): "library.playlists.cover.manage",
    ("DELETE", "/playlists/{playlist_ref}/cover"): "library.playlists.cover.manage",
    ("POST", "/playlists/{playlist_ref}/access-grants"): "library.playlists.access.manage",
    ("PATCH", "/playlists/{playlist_ref}/access-grants/{grant_ref}"): "library.playlists.access.manage",
    ("DELETE", "/playlists/{playlist_ref}/access-grants/{grant_ref}"): "library.playlists.access.manage",
    ("POST", "/playlists/{playlist_ref}/regenerate-derived-items"): "library.playlists.manage",
    ("POST", "/playlists/{playlist_ref}/default-sort"): "library.playlists.settings.manage",
    ("POST", "/playlists/{playlist_ref}/playback-settings"): "library.playlists.settings.manage",
    ("POST", "/track-preferences"): "library.track_preferences.manage",
    ("GET", "/track-preferences"): "library.track_preferences.manage",
    ("POST", "/album-ratings"): "library.album_preferences.manage",
}
# The app shell's addresses: signed out, each opens the sign-in page.
_APP_SHELL_PATHS = frozenset({"/", "/albums", "/loose-tracks"})


# An address naming a file path: by the parameter's name, or a value that is an absolute path.
_PATH_PARAMS = frozenset({"path", "track_path"})
_ABSOLUTE_PATH = re.compile(r"^(?:[A-Za-z]:[\\/](?!/)|\\\\[^\\]|/[^/]+/)")
_PRIVATE_CACHE_CONTROL = b"private, no-store"


def _names_file_path(query_string: bytes) -> bool:
    return any(
        name in _PATH_PARAMS or _ABSOLUTE_PATH.match(value)
        for name, value in parse_qsl(query_string.decode("latin-1"))
    )


class _PrivateCachePolicy:
    """No HTTP cache stores a private answer unless its route deliberately says it may.

    An answer to an address that names a file path is never stored, whatever its route says: the
    address is the cache's key. Outside the boundary, so its refusals and failures follow this too.
    Headers only, so streamed bodies pass through untouched.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        names_path = _names_file_path(scope.get("query_string", b""))
        if not names_path and _is_public(scope["method"], scope["path"]):
            await self.app(scope, receive, send)
            return

        async def send_with_policy(message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or [])
                if names_path or not any(key.lower() == b"cache-control" for key, _value in headers):
                    headers = [(key, value) for key, value in headers if key.lower() != b"cache-control"]
                    headers.append((b"cache-control", _PRIVATE_CACHE_CONTROL))
                    message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_policy)


def install_private_route_boundary(app: FastAPI) -> None:
    """Install the public health endpoint and default-private request boundary."""

    @app.get("/health")
    async def health(request: Request):
        # Every problem names the process that has it, web's first; `reason` is the first one. The external
        # watchdog restarts the server only for a web problem (owner, 2026-12-04 and 2026-12-22): the worker
        # supervisor restarts the worker itself.
        problems = []
        supervisor = getattr(request.app.state, "library_watch_supervisor", None)
        if supervisor is not None and supervisor.requires_server_restart:
            # Web's own watcher cannot be restarted and automatic recovery is on.
            problems.append({"reason": "library_watcher", "process": "web"})
        config = getattr(request.app.state, "config", None)
        if config is not None:
            from starlette.concurrency import run_in_threadpool

            from music_app.worker import status as worker_status

            # In worker mode a missing or stale background worker, or its stuck watcher, is unhealthy.
            problem = await run_in_threadpool(worker_status.worker_problem, config)
            if problem:
                problems.append({"reason": problem, "process": "worker"})
        if problems:
            return JSONResponse(
                {"status": "unhealthy", "reason": problems[0]["reason"], "problems": problems}, status_code=503,
            )
        return {"status": "ok"}

    @app.middleware("http")
    async def require_private_authentication(request: Request, call_next):
        _redact_lifecycle_link_query(request)
        # Always the routed path: `request.url` is rebuilt from the client's Host header.
        if _is_public(request.method, request.scope["path"]):
            return await call_next(request)
        route_path = matched_route_path(app, request.method, request.scope["path"]) or request.scope["path"]
        action = private_action_for_route(request.method, route_path) or "app.access"
        if (request.method == "GET" and route_path == "/playback/waveform"
                and str(request.query_params.get("loop_id") or "").strip()):
            # The route resolves this resource through the actor's owned loops.
            action = "library.loops.media.read"
        preference_headers = (
            {"Cache-Control": "no-store, max-age=0"}
            if route_path in {"/account/appearance", "/account/layout-preferences", "/api/account/appearance/selection-accent"} else {}
        )
        if route_path == "/cover" and any(
            key in request.query_params for key in ("library_id", "album_id", "selection_id")
        ):
            # Opaque saved-cover URLs remain stable across authorization changes.
            preference_headers = {"Cache-Control": "private, no-store"}
        await current_actor_from_request(request)
        resource = _private_resource(request, route_path)
        try:
            await require_action(action, resource=resource)(request)
            if route_path == '/utilities/log-history/export':
                await require_action('library.logs.read', resource=resource)(request)
            if route_path == "/cover":
                if request.query_params.get("loop_id"):
                    await require_action("library.loops.read", resource=resource)(request)
                from music_app.services.capability_artwork import browse_artwork_response

                artwork = await browse_artwork_response(request)
                if artwork is not None:
                    _refresh_session_csrf_cookie(request, artwork)
                    return artwork
        except HTTPException as exc:
            if exc.status_code == 403 and request.method.upper() not in _READ_METHODS:
                _LOGGER.warning("Write refused: %s %s needs %s.", request.method, route_path, action)
            if (
                exc.status_code == 401
                and request.method.upper() in _READ_METHODS
                and request.scope["path"] in _APP_SHELL_PATHS
            ):
                return RedirectResponse("/login", status_code=303)
            if (
                exc.status_code == 403
                and request.method == "GET"
                and route_path in {
                    "/admin/members",
                    "/admin/accounts/new",
                    "/admin/accounts/{account_id}",
                    "/admin/server",
                }
                and request.headers.get("sec-fetch-dest") == "document"
            ):
                # A denied browser page must remain readable. Fetch/API clients
                # retain the JSON error contract, and no admin handler is entered.
                return PlainTextResponse(
                    "Action not permitted.", status_code=403,
                    headers={**(exc.headers or {}), "Cache-Control": "no-store, max-age=0"},
                )
            return JSONResponse(
                {"detail": exc.detail},
                status_code=exc.status_code,
                headers={**(exc.headers or {}), **preference_headers},
            )
        csrf_mode = csrf_mode_for_route(request.method, route_path)
        if csrf_mode == "session_header" and not _valid_session_csrf(request):
            # Owner (11-09): writes failed now and then with a stale or missing page token. The refusal carries the
            # session's current token, so the page can retry once; the reason is logged for diagnosis.
            _LOGGER.warning(
                "Write refused: CSRF validation failed for %s %s (same origin %s, token cookie %s, token header %s).",
                request.method, route_path, _same_origin(request),
                bool(request.cookies.get(_SESSION_CSRF_COOKIE)), bool(request.headers.get(_SESSION_CSRF_HEADER)),
            )
            rejected = JSONResponse(
                {"detail": "CSRF validation failed."},
                status_code=403,
                headers=preference_headers,
            )
            if _same_origin(request):
                _refresh_session_csrf_cookie(request, rejected)
            return rejected
        mark_request_step("authenticated")
        response = await call_next(request)
        if request.method.upper() in _READ_METHODS:
            _refresh_session_csrf_cookie(request, response)
        return response

    app.add_middleware(_PrivateCachePolicy)

    # Sent outside every middleware; the failure itself is still raised and logged.
    @app.exception_handler(Exception)
    async def failed(_request: Request, _error: Exception) -> PlainTextResponse:
        return PlainTextResponse(
            "Internal Server Error", status_code=500, headers={"Cache-Control": _PRIVATE_CACHE_CONTROL.decode()},
        )


def _refresh_session_csrf_cookie(request: Request, response: Response) -> None:
    raw_session = request.cookies.get(_SESSION_COOKIE)
    try:
        current = issue_session_csrf(
            raw_session,
            getattr(request.app.state, "auth_policy_config", {}),
        )
    except (TypeError, ValueError):
        return
    if request.cookies.get(_SESSION_CSRF_COOKIE) == current:
        return
    response.set_cookie(
        _SESSION_CSRF_COOKIE,
        current,
        httponly=False,
        secure=True,
        samesite="lax",
        path="/",
    )


def _redact_lifecycle_link_query(request: Request) -> None:
    prefixes = {
        "/reset-password": "password_reset_link",
        "/accept-invitation": "account_invitation_link",
    }
    scope = request.scope
    prefix = prefixes.get(scope.get("path"))
    if prefix is None:
        return
    raw_query = scope.get("query_string", b"")
    if not raw_query:
        return
    if str(scope.get("method") or "").upper() == "GET":
        query_params = QueryParams(raw_query.decode("latin-1"))
        pairs = list(query_params.multi_items())
        if prefix == "password_reset_link":
            request.state.password_reset_link_invalid_marker = pairs == [("invalid", "1")]
        setattr(
            request.state,
            f"{prefix}_query_valid",
            (
                len(pairs) == 2
                and sum(key == "purpose" for key, _value in pairs) == 1
                and sum(key == "token" for key, _value in pairs) == 1
            ),
        )
        setattr(request.state, f"{prefix}_purpose", query_params.get("purpose"))
        setattr(request.state, f"{prefix}_token", query_params.get("token"))
    scope["query_string"] = b""
    request.__dict__.pop("_url", None)
    request.__dict__.pop("_query_params", None)


def _is_public(method: str, path: str) -> bool:
    normalized_method = method.upper()
    if path == "/accept-invitation/continue":
        return normalized_method in {"GET", "HEAD"}
    if path in _PUBLIC_AUTH_PATHS:
        return normalized_method in {"GET", "HEAD", "POST"}
    if path in {"/health", "/favicon.ico"}:
        return normalized_method in _READ_METHODS
    # The copy's worker script, served from the root only so its scope covers the app page; the
    # same file is public under /static/. The sign-in page installs it before anyone signs in.
    if path == "/app-copy-worker.js":
        return normalized_method in _READ_METHODS
    if path == "/static" or path.startswith("/static/"):
        return normalized_method in _READ_METHODS
    # A five-minute HMAC link for one APK, fetched by Android's DownloadManager without cookies.
    # The route itself refuses any link that is not genuine, current and still backed by an
    # attested device of an active account.
    if path.startswith("/artifacts/android/download/"):
        return normalized_method in _READ_METHODS
    # A five-minute HMAC link for one allowlisted download, fetched by Android's DownloadManager
    # without cookies. The route re-runs that download's own authorization for the account it
    # names, which must still be active.
    if path.startswith("/downloads/"):
        return normalized_method in _READ_METHODS
    return False


def private_action_for_route(method: str, route_path: str) -> str | None:
    return _PRIVATE_ROUTE_ACTIONS.get((str(method).upper(), str(route_path)))


def csrf_mode_for_route(method: str, route_path: str) -> str:
    normalized_method = str(method).upper()
    if normalized_method in _READ_METHODS or normalized_method in {"OPTIONS", "WEBSOCKET"}:
        return "none"
    if normalized_method == "POST" and route_path in {
        "/logout",
        "/account/password",
        "/account/password-suggestion/dismiss",
        "/playback/state/handoff",
    }:
        return "route_form"
    return "session_header"


def _private_resource(request: Request, route_path: str) -> ResourceScope | None:
    if route_path in {"/track", "/cover", "/playback/waveform"}:
        loop_id = str(request.query_params.get("loop_id") or "").strip()
        if loop_id:
            return ResourceScope("loop", _safe_reference(loop_id, request))
        private_path = str(request.query_params.get("path") or "").strip()
        if private_path:
            return ResourceScope("media", _privacy_reference(private_path, request))
        track_reference = str(request.query_params.get("track") or "").strip()
        if track_reference and route_path == "/playback/waveform":
            return ResourceScope("media", _privacy_reference(track_reference, request))
    if route_path == "/cover/{reference}":
        return ResourceScope("cover", _safe_reference(request.scope["path"].rsplit("/", 1)[-1], request))
    if route_path == "/loops/media/{loop_id}":
        return ResourceScope(
            "loop", _safe_reference(request.scope["path"].rsplit("/", 1)[-1], request)
        )
    if route_path == "/loops/pitch-preview/{preview_id}":
        return ResourceScope(
            "loop_preview",
            _safe_reference(request.scope["path"].rsplit("/", 1)[-1], request),
        )
    if route_path == "/utilities/cover-lookup/remote-image":
        remote_ref = str(request.query_params.get("url") or "").strip()
        if remote_ref:
            return ResourceScope("cover_candidate", _privacy_reference(remote_ref, request))
    return None


def _safe_reference(value: str, request: Request) -> str:
    try:
        return ResourceScope("loop", value).resource_ref
    except ValueError:
        return _privacy_reference(value, request)


def _privacy_reference(value: str, request: Request) -> str:
    config = getattr(request.app.state, "auth_policy_config", {})
    hmac_config = config.get("hmac") if isinstance(config, Mapping) else None
    secret = hmac_config.get("secret") if isinstance(hmac_config, Mapping) else None
    version = hmac_config.get("key_version") if isinstance(hmac_config, Mapping) else None
    if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32:
        raise RuntimeError("Policy resource-key configuration is invalid.")
    digest = hmac.new(
        secret.encode("utf-8"),
        f"policy-resource\0{value}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return f"hmac:v{int(version or 1)}:{digest}"


def _valid_session_csrf(request: Request) -> bool:
    if not _same_origin(request):
        return False
    cookie_value = request.cookies.get(_SESSION_CSRF_COOKIE)
    header_value = request.headers.get(_SESSION_CSRF_HEADER)
    if not isinstance(cookie_value, str) or not isinstance(header_value, str):
        return False
    try:
        if not hmac.compare_digest(cookie_value, header_value):
            return False
    except TypeError:
        return False
    return matches_session_csrf(
        request.cookies.get(_SESSION_COOKIE),
        header_value,
        getattr(request.app.state, "auth_policy_config", {}),
    )


def _same_origin(request: Request) -> bool:
    supplied = request.headers.get("origin")
    if not supplied:
        referer = request.headers.get("referer")
        if not referer:
            return False
        supplied = referer.split("/", 3)[:3]
        supplied = "/".join(supplied)
    expected = f"{request.url.scheme}://{request.url.netloc}"
    config = getattr(request.app.state, "auth_policy_config", {})
    trusted = config.get("trusted_origins") if isinstance(config, Mapping) else None
    allowed = {expected}
    if isinstance(trusted, (tuple, list)):
        allowed.update(str(item) for item in trusted)
    return supplied in allowed
