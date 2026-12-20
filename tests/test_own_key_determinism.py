from os import environ, fspath
from pathlib import Path
from sys import prefix
from typing import Final
lazy from collections.abc import Iterable

import pytest
from pygit2 import (
    IndexEntry,
    Repository,
    Signature,
    discover_repository,
    init_repository,
)
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core import units
from librarian.core.units import EveryMutation, InFile, Mutant, Unit
from librarian.shell.application import Librarian
from librarian.shell.environment import VENV
from librarian.shell.infrastructure.index import indexer_cache
from librarian.shell.interfaces.library import Keys
from tests.support import entry, symbol, tracked_file, write_file
from tests.test_key_determinism import INTERFACE, LOCAL, MUTMUT, PYTEST
lazy from librarian.core.reaches import UnitKey

WHO: Final = Signature("fixture", "fixture@localhost", 0, 0)
BRANCH: Final = "main"
README: Final = "README.md"
INDEXERS: Final = "src/librarian/core/indexers.py"
COMMAND_FOR: Final = symbol(f"{INDEXERS}::command_for")
GRAPH_CORE: Final = "tests/test_graph_core.py"
IN_UV: Final = "test_python_runs_in_the_uv_environment_only_beside_a_uv_lock"
CALLER: Final = symbol(f"{GRAPH_CORE}::{IN_UV}")
SIGNATURE: Final = "has_uv_lock: UvLockPresence,\n) -> str:"
WIDENED: Final = 'has_uv_lock: UvLockPresence,\n    lead: str = "",\n) -> str:'
BODY: Final = "return prefix + indexer.command + environment + tsconfig"
LED: Final = "return lead + prefix + indexer.command + environment + tsconfig"
MOVED: Final = FrozenOrderedDict[str, str]((
    ("TZ", "Asia/Tokyo"),
    ("LIBRARIAN_FIXTURE", "moved"),
))
KEPT: Final = FrozenOrderedDict[str, str]((("TZ", "UTC"),))
type Keyed = FrozenOrderedDict[str, UnitKey]


def _under_test() -> Repository:
    found = discover_repository(str(Path(__file__).parent))
    assert found is not None
    return Repository(found)


def _present(
    source: Path, *, entries: Iterable[object]
) -> OrderedSequence[str]:
    return FrozenList(
        path
        for each in entries
        if isinstance(each, IndexEntry)
        and (source / (path := fspath(each.path))).is_file()
    )


def _copied(clone: Path, *, repository: Repository) -> OrderedSequence[str]:
    source = Path(repository.workdir)
    paths = _present(source, entries=repository.index)
    for path in paths:
        target = clone / path
        target.parent.mkdir(parents=True, exist_ok=True)
        _ = target.write_bytes((source / path).read_bytes())
    return paths


def _committed(clone: Path, *, paths: Iterable[str]) -> Path:
    repository = init_repository(clone, initial_head=BRANCH)
    for path in paths:
        repository.index.add(path)
    repository.index.write()
    _ = repository.create_commit(
        "HEAD", WHO, WHO, "checkout", repository.index.write_tree(), []
    )
    (clone / VENV).symlink_to(prefix, target_is_directory=True)
    return clone


def _kept(clone: Path) -> Path:
    return _committed(clone, paths=_copied(clone, repository=_under_test()))


def _moved(clone: Path, *, source: Path) -> Path:
    paths = _copied(clone, repository=Repository(source))
    readme = clone / README
    _ = readme.write_text(f"{readme.read_text()}\nMoved.\n")
    _ = _committed(clone, paths=paths)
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
    base: Path, name: str, *, extra: OrderedMapping[str, str]
) -> FrozenOrderedDict[str, str]:
    home = base / "homes" / name
    environment = FrozenOrderedDict((
        ("HOME", str(home)),
        ("XDG_CACHE_HOME", str(home / "cache")),
        *extra.items(),
    ))
    shared = indexer_cache(environment)
    shared.parent.mkdir(parents=True)
    shared.symlink_to(indexer_cache(environ), target_is_directory=True)
    return environment


def _sample(keys: Keys) -> FrozenOrderedDict[str, Unit]:
    graph = keys.session.graph
    indexers = InFile(file=tracked_file(keys.tree, INDEXERS))
    return FrozenOrderedDict((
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
    ))


def _keyed(clone: Path, environment: OrderedMapping[str, str]) -> Keyed:
    librarian = Librarian.at(clone, environment=environment)
    assert librarian is not None
    keys = Keys.opened(librarian)
    assert isinstance(keys, Keys)
    sample = _sample(keys)
    found = keys.analysis.static_unit_keys(sample.values())
    return FrozenOrderedDict(
        (label, entry(found, unit)) for label, unit in sample.items()
    )


@pytest.mark.slow
def test_librarian_keys_change_only_inside_their_supports(
    tmp_path: Path,
) -> None:
    clone = _kept(tmp_path / "kept" / "librarian")
    moved = _moved(tmp_path / "moved" / "renamed", source=clone)
    built = _environment(tmp_path, "kept", extra=KEPT)
    kept = _keyed(clone, built)
    reused = _keyed(clone, built)
    bare = _keyed(clone, _environment(tmp_path, "bare", extra=KEPT))
    environment = _environment(tmp_path, "moved", extra=MOVED)
    before = _keyed(moved, environment)
    _widened(moved)
    after = _keyed(moved, environment)
    unchanged = FrozenOrderedSet(
        label for label, key in after.items() if kept.get(label) == key
    )
    assert reused == kept
    assert bare == kept
    assert before == kept
    assert all(isinstance(key, str) for key in kept.values())
    assert not unchanged
