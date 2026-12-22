from dataclasses import replace
from typing import Final
lazy from collections.abc import Iterable, Iterator
lazy from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core import units
from librarian.core.dependency_graph import Resolution
from librarian.core.digests import Mode, SourceFile
from librarian.core.edges import Edge, EdgeKind, Evidence
from librarian.core.keys import Snapshot
from librarian.core.selection import Graph, import_graph
from librarian.core.symbols import extract
from librarian.core.tree import file_tree
from librarian.shell.history import (
    Advance,
    History,
    Observation,
    RevisionInfo,
)
from librarian.shell.history_objects import (
    HistoryError,
    Object,
    StaleRootError,
    Update,
)
from librarian.shell.infrastructure.graph import SQLiteHistory
from librarian.shell.infrastructure.history_git import GitHistory
from librarian.shell.infrastructure.shared.database import connect
from librarian.shell.interfaces.library import dependencies
from librarian.shell.tracked_files import source_files
from tests.support import PINS, entry, repo_path, symbol, written
from tests.test_key_determinism import PYTEST
lazy from librarian.core.symbols import SymbolId
lazy from librarian.shell.history import HistoricalView
lazy from librarian.shell.history_objects import Store

START: Final = Advance(branch="main", expected=None)
FILE: Final = SourceFile(
    path=repo_path("source.bin"), mode=Mode.REGULAR, data=b"\x00\xff\r\n"
)
BASE: Final = RevisionInfo(author="Ada", message="original")


def test_a_revert_reuses_its_source_and_preserves_prior_revisions(
    tmp_path: Path,
) -> None:
    path = tmp_path / "history.db"
    with History.sqlite(path) as history:
        first = history.record(START, info=BASE, files=(FILE,))
        removed = history.record(
            Advance(branch="main", expected=first), info=BASE, files=()
        )
        restored = history.record(
            Advance(branch="main", expected=removed), info=BASE, files=(FILE,)
        )
    with History.sqlite(path) as reopened:
        assert reopened.tip("main") == restored
        assert reopened.revision(restored).parents == FrozenList((removed,))
        assert reopened.revision(removed).parents == FrozenList((first,))
        assert (
            reopened.revision(restored).source
            == reopened.revision(first).source
        )
        assert reopened.files(first) == FrozenList((FILE,))
        assert reopened.files(removed) == FrozenList()
        assert reopened.files(restored) == reopened.files(first)


def test_a_branch_can_merge_with_ordered_parents_across_stores(
    tmp_path: Path,
) -> None:
    with History.sqlite(tmp_path / "history.db") as source:
        initial = source.record(START, info=BASE, files=(FILE,))
        side = source.record(
            Advance(
                branch="side", expected=None, parents=FrozenList((initial,))
            ),
            info=BASE,
            files=(),
        )
        merged = source.record(
            Advance(
                branch="main",
                expected=initial,
                parents=FrozenList((initial, side)),
            ),
            info=BASE,
            files=(FILE,),
        )
        source.copy_to(History.git(tmp_path / "history.git"))
    with History.sqlite(tmp_path / "received.db") as received:
        History.git(tmp_path / "history.git").copy_to(received)
        assert received.tip("side") == side
        assert received.tip("main") == merged
        assert received.revision(merged).parents == FrozenList((initial, side))
        assert received.files(side) == FrozenList()
        assert received.files(initial) == received.files(merged)


TEXT: Final = "def first(): return 1\ndef other(): return 2\ndef caller(): return first()\n"
SOURCE: Final = SourceFile(
    path=repo_path("shop.py"), mode=Mode.REGULAR, data=TEXT.encode()
)
CALLER: Final = symbol("shop.py::caller")
ORIGINAL: Final = symbol("shop.py::first")
OTHER: Final = symbol("shop.py::other")


def _snapshot(
    target: SymbolId = ORIGINAL,
    *,
    text: str = TEXT,
    extra: Iterable[Edge] = (),
) -> Snapshot:
    tree = file_tree(FrozenList((SOURCE.path,)))
    definitions = extract(SOURCE.path, source=text.encode())
    edge = Edge(src=CALLER, dst=target, kind=EdgeKind.CALL, path=SOURCE.path)
    graph = Graph.of(
        import_graph(FrozenList(), tree=tree),
        symbols=FrozenList(definitions.values()),
        edges=FrozenList((edge, *extra)),
    )
    return Snapshot(
        tree=tree,
        files=FrozenOrderedDict(((SOURCE.path, written(text)),)),
        pins=PINS,
        graph=graph,
    )


