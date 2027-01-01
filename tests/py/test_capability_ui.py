"""Server projection and pre-paint visibility contracts for the current shell."""
from types import SimpleNamespace

from music_app.services.capabilities import capability_keys_for_roles
from music_app.services.capability_ui import UI_ACTIONS, build_capability_ui, is_current_library_owner
from music_app.services.current_actor import ActorState, CapabilityGrant, CurrentActor, LibraryRelationship
from music_app.services.policy import PolicyContext, RequestOrigin
from music_app.services.policy_evaluator import PolicyEvaluator
from music_app.template_environment import create_template_environment


def projection(roles, surface="private_web", bootstrap=False, primary_owner=False):
    actor = CurrentActor(
        state=ActorState.ACTIVE, account_id=7, session_id=8,
        is_bootstrap_owner=bootstrap, current_library_id=23 if primary_owner else None,
        library_relationships=(LibraryRelationship(23, "owner", True),) if primary_owner else (),
        capability_grants=tuple(CapabilityGrant(key, "library", 23) for key in capability_keys_for_roles(roles)),
    )
    evaluator = PolicyEvaluator()
    allowed = {}
    for action in UI_ACTIONS:
        context = PolicyContext.build(
            actor=actor, action=action, library_id=23, target_account_id=7,
            deployment_mode="self_hosted", request_origin=RequestOrigin("network", "test"),
            client_surface_class=surface,
        )
        if evaluator.evaluate(context).decision.allowed:
            allowed[action] = True
    return build_capability_ui(allowed, surface)


def test_viewer_has_appearance_but_no_audio_or_privileged_tabs():
    value = projection(["viewer"])
    assert value["allowed_actions"]["account.self.appearance.read"] is True
    assert ".play-track-button" in value["denied_selectors"]
    assert "appearance" not in value["denied_tabs"]
    assert {"problematic-files", "rules", "loops"} <= set(value["denied_tabs"])


def test_listener_keeps_playback_without_loops_problems_or_rules():
    value = projection(["listener"])
    assert ".play-track-button" not in value["denied_selectors"]
    assert ".global-player" not in value["denied_selectors"]
    assert {"problematic-files", "rules", "loops"} <= set(value["denied_tabs"])


def test_musician_keeps_practice_but_mobile_cannot_create():
    desktop = projection(["musician"])
    mobile = projection(["musician"], "mobile")
    assert "loops" not in desktop["denied_tabs"]
    assert "loops" not in mobile["denied_tabs"]
    assert "[data-playback-control-loop-actions]" not in desktop["denied_selectors"]
    assert "[data-playback-control-loop-actions]" in mobile["denied_selectors"]


def test_tv_limits_bootstrap_owner_and_admin_too():
    value = projection(["owner", "admin"], "tv", bootstrap=True)
    assert "loops" in value["denied_tabs"]
    assert "#track-modal-edit-tags" in value["denied_selectors"]
    assert "[data-remove-missing-album]" in value["denied_selectors"]
    assert 'a[href="/admin/members"]' in value["denied_selectors"]
    assert ".play-track-button" not in value["denied_selectors"]


def test_rendref_desktop_projection_only_hides_unimplemented_move():
    value = projection(["owner", "admin"], bootstrap=True, primary_owner=True)
    assert set(value["denied_selectors"]) == {
        "[data-move-problematic-album]",
        '[data-required-action="library.albums.move"]',
        '[data-album-card-action="move_to_library"]',
        '[data-album-card-action="move_to_hoard"]',
    }
    assert value["denied_tabs"] == []


def test_the_owners_web_projection_shows_moving_files_without_the_administrator_role():
    for surface in ("private_web", "desktop"):
        value = projection(["owner"], surface, primary_owner=True)
        assert '[data-required-action="library.files.move"]' not in value["denied_selectors"], surface
    for surface in ("mobile", "tv"):
        value = projection(["owner"], surface, primary_owner=True)
        assert '[data-required-action="library.files.move"]' in value["denied_selectors"], surface


def test_template_serializes_policy_and_hides_denied_controls_before_scripts():
    environment = create_template_environment()
    value = projection(["viewer"])
    rendered = environment.get_template("partials/capability-bootstrap.html").render(
        request=SimpleNamespace(state=SimpleNamespace(capability_ui=value)),
        runtime_asset_version="test-version",
    )
    assert 'id="capability-bootstrap"' in rendered
    assert '.play-track-button' in rendered
    assert '[data-utility-tab="problematic-files"]' in rendered
    assert 'display: none !important' in rendered
    assert rendered.index('id="capability-visibility"') < rendered.index('src="/static/js/capability-ui.js')


def test_unknown_and_false_decisions_are_not_exposed_as_permissions():
    value = build_capability_ui({"library.media.read": False}, "private_web")
    assert ".play-track-button" in value["denied_selectors"]
    assert "appearance" in value["denied_tabs"]


def test_current_library_owner_fact_matches_only_the_active_library():
    actor = CurrentActor(
        state=ActorState.ACTIVE,
        account_id=7,
        current_library_id=23,
        library_relationships=(
            LibraryRelationship(22, "owner", True),
            LibraryRelationship(23, "member", False),
        ),
    )
    assert is_current_library_owner(actor) is False
    owner = CurrentActor(
        state=ActorState.ACTIVE,
        account_id=7,
        current_library_id=23,
        library_relationships=(LibraryRelationship(23, "owner", True),),
    )
    assert is_current_library_owner(owner) is True
    assert build_capability_ui({}, "private_web", current_library_owner=True)[
        "current_library_owner"
    ] is True


