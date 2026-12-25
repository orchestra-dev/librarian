from json import dumps
from pathlib import PurePosixPath
from typing import final

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.digests import Digest, FileDigest, content_digest


@final
@record
class ProcessEvidence:
    invocation: Digest
    directories: FrozenOrderedSet[PurePosixPath]
    files: FrozenOrderedDict[PurePosixPath, FileDigest]

    def fingerprint(self) -> Digest:
        entries = FrozenList(
            (str(path), file.mode, file.content)
            for path, file in self.files.items()
        )
        inputs = (
            self.invocation,
            FrozenList(map(str, self.directories)),
            entries,
        )
        return content_digest(dumps(inputs, separators=(",", ":")).encode())


def invocation_digest(
    command: OrderedSequence[str],
    *,
    environment: OrderedMapping[str, str],
) -> Digest:
    inputs = FrozenList(command), FrozenList(environment.items())
    return content_digest(dumps(inputs, separators=(",", ":")).encode())
