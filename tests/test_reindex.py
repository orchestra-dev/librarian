from fcntl import LOCK_EX, flock
from typing import Final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, to

from librarian.core.incremental import (
    AnalysisEnvironment,
    analysis_identity,
    covers_inputs,
)
from librarian.core.indexers import (
    RUST_SCIP,
    BuildSources,
    FailedBuild,
    IndexPlan,
    IndexSource,
    detected,
    given,
    indexer_pins,
    stale,
)
from librarian.core.scip import IndexMeta
from librarian.shell.infrastructure.index.store import (
    AnalysisStore,
    BuildRequest,
    DependencyIndexes,
    IndexFiles,
    busy,
    started,
)
from tests import index_builds
from tests.calls import CallLog, call
from tests.indexer import EMPTY_INDEX
from tests.support import repo_path

BUILT: Final[IndexMeta] = IndexMeta(
    commit="abc", files=FrozenList(), commands=FrozenList("index")
)
FAILED: Final = FailedBuild(commit="abc", commands=FrozenList("index"))
ENVIRONMENT: Final = AnalysisEnvironment(
    location="/repo", version="1", parser=None, python=b"", mounted=b""
)


def test_a_missing_planned_source_does_not_match_an_empty_module() -> None:
    plan = detected(FrozenList("app.py"), project="app")
    missing = BuildSources(commit=None, sources=FrozenOrderedDict())
    empty = amend(
        missing, to(BuildSources, sources=FrozenOrderedDict(("app.py", b"")))
    )
    absent = analysis_identity(plan, taken=missing, environment=ENVIRONMENT)
    present = analysis_identity(plan, taken=empty, environment=ENVIRONMENT)
    assert absent is not None
    assert present is not None
    assert absent.context == present.context
    assert absent.exact != present.exact
    assert not covers_inputs(BUILT, plan=plan, taken=missing)


def test_import_order_changes_the_analysis_context_and_retained_index() -> None:
    taken = BuildSources(commit=None, sources=FrozenOrderedDict())
    roots = FrozenList(repo_path("app"), repo_path("vendor"))
    input_detected = detected(FrozenList("test_app.py"), project="app")
    plan = amend(
        input_detected,
        to(
            IndexPlan,
            python_roots=roots,
        ),
    )
    python_roots = FrozenList.of(reversed(roots))
    reordered = amend(plan, to(IndexPlan, python_roots=python_roots))
    first = analysis_identity(plan, taken=taken, environment=ENVIRONMENT)
    second = analysis_identity(reordered, taken=taken, environment=ENVIRONMENT)
    assert first is not None
    assert second is not None
    assert first.context != second.context
    assert first.exact != second.exact
    assert stale(BUILT, source=_source(changed=("pytest.ini",)))


def test_setup_and_index_commands_have_distinct_roles_in_the_identity() -> None:
    taken = BuildSources(commit=None, sources=FrozenOrderedDict())
    commands = given(("prepare", "index"), project="app")
    setup = amend(
        commands,
        to(
            IndexPlan,
            setup=FrozenList("prepare"),
            commands=FrozenList("index"),
        ),
    )
    first = analysis_identity(commands, taken=taken, environment=ENVIRONMENT)
    second = analysis_identity(setup, taken=taken, environment=ENVIRONMENT)
    assert first is not None
    assert second is not None
    assert first.context != second.context
    assert first.exact != second.exact


def _files(tmp_path: Path) -> IndexFiles:
    return IndexFiles(
        store=AnalysisStore(path=tmp_path / "index.scip"),
        cache=DependencyIndexes(path=tmp_path / "deps"),
    )


def _source(
    commands: Iterable[str] = ("index",),
    changed: Iterable[str] | None = (),
) -> IndexSource:
    return IndexSource(
        commands=FrozenList.of(commands),
        changed=FrozenList.of(changed) if changed is not None else None,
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
    assert stale(BUILT, source=_source(changed=("README.md", "src/app.ts")))


def test_index_built_by_other_indexers_is_stale() -> None:
    assert stale(BUILT, source=_source(commands=("index", "other")))


def test_rust_index_requires_its_analyzer_pin() -> None:
    commands = FrozenList(RUST_SCIP)
    unpinned: IndexMeta = IndexMeta(
        commit="abc", files=FrozenList(), commands=commands
    )
    current: IndexMeta = IndexMeta(
        commit="abc",
        files=FrozenList(),
        commands=commands,
        indexers=indexer_pins(commands),
    )
    source = _source(commands=commands)
    assert stale(unpinned, source=source)
    assert not stale(current, source=source)


def test_a_failed_build_waits_for_its_sources_or_indexers_to_change() -> None:
    assert not stale(FAILED, source=_source(changed=("README.md",)))
    assert stale(FAILED, source=_source(changed=("billing.py",)))
    assert stale(FAILED, source=_source(commands=("other",)))
    assert stale(FAILED, source=_source(changed=None))


def test_a_held_lock_starts_nothing(tmp_path: Path) -> None:
    files = _files(tmp_path)
    spawned = CallLog()

    def start_while_held() -> None:
        spawned.add("held")

    def start_after_release() -> None:
        spawned.add("free")

    with files.store.lock_path.open("ab") as other:
        flock(other, LOCK_EX)
        assert not started(files, spawn=start_while_held)
    assert started(files, spawn=start_after_release)
    assert spawned.calls == FrozenList(call("free"))


def test_a_build_that_finds_the_lock_held_builds_nothing(
    tmp_path: Path,
) -> None:
    files = _files(tmp_path)
    plan = IndexPlan(
        project="app",
        setup=FrozenList(),
        commands=FrozenList("true"),
        environment=None,
        tsconfig=None,
    )

    def snapshot() -> BuildSources:
        return BuildSources(commit="abc", sources=FrozenOrderedDict())

    with files.store.lock_path.open("ab") as other:
        flock(other, LOCK_EX)
        assert (
            index_builds.build(
                files,
                BuildRequest(root=tmp_path, plan=plan, indexer=EMPTY_INDEX),
                snapshot=snapshot,
            )
            is None
        )
    assert not busy(files)
