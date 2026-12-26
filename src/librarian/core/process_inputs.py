from enum import StrEnum, auto
from json import dumps
from pathlib import PurePosixPath
from typing import assert_never, final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence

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
    context: Digest
    operations: FrozenOrderedDict[str, Digest]
    arguments: FrozenOrderedDict[PurePosixPath, Digest]

    def program(self) -> Digest:
        operations = FrozenList(self.operations.items())
        data = dumps((self.context, operations), separators=(",", ":"))
        return content_digest(data.encode())

    def fingerprint(self) -> Digest:
        entries = FrozenList(
            (str(path), digest) for path, digest in self.arguments.items()
        )
        return content_digest(
            dumps((self.program(), entries), separators=(",", ":")).encode()
        )

    def _changed(self, earlier: FileCalls) -> Iterator[str]:
        return (
            name
            for name, digest in self.operations.items()
            if earlier.operations.get(name) != digest
        )

    def remaining(
        self,
        previous: OrderedSequence[Evaluated],
    ) -> OrderedMapping[PurePosixPath, FrozenOrderedSet[str]]:
        full = FrozenOrderedSet(self.operations)
        compatible = FrozenList(
            (item, FrozenOrderedSet(self._changed(item.calls)))
            for item in previous
            if item.calls.context == self.context and item.covered()
        )

        def needed(
            path: PurePosixPath,
            argument: Digest,
        ) -> FrozenOrderedSet[str]:
            matches = FrozenList(
                (item.outcomes.get(path, CallOutcome.INCOMPLETE), changed)
                for item, changed in compatible
                if item.calls.arguments.get(path) == argument
            )
            if not all(outcome.reusable() for outcome, _ in matches):
                return full
            return min(
                (changed for _, changed in matches), key=len, default=full
            )

        return FrozenOrderedDict(
            (path, needed(path, digest))
            for path, digest in self.arguments.items()
        )

    def identities(self) -> Iterator[tuple[PurePosixPath, Digest]]:
        program = self.program()
        shared = source_chunks("program", data=program.encode())
        return (
            (
                path,
                chunks_digest((
                    *shared,
                    *source_chunks(str(path), data=digest.encode()),
                )),
            )
            for path, digest in self.arguments.items()
        )


@final
@record
class Evaluated:
    calls: FileCalls
    outcomes: FrozenOrderedDict[PurePosixPath, CallOutcome]

    def covered(self) -> bool:
        return (
            bool(self.calls.operations)
            and bool(self.calls.arguments)
            and FrozenList(self.calls.arguments) == FrozenList(self.outcomes)
        )

    def results(self) -> Iterator[tuple[Digest, CallOutcome]]:
        return (
            (key, outcome)
            for path, key in self.calls.identities()
            if (outcome := self.outcomes.get(path)) is not None
        )

    def fingerprint(self) -> Digest:
        payload = self.calls.fingerprint(), FrozenList(self.outcomes.values())
        return content_digest(dumps(payload, separators=(",", ":")).encode())


@final
@record
class FileQueries:
    files: FrozenOrderedDict[PurePosixPath, Digest]
    directories: FrozenOrderedDict[PurePosixPath, Digest | None]
    missing: FrozenList[PurePosixPath]

    def paths(self) -> Iterator[PurePosixPath]:
        yield from self.files
        yield from self.directories
        yield from self.missing

    def fingerprint(self) -> Digest:
        inputs = (
            sorted((str(name), data) for name, data in self.files.items()),
            sorted(
                (str(name), data) for name, data in self.directories.items()
            ),
            sorted(map(str, self.missing)),
        )
        return content_digest(dumps(inputs, separators=(",", ":")).encode())


@final
@record
class ExternalResult:
    invocation: Digest
    queries: FileQueries
    outcome: CallOutcome
    output: str

    def covered(self) -> bool:
        paths = FrozenList(self.queries.paths())
        return (
            self.outcome.reusable()
            and bool(self.queries.files)
            and len(FrozenOrderedSet(paths)) == len(paths)
        )

    def fingerprint(self) -> Digest:
        inputs = (
            self.invocation,
            self.queries.fingerprint(),
            self.outcome,
            self.output,
        )
        return content_digest(dumps(inputs, separators=(",", ":")).encode())


type ExecutionEvidence = ProcessEvidence | Evaluated | ExternalResult
type ExecutionInputs = ProcessEvidence | FileCalls
