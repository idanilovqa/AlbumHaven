"""Find every test that drops the application schemas, so each one replays all migrations only on purpose.

A test that drops the schemas pays for a full migration replay, and conftest replays them again after it
(``restore_dropped_baselines``). ``isolatedPostgres.reset_to_prepared_baseline`` serves every other test. Only
a test whose subject is migration behavior may drop them, and the reviewed registry
``tests/ci/schema-replay-tests.json`` lists it by name with its file's reason.

Discovery is static. It follows the drop function through aliases, imports, helper functions and fixtures
(also autouse ones), and counts a ``drop schema`` statement of a module that uses the isolated database (a
dedicated test cluster's small schema replays nothing) when it names an application schema. A private schema of
a test's own is no replay. A name is read from a literal or from a string constant of this or an imported
module; a drop whose schema cannot be read that way counts as well. Any mention of the function inside a test
counts, so a monkeypatched name is listed too rather than missed.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

from tests.e2e.support.isolatedPostgres import _APPLICATION_SCHEMAS as APPLICATION_SCHEMAS

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / "tests" / "ci" / "schema-replay-tests.json"
DROP_FUNCTION = "drop_application_schemas"
_DROP_SQL = re.compile(r"\bdrop\s+schema\b", re.IGNORECASE)
_DROPPED_SCHEMAS = re.compile(
    r"\bdrop\s+schema\b(?:\s+if\s+exists\b)?([^;]*?)(?:\b(?:cascade|restrict)\b|;|$)", re.IGNORECASE)
_UNREADABLE = "\0"  # stands in SQL text for a value the guard cannot read
DROPS = "drops the application schemas"
UNCLEAR = "runs a `drop schema` whose schema name cannot be read statically"
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


class _Module:
    def __init__(self, source: str, sources: dict[str, str]):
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
        # What each function, or module-level SQL constant, drops itself.
        self.own_drops: dict[str, str] = {}
        if "isolatedPostgres" in source and _DROP_SQL.search(source):
            constants = _readable_constants(self.tree, sources)
            modules = {name: _module_constants(imported, sources) for name, node in self.functions.items()
                       if (imported := _returned_module(node))}
            for name, node in self.functions.items():
                parameters = {child.arg for child in ast.walk(node) if isinstance(child, ast.arg)}
                assigned = {child.id for child in ast.walk(node)
                            if isinstance(child, ast.Name) and not isinstance(child.ctx, ast.Load)}
                # What the function binds itself hides the module's names. Of its parameters, one named after a
                # fixture of this module that returns an imported module is known.
                readable = {key: value for key, value in constants.items()
                            if key.split(".", 1)[0] not in parameters | assigned}
                for fixture in modules.keys() & parameters - assigned:
                    readable.update({f"{fixture}.{key}": value for key, value in modules[fixture].items()})
                self.own_drops[name] = _dropped(node, readable)
            for node in self.tree.body:
                if isinstance(node, ast.Assign):
                    self.own_drops.update({target.id: _dropped(node, constants) for target in node.targets
                                           if isinstance(target, ast.Name)})


def _string_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level names assigned once, to a string literal."""
    assigned = [(target.id, node.value) for node in ast.walk(tree) if isinstance(node, (ast.Assign, ast.AnnAssign))
                for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
                if isinstance(target, ast.Name)]
    names = [name for name, _value in assigned]
    return {name: value.value for name, value in assigned if names.count(name) == 1
            and isinstance(value, ast.Constant) and isinstance(value.value, str)}


def _module_constants(dotted: str, sources: dict[str, str]) -> dict[str, str]:
    """The string constants of a repository module, named from the root or, as the E2E support modules name one
    another, from tests/e2e/support."""
    for path in (dotted.replace(".", "/") + ".py", f"tests/e2e/support/{dotted}.py"):
        source = sources.get(path)
        if source is None and (ROOT / path).is_file():
            source = (ROOT / path).read_text(encoding="utf-8")
        if source is not None:
            return _string_constants(ast.parse(source))
    return {}


def _returned_module(function: ast.AST) -> str:
    """The module named by a function whose only return is ``importlib.import_module("name")``, else ""."""
    returned = [child.value for child in ast.walk(function) if isinstance(child, ast.Return)]
    if len(returned) == 1 and isinstance(returned[0], ast.Call) and len(returned[0].args) == 1 \
            and ast.unparse(returned[0].func) == "importlib.import_module" \
            and isinstance(returned[0].args[0], ast.Constant):
        return str(returned[0].args[0].value)
    return ""