def test_tv_never_edits_covers_but_keeps_lookup():
    # Owner 2026-11-17: covers are not edited on TV, even by the owner.
    value = projection(["owner", "admin"], "tv", bootstrap=True)
    selectors = {".cover-lookup-manual-add", "[data-select-local-cover]", "[data-select-pasted-cover]",
                 "[data-save-cover-lookup-remote]", "[data-delete-local-cover]",
                 "[data-choose-cover-lookup-files]", "[data-add-cover-lookup-remote]",
                 "[data-fetch-problematic-cover]", '[data-status-action="fetch-covers"]'}
    assert selectors <= set(value["denied_selectors"])
    assert value["allowed_actions"]["library.covers.lookup"] is True
    for action in ("library.covers.write", "library.covers.upload", "library.covers.link",
                   "library.covers.delete", "library.covers.fetch", "library.covers.fetch.cancel"):
        assert value["allowed_actions"].get(action) is not True, action
    desktop = projection(["owner", "admin"], bootstrap=True)
    assert not selectors.intersection(desktop["denied_selectors"])


def test_gallery_actions_follow_folder_and_version_permissions():
    selectors = {
        '[data-album-card-action="open-explorer"]',
        '[data-album-card-action="mark-version"]',
    }
    assert selectors <= set(projection(["viewer"])["denied_selectors"])
    assert not selectors.intersection(projection(["owner"])["denied_selectors"])


def test_the_page_tells_the_album_menu_who_may_edit_an_albums_musicbrainz_id():
    # The menu builds its entry from the page's own list of rights: an action the list lacks is never offered.
    assert "library.album_identity.edit" in UI_ACTIONS


def test_album_fast_cover_fetch_follows_cover_lookup_permission():
    selectors = {"[data-track-modal-fast-cover-fetch]", "[data-open-track-modal-fetch-cover]"}
    for role in ("viewer", "listener", "musician", "admin"):
        assert selectors <= set(projection([role])["denied_selectors"])
    for surface in ("private_web", "mobile", "tv"):
        assert not selectors.intersection(projection(["owner"], surface)["denied_selectors"])


def test_duplicate_folder_actions_share_open_location_policy_without_hiding_files_tabs():
    selector = '[data-open-track-modal-duplicate-folder]'
    assert selector in projection(['viewer'])['denied_selectors']
    for surface in ('private_web', 'mobile', 'tv'):
        value = build_capability_ui({'library.files.open_location': False}, surface)
        assert selector in value['denied_selectors']
        assert '[data-track-duplicate-source-index]' not in value['denied_selectors']
    desktop = projection(['owner'])
    assert desktop['allowed_actions']['library.files.open_location'] is True
    assert selector not in desktop['denied_selectors']


def test_offline_read_only_hides_every_permitted_write_but_no_read():
    # IAR-005: a copy shown while the server is unreachable hides the account's write controls
    # through the same projection as denied ones; reads and playback stay.
    value = projection(["owner", "admin"], bootstrap=True)
    read_only = set(value["read_only_selectors"])
    assert {"#track-modal-edit-tags", "[data-open-tag-editor]", "[data-delete-local-cover]",
            '[data-status-action="full-rescan"]', '[data-required-action="library.files.edit_tags"]'} <= read_only
    assert ".play-track-button" not in read_only
    assert "[data-open-track-problematic]" not in read_only
    assert '[data-required-action="library.browse.read"]' not in read_only
    # A write the account cannot do is already denied, never listed twice.
    assert not read_only & set(value["denied_selectors"])
    assert not set(projection(["viewer"])["read_only_selectors"]) & {"#track-modal-edit-tags", "[data-open-tag-editor]"}


def test_every_action_the_page_asks_about_is_answered():
    """An action missing from UI_ACTIONS reads as denied for everyone, the owner included (2026-12-28)."""
    import re
    from pathlib import Path

    runtime = Path(__file__).resolve().parents[2] / "music_app" / "static" / "js" / "runtime"
    asked = {}
    for path in runtime.glob("*.js"):
        source = path.read_text(encoding="utf-8-sig")
        for action in re.findall(r"""allows(?:\?\.)?\(\s*['"]([a-z_]+(?:\.[a-z_]+)+)['"]""", source):
            asked.setdefault(action, path.name)
    # saved-lists.js puts these names together from its kinds.
    for kind in ("playlists", "album_tops"):
        for action in ("create", "manage", "items.manage"):
            asked[f"library.{kind}.{action}"] = "saved-lists.js"
    assert "integration.local_playlists.analyze" in asked
    assert {action: name for action, name in asked.items() if action not in UI_ACTIONS} == {}


def test_owner_may_make_edit_and_import_lists_and_a_listener_may_not():
    actions = [f"library.{kind}.{action}" for kind in ("playlists", "album_tops")
               for action in ("create", "manage", "items.manage")] + ["integration.local_playlists.analyze"]
    owner = projection(["owner"])["allowed_actions"]
    listener = projection(["listener"])["allowed_actions"]
    assert [action for action in actions if owner.get(action) is not True] == []
    assert [action for action in actions if listener.get(action)] == []
