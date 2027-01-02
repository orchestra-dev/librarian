from os import environ
from pathlib import Path
from sys import prefix
from typing import Final

import pytest
from pygit2 import (
    Repository,
    Signature,
    discover_repository,
    init_repository,
)
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
from std.result import raised
from std.runtime import run
lazy from std.collections import OrderedMapping

from librarian.core import units
from librarian.core.indexers import SCIP_PYTHON
from librarian.core.units import EveryMutation, InFile, Mutant, Unit
from librarian.shell.application import Librarian
from librarian.shell.environment import VENV
from librarian.shell.infrastructure.index.commands import (
    SharedInstalls,
    indexer_cache,
)
from librarian.shell.infrastructure.shared.files import occupying
from librarian.shell.interfaces.library import Keys
from tests.support import (
    commit,
    entry,
    init,
    stage,
    symbol,
    tracked_file,
    write_file,
)
from tests.test_key_determinism import INTERFACE, LOCAL, MUTMUT, PYTEST
lazy from librarian.core.reaches import UnitKey

WHO: Final = Signature("fixture", "fixture@localhost", 0, 0)
BRANCH: Final = "main"
README: Final = "README.md"
INDEXERS: Final = "src/librarian/core/indexers.py"
COMMAND_FOR: Final = symbol(f"{INDEXERS}::command_for")
GRAPH_CORE: Final = "tests/test_graph_core.py"
SOURCES: Final = FrozenList(
    ".python-version",
    "pyproject.toml",
    "uv.lock",
    README,
    "src/librarian/__init__.py",
    "src/librarian/core/__init__.py",
    INDEXERS,
    "tests/__init__.py",
    GRAPH_CORE,
)
IN_UV: Final = "test_python_runs_in_the_uv_environment_only_beside_a_uv_lock"
CALLER: Final = symbol(f"{GRAPH_CORE}::{IN_UV}")
SIGNATURE: Final = "has_uv_lock: UvLockPresence,\n) -> str:"
WIDENED: Final = 'has_uv_lock: UvLockPresence,\n    lead: str = "",\n) -> str:'
BODY: Final = "return prefix + indexer.command + environment + tsconfig"
LED: Final = "return lead + prefix + indexer.command + environment + tsconfig"
MOVED: Final = FrozenOrderedDict[str, str](
    ("TZ", "Asia/Tokyo"), ("LIBRARIAN_FIXTURE", "moved")
)
KEPT: Final = FrozenOrderedDict[str, str](("TZ", "UTC"))
type Keyed = FrozenOrderedDict[str, UnitKey]


def _under_test() -> Repository:
    text = str(Path(__file__).parent)
    found = discover_repository(text)
    assert found is not None
    return Repository(found)


def _copied(clone: Path, *, repository: Repository) -> None:
    source = Path(repository.workdir)
    for path in SOURCES:
        assert path in repository.index
        target = clone / path
        target.parent.mkdir(parents=True, exist_ok=True)
        _ = target.write_bytes((source / path).read_bytes())


def _committed(clone: Path) -> Path:
    repository = init_repository(clone, initial_head=BRANCH)
    for path in SOURCES:
        repository.index.add(path)
    repository.index.write()
    _ = repository.create_commit(
        "HEAD", WHO, WHO, "checkout", repository.index.write_tree(), []
    )
    (clone / VENV).symlink_to(prefix, target_is_directory=True)
    return clone


def _kept(clone: Path) -> Path:
    _copied(clone, repository=_under_test())
    manifest = clone / "pyproject.toml"
    package, _, _ = manifest.read_text().partition("[tool.librarian]")
    _ = manifest.write_text(package)
    return _committed(clone)


def _moved(clone: Path, *, source: Path) -> Path:
    _copied(clone, repository=Repository(source))
    readme = clone / README
    _ = readme.write_text(f"{readme.read_text()}\nMoved.\n")
    _ = _committed(clone)
    write_file(clone, "scratch/untracked.py", "UNTRACKED = 1\n")
    return clone


def _replaced(text: str, *, old: str, new: str) -> str:
    assert text.count(old) == 1
    return text.replace(old, new)


def _widened(clone: Path) -> None:
    indexers = clone / INDEXERS
    widened = _replaced(indexers.read_text(), old=SIGNATURE, new=WIDENED)
    _ = indexers.write_text(_replaced(widened, old=BODY, new=LED))


def _environment(
    base: Path,
    name: str,
    *,
    extra: OrderedMapping[str, str],
) -> FrozenOrderedDict[str, str]:
    home = base / "homes" / name
    environment = FrozenOrderedDict(
        ("HOME", str(home)),
        ("XDG_CACHE_HOME", str(home / "cache")),
        *extra.items(),
    )
    shared = indexer_cache(environment)
    shared.parent.mkdir(parents=True)
    shared.symlink_to(indexer_cache(environ), target_is_directory=True)
    return environment


