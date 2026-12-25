from enum import StrEnum, auto
from json import dumps
from pathlib import PurePosixPath
from typing import assert_never, final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.digests import (
    Digest,
    FileDigest,
    chunks_digest,
    content_digest,
    source_chunks,
)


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


class CallOutcome(StrEnum):
    CLEAN = auto()
    FINDINGS = auto()
    INCOMPLETE = auto()

    def reusable(self) -> bool:
        match self:
            case CallOutcome.CLEAN:
                return True
            case CallOutcome.FINDINGS | CallOutcome.INCOMPLETE:
                return False
            case _:
                assert_never(self)


@final
@record
class FileCalls:
    program: Digest
    arguments: FrozenOrderedDict[PurePosixPath, Digest]

    def fingerprint(self) -> Digest:
        entries = FrozenList(
            (str(path), digest) for path, digest in self.arguments.items()
        )
        return content_digest(
            dumps((self.program, entries), separators=(",", ":")).encode()
        )

    def _key(self, path: PurePosixPath, argument: Digest) -> Digest:
        return chunks_digest((
            *source_chunks("program", data=self.program.encode()),
            *source_chunks(str(path), data=argument.encode()),
        ))

    def reusable(
        self,
        previous: OrderedSet[Digest],
    ) -> OrderedSet[PurePosixPath]:
        return FrozenOrderedSet(
            path for path, key in self.identities() if key in previous
        )

    def identities(self) -> Iterator[tuple[PurePosixPath, Digest]]:
        return (
            (path, self._key(path, digest))
            for path, digest in self.arguments.items()
        )


@final
@record
class Evaluated:
    calls: FileCalls
    outcomes: FrozenOrderedDict[PurePosixPath, CallOutcome]

    def covered(self) -> bool:
        return bool(self.calls.arguments) and FrozenList(
            self.calls.arguments
        ) == FrozenList(self.outcomes)

    def results(self) -> Iterator[tuple[Digest, CallOutcome]]:
        return (
            (key, outcome)
            for path, key in self.calls.identities()
            if (outcome := self.outcomes.get(path)) is not None
        )

    def fingerprint(self) -> Digest:
        payload = self.calls.fingerprint(), FrozenList(self.outcomes.values())
        return content_digest(dumps(payload, separators=(",", ":")).encode())


type ExecutionEvidence = ProcessEvidence | Evaluated
type ExecutionInputs = ProcessEvidence | FileCalls
