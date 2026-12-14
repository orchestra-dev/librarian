from pathlib import PurePosixPath
from typing import Final, final
lazy from collections.abc import Container, Mapping

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

HERMETIC_PLUGIN: Final = "librarian_hermetic"
PYTEST: Final = FrozenList(("-m", "pytest"))
NO_CACHE: Final = FrozenList(("-p", "no:cacheprovider"))
SYSTEM_PATH: Final = "/usr/bin:/bin"
LOCALE: Final = "C.UTF-8"


@final
@record
class Scratch:
    home: PurePosixPath
    tmp: PurePosixPath
    pycache: PurePosixPath
    hypothesis: PurePosixPath

    @classmethod
    def within(cls, folder: PurePosixPath) -> Scratch:
        return cls(
            home=folder / "home",
            tmp=folder / "tmp",
            pycache=folder / "pycache",
            hypothesis=folder / "hypothesis",
        )

    def folders(self) -> FrozenList[PurePosixPath]:
        return FrozenList((self.home, self.tmp, self.pycache, self.hypothesis))


@final
@record
class TreeRun:
    root: PurePosixPath
    command: FrozenList[str]
    environment: FrozenOrderedDict[str, str]


@final
@record
class InsideRepository:
    path: PurePosixPath


@final
@record
class EnvironmentFailed:
    command: FrozenList[str]


type Unrunnable = InsideRepository | EnvironmentFailed


def _plugin(plugins: PurePosixPath | None) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict(
        (("PYTHONPATH", str(plugins)),) if plugins is not None else ()
    )


def tree_run(
    root: PurePosixPath,
    *,
    venv: PurePosixPath,
    scratch: Scratch,
    plugins: PurePosixPath | None,
) -> TreeRun:
    return TreeRun(
        root=root,
        command=FrozenList((
            str(venv / "bin" / "python"),
            *PYTEST,
            *NO_CACHE,
            *(("-p", HERMETIC_PLUGIN) if plugins is not None else ()),
        )),
        environment=FrozenOrderedDict((
            ("PATH", f"{venv / 'bin'}:{SYSTEM_PATH}"),
            ("HOME", str(scratch.home)),
            ("TMPDIR", str(scratch.tmp)),
            ("LANG", LOCALE),
            ("LC_ALL", LOCALE),
            ("TZ", "UTC"),
            ("PYTHONHASHSEED", "0"),
            ("PYTHONNOUSERSITE", "1"),
            ("PYTHONSAFEPATH", "1"),
            ("PYTHONPYCACHEPREFIX", str(scratch.pycache)),
            ("HYPOTHESIS_STORAGE_DIRECTORY", str(scratch.hypothesis)),
            *_plugin(plugins).items(),
        )),
    )


def stale_copies(
    owners: Mapping[str, PurePosixPath | None],
    *,
    existing: Container[PurePosixPath],
) -> FrozenOrderedSet[str]:
    return FrozenOrderedSet(
        name
        for name, checkout in owners.items()
        if checkout is not None and checkout not in existing
    )
