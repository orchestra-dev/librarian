from enum import Enum, auto
from pathlib import PurePosixPath
from typing import Final, final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

from librarian.core.hermetic import Scratch

LAUNCHER: Final = PurePosixPath("/usr/bin/bwrap")
PRIVATE: Final = FrozenList(map(PurePosixPath, ("/proc", "/dev", "/scratch")))


class SystemFiles(Enum):
    MINIMAL = auto()
    PROCESS = auto()


def _absolute(path: PurePosixPath) -> bool:
    return path.anchor == "/" and len(path.parts) > 1 and ".." not in path.parts


def _destination(path: PurePosixPath) -> bool:
    return _absolute(path) and not any(
        path.is_relative_to(reserved) or reserved.is_relative_to(path)
        for reserved in PRIVATE
    )


@final
@record
class Namespace:
    directory: PurePosixPath
    readonly: FrozenOrderedDict[PurePosixPath, PurePosixPath]
    system: SystemFiles = SystemFiles.MINIMAL
    scratch: Scratch | None = None
    executable: PurePosixPath | None = None

    def _mounts(self) -> Iterator[str]:
        if self.system is SystemFiles.PROCESS:
            yield from ("--dev", "/dev", "--proc", "/proc")
        else:
            yield from ("--dev-bind", "/dev/null", "/dev/null")
        if self.executable is not None:
            yield from ("--symlink", str(self.executable), "/proc/self/exe")
        for destination, source in self.readonly.items():
            yield from ("--ro-bind", str(source), str(destination))
        if self.scratch is None:
            return
        folder = str(self.scratch.home.parent)
        yield from ("--bind", folder, folder)

    def _executable_visible(self) -> bool:
        program = self.executable
        return program is None or (
            self.system is SystemFiles.MINIMAL
            and _destination(program)
            and any(program.is_relative_to(path) for path in self.readonly)
        )

    def prefix(self) -> FrozenList[str] | None:
        if (
            not _destination(self.directory)
            or not self.readonly
            or not self._executable_visible()
        ):
            return None
        if any(
            not _destination(destination) or not _absolute(source)
            for destination, source in self.readonly.items()
        ):
            return None
        if self.scratch is not None:
            folder = self.scratch.home.parent
            if not _destination(folder) or any(
                folder.is_relative_to(path) or path.is_relative_to(folder)
                for path in self.readonly
            ):
                return None
        return FrozenList((
            str(LAUNCHER),
            "--unshare-all",
            "--unshare-user",
            "--disable-userns",
            "--die-with-parent",
            "--new-session",
            "--cap-drop",
            "ALL",
            "--hostname",
            "checks",
            "--tmpfs",
            "/scratch",
            "--dir",
            "/scratch/home",
            *self._mounts(),
            "--remount-ro",
            "/",
            "--chdir",
            str(self.directory),
            "--",
        ))
