"""DATA_DIR holds media and key material only: app data lives in Postgres rows.

`Config` names no file under DATA_DIR and no structured-data file setting, and every DATA_DIR
subdirectory is named by `data_directory(kind)`.
"""

from __future__ import annotations

import ast
from pathlib import Path
import re

import pytest

from config import Config, DataDirectory, data_directory

ROOT = Path(__file__).resolve().parents[2]
STRUCTURED_SUFFIXES = {".json", ".db", ".sqlite", ".pickle", ".csv"}
MEDIA_KINDS = {"previews", "cover_variants", "display_cover_cache", "loops", "loop_previews", "tls", "logs"}
DATA_DIR_NAME = re.compile(r"_?data_dir", re.I)


def _settings() -> dict[str, object]:
    return {name: value for name, value in vars(Config).items() if name.isupper() and not name.startswith("_")}


def _under(path: Path, directory: Path) -> bool:
    return path.resolve(strict=False).is_relative_to(directory.resolve(strict=False))


def test_config_names_no_file_under_data_dir():
    data_dir = Path(Config.DATA_DIR)
    found = sorted(
        name
        for name, value in _settings().items()
        if name != "DATA_DIR" and isinstance(value, (str, Path)) and str(value).strip()
        and _under(Path(str(value)), data_dir)
    )
    assert found == []


def test_no_path_setting_resolves_to_a_structured_data_file():
    found = sorted(
        name
        for name, value in _settings().items()
        if name.endswith("_PATH") and isinstance(value, (str, Path))
        and Path(str(value)).suffix.lower() in STRUCTURED_SUFFIXES
    )
    assert found == []


def test_data_directory_kinds_are_media_only():
    assert {kind.name.lower() for kind in DataDirectory} == MEDIA_KINDS
    assert all(not Path(kind.value).suffix for kind in DataDirectory)


def test_data_directory_names_each_kind_under_data_dir(tmp_path):
    for kind in DataDirectory:
        assert data_directory(kind, data_dir=tmp_path) == tmp_path / kind.value
    with pytest.raises(TypeError):
        data_directory("cover_search_cache.json", data_dir=tmp_path)


def _runtime_files() -> list[Path]:
    files = [ROOT / "app.py", ROOT / "config.py"]
    files += [
        path for path in sorted((ROOT / "music_app").rglob("*.py"))
        if "tests" not in path.relative_to(ROOT).parts and "__pycache__" not in path.parts
    ]
    return files


def _names_data_dir(node: ast.AST) -> bool:
    """The expression is DATA_DIR: `Config.DATA_DIR`, `config["DATA_DIR"]`, `config.get("DATA_DIR")`,
    or a name or attribute called `data_dir`."""
    for item in ast.walk(node):
        if isinstance(item, ast.Name) and DATA_DIR_NAME.fullmatch(item.id):
            return True
        if isinstance(item, ast.Attribute) and DATA_DIR_NAME.fullmatch(item.attr):
            return True
        if isinstance(item, ast.Constant) and item.value == "DATA_DIR":
            return True
    return False


def _data_dir_joins(tree: ast.Module) -> list[int]:
    helper = next((node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "data_directory"), None)
    skipped = {id(node) for node in ast.walk(helper)} if helper is not None else set()
    lines = set()
    for node in ast.walk(tree):
        if id(node) in skipped:
            continue
        joined = None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            joined = node.left
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "joinpath":
                joined = node.func.value
            elif node.func.attr == "join" and ast.unparse(node.func.value) == "os.path" and node.args:
                joined = node.args[0]
        if joined is not None and _names_data_dir(joined):
            lines.add(node.lineno)
    return sorted(lines)


def test_data_dir_subdirectories_come_only_from_data_directory():
    found = []
    for path in _runtime_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found += [f"{path.relative_to(ROOT).as_posix()}:{line}" for line in _data_dir_joins(tree)]
    assert found == []
