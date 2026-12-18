import io

from scripts import refresh_musicbrainz_genres


class Catalog:
    def __init__(self, error=None):
        self.error = error
        self.calls = []

    def refresh(self, client, *, now, progress, batch_size):
        self.calls.append((client, batch_size))
        if self.error:
            raise self.error
        progress({"phase": "genres", "done": 2232, "total": 2232})
        progress({"phase": "tags", "done": 1932, "total": 1932})
        progress({"phase": "done", "done": 1932, "total": 1932})
        return {"genres": 2232, "tags": 1932}


ENVIRON = {"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://app:secret@localhost/db",
           "MUSICBRAINZ_BASE_URL": "http://mirror.test/ws/2"}


def test_command_refreshes_the_list_and_reclassifies_tags_printing_progress_only():
    stdout = io.StringIO()
    catalog = Catalog()
    clients = []

    exit_code = refresh_musicbrainz_genres.main(
        ["--batch-size", "200"], environ=ENVIRON, stdout=stdout, stderr=io.StringIO(),
        catalog_factory=lambda config: catalog, client_factory=lambda config: clients.append(config) or "client")

    assert exit_code == 0
    assert catalog.calls == [("client", 200)]
    assert clients[0]["MUSICBRAINZ_BASE_URL"] == "http://mirror.test/ws/2"
    assert stdout.getvalue() == (
        "genres: 2232 of 2232\n"
        "tags: 1932 of 1932\n"
        "Stored 2232 MusicBrainz genres and classified 1932 tags.\n")
    assert "secret" not in stdout.getvalue()


def test_command_reports_failure_without_secret_values():
    stderr = io.StringIO()

    exit_code = refresh_musicbrainz_genres.main(
        [], environ=ENVIRON, stdout=io.StringIO(), stderr=stderr,
        catalog_factory=lambda config: Catalog(error=RuntimeError("secret")), client_factory=lambda config: "client")

    assert exit_code == 1
    assert stderr.getvalue() == "MusicBrainz genre refresh failed: RuntimeError.\n"
