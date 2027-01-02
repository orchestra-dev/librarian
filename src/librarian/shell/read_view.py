from json import dumps
from pathlib import Path, PurePosixPath
from stat import S_ISCHR, S_ISREG
from sys import executable, platform
from typing import Final, final
lazy from collections.abc import Callable

from std.codec import Json, decode
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.command import Argv, checked, command_lines, executed
from std.effect import effect
from std.files import FileKind, read
from std.record import record
from std.result import Err, Ok, value
lazy from std.collections import OrderedMapping, OrderedSet
lazy from std.effect import Effect

from librarian.core.digests import content_digest
from librarian.core.file_queries import FileQueries
from librarian.shell.file_reads import FILE_LSTAT
from librarian.shell.isolation import Namespace
lazy from librarian.core.digests import Digest

WORKER: Final = "librarian.shell.interfaces.read_view"
MOUNTED: Final = "mounted"
UNMOUNT: Final = "/usr/bin/fusermount3"
ENV: Final = FrozenOrderedDict.of({
    "PATH": "/usr/bin:/bin",
    "LC_ALL": "C.UTF-8",
})
QUERIES: Final = Json(FileQueries)


def _kind(kind: FileKind) -> str:
    match kind:
        case FileKind.DIRECTORY:
            return "directory"
        case FileKind.REGULAR:
            return "file"
        case _:
            raise OSError(kind)


def listing_digest(entries: OrderedMapping[str, FileKind]) -> Digest:
    names = sorted((name, _kind(kind)) for name, kind in entries.items())
    payload = dumps(names, ensure_ascii=False, separators=(",", ":"))
    return content_digest(payload.encode())


@final
@record
class ReadView:
    roots: FrozenOrderedDict[PurePosixPath, Path]
    programs: FrozenOrderedSet[Path]

    def fingerprint(self) -> Digest:
        pairs = FrozenList.of(
            (str(name), str(root)) for name, root in self.roots.items()
        )
        return content_digest(
            dumps((pairs, FrozenList.of(map(str, self.programs)))).encode()
        )

    def _executable(self, path: Path) -> bool:
        match FILE_LSTAT(path):
            case Ok(info) if S_ISREG(info.st_mode) and info.st_mode & 0o111:
                return any(
                    path.is_relative_to(root) for root in self.roots.values()
                )
            case _:
                return False

    def available(self) -> bool:
        if platform != "linux" or not self.programs or not self.roots:
            return False
        match FILE_LSTAT(Path("/dev/fuse")), FILE_LSTAT(Path(UNMOUNT)):
            case Ok(device), Ok(helper) if (
                S_ISCHR(device.st_mode)
                and S_ISREG(helper.st_mode)
                and helper.st_mode & 0o111
            ):
                pass
            case _:
                return False
        names = self.roots.keys()
        return (
            all(
                path.anchor == "/"
                and ".." not in path.parts
                and path.parent != path
                for path in (*names, *self.roots.values())
            )
            and all(
                parent not in self.roots
                for path in names
                for parent in path.parents
            )
            and all(map(self._executable, self.programs))
        )

    def namespace(
        self,
        *,
        directory: PurePosixPath,
        program: PurePosixPath,
        mount: PurePosixPath,
        request: PurePosixPath | None = None,
    ) -> Namespace:
        return Namespace(
            directory=directory,
            executable=program,
            request=request,
            readonly=FrozenOrderedDict.of_pairs(
                (name, mount / str(index))
                for index, name in enumerate(self.roots)
            ),
        )

    def _workspace(self, folder: Path) -> bool:
        if (
            not self.available()
            or not folder.is_absolute()
            or ".." in folder.parts
            or any(
                folder.is_relative_to(root) or root.is_relative_to(folder)
                for root in self.roots.values()
            )
        ):
            return False
        mount = folder / "view"
        report = folder / "queries.json"
        match FILE_LSTAT(mount), FILE_LSTAT(report):
            case Err(FileNotFoundError()), Err(FileNotFoundError()):
                return True
            case _:
                return False

    @effect
    async def observe[T](
        self,
        folder: Path,
        *,
        required: OrderedSet[Path],
        execute: Callable[[Path], Effect[T]],
    ) -> Ok[tuple[T, FileQueries] | None]:
        if not self._workspace(folder):
            return Ok(None)
        mount = folder / "view"
        report = folder / "queries.json"
        reader = Argv(
            executable,
            "-I",
            "-B",
            "-m",
            WORKER,
            str(mount),
            str(report),
            str(len(self.programs)),
            str(len(required)),
            *map(str, self.programs),
            *map(str, required),
            *map(str, self.roots.values()),
        )
        lines = reader >> command_lines(env=ENV, cwd=folder)
        async with lines.subscribed() as stream:
            if await anext(stream, None) != Ok(MOUNTED):
                return Ok(None)
            result = await execute(mount)
            release = (
                Argv(UNMOUNT, "-u", str(mount))
                >> executed(env=ENV)
                >> checked
            )
            match await release:
                case Err():
                    return Ok(None)
                case _:
                    pass
            if await anext(stream, None) is not None:
                return Ok(None)
        match await (report >> read >> decode(QUERIES)):
            case Ok(queries) if queries.covered():
                return Ok((value(result), queries))
            case _:
                return Ok(None)
