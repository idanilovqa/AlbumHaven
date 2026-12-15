"""Give each pytest-xdist worker its own Postgres targets and its own evidence file.

CI provisions, for every worker after the first, a template copy of the isolated
database, a template copy of the pristine contract database and a disposable
cluster for the dedicated empty-database tests, and writes that worker's
environment to ``<ALBUM_HAVEN_PYTEST_WORKER_ENV_DIR>/<worker>.json``. The first
worker (gw0) keeps the job's own targets, so no two workers share a database.
"""
from __future__ import annotations

import json
import os
from collections.abc import MutableMapping
from pathlib import Path

WORKER_ENV = "PYTEST_XDIST_WORKER"
WORKER_ENV_DIR = "ALBUM_HAVEN_PYTEST_WORKER_ENV_DIR"
EVIDENCE_ENV = "BOUNDED_INTERACTION_EVIDENCE"
FIRST_WORKER = "gw0"


def apply_worker_environment(environ: MutableMapping[str, str] = os.environ) -> None:
    """In a worker: point the Postgres variables at the worker's own targets."""
    worker = environ.get(WORKER_ENV, "").strip()
    if not worker:
        return
    directory = environ.get(WORKER_ENV_DIR, "").strip()
    if directory and worker != FIRST_WORKER:
        path = Path(directory) / f"{worker}.json"
        if not path.is_file():
            raise RuntimeError(f"{path} is missing: pytest worker {worker} has no Postgres targets of its own.")
        environ.update(json.loads(path.read_text(encoding="utf-8")))
    evidence = environ.get(EVIDENCE_ENV, "").strip()
    if evidence:
        # Appends from several processes to one file can interleave; the controller merges these.
        environ[EVIDENCE_ENV] = f"{evidence}.{worker}"


def merge_worker_evidence(environ: MutableMapping[str, str] = os.environ) -> None:
    """In the controller, after the workers finish: append each worker's evidence to the job's file."""
    if environ.get(WORKER_ENV, "").strip():
        return
    evidence = environ.get(EVIDENCE_ENV, "").strip()
    if not evidence:
        return
    target = Path(evidence)
    parts = sorted(target.parent.glob(f"{target.name}.gw*"))
    if not parts:
        return
    with target.open("a", encoding="utf-8") as merged:
        for part in parts:
            merged.write(part.read_text(encoding="utf-8"))
            part.unlink()
