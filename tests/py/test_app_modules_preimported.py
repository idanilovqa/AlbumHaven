"""Every music_app module is imported before the first test (conftest.py, _import_every_app_module_first).

So no module is imported for the first time while a test has a name replaced: monkeypatch restores the module
it replaced the name on, never a second module that bound the replacement by name at its import.
"""

import os
import pkgutil
import subprocess
import sys
from pathlib import Path

import music_app
from tests.py import pytest_shards

PROBE = Path(__file__).with_name("preimport_leak_probe.py")


def test_every_app_module_is_imported_before_a_test_runs():
    names = [module.name for module in pkgutil.walk_packages(music_app.__path__, "music_app.")]
    assert len(names) > 300, "the walk must see the application's modules"
    assert [name for name in names if name not in sys.modules] == []


def test_a_module_first_wanted_under_a_patch_does_not_keep_the_replacement():
    # A child process, so the module is not already imported by an earlier test of this one, and so a red
    # result leaves nothing behind here. It runs the probe whichever shard this test is in: with the shard
    # selection inherited, a shard that does not own the probe's file deselects it and nothing is checked.
    environment = {name: value for name, value in os.environ.items() if name != pytest_shards.SHARD_ENV}
    result = subprocess.run(
        [sys.executable, "-m", "pytest", str(PROBE), "-q", "-p", "no:cacheprovider", "-p", "no:xdist"],
        cwd=Path(__file__).resolve().parents[2], env=environment,
        capture_output=True, text=True, timeout=300, check=False,
    )
    assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-2000:]
    assert "1 passed" in result.stdout, result.stdout[-3000:]
