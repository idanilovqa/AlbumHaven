"""Each module of the tag save, the comparison and the look up queue loads whichever is imported first: they use each
other, and a circle of top-level imports stops the app from starting."""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("module", [
    "library_browse_postgres", "musicbrainz_corrections_postgres", "musicbrainz_lookup_queue_postgres",
    "musicbrainz_tag_edit_choice", "tag_edit_intents_postgres",
])
def test_a_module_loads_with_none_of_the_others_loaded_before_it(module):
    done = subprocess.run([sys.executable, "-c", f"import music_app.services.{module}"], cwd=ROOT, capture_output=True,
                          text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-2000:]
