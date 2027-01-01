"""The supposed artist of a Loose Tracks entry whose files name none (loose_entry_artist)."""
from music_app.services.loose_entry_artist import load_supposed_artists

ROOT = "/fixture-music"
FOLDER = f"{ROOT}/Rock/Harbor Lanterns/1976 - Low Tide"
FIRST, SECOND = f"{FOLDER}/05. Broken.mp3", f"{FOLDER}/06. Broken Too.mp3"


class _Connection:
    def __init__(self, artists):
        self.artists, self.statements = artists, []

    def execute(self, sql, params):
        self.statements.append(params)
        return self

    def fetchall(self):
        return [{"paths": [FIRST, SECOND], "root_path": ROOT, "artists": self.artists}]


def test_the_folder_s_other_files_name_the_artist_where_they_agree():
    connection = _Connection(["Harbour Lanterns"])

    assert load_supposed_artists(connection, [FIRST, SECOND, FIRST, ""]) == {
        FIRST: "Harbour Lanterns", SECOND: "Harbour Lanterns"}
    assert connection.statements == [{"paths": [FIRST, SECOND]}], "one statement, each file asked once"


def test_files_of_two_artists_name_none_and_the_folder_name_is_not_asked():
    assert load_supposed_artists(_Connection(["Harbour Lanterns", "Other Band"]), [FIRST]) == {}


def test_without_other_files_the_folders_around_the_album_s_name_the_artist():
    assert load_supposed_artists(_Connection(None), [FIRST]) == {FIRST: "Harbor Lanterns", SECOND: "Harbor Lanterns"}
    # An album filed under no artist says nothing of its folder: the names are asked.
    assert load_supposed_artists(_Connection(["Various Artists", "Unknown Artist"]), [FIRST])[FIRST] == "Harbor Lanterns"


def test_no_file_asked_reads_nothing():
    connection = _Connection(["Harbour Lanterns"])

    assert load_supposed_artists(connection, []) == {} and connection.statements == []
