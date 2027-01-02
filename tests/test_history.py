lazy from pathlib import Path

from std.collections import FrozenList
from std.record import amend, to

from librarian.core.digests import SourceFile
from librarian.core.edges import Edge, EdgeKind
from librarian.shell.history import Advance, History, Observation
from tests import revision_sources
from tests.revision_sources import (
    BASE,
    CALLER,
    FILE,
    ORIGINAL,
    OTHER,
    SOURCE,
    START,
    TEXT,
)


def test_a_revert_reuses_its_source_and_preserves_prior_revisions(
    tmp_path: Path,
) -> None:
    path = tmp_path / "revision_sources.sqlite3"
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
    with History.sqlite(tmp_path / "revision_sources.sqlite3") as source:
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
        source.copy_to(History.git(tmp_path / "git-history"))
    with History.sqlite(tmp_path / "received.db") as received:
        History.git(tmp_path / "git-history").copy_to(received)
        assert received.tip("side") == side
        assert received.tip("main") == merged
        assert received.revision(merged).parents == FrozenList((initial, side))
        assert received.files(side) == FrozenList()
        assert received.files(initial) == received.files(merged)


def test_edits_propagate_to_callers_and_a_revert_uses_the_original_view(
    tmp_path: Path,
) -> None:
    changed = TEXT.replace("return 1", "return 3")
    with History.sqlite(tmp_path / "revision_sources.sqlite3") as history:
        first = history.record(
            START,
            info=BASE,
            files=(SOURCE,),
            observation=Observation(
                context="py", snapshot=revision_sources.snapshot()
            ),
        )
        edited = history.record(
            Advance(branch="main", expected=first),
            info=BASE,
            files=(amend(SOURCE, to(SourceFile, data=changed.encode())),),
            observation=Observation(
                context="py", snapshot=revision_sources.snapshot(text=changed)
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
    with History.sqlite(tmp_path / "revision_sources.sqlite3") as history:
        before = history.record(
            START,
            info=BASE,
            files=(amend(SOURCE, to(SourceFile, data=text.encode())),),
            observation=Observation(
                context="py",
                snapshot=revision_sources.snapshot(text=text, extra=(back,)),
            ),
        )
        after = history.record(
            Advance(branch="main", expected=before),
            info=BASE,
            files=(amend(SOURCE, to(SourceFile, data=changed.encode())),),
            observation=Observation(
                context="py",
                snapshot=revision_sources.snapshot(text=changed, extra=(back,)),
            ),
        )
        initial = history.view(before, context="py")
        current = history.view(after, context="py")
        assert initial is not None
        assert current is not None
        assert initial.version(ORIGINAL) != initial.version(CALLER)
        assert initial.version(CALLER) != current.version(CALLER)
        assert current.version(OTHER) == initial.version(OTHER)
