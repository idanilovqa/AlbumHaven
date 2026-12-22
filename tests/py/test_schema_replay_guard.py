"""Only registered migration tests may drop the schemas and replay every migration (P9-CI-025-01)."""
from __future__ import annotations

import pytest

from tests.py import schema_replay_guard as guard

FILE = "tests/py/test_seeded.py"
_HELPERS = """
from tests.e2e.support import isolatedPostgres
drop = isolatedPostgres.drop_application_schemas

def fresh_database(url):
    drop(url)
    isolatedPostgres.prepare_isolated_database(url, url)
"""


def test_only_registered_tests_drop_the_application_schemas():
    errors = guard.registry_errors(guard.tests_that_drop_schemas(guard.repository_sources()), guard.load_registry())
    assert not errors, "\n".join(errors)


@pytest.mark.parametrize("source", [
    pytest.param("""
from tests.e2e.support import isolatedPostgres
def test_seeded(url):
    isolatedPostgres.drop_application_schemas(url)
    isolatedPostgres.prepare_isolated_database(url, url)
""", id="direct"),
    pytest.param("""
from tests.e2e.support import isolatedPostgres
def test_seeded(url):
    reset = isolatedPostgres.drop_application_schemas
    reset(url)
""", id="local-alias"),
    pytest.param("""
from tests.py.test_helpers import fresh_database as fresh
def test_seeded(url):
    fresh(url)
""", id="helper-of-another-module"),
    pytest.param("""
import pytest
from tests.py.test_helpers import drop
@pytest.fixture
def library(url):
    drop(url)
    yield url
def test_seeded(library):
    assert library
""", id="fixture"),
    pytest.param("""
import pytest
from tests.py.test_helpers import drop
@pytest.fixture(autouse=True)
def library(url):
    drop(url)
def test_seeded():
    pass
""", id="autouse-fixture"),
    pytest.param("""
import pytest
from tests.py.test_helpers import fresh_database
@pytest.mark.usefixtures("fresh_database")
def test_seeded():
    pass
""", id="named-fixture"),
    pytest.param("""
from tests.e2e.support import isolatedPostgres
def test_seeded(url):
    getattr(isolatedPostgres, "drop_application_schemas")(url)
""", id="getattr"),
    pytest.param("""
from tests.e2e.support import isolatedPostgres
def test_seeded(url, schema):
    with isolatedPostgres._connect(url) as connection:
        connection.execute("DROP  schema if exists private_copy, library cascade")
""", id="own-sql"),
    pytest.param("""
from tests.e2e.support import isolatedPostgres
RESET = "drop schema ops cascade"
def test_seeded(connection):
    connection.execute(RESET)
""", id="own-sql-constant"),
])
def test_a_seeded_replaying_test_fails_unless_registered(source):
    found = guard.tests_that_drop_schemas({FILE: source, "tests/py/test_helpers.py": _HELPERS})

    assert found == {FILE: {"test_seeded": guard.DROPS}}
    (error,) = guard.registry_errors(found, {})
    assert error.startswith(f"{FILE}::test_seeded drops the application schemas")
    assert guard.registry_errors(found, {FILE: {"reason": "Tests a migration.", "tests": ["test_seeded"]}}) == []


def test_a_test_on_the_shared_baseline_is_not_reported():
    source = '''
from tests.e2e.support import isolatedPostgres
def test_shared(url):
    """Never runs `drop schema`."""
    isolatedPostgres.reset_to_prepared_baseline(url, url)
    isolatedPostgres.prepare_isolated_database(url, url)
'''
    dedicated = """
def test_dedicated_cluster(connection):
    connection.execute("drop schema library cascade")
"""
    assert guard.tests_that_drop_schemas({
        FILE: source, "tests/py/test_dedicated.py": dedicated, "tests/py/test_helpers.py": _HELPERS}) == {}


_CONSTANTS = 'PRIVATE_SCHEMA = "private_copy"\nAPPLICATION_SCHEMA = "library"\n'


