from enum import Enum, auto
from pathlib import PurePosixPath
from typing import Final, final

from std.collections import FrozenList, FrozenOrderedDict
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


class PreparationFailure(Enum):
    SYNC = auto()
    FILES_CHANGED = auto()
    INTERPRETER_CHANGED = auto()
    DEPENDENCIES_CHANGED = auto()


@final
@record
class EnvironmentFailed:
    command: FrozenList[str]
    reason: PreparationFailure = PreparationFailure.SYNC


type Unrunnable = EnvironmentFailed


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
            ("GIT_CEILING_DIRECTORIES", str(root.parent)),
            ("HYPOTHESIS_STORAGE_DIRECTORY", str(scratch.hypothesis)),
            *_plugin(plugins).items(),
        )),
    )
