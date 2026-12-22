"""Find every test that drops the application schemas, so each one replays all migrations only on purpose.

A test that drops the schemas pays for a full migration replay, and conftest replays them again after it
(``restore_dropped_baselines``). ``isolatedPostgres.reset_to_prepared_baseline`` serves every other test. Only
a test whose subject is migration behavior may drop them, and the reviewed registry
``tests/ci/schema-replay-tests.json`` lists it by name with its file's reason.

Discovery is static. It follows the drop function through aliases, imports, helper functions and fixtures
(also autouse ones), and counts a ``drop schema`` statement of a test's own as a drop in a module that uses the
isolated database (a dedicated test cluster's small schema replays nothing). Any mention of the function inside
a test counts, so a monkeypatched name is listed too rather than missed.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / "tests" / "ci" / "schema-replay-tests.json"
DROP_FUNCTION = "drop_application_schemas"
_DROP_SQL = re.compile(r"\bdrop\s+schema\b", re.IGNORECASE)
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


class _Module:
    def __init__(self, source: str):
        self.tree = ast.parse(source)
        # Each function by its test id: "test_x", or "TestCase::test_x" inside a class.
        self.functions: dict[str, ast.AST] = {}
        for node in self.tree.body:
            if isinstance(node, _FUNCTIONS):
                self.functions[node.name] = node
            elif isinstance(node, ast.ClassDef):
                self.functions.update(
                    {f"{node.name}::{item.name}": item for item in node.body if isinstance(item, _FUNCTIONS)})
        self.mentions = {name: _mentioned(node) for name, node in self.functions.items()}
        self.autouse = {name for name, node in self.functions.items() if _is_autouse_fixture(node)}
        # ``alias = something.name`` and ``from module import name as alias``, wherever they stand.
        self.aliases: list[tuple[str, str]] = []
        self.imports: list[tuple[str, str, str]] = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, (ast.Name, ast.Attribute)):
                value = node.value.id if isinstance(node.value, ast.Name) else node.value.attr
                self.aliases += [(target.id, value) for target in node.targets if isinstance(target, ast.Name)]
            elif isinstance(node, ast.ImportFrom):
                source_module = (node.module or "").rsplit(".", 1)[-1]
                self.imports += [(alias.asname or alias.name, source_module, alias.name) for alias in node.names]
        # Names that reach a drop when mentioned in this module, and the functions that run one themselves.
        self.own_sql = {name for name, node in self.functions.items()
                        if "isolatedPostgres" in source and _runs_drop_sql(node)}
        self.dropping = {DROP_FUNCTION, *(name.rsplit("::", 1)[-1] for name in self.own_sql)}


def _mentioned(node: ast.AST) -> set[str]:
    """Every identifier, attribute, parameter (a fixture request) and whole-string name in the node."""
    names = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
        elif isinstance(child, ast.arg):
            names.add(child.arg)
        elif isinstance(child, ast.alias):
            names.add(child.name)
        elif isinstance(child, ast.Constant) and isinstance(child.value, str) and child.value.isidentifier():
            names.add(child.value)  # getattr, monkeypatch.setattr, usefixtures
    return names


def _runs_drop_sql(node: ast.AST) -> bool:
    documentation = {id(child.value) for child in ast.walk(node) if isinstance(child, ast.Expr)}
    return any(isinstance(child, ast.Constant) and isinstance(child.value, str) and id(child) not in documentation
               and _DROP_SQL.search(child.value) for child in ast.walk(node))


def _is_autouse_fixture(node: ast.AST) -> bool:
    return any(isinstance(decorator, ast.Call) and any(
        keyword.arg == "autouse" and not (isinstance(keyword.value, ast.Constant) and not keyword.value.value)
        for keyword in decorator.keywords) for decorator in node.decorator_list)


def tests_that_drop_schemas(sources: dict[str, str]) -> dict[str, list[str]]:
    """``{file: [test id, ...]}`` for ``sources``, ``{file: source}`` of modules that may import one another."""
    modules = {path: _Module(source) for path, source in sources.items()}
    by_name = {Path(path).stem: module for path, module in modules.items()}
    changed = True
    while changed:
        changed = False
        for module in modules.values():
            found = {name.rsplit("::", 1)[-1] for name, mentions in module.mentions.items() if mentions & module.dropping}
            found |= {alias for alias, value in module.aliases if value in module.dropping}
            found |= {alias for alias, source_module, name in module.imports
                      if name == DROP_FUNCTION or (source_module in by_name and name in by_name[source_module].dropping)}
            if not found <= module.dropping:
                module.dropping |= found
                changed = True
    dropping_tests = {}
    for path, module in modules.items():
        every_test = bool(module.autouse and {name.rsplit("::", 1)[-1] for name in module.autouse} & module.dropping)
        tests = [name for name in module.functions if name.rsplit("::", 1)[-1].startswith("test_")
                 and (every_test or name in module.own_sql or module.mentions[name] & module.dropping)]
        if tests:
            dropping_tests[path] = sorted(tests)
    return dropping_tests


def repository_sources() -> dict[str, str]:
    """The modules under tests/py that can reach a drop: they name it, or import from a module that can."""
    unread = {path: path.read_text(encoding="utf-8") for path in sorted((ROOT / "tests" / "py").glob("*.py"))
              if path.stem not in ("schema_replay_guard", "test_schema_replay_guard")}
    chosen: dict[str, str] = {}
    pattern = re.compile(rf"{DROP_FUNCTION}|{_DROP_SQL.pattern}", re.IGNORECASE)
    while found := {path: source for path, source in unread.items() if pattern.search(source)}:
        chosen.update({path.relative_to(ROOT).as_posix(): source for path, source in found.items()})
        unread = {path: source for path, source in unread.items() if path not in found}
        pattern = re.compile(rf"\b(?:{'|'.join(re.escape(path.stem) for path in found)})\s+import\b")
    return dict(sorted(chosen.items()))


def load_registry() -> dict[str, dict[str, object]]:
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def registry_errors(found: dict[str, list[str]], registry: dict[str, dict[str, object]]) -> list[str]:
    errors = []
    for path in sorted({*found, *registry}):
        entry = registry.get(path, {})
        registered = set(entry.get("tests", ()))
        for test in sorted(set(found.get(path, ())) - registered):
            errors.append(
                f"{path}::{test} drops the application schemas, so all migrations are replayed for it and again after "
                "it. Start from isolatedPostgres.reset_to_prepared_baseline, or, when migration behavior is its "
                f"subject, list it in {REGISTRY_PATH.relative_to(ROOT).as_posix()}.")
        for test in sorted(registered - set(found.get(path, ()))):
            errors.append(f"{path}::{test} is registered but no longer drops the application schemas: remove it.")
        if path in registry and not str(entry.get("reason") or "").strip():
            errors.append(f"{path} is registered without a reason.")
    return errors
