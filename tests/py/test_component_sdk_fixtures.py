"""Every scripted reply in a component SDK fixture has the shape its route really answers with, and a replayed bug fits."""

import json
import runpy
from pathlib import Path

import pytest

from music_app.services.allowed_actions import AllowedActions
from music_app.services.log_history import HistoryScope
from music_app.services.log_history_postgres import LogHistoryPostgresAdapter

FIXTURES = Path(__file__).resolve().parents[1] / "components" / "sdk" / "fixtures"


class _LogHistoryRows:
    """The rows behind a page, for the real adapter to read and serialize."""

    def __init__(self, items):
        self._items = items
        self._result = []

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        return False

    def execute(self, sql, _params=()):
        if "from ops.log_history_heads" in sql:
            self._result = [{"revision": 7, "retention_epoch": 0, "token_secret": "component-fixture"}]
        elif "with visible as" in sql:
            self._result = [{"payload": item} for item in self._items]
        else:
            self._result = []
        return self

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return self._result


def _log_history_page(body):
    """GET /utilities/log-history (utilities_log_history in api_read_asgi_routes.py)."""
    adapter = LogHistoryPostgresAdapter(
        {"ALBUM_HAVEN_APP_DATABASE_URL": "component-fixture"}, connect=lambda _url: _LogHistoryRows(body["items"]),
    )
    page = adapter.page(scope=HistoryScope(library_id=1, account_id=1, origin_kind="request"), query=None)
    actions = AllowedActions(keys=tuple(body["allowed_actions"])).as_payload()
    # The snapshot is a signed token: only its presence is part of the shape.
    return {"ok": True, **page, "snapshot": body["snapshot"], "allowed_actions": actions}


# The app declares no response models, so each contract runs the production serializer over the fixture's own data.
CONTRACTS = {"log-history-page": _log_history_page}

REPLIES = [
    pytest.param(reply, id=f"{path.parent.name}/{path.stem}-{reply['method']}-{reply['path']}")
    for path in sorted(FIXTURES.rglob("*.json"))
    for reply in json.loads(path.read_text(encoding="utf-8")).get("responses", [])
]


@pytest.mark.parametrize("reply", REPLIES)
def test_a_scripted_reply_matches_what_its_route_answers(reply):
    assert reply.get("contract") in CONTRACTS, "name the reply's contract and add it to CONTRACTS"
    assert reply["body"] == CONTRACTS[reply["contract"]](reply["body"])


def test_a_drifted_reply_is_caught():
    body = json.loads((FIXTURES / "Button" / "relation-retry.json").read_text(encoding="utf-8"))["responses"][0]["body"]
    renamed = {**body, "items": [{**body["items"][0], "can_retry": True}]}
    assert renamed != _log_history_page(renamed)
    without_cursor = {key: value for key, value in body.items() if key != "next_cursor"}
    assert without_cursor != _log_history_page(without_cursor)


def test_a_recorded_regression_whose_code_has_moved_is_refused():
    with_regression = runpy.run_path(str(FIXTURES.parent / "fixture-server.py"), run_name="component_sdk_server")["with_regression"]
    entry = {"id": "HR-X", "edits": [{"file": "a.css", "find": "one\ntwo", "replace": ""}]}
    assert with_regression(entry, lambda _name: "zero\r\none\r\ntwo\r\n") == {"a.css": "zero\r\n\r\n"}
    for text in ("nothing", "one\ntwo one\ntwo"):
        with pytest.raises(ValueError, match="Record the regression again"):
            with_regression(entry, lambda _name, text=text: text)
