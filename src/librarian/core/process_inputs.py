from enum import StrEnum, auto
from json import dumps
from pathlib import PurePosixPath
from re import fullmatch
from typing import assert_never, final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import amend, record, to
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.closures import connected
from librarian.core.digests import (
    Digest,
    chunks_digest,
    content_digest,
    source_chunks,
)
from librarian.core.file_queries import FileQueries
from librarian.core.hermetic import ProcessEvidence
lazy from librarian.core.verification import LocalBinding


def invocation_digest(
    command: OrderedSequence[str],
    *,
    environment: OrderedMapping[str, str],
) -> Digest:
    inputs = FrozenList.of(command), FrozenList.of(environment.items())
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
        operations = FrozenList.of(self.operations.items())
        data = dumps((self.context, operations), separators=(",", ":"))
        return content_digest(data.encode())

    def fingerprint(self) -> Digest:
        entries = FrozenList.of(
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
        full = FrozenOrderedSet.of(self.operations)
        compatible = FrozenList.of(
            (item, FrozenOrderedSet.of(self._changed(item.calls)))
            for item in previous
            if item.calls.context == self.context and item.covered()
        )

        def needed(
            path: PurePosixPath,
            argument: Digest,
        ) -> FrozenOrderedSet[str]:
            matches = FrozenList.of(
                (item.outcomes.get(path, CallOutcome.INCOMPLETE), changed)
                for item, changed in compatible
                if item.calls.arguments.get(path) == argument
            )
            if not all(outcome.reusable() for outcome, _ in matches):
                return full
            return min(
                (changed for _, changed in matches), key=len, default=full
            )

        return FrozenOrderedDict.of_pairs(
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
            and FrozenList.of(self.calls.arguments)
            == FrozenList.of(self.outcomes)
        )

    def results(self) -> Iterator[tuple[Digest, CallOutcome]]:
        return (
            (key, outcome)
            for path, key in self.calls.identities()
            if (outcome := self.outcomes.get(path)) is not None
        )

    def fingerprint(self) -> Digest:
        payload = (
            self.calls.fingerprint(),
            FrozenList.of(self.outcomes.values()),
        )
        return content_digest(dumps(payload, separators=(",", ":")).encode())


@final
@record
class InterfaceMatch:
    checked: FrozenList[PurePosixPath]
    interfaces: FrozenOrderedDict[PurePosixPath, Digest]

    def matches(self, current: OrderedMapping[PurePosixPath, Digest]) -> bool:
        return bool(self.interfaces) and all(
            current.get(name) == digest
            for name, digest in self.interfaces.items()
        )


@final
@record
class FileAnalysis:
    checked: FrozenList[PurePosixPath]
    imports: FrozenOrderedDict[PurePosixPath, FrozenList[PurePosixPath]]
    shared: FrozenList[PurePosixPath]
    ambient: FrozenList[PurePosixPath]
    interfaces: FrozenOrderedDict[PurePosixPath, Digest]

    def covered(self) -> bool:
        checked = FrozenOrderedSet.of(self.checked)
        return (
            bool(checked)
            and len(checked) == len(self.checked)
            and len(FrozenOrderedSet.of(self.ambient)) == len(self.ambient)
            and all(path not in self.imports for path in self.ambient)
            and all(path in self.imports for path in (*checked, *self.shared))
            and all(
                path in self.imports and fullmatch(r"[0-9a-f]{64}", digest)
                for path, digest in self.interfaces.items()
            )
            and all(
                provider in self.imports
                for providers in self.imports.values()
                for provider in providers
            )
        )

    def affected(
        self,
        changes: OrderedSet[PurePosixPath],
    ) -> OrderedSet[PurePosixPath]:
        consumers = (
            (provider, subject)
            for subject, providers in self.imports.items()
            for provider in providers
        ) ^ related()
        affected = connected(changes, edges=consumers)
        if any(path in affected for path in self.shared):
            return FrozenOrderedSet.of(self.imports)
        return affected

    def limited(
        self,
        changes: OrderedSet[PurePosixPath],
        *,
        selected: OrderedSequence[PurePosixPath],
    ) -> InterfaceMatch | None:
        if len(selected) == len(changes):
            return None
        affected = FrozenOrderedSet.of(selected)
        if any(name in affected for name in self.shared):
            return None
        guards = FrozenOrderedDict.of_pairs(
            (name, digest)
            for name, digest in self.interfaces.items()
            if name in changes
            and affected.isdisjoint(self.imports.get(name, ()))
        )
        if not guards:
            return None
        remaining = FrozenOrderedSet.of(
            name for name in changes if name not in guards
        )
        required = self.affected(remaining) if remaining else remaining
        checked = FrozenList.of(
            path for path in selected if path in guards or path in required
        )
        if checked == selected:
            return None
        return InterfaceMatch(checked=checked, interfaces=guards)

    def fingerprint(self) -> Digest:
        inputs = (
            FrozenList.of(map(str, self.checked)),
            sorted(
                (str(path), sorted(map(str, providers)))
                for path, providers in self.imports.items()
            ),
            sorted(map(str, self.shared)),
            FrozenList.of(map(str, self.ambient)),
            sorted(
                (str(name), digest) for name, digest in self.interfaces.items()
            ),
        )
        return content_digest(dumps(inputs, separators=(",", ":")).encode())


@final
@record
class ExternalResult:
    invocation: Digest
    queries: FileQueries
    outcome: CallOutcome
    output: str
    analysis: FileAnalysis | None = None

    def covered(self) -> bool:
        return (
            self.outcome.reusable()
            and self.queries.covered()
            and (
                self.analysis is None
                or (
                    self.analysis.covered()
                    and all(
                        path in self.queries.files
                        for path in (
                            *self.analysis.imports,
                            *self.analysis.ambient,
                        )
                    )
                )
            )
        )

    def fingerprint(self) -> Digest:
        inputs = (
            self.invocation,
            self.queries.fingerprint(),
            self.outcome,
            self.output,
            self.analysis.fingerprint() if self.analysis is not None else None,
        )
        return content_digest(dumps(inputs, separators=(",", ":")).encode())


@final
@record
class Recheck:
    invocation: Digest
    baseline: LocalBinding
    selected: FrozenList[PurePosixPath]
    limited: InterfaceMatch | None
    queries: FileQueries
    analysis: FileAnalysis
    output: str

    def _covers(self, update: FileAnalysis) -> bool:
        limit = self.limited
        return update.checked == self.selected or (
            limit is not None
            and update.checked == limit.checked
            and limit.matches(update.interfaces)
            and all(
                self.analysis.imports.get(name) == update.imports.get(name)
                for name in limit.interfaces
            )
        )

    def _reported(self, update: FileAnalysis, *, queries: FileQueries) -> bool:
        selected = FrozenOrderedSet.of(update.checked)
        return (
            FrozenOrderedSet.of(update.imports) == selected
            and all(path in selected for path in update.interfaces)
            and update.ambient == self.analysis.ambient
            and all(
                path in queries.files for path in (*selected, *update.ambient)
            )
            and not update.shared
        )

    def complete(self, fresh: ExternalResult) -> ExternalResult | None:
        update = fresh.analysis
        if (
            fresh.invocation != self.invocation
            or not fresh.outcome.reusable()
            or update is None
            or not self._covers(update)
            or not self._reported(update, queries=fresh.queries)
        ):
            return None
        combined = self.queries.merged(fresh.queries)
        if combined is None:
            return None
        retained = FrozenOrderedDict.of_pairs(
            (name, digest)
            for name, digest in self.analysis.interfaces.items()
            if name not in update.imports
        )
        analysis = amend(
            self.analysis,
            to(
                FileAnalysis,
                checked=update.checked,
                imports=self.analysis.imports | update.imports,
                interfaces=retained | update.interfaces,
            ),
        )
        result = amend(
            fresh, to(ExternalResult, queries=combined, analysis=analysis)
        )
        return result if result.covered() else None


type ExecutionEvidence = ProcessEvidence | Evaluated | ExternalResult
type ExecutionInputs = ProcessEvidence | FileCalls
