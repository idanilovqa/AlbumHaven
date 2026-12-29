"""The app, and each module of the tag save, the comparison and the look up queue, loads in a process that has loaded
nothing before: they use each other, and a circle of top-level imports stops the app from starting. First by name, so
a run says so before anything else."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
APP = """
import pathlib, sys
import pytest
from tests.py.asgi_testing import create_test_asgi_app
early = sorted(name for name in sys.modules if name.startswith("music_app"))
assert not early, f"loaded before the app itself: {early}"
with pytest.MonkeyPatch.context() as patch:
    assert create_test_asgi_app(pathlib.Path(sys.argv[1]), patch).routes
"""


def _run(code, *arguments):
    done = subprocess.run([sys.executable, "-c", code, *arguments], cwd=ROOT, capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]


def test_the_app_is_made_in_a_fresh_process(tmp_path):
    _run(APP, str(tmp_path))


@pytest.mark.parametrize("module", [
    "library_browse_postgres", "musicbrainz_corrections_postgres", "musicbrainz_lookup_queue_postgres",
    "musicbrainz_tag_edit_choice", "tag_edit_intents_postgres",
])
def test_a_module_loads_with_none_of_the_others_loaded_before_it(module):
    _run(f"import music_app.services.{module}")
