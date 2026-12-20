from fcntl import LOCK_EX, flock
from typing import Final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.indexers import (
    RUST_SCIP,
    BuildSources,
    FailedBuild,
    IndexPlan,
    IndexSource,
    indexer_pins,
    rust_source_version,
    stale,
)
from librarian.core.scip import IndexMeta
from librarian.shell.infrastructure.index import DependencyIndexes, IndexFiles
from tests.fakes import EMPTY_INDEX, CallLog, call

BUILT: Final = IndexMeta(
    commit="abc", files=FrozenList(), commands=FrozenList(("index",))
)
FAILED: Final = FailedBuild(commit="abc", commands=FrozenList(("index",)))


def _files(tmp_path: Path) -> IndexFiles:
    return IndexFiles(
        path=tmp_path / "index.scip",
        cache=DependencyIndexes(path=tmp_path / "deps"),
    )


def _source(
    commands: Iterable[str] = ("index",),
    changed: Iterable[str] | None = (),
    staged: Iterable[str] = (),
) -> IndexSource:
    return IndexSource(
        commands=FrozenList(commands),
        changed=FrozenList(changed) if changed is not None else None,
        staged=FrozenList(staged),
    )


def test_no_index_is_stale_when_an_indexer_can_build_one() -> None:
    assert stale(None, source=_source())


def test_nothing_is_stale_without_an_indexer() -> None:
    assert not stale(None, source=_source(commands=()))
    assert not stale(BUILT, source=_source(commands=(), changed=None))


def test_empty_index_without_indexed_changes_is_fresh() -> None:
    assert not BUILT.files
    assert not stale(BUILT, source=_source(changed=("README.md",)))


def test_index_from_an_unknown_commit_is_stale() -> None:
    assert stale(BUILT, source=_source(changed=None))


def test_indexed_file_changed_since_the_index_makes_it_stale() -> None:
    assert stale(BUILT, source=_source(changed=("README.md", "billing.py")))


def test_index_built_by_other_indexers_is_stale() -> None:
    assert stale(BUILT, source=_source(commands=("index", "other")))


def test_rust_index_metadata_from_before_source_coverage_is_stale() -> None:
    commands = FrozenList((RUST_SCIP,))
    old = IndexMeta(commit="abc", files=FrozenList(), commands=commands)
    current = IndexMeta(
        commit="abc",
        files=FrozenList(),
        commands=commands,
        rust_source_version=rust_source_version(commands),
        indexers=indexer_pins(commands),
    )
    source = _source(commands=commands)
    assert stale(old, source=source)
    assert not stale(current, source=source)


def test_staged_indexed_file_makes_index_stale() -> None:
    assert stale(BUILT, source=_source(staged=("README.md", "src/app.ts")))


def test_a_failed_build_waits_for_its_sources_or_indexers_to_change() -> None:
    assert not stale(FAILED, source=_source(changed=("README.md",)))
    assert stale(FAILED, source=_source(changed=("billing.py",)))
    assert stale(FAILED, source=_source(staged=("billing.py",)))
    assert stale(FAILED, source=_source(commands=("other",)))
    assert stale(FAILED, source=_source(changed=None))


def test_a_held_lock_starts_nothing(tmp_path: Path) -> None:
    files = _files(tmp_path)
    spawned = CallLog()

    def start_while_held() -> None:
        spawned.add("held")

    def start_after_release() -> None:
        spawned.add("free")

    with files.paths.lock_path.open("ab") as other:
        flock(other, LOCK_EX)
        assert not files.start(start_while_held)
    assert files.start(start_after_release)
    assert spawned.calls == FrozenList((call("free"),))


def test_a_build_that_finds_the_lock_held_builds_nothing(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    plan = IndexPlan(
        project="app",
        setup=FrozenList(),
        commands=FrozenList(("true",)),
        environment=None,
        tsconfig=None,
    )

    def snapshot() -> BuildSources:
        return BuildSources(commit="abc", sources=FrozenOrderedDict())

    with files.paths.lock_path.open("ab") as other:
        flock(other, LOCK_EX)
        assert (
            files.build(
                tmp_path,
                plan=plan,
                indexer=EMPTY_INDEX,
                snapshot=snapshot,
            )
            is None
        )
    assert not files.busy()
