from contextlib import contextmanager
from functools import lru_cache, partial
from hashlib import file_digest, sha256
from os import readlink
from pathlib import Path
from stat import S_ISDIR, S_ISLNK, S_ISREG
from typing import Final, Never, final
lazy from collections.abc import Generator, Iterable, Iterator

from std import blocking, effect
from std.files import file_stat, write
from std.record import record
from std.result import Err, Ok, catching, raised, value

from librarian.shell.file_reads import (
    FILE_LSTAT,
    FILE_STAT,
    file_stamp,
)
from librarian.shell.infrastructure.shared.bytecode import Bytecode
from librarian.shell.infrastructure.shared.files import (
    Removal,
    available,
    read_optional,
    remove_tree,
)
from librarian.shell.runtime import run
lazy from librarian.shell.infrastructure.shared.processes import Start

RECENT_FILES: Final = 65536


_LINK: Final = catching(OSError)(readlink)
_OPEN: Final = catching(OSError)(Path.open)


def _unreadable(error: OSError) -> Never:
    raise error


@lru_cache(maxsize=RECENT_FILES)
def _content(path: Path, _stamp: str) -> bytes:
    with raised(_OPEN(path, "rb")) as stream:
        return file_digest(stream, "sha256").digest()


def _entry(path: Path) -> Iterator[bytes]:
    found = raised(FILE_LSTAT(path))
    stamp = file_stamp(found)
    yield repr(path).encode()
    yield stamp.encode()
    if S_ISLNK(found.st_mode):
        target = raised(_LINK(path))
        yield repr(target).encode()
        linked = raised(FILE_STAT(path))
        yield file_stamp(linked).encode()
    elif S_ISREG(found.st_mode) and found.st_nlink == 1:
        yield _content(path, stamp)
    elif not S_ISDIR(found.st_mode):
        raise OSError(path)


def _contents(paths: Iterable[Path], *, inputs: bytes) -> bytes:
    digest = sha256(inputs)
    for path in paths:
        for item in _entry(path):
            digest.update(len(item).to_bytes(8))
            digest.update(item)
    return digest.digest()


@effect.catching(OSError)
async def _fingerprint(folder: Path, *, inputs: bytes) -> bytes:
    root = raised(await (folder >> file_stat(follow_symlinks=False)))
    if not S_ISDIR(root.st_mode):
        raise NotADirectoryError(folder)
    walk = folder.walk

    def paths() -> Iterator[Path]:
        for directory, children, names in walk(on_error=_unreadable):
            children.sort()
            yield directory
            yield from (directory / name for name in sorted(names))

    inspect = partial(_contents, paths(), inputs=inputs)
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
    def _bytecode(self) -> Path:
        return self.folder / "bytecode"

    @catching(OSError)
    def _proof(self) -> bytes:
        installed = raised(_fingerprint(self.path, inputs=self.inputs) > run)
        return installed + self._compiled()

    def _compiled(self) -> bytes:
        match FILE_LSTAT(self._bytecode):
            case Err(FileNotFoundError()):
                return b""
            case _:
                return raised(
                    _fingerprint(self._bytecode, inputs=self.inputs) > run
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

    @contextmanager
    def used(self, *, scratch: Path, start: Start) -> Generator[None]:
        compiled = Bytecode(
            directory=self._bytecode, venv=self.path, scratch=scratch
        )
        expected = self._proof()
        try:
            match expected:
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
            _content.cache_clear()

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
