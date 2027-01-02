"""The covers a joined album shows when its own and its bonus album's were both chosen in the app."""
import base64

from music_app.services.album_bonus_join_covers import _covers, joined_covers
from music_app.services.artbox_same_picture import path_key

FRONT, BACK, THIRD, FOURTH = ({"kind": "local", "path": f"/music/Orrin Vale/{name}.jpg"}
                              for name in ("Glasswork/front", "Glasswork Live/front", "Glasswork Live/back",
                                           "Glasswork Live/inlay"))


def _signature(shade: int, width: int = 600, height: int = 600) -> str:
    return f"v1:{width}:{height}:{base64.b64encode(bytes([shade]) * (16 * 16 * 3)).decode('ascii')}"


def _paths(covers):
    return [cover["path"] for cover in covers]


def test_two_chosen_covers_that_differ_are_both_shown_the_main_album_s_first():
    shown = joined_covers([FRONT], [BACK], {})
    assert _paths(shown) == [FRONT["path"], BACK["path"]]
    assert len({cover["selection_id"] for cover in shown}) == 2


def test_the_same_file_or_the_same_picture_in_two_files_is_one_cover():
    assert joined_covers([FRONT], [dict(FRONT)], {}) is None
    same = {path_key(FRONT["path"]): _signature(40), path_key(BACK["path"]): _signature(41)}
    assert joined_covers([FRONT], [BACK], same) is None
    other = {path_key(FRONT["path"]): _signature(40), path_key(BACK["path"]): _signature(200)}
    assert _paths(joined_covers([FRONT], [BACK], other)) == [FRONT["path"], BACK["path"]]
    # A file without a stored signature is another picture: no file is opened to compare.
    assert _paths(joined_covers([FRONT], [BACK], {path_key(FRONT["path"]): _signature(40)})) == [
        FRONT["path"], BACK["path"]]


def test_saved_covers_keep_their_order_and_ids_and_no_more_than_three_are_shown():
    main = [{**FRONT, "selection_id": "one"}, {**THIRD, "selection_id": "two"}]
    shown = joined_covers(main, [{**BACK, "selection_id": "theirs"}, {**FOURTH, "selection_id": "more"}], {})
    assert _paths(shown) == [FRONT["path"], THIRD["path"], BACK["path"]]
    assert [cover["selection_id"] for cover in shown[:2]] == ["one", "two"]
    assert shown[2]["selection_id"] not in {"one", "two", "theirs"}
    assert joined_covers(main + [{**BACK, "selection_id": "three"}], [FOURTH], {}) is None


def test_an_album_s_covers_are_its_saved_selection_else_its_one_cover():
    assert _covers(FRONT["path"], {"cover_selection_origin": "user"}) == [FRONT]
    saved = {"selected_covers": [{**BACK, "selection_id": "one"}], "selected_covers_revision": 2}
    assert _covers(FRONT["path"], saved) == saved["selected_covers"]
    remote = _covers(None, {"remote_cover_url": "https://covers.example/front.jpg"})
    assert remote == [{"kind": "remote", "url": "https://covers.example/front.jpg"}]
    assert _covers(None, {}) == []
    # What cannot be read is left alone.
    assert _covers("front.jpg", {}) == []
    assert joined_covers([], [BACK], {}) is None
