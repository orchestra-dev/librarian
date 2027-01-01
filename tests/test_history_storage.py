lazy from collections.abc import Iterator
lazy from pathlib import Path

import pytest
from std.collections import FrozenList
from std.record import amend, to

from librarian.core import units
from librarian.core.dependency_graph import Resolution
from librarian.core.digests import Mode, SourceFile
from librarian.core.edges import Edge, EdgeKind, Evidence
from librarian.shell.history import Advance, History, Observation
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
from tests import revision_sources
from tests.revision_sources import (
    BASE,
    CALLER,
    FILE,
    ORIGINAL,
    OTHER,
    SOURCE,
    START,
)
from tests.support import PYTEST, entry, repo_path, symbol
lazy from librarian.shell.history import HistoricalView
lazy from librarian.shell.history_objects import Store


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
        snapshot = revision_sources.snapshot()
        first = history.record(START, info=BASE, files=(SOURCE,))
        _ = history.analyze(
            first, Observation(context="plain", snapshot=snapshot)
        )
        _ = history.analyze(
            first,
            Observation(
                context="alternative", snapshot=revision_sources.snapshot(OTHER)
            ),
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


def test_recording_rejects_drift_and_conflicting_bindings_before_advancing(
    tmp_path: Path,
) -> None:
    with History.sqlite(tmp_path / "revision_sources.sqlite3") as history:
        observation = Observation(
            context="py", snapshot=revision_sources.snapshot()
        )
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
        new_observation = amend(
            observation,
            to(Observation, snapshot=revision_sources.snapshot(OTHER)),
        )
        with pytest.raises(StaleRootError, match="views/"):
            _ = history.record(
                Advance(branch="main", expected=first),
                info=BASE,
                files=(SOURCE,),
                observation=new_observation,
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
    with History.sqlite(tmp_path / "revision_sources.sqlite3") as history:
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
        store.publish(
            (advance,), objects=(amend(new, to(Object, data=old.data)),)
        )
    with pytest.raises(HistoryError, match="Missing"):
        store.publish((advance,), objects=())
    assert store.target(create.name) == old.id
    with pytest.raises(HistoryError, match="Missing"):
        _ = store.read(new.id)
    store.publish((advance,), objects=(new,))
    with pytest.raises(StaleRootError, match="heads/main"):
        store.publish((amend(advance, to(Update, target=old.id)),), objects=())
    assert store.target(create.name) == new.id
    assert store.read(old.id) == old.data


def test_sqlite_exposes_only_complete_writes_from_the_expected_tip(
    tmp_path: Path,
) -> None:
    with connect(tmp_path / "store.db") as db:
        _atomic(SQLiteHistory(db=db))


def test_a_supplied_object_cannot_hide_damage_in_the_stored_copy(
    tmp_path: Path,
) -> None:
    shared = Object.of(b"shared")
    left = Update(name="left", expected=None, target=shared.id)
    right = amend(left, to(Update, name="right"))
    with connect(tmp_path / "store.db") as db:
        store = SQLiteHistory(db=db)
        store.publish((), objects=(shared,))
        _ = db.execute(
            "UPDATE history_objects SET data = ? WHERE id = ?",
            (b"damaged", shared.id),
        )
        for supplied in ((), (shared,)):
            with pytest.raises(HistoryError, match="Damaged"):
                store.publish((left, right), objects=supplied)
            assert not store.roots()


def test_a_failed_publication_does_not_discard_the_other_writes_in_a_refresh(
    tmp_path: Path,
) -> None:
    database = tmp_path / "store.db"
    with connect(database) as db:
        store = SQLiteHistory(db=db)
        with store.writing():
            _atomic(store)
            with connect(database) as reader:
                assert not SQLiteHistory(db=reader).roots()
    with connect(database) as reader:
        assert (
            SQLiteHistory(db=reader).target("heads/main")
            == Object.of(b"new").id
        )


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
    missing = amend(
        guess, to(Edge, src=unknown, dst=ORIGINAL, evidence=Evidence.SCIP)
    )
    snapshot = revision_sources.snapshot(extra=(guess, missing))
    with History.sqlite(tmp_path / "revision_sources.sqlite3") as history:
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
