"""The command that carries paid answers about covers between databases. No database: its calls are faked."""
from __future__ import annotations

import json

import pytest

from scripts import cover_answers as command

KINDS = ("picture", "pair", "web_search")


@pytest.fixture(autouse=True)
def _database(monkeypatch):
    monkeypatch.setenv("ALBUM_HAVEN_APP_DATABASE_URL", "postgresql://unused")


def test_what_is_exported_is_what_is_imported_page_by_page_and_nothing_begins_to_wait(tmp_path, monkeypatch):
    answers = {kind: [{"kind": kind, "album_key": f"{kind} {number}"} for number in range(501 if kind == "pair" else 1)] for kind in KINDS}
    monkeypatch.setattr(command, "export_cover_answers", lambda _config, _library, kind, *, after, limit: (
        answers[kind][after:after + limit], after + limit))
    findings = {kind: [{"kind": kind, "url": f"{kind} {number}"} for number in range(501 if kind == "edition_picture" else 1)] for kind in command.FINDINGS}
    monkeypatch.setattr(command, "export_cover_findings", lambda _config, _library, kind, *, after, limit: (
        findings[kind][after or 0:(after or 0) + limit], (after or 0) + limit))
    read = {json.dumps(row) for rows in findings.values() for row in rows}
    monkeypatch.setattr(command, "import_cover_findings", lambda _config, _library, page: (
        sum(json.dumps(row) in read for row in page), read.difference_update(map(json.dumps, page)))[0])
    monkeypatch.setattr(command, "queue_existing_cover_checks", lambda _config: pytest.fail("no album waits because of an import"))
    known, pages, said = set(), [], []

    def store(_config, library, page):
        assert library == 3
        pages.append(len(page))
        new = {row["album_key"] for row in page} - known
        known.update(new)
        return len(new)

    monkeypatch.setattr(command, "import_cover_answers", store)
    file = tmp_path / "answers.jsonl"
    command.main(["export", str(file), "--library", "3"], say=said.append)
    assert [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()] == [
        *(row for rows in findings.values() for row in rows), *(row for kind in KINDS for row in answers[kind])]
    for taken in (1007, 0):  # The second time nothing is new.
        command.main(["import", str(file), "--library", "3"], say=said.append)
        assert said[-1] == f"Read 1007 of 1007 answers and findings: {taken} taken over, {1007 - taken} known here already or about albums that are not here."
    assert sum(pages) == 503 * 2 and max(pages) <= 500 and len([line for line in said if line.startswith("Read")]) == 6
    with pytest.raises(FileExistsError):
        command.main(["export", str(file), "--library", "3"], say=said.append)


def test_the_look_at_existing_covers_is_a_step_of_its_own(monkeypatch):
    said = []
    monkeypatch.setattr(command, "queue_existing_cover_checks", lambda _config: 7)
    command.main(["look"], say=said.append)
    assert said == ["7 existing covers now wait for their look."]
    with pytest.raises(SystemExit):
        command.main(["import"], say=said.append)


@pytest.mark.parametrize("arguments, apply, second", [
    (["doubts"], False, "About the certain release's own front cover, to drop with --apply: 3."),
    (["doubts", "--apply"], True, "About the certain release's own front cover, dropped: 3.")])
def test_stored_doubts_are_read_again_and_only_counted_unless_told_to_apply(monkeypatch, arguments, apply, second):
    asked, said = [], []

    def reread(config, *, apply):
        asked.append((config["ALBUM_HAVEN_APP_DATABASE_URL"], apply))
        return {"looked_at": 9, "dropped": 3, "albums_changed": 2 if apply else 0, "left": 6, "words_without_reference": 4,
                "albums_with_words_without_reference": 2}

    monkeypatch.setattr(command, "reread_stored_doubts", reread)
    monkeypatch.setattr(command, "queue_existing_cover_checks", lambda _config: pytest.fail("no album waits because of it"))
    assert command.main(arguments, say=said.append) == 0
    # Counts only: no album and no title is printed.
    assert asked == [("postgresql://unused", apply)] and said == [
        "Stored doubts looked at: 9.", second, f"Albums whose shown state changed with it: {2 if apply else 0}.", "Left: 6.",
        "Of those left, resting on words with no front stored for the album's certain release: 4 in 2 albums."]


def test_an_answer_made_with_a_discogs_picture_is_left_out_of_an_import_and_its_picture_is_kept(tmp_path, monkeypatch):
    from PIL import Image

    from music_app.services.picture_signature import picture_signature

    def signature(colour):
        image = Image.new("RGB", (64, 64), colour)
        image.paste("white", (0, 0, 32, 20 + len(colour)))
        image.save(tmp_path / f"{colour}.png")
        return picture_signature(tmp_path / f"{colour}.png")

    theirs, other, third = signature("red"), signature("navy"), signature("darkgreen")
    rows = [
        {"kind": "release_picture", "album_key": "a", "source": "discogs", "url": "https://i.discogs.com/a.jpg", "signature": theirs, "by_id": None},
        {"kind": "release_picture", "album_key": "a", "source": "deezer", "url": "https://images.example/a.jpg", "signature": other, "by_id": None},
        {"kind": "release_picture", "album_key": "b", "source": "discogs", "url": "https://i.discogs.com/b.jpg", "signature": theirs, "by_id": "discogs_release"},
        {"kind": "picture", "album_key": "a", "signature": theirs},   # About the picture itself.
        {"kind": "picture", "album_key": "a", "signature": other},    # About another picture of the album: kept.
        {"kind": "picture", "album_key": "b", "signature": third},    # With the Discogs release's picture as a reference.
        {"kind": "pair", "album_key": "a", "first_signature": other, "second_signature": theirs},
        {"kind": "pair", "album_key": "a", "first_signature": other, "second_signature": third},
        {"kind": "picture", "album_key": "c", "signature": theirs},   # Another album, which has no Discogs picture.
    ]
    file = tmp_path / "answers.jsonl"
    file.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    findings, answers, said = [], [], []
    monkeypatch.setattr(command, "import_cover_findings", lambda _config, _library, page: findings.extend(page) or len(page))
    monkeypatch.setattr(command, "import_cover_answers", lambda _config, _library, page: answers.extend(page) or len(page))

    command.main(["import", str(file), "--library", "3"], say=said.append)

    assert findings == rows[:3] and answers == [rows[4], rows[7], rows[8]]
    assert said[-1] == "3 answers made with a picture from Discogs were left out."
