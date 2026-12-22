"""The bounded-interaction discovery gives one answer for one source tree, whatever Python's hash seed is."""
import json
import os
import subprocess
import sys
from pathlib import Path

DISCOVERY = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "bounded_interaction_discovery.py"
SERVICE = '''
import os


def open_values():
    return os.listdir("a")


def read_values():
    return open_values()


def restore_values():
    return open_values()


def write_values():
    return open_values()


def reconcile(read_physical_values, restore_physical_values, write_physical_values):
    read_physical_values()
    restore_physical_values()
    write_physical_values()
'''
ROUTES = '''
from fastapi import APIRouter

from music_app.services.values import read_values, reconcile, restore_values, write_values

router = APIRouter()


@router.get("/values")
def values():
    reconcile(
        restore_physical_values=lambda: restore_values(),
        write_physical_values=lambda: write_values(),
        read_physical_values=lambda: read_values(),
    )
'''


def test_the_hash_seed_never_changes_the_discovery(tmp_path):
    # Each run of Python draws its own seed. A set of the parameters a function calls was walked in that seed's
    # order, so the path reported to a hazard changed between runs of the same commit.
    for relative, source in {"music_app/routes/values_routes.py": ROUTES, "music_app/services/values.py": SERVICE}.items():
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source, encoding="utf-8")

    answers = {
        subprocess.run(
            [sys.executable, str(DISCOVERY), "--root", str(tmp_path), "--analysis"],
            env={**os.environ, "PYTHONHASHSEED": str(seed)}, capture_output=True, text=True, check=True,
        ).stdout
        for seed in range(8)
    }

    assert any(hazard["via"] for answer in answers for hazard in json.loads(answer)["hazards"])
    assert len(answers) == 1
