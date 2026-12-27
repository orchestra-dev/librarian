import os
import sys
from asyncio import Runner
from contextlib import ExitStack
from errno import EIO, ENOENT
from functools import partial
from os import (
    O_DIRECTORY,
    O_NOFOLLOW,
    O_NONBLOCK,
    O_PATH,
    O_RDONLY,
    close,
    fdopen,
    fstat,
    listdir,
    stat,
)
from pathlib import Path, PurePosixPath
from stat import S_IFDIR, S_IFREG, S_ISDIR, S_ISREG
from typing import Final, final

from std import effect
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.files import ensured_directory, write
from std.record import record
from std.result import Err, Ok, raised
lazy from mfusepy import FUSE
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.digests import content_digest
from librarian.core.file_queries import FileQueries
from librarian.shell.file_reads import OpenDirectory
from librarian.shell.read_view import MOUNTED, QUERIES, listing_digest
from librarian.shell.runtime import run
lazy from librarian.core.digests import Digest

DIRECTORY: Final = FrozenOrderedDict.of({
    "st_mode": S_IFDIR | 0o555,
    "st_nlink": 2,
})
OPEN: Final = O_RDONLY | O_NOFOLLOW | O_NONBLOCK


async def _opened(
    path: Path,
    stack: ExitStack,
    *,
    flags: int = OPEN,
) -> int:
    if path.parent == path:
        descriptor = os.open(path, O_PATH | O_DIRECTORY | O_NOFOLLOW)
    else:
        parent = await _opened(
            path.parent, stack, flags=O_PATH | O_DIRECTORY | O_NOFOLLOW
        )
        descriptor = os.open(path.name, flags, dir_fd=parent)
    _ = stack.callback(close, descriptor)
    return descriptor


@effect.catching(OSError, ValueError)
async def _lookup(path: Path) -> bytes | None:
    with ExitStack() as stack:
        descriptor = await _opened(path, stack)
        found = fstat(descriptor)
        if S_ISDIR(found.st_mode):
            return None
        if not S_ISREG(found.st_mode):
            raise OSError(EIO, str(path))
        with fdopen(descriptor, "rb", closefd=False) as stream:
            return stream.read()


@final
@record
class _Listing:
    names: FrozenList[str]
    digest: Digest


@effect.catching(OSError, ValueError)
async def _listing(path: Path) -> _Listing:
    with ExitStack() as stack:
        descriptor = await _opened(path, stack, flags=OPEN | O_DIRECTORY)
        opened = OpenDirectory(
            path=path,
            descriptor=descriptor,
            listing=partial(listdir, descriptor),
            inspect=partial(stat, dir_fd=descriptor, follow_symlinks=False),
            reads=None,
        )
        entries = opened.entries(omit=FrozenOrderedSet())
        return _Listing(
            names=FrozenList((".", "..", *entries)),
            digest=listing_digest(entries),
        )


@final
class Filesystem:
    use_ns: Final = True

    def __init__(
        self,
        roots: OrderedSequence[Path],
        *,
        runner: Runner,
        programs: OrderedSet[Path],
    ) -> None:
        self._runner = runner
        self._roots = FrozenOrderedDict(
            (str(index), root) for index, root in enumerate(roots)
        )
        self._programs = programs
        self._files = dict[Path, bytes]()
        self._read = set[Path]()
        self._directories = dict[Path, _Listing | None]()
        self._missing = dict[Path, None]()
        self._failure: Path | None = None

    @staticmethod
    def init(_name: str) -> None:
        _ = sys.stdout.write(f"{MOUNTED}\n")
        _ = sys.stdout.flush()

    def _source(self, name: str) -> Path:
        path = PurePosixPath(name)
        match path.parts:
            case ("/", slot, *tail) if (
                (root := self._roots.get(slot)) is not None
                and ".." not in tail
                and ".git" not in tail[:-1]
            ):
                return root / Path(*tail)
            case _:
                self._failure = Path(name)
                raise OSError(EIO, name)

    def _load(self, path: Path) -> None:
        if (
            path in self._files
            or path in self._directories
            or path in self._missing
        ):
            return
        match self._runner.run(_lookup(path)):
            case Ok(bytes() as data):
                self._files.update(((path, data),))
            case Ok(None):
                self._directories.update(((path, None),))
            case Err(FileNotFoundError()):
                self._missing.update(((path, None),))
            case _:
                self._failure = path
                raise OSError(EIO, str(path))

    def getattr(
        self,
        path_text: str,
        _fh: int | None = None,
    ) -> OrderedMapping[str, int]:
        if path_text == "/":
            return DIRECTORY
        name = self._source(path_text)
        self._load(name)
        if name in self._missing:
            raise FileNotFoundError(ENOENT, path_text)
        if name in self._directories:
            return DIRECTORY
        mode = 0o555 if name in self._programs else 0o444
        return FrozenOrderedDict.of({
            "st_mode": S_IFREG | mode,
            "st_nlink": 1,
            "st_size": len(self._files.get(name, b"")),
        })

    def read(
        self,
        path_text: str,
        size: int,
        *request: int,
    ) -> bytes:
        offset, _ = request
        name = self._source(path_text)
        match self._files.get(name):
            case None:
                self._failure = name
                raise OSError(EIO, path_text)
            case data:
                self._read.add(name)
                return data[offset : offset + size]

    def readdir(self, path_text: str, _fh: int) -> FrozenList[str]:
        name = self._source(path_text)
        if name not in self._directories or name.name == ".git":
            self._failure = name
            raise OSError(EIO, path_text)
        previous = self._directories.get(name)
        if previous is not None:
            return previous.names
        match self._runner.run(_listing(name)):
            case Ok(answer):
                self._directories.update(((name, answer),))
                return answer.names
            case _:
                self._failure = name
                raise OSError(EIO, path_text)

    def queries(self, required: OrderedSet[Path]) -> FileQueries | None:
        if self._failure is not None or any(
            path not in self._read for path in required
        ):
            return None
        return FileQueries(
            files=FrozenOrderedDict(
                (PurePosixPath(path), content_digest(data))
                for path, data in self._files.items()
            ),
            directories=FrozenOrderedDict(
                (
                    PurePosixPath(path),
                    listing.digest if listing is not None else None,
                )
                for path, listing in self._directories.items()
            ),
            missing=FrozenList(map(PurePosixPath, self._missing)),
        )


def main() -> int:
    _, folder, output, *arguments = sys.argv
    count, required, *paths = arguments
    position = int(count)
    last = position + int(required)
    programs = FrozenOrderedSet(map(Path, paths[:position]))
    reads = FrozenOrderedSet(map(Path, paths[position:last]))
    roots = FrozenList(map(Path, paths[last:]))
    raised(Path(folder) >> ensured_directory > run)
    with Runner() as runner:
        filesystem = Filesystem(roots, programs=programs, runner=runner)
        _ = FUSE(
            filesystem,
            folder,
            foreground=True,
            nothreads=True,
            ro=True,
            auto_unmount=True,
        )
    queries = filesystem.queries(reads)
    if queries is None:
        return 1
    raised(queries >> write(QUERIES) >> Path(output) > run)
    return 0
