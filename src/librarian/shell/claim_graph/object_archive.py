from compression.zstd import ZstdError, ZstdFile
from io import BytesIO
from stat import S_ISREG
from typing import Final, final
lazy from collections.abc import Callable, Iterator
lazy from pathlib import Path

from std.codec import Json, Utf8
from std.collections import FrozenOrderedDict
from std.files import file_stat, write
from std.record import record
from std.result import Err, FailureError, Ok, catching, raised
lazy from std.collections import OrderedMapping

from librarian.core.digests import Digest
from librarian.shell.file_reads import view_contents
from librarian.shell.history_objects import (
    HistoryError,
    Object,
    Roots,
    StaleRootError,
)
from librarian.shell.index_wire import ENVELOPE
from librarian.shell.runtime import run


@final
@record
class _Directory:
    identity: Digest
    roots: Roots
    sizes: FrozenOrderedDict[Digest, int]

    @staticmethod
    def read(line: bytes) -> _Directory:
        header = raised(Utf8.parse(line))
        envelope = raised(ENVELOPE.parse(header))
        checked = envelope.checked()
        text = raised(Utf8.parse(checked))
        return raised(_DIRECTORY.parse(text))

    def objects(self, stream: ZstdFile) -> Iterator[Object]:
        for digest, size in self.sizes.items():
            if size <= 0:
                raise HistoryError(reason="Invalid archive object size")
            data = stream.read(size)
            if len(data) != size:
                raise HistoryError(reason="Incomplete archive object")
            yield Object(id=digest, data=data)
        if stream.read(1):
            raise HistoryError(reason="Unexpected archive data")


_DIRECTORY: Final = Json(_Directory, preserve_type=False)


@final
@record
class ObjectArchive:
    path: Path
    identity: Digest

    def read[T](
        self,
        load: Callable[[Roots, Iterator[Object]], T | None],
    ) -> T | None:
        @catching(
            OSError,
            EOFError,
            ZstdError,
            ValueError,
            FailureError,
            StaleRootError,
            OverflowError,
        )
        def attempt() -> T | None:
            info = raised(self.path >> file_stat(follow_symlinks=False) > run)
            if not S_ISREG(info.st_mode) or info.st_nlink != 1:
                return None
            raw = raised(view_contents(self.path) > run)
            if raw is None:
                return None
            with ZstdFile(BytesIO(raw)) as stream:
                directory = _Directory.read(stream.readline())
                if directory.identity != self.identity:
                    return None
                return load(directory.roots, directory.objects(stream))

        match attempt():
            case Ok(found):
                return found
            case _:
                return None

    @catching(OSError, ZstdError, ValueError, FailureError, OverflowError)
    def save(
        self,
        roots: Roots,
        *,
        objects: OrderedMapping[Digest, Object],
    ) -> None:
        match self.path >> file_stat(follow_symlinks=False) > run:
            case Ok(info) if S_ISREG(info.st_mode) and info.st_nlink == 1:
                pass
            case Err(FileNotFoundError()):
                pass
            case _:
                return
        sizes = FrozenOrderedDict(
            (key, len(node.data)) for key, node in objects.items()
        )
        directory = _Directory(identity=self.identity, roots=roots, sizes=sizes)
        encoded = Object.encoded(directory, codec=_DIRECTORY)
        header = raised(ENVELOPE.render(encoded))
        buffer = BytesIO()
        with ZstdFile(buffer, "wb", level=1) as stream:
            _ = stream.write((header + "\n").encode())
            for node in objects.values():
                _ = stream.write(node.data)
        _ = buffer.getvalue() >> write(bytes, mode="replace") >> self.path > run