def _sample(keys: Keys) -> FrozenOrderedDict[str, Unit]:
    graph = keys.session.graph
    indexers = InFile(file=tracked_file(keys.tree, INDEXERS))
    return FrozenOrderedDict(
        ("lint", Unit(check=LOCAL, subject=indexers)),
        ("interface", Unit(check=INTERFACE, subject=indexers)),
        (
            "mutant",
            Unit(
                check=MUTMUT,
                subject=Mutant(
                    symbol=entry(graph.by_id, COMMAND_FOR),
                    mutation=EveryMutation(),
                ),
            ),
        ),
        (
            "case",
            Unit(
                check=PYTEST,
                subject=units.TestCase(
                    test=entry(graph.by_id, CALLER), case=None
                ),
            ),
        ),
    )


def _keyed(clone: Path, environment: OrderedMapping[str, str]) -> Keyed:
    librarian = Librarian.at(clone, environment=environment)
    assert librarian is not None
    keys = Keys.opened(librarian)
    assert isinstance(keys, Keys)
    sample = _sample(keys)
    found = keys.analysis.static_unit_keys(sample.values())
    return FrozenOrderedDict.of_pairs(
        (label, entry(found, unit)) for label, unit in sample.items()
    )


def _ensure_python_indexer() -> None:
    cache = indexer_cache(environ)
    cache.mkdir(parents=True, exist_ok=True)
    with occupying(cache / "python.lock"):
        _ = raised(SharedInstalls(path=cache).tool(SCIP_PYTHON) > run)


@record
class Checkout:
    clone: Path
    environment: FrozenOrderedDict[str, str]
    keys: Keyed


@pytest.fixture(scope="module")
def checkout(tmp_path_factory: pytest.TempPathFactory) -> Checkout:
    _ensure_python_indexer()
    base = tmp_path_factory.mktemp("librarian")
    clone = _kept(base / "kept" / "librarian")
    built = _environment(base, "kept", extra=KEPT)
    return Checkout(clone=clone, environment=built, keys=_keyed(clone, built))


@pytest.mark.slow
def test_librarian_keys_survive_an_empty_dependency_cache(
    tmp_path: Path,
    checkout: Checkout,
) -> None:
    reused = _keyed(checkout.clone, checkout.environment)
    bare = _keyed(checkout.clone, _environment(tmp_path, "bare", extra=KEPT))
    assert reused == checkout.keys
    assert bare == checkout.keys


@pytest.mark.slow
def test_librarian_keys_change_only_inside_their_supports(
    tmp_path: Path,
    checkout: Checkout,
) -> None:
    moved = _moved(tmp_path / "moved" / "renamed", source=checkout.clone)
    environment = _environment(tmp_path, "moved", extra=MOVED)
    before = _keyed(moved, environment)
    _widened(moved)
    after = _keyed(moved, environment)
    unchanged = FrozenOrderedSet.of(
        label for label, key in after.items() if checkout.keys.get(label) == key
    )
    assert before == checkout.keys
    assert all(isinstance(key, str) for key in checkout.keys.values())
    assert not unchanged


def _billing_key(root: Path, *, test_name: str) -> str:
    application = Librarian.at(root, environment=FrozenOrderedDict[str, str]())
    assert application is not None
    keys = Keys.opened(application)
    assert isinstance(keys, Keys)
    graph = keys.session.graph
    assert symbol("rates.py::Rate.cents") in FrozenOrderedSet.of(
        edge.dst for edge in graph.uses.get(symbol("billing.py::bill"), ())
    )
    test = entry(graph.by_id, symbol(f"{test_name}::test_bill"))
    unit = Unit(check=PYTEST, subject=units.TestCase(test=test, case=None))
    key = entry(keys.analysis.static_unit_keys((unit,)), unit)
    assert isinstance(key, str)
    return key


@pytest.mark.slow
@pytest.mark.parametrize(
    ("manifest", "test_name", "library"),
    FrozenList(
        ("pyproject.toml", "test_billing.py", "lib"),
        ("part/pyproject.toml", "part/test_billing.py", "../lib"),
    ),
)
def test_the_static_key_follows_a_method_returned_through_a_declared_root(
    tmp_path: Path,
    manifest: str,
    test_name: str,
    library: str,
) -> None:
    write_file(
        tmp_path, manifest, f'[tool.pytest]\npythonpath = ["{library}"]\n'
    )
    write_file(
        tmp_path,
        "lib/basket.py",
        "from rates import Rate\n\ndef rate() -> Rate:\n    return Rate()\n",
    )
    write_file(
        tmp_path,
        "billing.py",
        "from basket import rate\n\ndef bill() -> int:\n    return rate().cents()\n",
    )
    write_file(
        tmp_path,
        test_name,
        "from billing import bill\n\ndef test_bill() -> None:\n    assert bill() == 4\n",
    )
    method = "class Rate:\n    def cents(self) -> int:\n        return 4\n"
    rates = tmp_path / "rates.py"
    _ = rates.write_text(method)
    init(tmp_path)
    stage(tmp_path)
    commit(tmp_path, "billing")
    _ensure_python_indexer()
    initial = _billing_key(tmp_path, test_name=test_name)
    _ = rates.write_text(method.replace("return 4", "return 9"))
    assert _billing_key(tmp_path, test_name=test_name) != initial
    _ = rates.write_text(method)
    assert _billing_key(tmp_path, test_name=test_name) == initial
