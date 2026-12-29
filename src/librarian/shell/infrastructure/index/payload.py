import os
from contextlib import ExitStack
from functools import partial
from os import O_NOFOLLOW, O_NONBLOCK, O_RDONLY, close, fstat, pread
from pathlib import Path
from stat import S_ISREG
from typing import Final, final
from weakref import finalize

from std import blocking, effect
from std.record import record
from std.result import Ok, catching, raised

from librarian.core.digests import Digest, content_digest
from librarian.shell.file_reads import file_stamp
from librarian.shell.runtime import run


@final
class InvalidAnalysisError(OSError):
    def __init__(self, path: Path) -> None:
        super().__init__(f"Missing or invalid index data: {path}")


@final
@record
class PayloadVersion:
    digest: Digest
    stamp: str


@final
class IndexPayload:
    def __init__(
        self,
        path: Path,
        *,
        descriptor: int,
        size: int,
        version: PayloadVersion,
    ) -> None:
        self._path: Final = path
        self._descriptor: Final = descriptor
        self._size: Final = size
        self.version: Final = version
        self._data: bytes | None = None

    @effect.catching(OSError)
    async def _read(self, start: int, stop: int) -> bytes:
        read = partial(pread, self._descriptor, stop - start, start)
        fetch = catching(OSError)(read)
        data = raised(await blocking.call(fetch))
        if (
            len(data) != stop - start
            or fstat(self._descriptor).st_size != self._size
        ):
            raise InvalidAnalysisError(self._path)
        return data

    def region(self, start: int, stop: int) -> bytes | None:
        if not 0 <= start <= stop <= self._size:
            return None
        if self._data is not None:
            return self._data[start:stop]
        match self._read(start, stop) > run:
            case Ok(data):
                return data
            case _:
                return None

    @effect.catching(OSError)
    async def validated(self) -> bytes:
        if self._data is None:
            data = raised(await self._read(0, self._size))
            if content_digest(data) != self.version.digest:
                raise InvalidAnalysisError(self._path)
            self._data = data
        return self._data


@effect.catching(OSError)
async def open_payload(
    path: Path,
    *,
    digest: Digest,
    previous: PayloadVersion | None,
) -> IndexPayload:
    with ExitStack() as stack:
        descriptor = os.open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK)
        _ = stack.callback(close, descriptor)
        info = fstat(descriptor)
        if not S_ISREG(info.st_mode):
            raise InvalidAnalysisError(path)
        version = PayloadVersion(digest=digest, stamp=file_stamp(info))
        payload = IndexPayload(
            path, descriptor=descriptor, size=info.st_size, version=version
        )
        if version != previous:
            _ = raised(await payload.validated())
        _ = finalize(payload, close, descriptor)
        _ = stack.pop_all()
    return payload