def _readable_constants(tree: ast.Module, sources: dict[str, str]) -> dict[str, str]:
    """The string constants code of this module can name: ``NAME``, and ``alias.NAME`` of an imported module."""
    constants = _string_constants(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            exported = _module_constants(node.module, sources)
            for alias in node.names:
                name = alias.asname or alias.name
                if alias.name in exported:
                    constants[name] = exported[alias.name]
                constants.update({f"{name}.{key}": value
                                  for key, value in _module_constants(f"{node.module}.{alias.name}", sources).items()})
        elif isinstance(node, ast.Import):
            for alias in node.names:
                constants.update({f"{alias.asname or alias.name}.{key}": value
                                  for key, value in _module_constants(alias.name, sources).items()})
    return constants


def _dropped(node: ast.AST, constants: dict[str, str]) -> str:
    """``DROPS``, ``UNCLEAR`` or "" for the ``drop schema`` statements written in the node."""
    documentation = {id(child.value) for child in ast.walk(node) if isinstance(child, ast.Expr)}
    interpolated = [child for child in ast.walk(node) if isinstance(child, ast.JoinedStr)]
    parts = {id(part) for text in interpolated for part in ast.walk(text) if part is not text}
    texts = ["".join(
        part.value if isinstance(part, ast.Constant) else constants.get(ast.unparse(part.value), _UNREADABLE)
        for part in text.values) for text in interpolated]
    texts += [child.value for child in ast.walk(node) if isinstance(child, ast.Constant)
              and isinstance(child.value, str) and id(child) not in documentation | parts]
    found = ""
    for text in texts:
        for match in _DROPPED_SCHEMAS.finditer(text):
            schemas = [name.strip().strip('"').lower() for name in match.group(1).split(",")]
            if set(schemas) & set(APPLICATION_SCHEMAS):
                return DROPS
            if not all(re.fullmatch(r"[a-z_]\w*", name) for name in schemas):
                found = UNCLEAR
    return found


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


def _is_autouse_fixture(node: ast.AST) -> bool:
    return any(isinstance(decorator, ast.Call) and any(
        keyword.arg == "autouse" and not (isinstance(keyword.value, ast.Constant) and not keyword.value.value)
        for keyword in decorator.keywords) for decorator in node.decorator_list)


def tests_that_drop_schemas(sources: dict[str, str]) -> dict[str, dict[str, str]]:
    """``{file: {test id: DROPS or UNCLEAR}}`` for ``sources``, ``{file: source}`` of modules that may import
    one another."""
    modules = {path: _Module(source, sources) for path, source in sources.items()}
    reaching = _tests_reaching(modules, {DROPS, UNCLEAR})
    certain = _tests_reaching(modules, {DROPS})
    return {path: {test: DROPS if test in certain.get(path, ()) else UNCLEAR for test in tests}
            for path, tests in reaching.items()}


def _tests_reaching(modules: dict[str, _Module], kinds: set[str]) -> dict[str, list[str]]:
    by_name = {Path(path).stem: path for path in modules}
    # The names that reach a drop of these kinds when mentioned in each module.
    dropping = {path: {DROP_FUNCTION, *(name.rsplit("::", 1)[-1] for name, kind in module.own_drops.items()
                                        if kind in kinds)} for path, module in modules.items()}
    changed = True
    while changed:
        changed = False
        for path, module in modules.items():
            names = dropping[path]
            found = {name.rsplit("::", 1)[-1] for name, mentions in module.mentions.items() if mentions & names}
            found |= {alias for alias, value in module.aliases if value in names}
            found |= {alias for alias, source_module, name in module.imports
                      if name == DROP_FUNCTION or name in dropping.get(by_name.get(source_module), ())}
            if not found <= names:
                names |= found
                changed = True
    tests = {}
    for path, module in modules.items():
        every_test = bool({name.rsplit("::", 1)[-1] for name in module.autouse} & dropping[path])
        tests[path] = sorted(
            name for name in module.functions if name.rsplit("::", 1)[-1].startswith("test_")
            and (every_test or module.own_drops.get(name) in kinds or module.mentions[name] & dropping[path]))
    return {path: names for path, names in tests.items() if names}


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


def registry_errors(found: dict[str, dict[str, str]], registry: dict[str, dict[str, object]]) -> list[str]:
    errors = []
    for path in sorted({*found, *registry}):
        entry = registry.get(path, {})
        registered = set(entry.get("tests", ()))
        for test in sorted(set(found.get(path, ())) - registered):
            why = found[path][test]
            advice = (
                "Name a private schema with a literal or a module-level string constant."
                if why == UNCLEAR else
                "All migrations are replayed for it and again after it: start from "
                "isolatedPostgres.reset_to_prepared_baseline."
            )
            errors.append(
                f"{path}::{test} {why}. {advice} When migration behavior is its subject, list it in "
                f"{REGISTRY_PATH.relative_to(ROOT).as_posix()}.")
        for test in sorted(registered - set(found.get(path, ()))):
            errors.append(f"{path}::{test} is registered but no longer drops the application schemas: remove it.")
        if path in registry and not str(entry.get("reason") or "").strip():
            errors.append(f"{path} is registered without a reason.")
    return errors
