from contextlib import contextmanager
from enum import Enum, auto
from functools import partial
from hashlib import file_digest, sha256
from itertools import chain
from os import fsencode, readlink, scandir
from pathlib import Path
from shutil import copytree
from stat import S_ISDIR, S_ISLNK, S_ISREG
from subprocess import SubprocessError
from sys import implementation
from typing import Final, Never
lazy from collections.abc import Generator, Iterable, Iterator
lazy from os import DirEntry, stat_result

from std import blocking, effect
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.effect import collected, do, settled
from std.files import File, link_stat, read, renamed, resolved_path
from std.record import record
from std.result import Err, Ok, catching, raised, value
lazy from std.effect import Effect, Steps

from librarian.shell.file_reads import (
    FILE_LSTAT,
    file_stamp,
    glob_paths,
    predates,
)
from librarian.shell.infrastructure.shared.files import (
    Removal,
    available,
    discarded,
    removed_tree,
    scratch,
)
from librarian.shell.infrastructure.shared.processes import (
    Inherit,
    Process,
    ProcessOutput,
)
from librarian.shell.runtime import run
lazy from librarian.shell.infrastructure.shared.processes import (
    Start,
    Stopped,
)

_LINK: Final = catching(OSError)(readlink)
_OPEN: Final = catching(OSError)(Path.open)
_SCAN: Final = catching(OSError)(scandir)


def _content(path: Path) -> bytes:
    with raised(_OPEN(path, "rb")) as stream:
        return file_digest(stream, "sha256").digest()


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
    if not predates(found, marker=synced):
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
    root = raised(await (folder >> link_stat))
    if not S_ISDIR(root.st_mode):
        raise NotADirectoryError(folder)
    entries = _entries(str(folder), synced=synced, links=links)
    inspect = partial(
        _contents, entries, inputs=inputs, root=root, synced=synced
    )
    return value(await blocking.call(inspect))


_SUFFIX: Final = f".{implementation.cache_tag}.pyc"


_copied: Final = blocking.step(catching=OSError)(copytree)


def _regular(path: Path) -> bool:
    match FILE_LSTAT(path):
        case Ok(found):
            return S_ISREG(found.st_mode)
        case _:
            return False


def _source(cached: Path, *, prefix: Path, library: Path) -> Path | None:
    relative = cached.relative_to(prefix)
    name = relative.name.removesuffix(_SUFFIX)
    source = library / relative.with_name(f"{name}.py")
    return source if _regular(source) else None


@do
def _unlinked(source: Path) -> Steps[str | None, Never]:
    place = yield from ((source >> resolved_path) | Ok(None))
    return str(source) if place == source else None


@do
def _sources(
    library: Path,
    *,
    scratch: Path,
) -> Steps[FrozenList[str], Never]:
    prefix = scratch / library.relative_to(library.anchor)
    names = yield from glob_paths(prefix, f"**/*{_SUFFIX}")
    sources = FrozenList.of(
        source
        for cached in names
        if (source := _source(cached, prefix=prefix, library=library))
        is not None
    )
    places = yield from collected(_unlinked(source) for source in sources)
    return FrozenList.of(place for place in places if place is not None)


@record
class _Bytecode:
    directory: Path
    venv: Path
    scratch: Path

    def populate(self) -> Effect[Path, OSError]:
        return _copied(
            self.directory, dst=self.scratch, dirs_exist_ok=True
        )

    @do
    def _compiled(
        self,
        folder: Path,
        *,
        sources: FrozenList[str],
        start: Start,
    ) -> Steps[None, Stopped]:
        target = folder / "bytecode"
        arguments = FrozenList(
            str(self.venv / "bin" / "python"),
            "-I",
            "-S",
            "-B",
            "-X",
            f"pycache_prefix={target}",
            "-m",
            "compileall",
            "-q",
            "-f",
            "--invalidation-mode",
            "checked-hash",
            "--",
            *sources,
        )
        yield from start(
            Process(
                arguments=arguments,
                cwd=folder,
                output=ProcessOutput.SILENT,
                environment=FrozenOrderedDict(),
                inherit=Inherit.NONE,
            )
        )
        yield from renamed(target, to=self.directory)

    @effect.catching(OSError, SubprocessError)
    @do
    def compile(self, start: Start) -> Steps[None, Stopped]:
        interpreter = yield from (
            (self.venv / "bin" / "python") >> resolved_path
        )
        homes = FrozenOrderedSet(self.venv, interpreter.parent.parent)
        found = yield from collected(
            _sources(home / "lib", scratch=self.scratch) for home in homes
        )
        sources = FrozenList.of(chain.from_iterable(found))
        if sources:
            yield from scratch(
                partial(self._compiled, sources=sources, start=start),
                prefix="librarian-",
                inside=self.directory.parent,
            )


@record
class _Opened:
    proof: bytes
    primed: bool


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

    @do
    def _proof(self) -> Steps[bytes, OSError]:
        synced = yield from FILE_LSTAT(self._sync_point)
        if not S_ISREG(synced.st_mode) or synced.st_nlink != 1:
            yield from Err(OSError(self._sync_point))
        installed = yield from installation_fingerprint(
            self.path, inputs=self.inputs, synced=synced
        )
        compiled = yield from self._compiled()
        return installed + compiled

    @do
    def _compiled(self) -> Steps[bytes, OSError]:
        match FILE_LSTAT(self._bytecode):
            case Err(FileNotFoundError()):
                return b""
            case _:
                found = yield from installation_fingerprint(
                    self._bytecode, inputs=self.inputs
                )
                return found

    @effect.catching(OSError)
    @do
    def prepare(self) -> Steps[None, OSError]:
        marker = (
            (yield from ((self._marker >> read) | Ok(None)))
            if _regular(self._marker)
            else None
        )
        yield from discarded(self._marker)
        if self.folder.is_symlink():
            yield from Err(NotADirectoryError(self.folder))
        if marker is not None:
            proof = yield from (self._proof() | Ok(None))
            if proof == marker:
                return
        if self.folder.exists():
            yield from removed_tree(self.folder, mode=Removal.REQUIRED)

    @do
    def _opened(self, compiled: _Bytecode) -> Steps[_Opened, OSError]:
        yield from (b"" >> File(self._sync_point))
        proof = yield from self._proof()
        primed = compiled.directory.is_dir()
        if primed:
            yield from (compiled.populate() | Ok(None))
        return _Opened(proof=proof, primed=primed)

    @do
    def _retained(
        self,
        compiled: _Bytecode,
        *,
        opened: _Opened,
        start: Start,
    ) -> Steps[None, OSError]:
        data = opened.proof
        if not opened.primed:
            proof = yield from (self._proof() | Ok(None))
            if proof != opened.proof:
                return
            failed = yield from compiled.compile(start).merged()
            if failed is None:
                bytecode = yield from self._compiled()
                data = opened.proof + bytecode
        yield from (data >> File(self._marker))

    def _closed(self) -> Effect[None]:
        return (
            settled(Ok(None))
            if _regular(self._marker)
            else (discarded(self._sync_point) | Ok(None))
        )

    @contextmanager
    def used(self, *, scratch: Path, start: Start) -> Generator[None]:
        compiled = _Bytecode(
            directory=self._bytecode, venv=self.path, scratch=scratch
        )
        try:
            opened = self._opened(compiled) > run
            yield
            match opened:
                case Ok(found):
                    retaining = self._retained(
                        compiled, opened=found, start=start
                    )
                    _ = retaining > run
                case _:
                    pass
        finally:
            _ = self._closed() > run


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
        match install.prepare() > run:
            case Err():
                yield None
            case _:
                yield install
