from contextlib import contextmanager
from enum import Enum, auto
from functools import partial
from hashlib import file_digest, sha256
from os import fsencode, readlink, scandir
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG
from sys import platform
from typing import Final, final
lazy from collections.abc import Generator, Iterable, Iterator
lazy from os import DirEntry, stat_result

from std import blocking, effect
from std.files import file_stat, unlinked, write
from std.record import record
from std.result import Err, Ok, catching, raised, value

from librarian.shell.file_reads import FILE_LSTAT, file_stamp
from librarian.shell.infrastructure.shared.bytecode import Bytecode
from librarian.shell.infrastructure.shared.files import (
    Removal,
    available,
    read_optional,
    remove_tree,
)
from librarian.shell.runtime import run
lazy from librarian.shell.infrastructure.shared.processes import Start

_LINK: Final = catching(OSError)(readlink)
_OPEN: Final = catching(OSError)(Path.open)
_SCAN: Final = catching(OSError)(scandir)


def _content(path: Path) -> bytes:
    with raised(_OPEN(path, "rb")) as stream:
        return file_digest(stream, "sha256").digest()


def _predates_sync(found: stat_result, *, synced: stat_result | None) -> bool:
    return (
        platform == "linux"
        and synced is not None
        and found.st_dev == synced.st_dev
        and found.st_ino != 0
        and 0 < found.st_ctime_ns < synced.st_ctime_ns
    )


class Links(Enum):
    REJECT = auto()
    FOLLOW = auto()


def entry_evidence(
    entry: DirEntry[str],
    *,
    synced: stat_result | None,
    links: Links = Links.FOLLOW,
) -> Iterator[bytes]:
    found = entry.stat(follow_symlinks=False)
    yield fsencode(entry.path)
    yield file_stamp(found).encode()
    if S_ISDIR(found.st_mode):
        yield from _entries(entry.path, synced=synced, links=links)
        return
    if S_ISLNK(found.st_mode) and links is Links.FOLLOW:
        target = raised(_LINK(entry.path))
        yield fsencode(target)
        linked = entry.stat(follow_symlinks=True)
        yield file_stamp(linked).encode()
        return
    if not S_ISREG(found.st_mode) or found.st_nlink != 1:
        raise OSError(entry.path)
    if not _predates_sync(found, synced=synced):
        yield _content(Path(entry.path))


def _name(entry: DirEntry[str]) -> str:
    return entry.name


def _entries(
    folder: str,
    *,
    synced: stat_result | None,
    links: Links,
) -> Iterator[bytes]:
    with raised(_SCAN(folder)) as stream:
        entries = sorted(stream, key=_name)
    for entry in entries:
        yield from entry_evidence(entry, synced=synced, links=links)


def _contents(
    entries: Iterable[bytes],
    *,
    inputs: bytes,
    root: stat_result,
    synced: stat_result | None,
) -> bytes:
    digest = sha256(inputs)
    digest.update(file_stamp(root).encode())
    if synced is not None:
        digest.update(file_stamp(synced).encode())
    for item in entries:
        digest.update(len(item).to_bytes(8))
        digest.update(item)
    return digest.digest()


@effect.catching(OSError)
async def installation_fingerprint(
    folder: Path,
    *,
    inputs: bytes,
    synced: stat_result | None = None,
    links: Links = Links.FOLLOW,
) -> bytes:
    root = raised(await (folder >> file_stat(follow_symlinks=False)))
    if not S_ISDIR(root.st_mode):
        raise NotADirectoryError(folder)
    entries = _entries(str(folder), synced=synced, links=links)
    inspect = partial(
        _contents, entries, inputs=inputs, root=root, synced=synced
    )
    return value(await blocking.call(inspect))


@final
@record
class Installation:
    folder: Path
    inputs: bytes

    @property
    def path(self) -> Path:
        return self.folder / "venv"

    @property
    def _marker(self) -> Path:
        return self.folder.with_suffix(".digest")

    @property
    def _sync_point(self) -> Path:
        return self.folder / "synced"

    @property
    def _bytecode(self) -> Path:
        return self.folder / "bytecode"

    @catching(OSError)
    def _proof(self) -> bytes:
        synced = raised(FILE_LSTAT(self._sync_point))
        if not S_ISREG(synced.st_mode) or synced.st_nlink != 1:
            raise OSError(self._sync_point)
        installed = raised(
            installation_fingerprint(
                self.path, inputs=self.inputs, synced=synced
            )
            > run
        )
        return installed + self._compiled()

    def _compiled(self) -> bytes:
        match FILE_LSTAT(self._bytecode):
            case Err(FileNotFoundError()):
                return b""
            case _:
                return raised(
                    installation_fingerprint(self._bytecode, inputs=self.inputs)
                    > run
                )

    @catching(OSError)
    def prepare(self) -> None:
        marker = (
            read_optional(self._marker)
            if self._marker.is_file(follow_symlinks=False)
            else None
        )
        self._marker.unlink(missing_ok=True)
        if self.folder.is_symlink():
            raise NotADirectoryError(self.folder)
        if marker is not None and self._proof() == Ok(marker):
            return
        if self.folder.exists():
            remove_tree(self.folder, mode=Removal.REQUIRED)

    @catching(OSError)
    def _after_sync(self) -> bytes:
        raised(b"" >> write(bytes, mode="replace") >> self._sync_point > run)
        return raised(self._proof())

    @contextmanager
    def used(self, *, scratch: Path, start: Start) -> Generator[None]:
        compiled = Bytecode(
            directory=self._bytecode, venv=self.path, scratch=scratch
        )
        try:
            match expected := self._after_sync():
                case Err():
                    yield
                    return
                case _:
                    pass
            if compiled.directory.is_dir():
                compiled.populate()
                yield
                self._save(expected.value)
            else:
                yield
                if self._proof() == expected:
                    _ = self._prime(
                        compiled, start=start, installed=expected.value
                    )
        finally:
            if not self._marker.is_file(follow_symlinks=False):
                _ = self._sync_point >> unlinked > run

    @catching(OSError)
    def _prime(
        self,
        compiled: Bytecode,
        *,
        start: Start,
        installed: bytes,
    ) -> None:
        match compiled.compile(start):
            case Err():
                self._save(installed)
            case _:
                self._save(installed + self._compiled())

    def _save(self, digest: bytes) -> None:
        _ = digest >> write(bytes, mode="replace") >> self._marker > run


@contextmanager
def local_installation(
    folder: Path,
    *,
    inputs: bytes | None,
) -> Generator[Installation | None]:
    if inputs is None:
        yield None
        return
    with available(folder / "test-venv.lock") as exclusive:
        install = Installation(folder=folder / "test-venv", inputs=inputs)
        if not exclusive:
            yield None
            return
        match install.prepare():
            case Err():
                yield None
            case _:
                yield install