@pytest.mark.parametrize("statement", [
    '"drop schema private_copy cascade"',
    'f"drop schema if exists {OWN_SCHEMA} cascade"',
    'f"drop schema if exists {constants.PRIVATE_SCHEMA} cascade"',
    'f"drop schema {PRIVATE_SCHEMA}, {OWN_SCHEMA}"',
])
def test_dropping_a_private_schema_is_allowed(statement):
    assert _own_drop(statement) == {}


@pytest.mark.parametrize("statement", [
    *(f'"drop schema {schema} cascade"' for schema in guard.APPLICATION_SCHEMAS),
    'f"drop schema if exists {constants.APPLICATION_SCHEMA} cascade"',
    'f"drop schema {OWN_SCHEMA}, library"',
    '"drop schema private_copy; drop schema \\"app\\" cascade"',
])
def test_dropping_an_application_schema_is_caught(statement):
    assert _own_drop(statement) == {FILE: {"test_seeded": guard.DROPS}}


@pytest.mark.parametrize("statement", [
    'f"drop schema {schema} cascade"',
    '"drop schema " + schema',
    'sql.SQL("drop schema {} cascade").format(sql.Identifier(OWN_SCHEMA))',
    '"drop schema %s" % schema',
    'f"drop schema {constants.UNKNOWN} cascade"',
])
def test_a_drop_whose_schema_cannot_be_read_is_caught_and_says_so(statement):
    found = _own_drop(statement)

    assert found == {FILE: {"test_seeded": guard.UNCLEAR}}
    (error,) = guard.registry_errors(found, {})
    assert "schema name cannot be read statically" in error
    assert "literal or a module-level string constant" in error


def test_a_parameter_hides_the_module_constant_of_its_name():
    assert _own_drop('f"drop schema {OWN_SCHEMA} cascade"', parameters="connection, OWN_SCHEMA") == {
        FILE: {"test_seeded": guard.UNCLEAR}}


@pytest.mark.parametrize("schema, expected", [
    ("PRIVATE_SCHEMA", {}), ("APPLICATION_SCHEMA", {FILE: {"test_seeded": guard.DROPS}}),
    ("UNKNOWN", {FILE: {"test_seeded": guard.UNCLEAR}}),
])
def test_a_fixture_that_returns_an_imported_module_names_its_constants(schema, expected):
    source = f"""
import importlib
import pytest
from tests.e2e.support import isolatedPostgres
@pytest.fixture
def support():
    return importlib.import_module("seededSupport")
def test_seeded(connection, support):
    connection.execute(f"drop schema if exists {{support.{schema}}} cascade")
"""
    assert guard.tests_that_drop_schemas({FILE: source, "tests/e2e/support/seededSupport.py": _CONSTANTS}) == expected


def _own_drop(statement, parameters="connection, schema"):
    source = f"""
from psycopg import sql
from tests.e2e.support import isolatedPostgres
from tests.py import seeded_constants as constants
from tests.py.seeded_constants import PRIVATE_SCHEMA
OWN_SCHEMA = "own_copy"
def test_seeded({parameters}):
    connection.execute({statement})
"""
    return guard.tests_that_drop_schemas({FILE: source, "tests/py/seeded_constants.py": _CONSTANTS})


def test_a_stale_or_unexplained_registration_fails():
    errors = guard.registry_errors({}, {FILE: {"reason": " ", "tests": ["test_gone"]}})

    assert len(errors) == 2
    assert "test_gone is registered but no longer drops" in errors[0]
    assert "registered without a reason" in errors[1]


def test_the_scan_skips_only_modules_that_cannot_reach_a_drop(tmp_path, monkeypatch):
    modules = {"test_helpers": _HELPERS, "test_user": "from tests.py.test_helpers import fresh_database\n",
               "test_users_user": "from tests.py.test_user import fresh_database\n", "test_other": "import os\n"}
    (tmp_path / "tests" / "py").mkdir(parents=True)
    for name, source in modules.items():
        (tmp_path / "tests" / "py" / f"{name}.py").write_text(source, encoding="utf-8")
    monkeypatch.setattr(guard, "ROOT", tmp_path)

    assert list(guard.repository_sources()) == [
        f"tests/py/{name}.py" for name in ("test_helpers", "test_user", "test_users_user")]
