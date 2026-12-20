import json

import pytest

from tests.py import xdist_workers


def test_a_later_worker_takes_its_own_targets_and_evidence_file(tmp_path):
    (tmp_path / "gw2.json").write_text(json.dumps({"DATABASE_APP_URL": "postgresql://worker2"}), encoding="utf-8")
    environ = {
        "PYTEST_XDIST_WORKER": "gw2",
        "ALBUM_HAVEN_PYTEST_WORKER_ENV_DIR": str(tmp_path),
        "DATABASE_APP_URL": "postgresql://job",
        "BOUNDED_INTERACTION_EVIDENCE": str(tmp_path / "evidence.jsonl"),
    }

    xdist_workers.apply_worker_environment(environ)

    assert environ["DATABASE_APP_URL"] == "postgresql://worker2"
    assert environ["BOUNDED_INTERACTION_EVIDENCE"] == str(tmp_path / "evidence.jsonl.gw2")


def test_the_first_worker_keeps_the_job_targets(tmp_path):
    environ = {
        "PYTEST_XDIST_WORKER": "gw0",
        "ALBUM_HAVEN_PYTEST_WORKER_ENV_DIR": str(tmp_path),
        "DATABASE_APP_URL": "postgresql://job",
    }

    xdist_workers.apply_worker_environment(environ)

    assert environ["DATABASE_APP_URL"] == "postgresql://job"


def test_a_later_worker_without_targets_of_its_own_refuses_to_share_the_job_targets(tmp_path):
    environ = {"PYTEST_XDIST_WORKER": "gw1", "ALBUM_HAVEN_PYTEST_WORKER_ENV_DIR": str(tmp_path)}

    with pytest.raises(RuntimeError, match="no Postgres targets of its own"):
        xdist_workers.apply_worker_environment(environ)


def test_the_controller_merges_each_worker_evidence_file_once(tmp_path):
    evidence = tmp_path / "evidence.jsonl"
    evidence.write_text('{"id": "a"}\n', encoding="utf-8")
    (tmp_path / "evidence.jsonl.gw0").write_text('{"id": "b"}\n', encoding="utf-8")
    (tmp_path / "evidence.jsonl.gw1").write_text('{"id": "c"}\n', encoding="utf-8")

    xdist_workers.merge_worker_evidence({"BOUNDED_INTERACTION_EVIDENCE": str(evidence)})

    assert evidence.read_text(encoding="utf-8").splitlines() == ['{"id": "a"}', '{"id": "b"}', '{"id": "c"}']
    assert sorted(path.name for path in tmp_path.iterdir()) == ["evidence.jsonl"]