def _caller_key(view: HistoricalView) -> str:
    test = entry(view.session.graph.by_id, CALLER)
    case = units.Unit(
        check=PYTEST, subject=units.TestCase(test=test, case=None)
    )
    key = entry(dependencies(view, (case,)).keys, case)
    assert isinstance(key, str)
    return key


def test_the_same_source_can_bind_a_caller_to_different_definitions(
    tmp_path: Path,
) -> None:
    with History.sqlite(tmp_path / "store.db") as history:
        snapshot = _snapshot()
        first = history.record(START, info=BASE, files=(SOURCE,))
        _ = history.analyze(
            first, Observation(context="plain", snapshot=snapshot)
        )
        _ = history.analyze(
            first, Observation(context="alternative", snapshot=_snapshot(OTHER))
        )
        before = history.view(first, context="plain")
        after = history.view(first, context="alternative")
        assert before is not None
        assert after is not None
        assert before.session == snapshot
        assert _caller_key(before) != _caller_key(after)
        assert before.version(CALLER) != after.version(CALLER)
        assert before.version(ORIGINAL) == after.version(ORIGINAL)
        assert before.dependencies(ORIGINAL) == FrozenList()
        assert before.dependencies(symbol("shop.py::unknown")) is None
        assert before.dependencies(CALLER) != after.dependencies(CALLER)
        assert before.dependents(ORIGINAL) == before.dependencies(CALLER)
        assert after.dependents(ORIGINAL) == FrozenList()
        assert history.view(first, context="missing") is None


def test_edits_propagate_to_callers_and_a_revert_uses_the_original_view(
    tmp_path: Path,
) -> None:
    changed = TEXT.replace("return 1", "return 3")
    with History.sqlite(tmp_path / "history.db") as history:
        first = history.record(
            START,
            info=BASE,
            files=(SOURCE,),
            observation=Observation(context="py", snapshot=_snapshot()),
        )
        edited = history.record(
            Advance(branch="main", expected=first),
            info=BASE,
            files=(replace(SOURCE, data=changed.encode()),),
            observation=Observation(
                context="py", snapshot=_snapshot(text=changed)
            ),
        )
        reverted = history.record(
            Advance(branch="main", expected=edited), info=BASE, files=(SOURCE,)
        )
        history.copy_to(History.git(tmp_path / "stored.git"))
    with History.sqlite(tmp_path / "received.db") as received:
        History.git(tmp_path / "stored.git").copy_to(received)
        initial = received.view(first, context="py")
        current = received.view(edited, context="py")
        assert initial is not None
        assert current is not None
        assert initial.version(ORIGINAL) != current.version(ORIGINAL)
        assert initial.version(CALLER) != current.version(CALLER)
        assert initial.version(OTHER) == current.version(OTHER)
        assert initial.dependencies(CALLER) == current.dependencies(CALLER)
        assert initial.dependents(ORIGINAL) == current.dependents(ORIGINAL)
        assert reverted != first
        assert received.current("main", context="py") == initial
        assert received.view(reverted, context="py") == initial


def test_recursive_members_share_edits_and_keep_distinct_versions(
    tmp_path: Path,
) -> None:
    back = Edge(src=ORIGINAL, dst=CALLER, kind=EdgeKind.CALL, path=SOURCE.path)
    text = TEXT.replace("return 1", "return caller()")
    changed = text.replace("return caller()", "return caller() + 1")
    with History.sqlite(tmp_path / "history.db") as history:
        before = history.record(
            START,
            info=BASE,
            files=(replace(SOURCE, data=text.encode()),),
            observation=Observation(
                context="py", snapshot=_snapshot(text=text, extra=(back,))
            ),
        )
        after = history.record(
            Advance(branch="main", expected=before),
            info=BASE,
            files=(replace(SOURCE, data=changed.encode()),),
            observation=Observation(
                context="py", snapshot=_snapshot(text=changed, extra=(back,))
            ),
        )
        initial = history.view(before, context="py")
        current = history.view(after, context="py")
        assert initial is not None
        assert current is not None
        assert initial.version(ORIGINAL) != initial.version(CALLER)
        assert initial.version(CALLER) != current.version(CALLER)
        assert current.version(OTHER) == initial.version(OTHER)


