import pytest
from std.collections import FrozenList, FrozenOrderedSet

from librarian.core.dependencies import LockGraph, Requires
from librarian.core.packages import PackageName
from librarian.shell.environment import LockMarkerError, applying
from tests.lock_edges import GRAPHED_LOCK, ROOT_PACKAGE, STD_EDGE, TEST_EDGE


def test_a_lock_graph_keeps_the_edges_whose_markers_apply() -> None:
    assert applying(GRAPHED_LOCK) == LockGraph(
        roots=FrozenOrderedSet((ROOT_PACKAGE,)),
        requires=FrozenList((STD_EDGE, TEST_EDGE)),
    )


def test_a_lock_marker_that_does_not_parse_is_a_lock_marker_error() -> None:
    app = PackageName("app")
    broken = Requires(
        package=app,
        extra=None,
        needs=PackageName("std"),
        extras=FrozenList(),
        marker="python_version <",
    )
    with pytest.raises(LockMarkerError):
        _ = applying(
            LockGraph(
                roots=FrozenOrderedSet((app,)), requires=FrozenList((broken,))
            )
        )
