from typing import Final

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)

from librarian.core.edges import Edge, EdgeKind, Evidence
from librarian.core.fixtures import (
    Fixture,
    FixtureRequest,
    fixture_edges,
    fixture_sites,
)
from librarian.core.python_tests import suite_reach
from librarian.core.tree import RepoPath, file_tree
from tests.support import repo_path, source_of, symbol

FIXTURE: Final = b"""\
import pytest


@pytest.fixture
def repo():
    return 1
"""
TEST: Final = b"""\
def test_reads(repo, other: int, flag=True):
    assert repo
"""
SAME_MODULE: Final = b"""\
from pytest import fixture


@fixture(scope="module")
def repo():
    return 2


def test_reads(repo):
    assert repo
"""

OVERRIDE: Final = b"""\
import pytest


@pytest.fixture
def repo(repo, tmp_path):
    return repo
"""
REQUESTING: Final = b"""\
import pytest


@pytest.fixture
def repo():
    return 1


@pytest.fixture
def invoice(repo, request):
    return repo
"""
MODULE_OVERRIDE: Final = b"""\
import pytest


@pytest.fixture
def repo(repo):
    return repo


def test_reads(repo):
    assert repo
"""
CYCLE: Final = b"""\
import pytest


@pytest.fixture
def first(second):
    return second


@pytest.fixture
def second(first):
    return first
"""


def _edges(sources: OrderedMapping[str, bytes]) -> OrderedSequence[Edge]:
    sites = FrozenList(
        fixture_sites(source_of(path, source=source))
        for path, source in sources.items()
    )
    tree = file_tree(FrozenList(repo_path(path) for path in sources))
    return fixture_edges(
        FrozenList(request for site in sites for request in site.requests),
        fixtures=FrozenList(
            fixture for site in sites for fixture in site.fixtures
        ),
        tree=tree,
    )


def _use(requester: str, fixture: str) -> Edge:
    found = symbol(requester)
    return Edge(
        src=found,
        dst=symbol(fixture),
        kind=EdgeKind.CALL,
        path=found.path,
        evidence=Evidence.FIXTURE,
    )


def test_sites_name_fixtures_and_the_parameters_of_tests() -> None:
    path = repo_path("tests/a/test_x.py")
    requester = symbol("tests/a/test_x.py::test_reads")
    source = source_of(str(path), source=SAME_MODULE)
    assert fixture_sites(source).fixtures == (
        FrozenList((
            Fixture(id=symbol("tests/a/test_x.py::repo"), name="repo"),
        ))
    )
    parsed_source = source_of(str(path), source=TEST)
    assert fixture_sites(parsed_source).requests == FrozenList((
        FixtureRequest(requester=requester, name="repo"),
        FixtureRequest(requester=requester, name="other"),
        FixtureRequest(requester=requester, name="flag"),
    ))


def test_a_parameter_uses_the_fixture_in_the_nearest_conftest() -> None:
    assert _edges(
        FrozenOrderedDict((
            ("tests/conftest.py", FIXTURE),
            ("tests/a/conftest.py", FIXTURE),
            ("tests/a/test_x.py", TEST),
            ("tests/b/conftest.py", FIXTURE),
        ))
    ) == FrozenList((
        _use("tests/a/test_x.py::test_reads", "tests/a/conftest.py::repo"),
    ))


def test_a_fixture_in_the_same_module_wins_over_a_conftest() -> None:
    assert _edges(
        FrozenOrderedDict((
            ("tests/conftest.py", FIXTURE),
            ("tests/a/test_x.py", SAME_MODULE),
        ))
    ) == FrozenList((
        _use("tests/a/test_x.py::test_reads", "tests/a/test_x.py::repo"),
    ))


def test_a_parameter_without_a_fixture_uses_nothing() -> None:
    assert not _edges(FrozenOrderedDict((("tests/a/test_x.py", TEST),)))


def test_a_fixture_uses_the_fixtures_its_parameters_name() -> None:
    assert _edges(
        FrozenOrderedDict((("tests/conftest.py", REQUESTING),))
    ) == FrozenList((
        _use("tests/conftest.py::invoice", "tests/conftest.py::repo"),
    ))


def test_a_module_override_uses_the_nearest_conftest_fixture() -> None:
    edges = _edges(
        FrozenOrderedDict((
            ("tests/conftest.py", FIXTURE),
            ("tests/a/conftest.py", FIXTURE),
            ("tests/a/test_x.py", MODULE_OVERRIDE),
        ))
    )
    assert FrozenOrderedSet(edges) == FrozenOrderedSet((
        _use("tests/a/test_x.py::repo", "tests/a/conftest.py::repo"),
        _use("tests/a/test_x.py::test_reads", "tests/a/test_x.py::repo"),
    ))


def test_a_conftest_override_uses_the_conftest_above_it() -> None:
    edges = _edges(
        FrozenOrderedDict((
            ("tests/conftest.py", FIXTURE),
            ("tests/a/conftest.py", OVERRIDE),
            ("tests/a/test_x.py", TEST),
        ))
    )
    assert FrozenOrderedSet(edges) == FrozenOrderedSet((
        _use("tests/a/conftest.py::repo", "tests/conftest.py::repo"),
        _use("tests/a/test_x.py::test_reads", "tests/a/conftest.py::repo"),
    ))


def test_fixtures_that_request_each_other_link_once_each_way() -> None:
    edges = _edges(FrozenOrderedDict((("tests/conftest.py", CYCLE),)))
    assert FrozenOrderedSet(edges) == FrozenOrderedSet((
        _use("tests/conftest.py::first", "tests/conftest.py::second"),
        _use("tests/conftest.py::second", "tests/conftest.py::first"),
    ))


def test_suite_routes_follow_only_requested_helpers_and_stop_at_cycles() -> (
    None
):
    suite = repo_path("tests/test_shop.py")
    excluded = repo_path("tests/test_live.py")
    store = repo_path("src/shop/store.py")
    mail = repo_path("src/shop/mail.py")
    sources = FrozenOrderedDict[RepoPath, str]((
        (suite, "def test_shop(shop): pass\n"),
        (excluded, "from shop import mail\n"),
        (
            repo_path("tests/conftest.py"),
            (
                "import pytest\nlazy from shop import store, mail\n"
                "@pytest.fixture\ndef shop(): return connect()\n"
                "def connect(): return shop() or store.open()\n"
                "@pytest.fixture\ndef unused(): return mail.send()\n"
            ),
        ),
        (store, ""),
        (mail, ""),
    ))
    (reach,) = suite_reach(
        sources,
        targets=FrozenOrderedSet((store, mail)),
        excluded=FrozenOrderedSet((excluded,)),
    )
    assert reach.suite == suite
    (route,) = reach.routes
    assert FrozenList(map(str, route)) == (
        "tests/test_shop.py::<toplevel>",
        "tests/test_shop.py::test_shop",
        "tests/conftest.py::shop",
        "tests/conftest.py::connect",
        "src/shop/store.py::<toplevel>",
    )