def test_recording_rejects_drift_and_conflicting_bindings_before_advancing(
    tmp_path: Path,
) -> None:
    with History.sqlite(tmp_path / "history.db") as history:
        observation = Observation(context="py", snapshot=_snapshot())
        first = history.record(
            START,
            info=BASE,
            files=(SOURCE,),
            observation=observation,
        )
        with pytest.raises(HistoryError, match="does not match"):
            _ = history.record(
                Advance(branch="main", expected=first),
                info=BASE,
                files=(FILE,),
                observation=observation,
            )
        with pytest.raises(StaleRootError, match="views/"):
            _ = history.record(
                Advance(branch="main", expected=first),
                info=BASE,
                files=(SOURCE,),
                observation=replace(observation, snapshot=_snapshot(OTHER)),
            )
        assert history.tip("main") == first
        view = history.view(first, context="py")
        assert view is not None
        assert view.session == observation.snapshot


def test_a_checkout_keeps_the_link_itself_and_the_executable_bit(
    tmp_path: Path,
) -> None:
    script = tmp_path / "run"
    _ = script.write_bytes(FILE.data)
    script.chmod(0o755)
    (tmp_path / "link").symlink_to("../missing")
    paths = (repo_path("run"), repo_path("link"))
    with History.sqlite(tmp_path / "history.db") as history:
        first = history.record(
            START,
            info=BASE,
            files=source_files(tmp_path, paths),
        )
        script.chmod(0o644)
        second = history.record(
            Advance(branch="main", expected=first),
            info=BASE,
            files=source_files(tmp_path, paths),
        )
        assert history.revision(first).source != history.revision(second).source
        assert history.files(first) == FrozenList((
            SourceFile(
                path=repo_path("link"), mode=Mode.SYMLINK, data=b"../missing"
            ),
            SourceFile(
                path=repo_path("run"), mode=Mode.EXECUTABLE, data=FILE.data
            ),
        ))


def _interrupted(item: Object) -> Iterator[Object]:
    yield item
    raise InterruptedError


def _atomic(store: Store) -> None:
    old = Object.of(b"original")
    new = Object.of(b"new")
    create = Update(name="heads/main", expected=None, target=old.id)
    advance = Update(name=create.name, expected=old.id, target=new.id)
    store.publish((create,), objects=(old,))
    with pytest.raises(InterruptedError):
        store.publish((advance,), objects=_interrupted(new))
    with pytest.raises(HistoryError, match="Damaged"):
        store.publish((advance,), objects=(replace(new, data=old.data),))
    with pytest.raises(HistoryError, match="Missing"):
        store.publish((advance,), objects=())
    assert store.target(create.name) == old.id
    with pytest.raises(HistoryError, match="Missing"):
        _ = store.read(new.id)
    store.publish((advance,), objects=(new,))
    with pytest.raises(StaleRootError, match="heads/main"):
        store.publish((replace(advance, target=old.id),), objects=())
    assert store.target(create.name) == new.id
    assert store.read(old.id) == old.data


def test_sqlite_exposes_only_complete_writes_from_the_expected_tip(
    tmp_path: Path,
) -> None:
    with connect(tmp_path / "store.db") as db:
        _atomic(SQLiteHistory(db=db))


def test_git_exposes_only_complete_writes_from_the_expected_tip(
    tmp_path: Path,
) -> None:
    _atomic(GitHistory.open(tmp_path / "store.git"))


def test_unresolved_evidence_is_visible_but_is_not_a_resolved_call(
    tmp_path: Path,
) -> None:
    guess = Edge(
        src=CALLER,
        dst=OTHER,
        path=SOURCE.path,
        kind=EdgeKind.REF,
        evidence=Evidence.NAME,
    )
    unknown = symbol("shop.py::unknown")
    missing = replace(guess, src=unknown, dst=ORIGINAL, evidence=Evidence.SCIP)
    snapshot = _snapshot(extra=(guess, missing))
    with History.sqlite(tmp_path / "history.db") as history:
        assert history.current("main", context="py") is None
        _ = history.record(
            START,
            info=BASE,
            files=(SOURCE,),
            observation=Observation(context="py", snapshot=snapshot),
        )
        view = history.current("main", context="py")
        assert view is not None
        assert view.version(unknown) is None
        assert guess not in (view.dependencies(CALLER) or ())
        graph = dependencies(view, ())
        assert any(
            link.evidence == guess and link.resolution is Resolution.UNRESOLVED
            for link in graph.inputs(CALLER)
        )
        assert any(
            link.evidence == missing
            and link.resolution is Resolution.UNRESOLVED
            for link in graph.consumers(ORIGINAL)
        )
