"""Which pytest tests read a clock, and so may check a time: read from their source, never by running them.

    python -I scripts/ci/python_clock_reads.py <checkout>   (stdin: a JSON array of tests, "tests/py/test_x.py::test_name")

Prints {test: reason or null}. A test's source is its own function and every function, class and fixture of tests/ it
names, directly or through another. Every read of a clock there counts, whatever it is for, with two exceptions:
  - one that only feeds a "<name>_ms" operation counter (`started = perf_counter()` and
    `counts.count("lock_wait_ms", perf_counter() - started)`): the interaction registry's budgets judge a counter, and
    the caller refuses an entry with a budget in ms;
  - a wall clock (`time.time()`, `datetime.now()`) written as data, such as a row's timestamp: never compared,
    subtracted from or by another time, nor returned.
A test whose source cannot be read has a reason too. Two shared modules are not followed: asgi_testing.py's watchdog
of a blocked event loop and bounded_interactions.py's counters are the harness of every contract, not one's own check.
"""

from __future__ import annotations

import ast
import functools
import json
import sys
from pathlib import Path

WALL_CLOCKS = {"time", "now", "utcnow"}
CLOCKS = {"time_ns", "monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns", "process_time",
          "process_time_ns", "thread_time", "thread_time_ns", "timeit"}
HARNESS = {"tests/py/asgi_testing.py", "tests/py/bounded_interactions.py"}
CONFTEST = "tests/py/conftest.py"
DEFINITIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


class Module:
    def __init__(self, root: Path, file: str):
        tree = ast.parse((root / file).read_text(encoding="utf-8"))
        self.definitions: dict[str, list[ast.AST]] = {}
        self.imported: dict[str, tuple[str, str | None]] = {}
        self.clock_names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, DEFINITIONS):
                self.definitions.setdefault(node.name, []).append(node)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("tests.") and alias.asname:
                        self.imported[alias.asname] = (f"{alias.name.replace('.', '/')}.py", None)
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    name = alias.asname or alias.name
                    if node.module == "time" and alias.name in CLOCKS | WALL_CLOCKS:
                        self.clock_names.add(name)
                    elif (node.module or "").startswith("tests."):
                        package = node.module.replace(".", "/")
                        is_module = (root / package / f"{alias.name}.py").is_file()
                        self.imported[name] = (f"{package}/{alias.name}.py", None) if is_module else (f"{package}.py", alias.name)


def is_clock(node: ast.AST, module: Module) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr in CLOCKS
    return isinstance(node, ast.Name) and node.id in module.clock_names


def is_wall_clock_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in WALL_CLOCKS


def is_moment(node: ast.AST) -> bool:
    """A wall-clock time itself, moved or formatted; not a row or a call that only holds one."""
    if isinstance(node, ast.BinOp):
        return is_moment(node.left) or is_moment(node.right)
    if isinstance(node, ast.IfExp):
        return is_moment(node.body) or is_moment(node.orelse)
    return is_wall_clock_call(node) or (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and is_moment(node.func.value))


def feeds_counter(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "count"
            and bool(node.args) and isinstance(node.args[0], ast.Constant) and str(node.args[0].value).endswith("_ms"))


def is_fixed(node: ast.AST) -> bool:
    """A constant or a timedelta: `now() - timedelta(days=1)` is a moment, not an elapsed time."""
    called = node.func if isinstance(node, ast.Call) else None
    return isinstance(node, ast.Constant) or getattr(called, "attr", getattr(called, "id", None)) == "timedelta"


def within(node: ast.AST, is_kind) -> set[int]:
    return {id(inner) for outer in ast.walk(node) if is_kind(outer) for inner in ast.walk(outer)}


def judges_time(node: ast.AST) -> bool:
    return (isinstance(node, (ast.Compare, ast.Return, ast.Lambda))
            or isinstance(node, ast.BinOp) and isinstance(node.op, ast.Sub) and not is_fixed(node.right))


def clock_line(definition: ast.AST, module: Module) -> int | None:
    """The first line of a definition that reads a clock for anything but an operation counter or a data value."""
    counted = within(definition, feeds_counter)
    judged = within(definition, judges_time)
    started: dict[str, int] = {}
    moments: dict[str, int] = {}
    harmless = set(counted)
    for node in ast.walk(definition):
        value = getattr(node, "value", None)
        if not isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) or value is None:
            continue
        names = [target.id for target in getattr(node, "targets", None) or [node.target] if isinstance(target, ast.Name)]
        if isinstance(value, ast.Call) and is_clock(value.func, module):
            started.update(dict.fromkeys(names, node.lineno))
            harmless.add(id(value.func))
        if is_moment(value):
            moments.update(dict.fromkeys(names, node.lineno))
    for node in ast.walk(definition):
        if is_clock(node, module) and id(node) not in harmless or is_wall_clock_call(node) and id(node) in judged:
            return node.lineno
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in started and id(node) not in counted:
                return started[node.id]
            if node.id in moments and id(node) in judged:
                return moments[node.id]
    return None


def main() -> None:
    root = Path(sys.argv[1])
    load = functools.cache(lambda file: Module(root, file))

    def reason(test: str) -> str | None:
        file, *_, name = test.split("::")
        pending: list[tuple[str, str]] = [(file, name)]
        seen: set[tuple[str, str]] = set()
        if name not in load(file).definitions:
            return "its source cannot be read"
        while pending:
            file, name = at = pending.pop()
            if at in seen or file in HARNESS:
                continue
            seen.add(at)
            module = load(file)
            if name in module.imported and module.imported[name][1]:
                pending.append(module.imported[name])
            if name not in module.definitions:
                if file != CONFTEST and name not in module.imported:
                    pending.append((CONFTEST, name))
                continue
            for definition in module.definitions[name]:
                line = clock_line(definition, module)
                if line is not None:
                    return f"it reads a clock ({file}:{line})"
                for node in ast.walk(definition):
                    if isinstance(node, ast.Name):
                        pending.append((file, node.id))
                    elif isinstance(node, ast.arg):
                        pending.append((file, node.arg))
                    elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isidentifier():
                        # usefixtures("name") and getfixturevalue("name")
                        pending.append((file, node.value))
                    elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                        target = module.imported.get(node.value.id)
                        if target and target[1] is None:
                            pending.append((target[0], node.attr))
        return None

    answers = {}
    for test in json.load(sys.stdin):
        try:
            answers[test] = reason(test)
        except (OSError, SyntaxError, ValueError) as error:
            answers[test] = f"its source cannot be read ({error})"
    json.dump(answers, sys.stdout)


if __name__ == "__main__":
    main()
