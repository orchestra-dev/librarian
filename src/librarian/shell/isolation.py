from enum import Enum, auto
from pathlib import PurePosixPath
from typing import Final, final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record

from librarian.core.hermetic import Scratch
from librarian.core.native import LIB, LOADER

LAUNCHER: Final = PurePosixPath("/usr/bin/bwrap")
PRIVATE: Final = FrozenList(map(PurePosixPath, ("/proc", "/dev", "/scratch")))
PROGRAM: Final = PurePosixPath("/tools/program")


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
    scratch_source: PurePosixPath | None = None
    executable: PurePosixPath | None = None
    request: PurePosixPath | None = None

    def _mounts(self) -> Iterator[str]:
        if self.system is SystemFiles.PROCESS:
            yield from ("--dev", "/dev", "--proc", "/proc")
        else:
            yield from ("--dev-bind", "/dev/null", "/dev/null")
        if self.executable is not None:
            yield from ("--symlink", str(self.executable), "/proc/self/exe")
        for destination, source in self.readonly.items():
            yield from ("--ro-bind", str(source), str(destination))
        if self.request is not None:
            yield from (
                "--perms",
                "0444",
                "--ro-bind-data",
                "0",
                str(self.request),
            )
        if self.scratch is None:
            return
        folder = self.scratch.home.parent
        yield from ("--bind", str(self.scratch_source or folder), str(folder))

    def _executable_visible(self) -> bool:
        program = self.executable
        return program is None or (
            self.system is SystemFiles.MINIMAL
            and _destination(program)
            and any(program.is_relative_to(path) for path in self.readonly)
        )

    def _writable(self) -> bool:
        if self.scratch is None:
            return self.scratch_source is None
        folder = self.scratch.home.parent
        return (
            _destination(folder)
            and (self.scratch_source is None or _absolute(self.scratch_source))
            and all(
                not folder.is_relative_to(path)
                and not path.is_relative_to(folder)
                for path in self.readonly
            )
        )

    def _disjoint(self) -> bool:
        paths = (
            *self.readonly,
            *((self.request,) if self.request is not None else ()),
        )
        return (
            self.request is None
            or (
                _destination(self.request)
                and self.request not in self.readonly
                and self.scratch is None
            )
        ) and all(
            parent not in paths for path in paths for parent in path.parents
        )

    def prefix(self) -> FrozenList[str] | None:
        if (
            not _destination(self.directory)
            or not self._disjoint()
            or not self.readonly
            or not self._executable_visible()
            or not self._writable()
        ):
            return None
        if any(
            not _destination(destination) or not _absolute(source)
            for destination, source in self.readonly.items()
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


def library_probe(
    binary: PurePosixPath,
    *,
    root: PurePosixPath,
) -> FrozenList[str] | None:
    discovery = Namespace(
        directory=PROGRAM.parent,
        readonly=FrozenOrderedDict((
            (LOADER, root / LOADER.relative_to("/")),
            (LIB, root / LIB.relative_to("/")),
            (PROGRAM, binary),
        )),
    )
    prefix = discovery.prefix()
    return (
        FrozenList((
            *prefix,
            str(LOADER),
            "--inhibit-cache",
            "--list",
            str(PROGRAM),
        ))
        if prefix is not None
        else None
    )
