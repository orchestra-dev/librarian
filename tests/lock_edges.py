from typing import Final

from std.collections import FrozenList, FrozenOrderedSet

from librarian.core.dependencies import LockGraph, Requires
from librarian.core.packages import PackageName

ROOT_PACKAGE: Final = PackageName("app")


STD_EDGE: Final = Requires(
    package=ROOT_PACKAGE,
    extra=None,
    needs=PackageName("std"),
    extras=FrozenList(("shell",)),
    marker=None,
)


TEST_EDGE: Final = Requires(
    package=ROOT_PACKAGE,
    extra=None,
    needs=PackageName("pytest"),
    extras=FrozenList(),
    marker=None,
)


WINDOWS_EDGE: Final = Requires(
    package=ROOT_PACKAGE,
    extra=None,
    needs=PackageName("pywin32"),
    extras=FrozenList(),
    marker="python_version < '3'",
)


GRAPHED_LOCK: Final = LockGraph(
    roots=FrozenOrderedSet((ROOT_PACKAGE,)),
    requires=FrozenList((STD_EDGE, WINDOWS_EDGE, TEST_EDGE)),
)
