from typing import Final, final
lazy from pathlib import Path

from pygit2 import GitError
from std.codec import Json
from std.collections import FrozenList, FrozenOrderedDict
from std.files import read, write
from std.record import record
from std.result import Ok, catching
lazy from std.collections import OrderedSequence

from librarian.core.digests import content_digest
from librarian.core.process_inputs import CallOutcome, Evaluated, ExternalResult
from librarian.core.verification import LocalBinding
from librarian.shell.infrastructure.notes.checkout import checkout_proof
from librarian.shell.infrastructure.shared.files import ensure_parents
from librarian.shell.runtime import run
lazy from librarian.core.digests import Digest
lazy from librarian.core.process_inputs import (
    ExecutionEvidence,
    ExecutionInputs,
)
lazy from librarian.core.verification import LocalCheck
lazy from librarian.shell.infrastructure.notes.checkout import CheckoutProof


@final
@record
class _Group:
    identity: str
    processes: FrozenList[ExecutionEvidence]

    def results(self) -> OrderedSequence[tuple[Digest, CallOutcome]]:
        return FrozenList(
            entry
            for process in self.processes
            if isinstance(process, Evaluated)
            for entry in process.results()
        )

    def binding(self) -> LocalBinding | None:
        if not self.processes or any(
            isinstance(process, Evaluated | ExternalResult)
            and not process.covered()
            for process in self.processes
        ):
            return None
        answers = self.results()
        known = FrozenOrderedDict(answers)
        if any(known.get(key) != outcome for key, outcome in answers):
            return None
        fingerprints = FrozenList(
            process.fingerprint() for process in self.processes
        )
        return LocalBinding(
            content_digest(repr((self.identity, fingerprints)).encode())
        )

    def inputs(self) -> OrderedSequence[Digest]:
        return FrozenList(
            (
                process.calls if isinstance(process, Evaluated) else process
            ).fingerprint()
            for process in self.processes
        )


@final
@record
class _Stored:
    group: _Group
    binding: LocalBinding | None


_STORED: Final = Json(_Stored)


@final
@record
class ProcessStore:
    location: CheckoutProof

    def _load(self) -> _Stored | None:
        match self.location.path >> read(_STORED) > run:
            case Ok(_Stored(group=group, binding=binding) as found) if (
                group.identity == self.location.identity
                and binding is not None
                and binding == group.binding()
            ):
                return found
            case _:
                return None

    def evaluations(self) -> OrderedSequence[Evaluated]:
        stored = self._load()
        if stored is None:
            return FrozenList()
        return FrozenList(
            item
            for item in stored.group.processes
            if isinstance(item, Evaluated)
        )

    def external(self) -> tuple[ExternalResult, LocalBinding] | None:
        match self._load():
            case _Stored(
                group=_Group(processes=[ExternalResult() as result]),
                binding=str() as binding,
            ):
                return result, LocalBinding(binding)
            case _:
                return None

    @catching(OSError)
    def save(
        self,
        evidence: OrderedSequence[ExecutionEvidence | None],
    ) -> LocalBinding | None:
        group = _Group(
            identity=self.location.identity,
            processes=FrozenList(
                process for process in evidence if process is not None
            )
            if None not in evidence
            else FrozenList(),
        )
        stored = _Stored(group=group, binding=group.binding())
        path = self.location.path
        ensure_parents(path.parent)
        match stored >> write(_STORED, mode="replace") >> path > run:
            case Ok():
                return stored.binding
            case _:
                return None

    def confirmed(
        self,
        evidence: OrderedSequence[ExecutionInputs | None],
    ) -> LocalBinding | None:
        stored = self._load()
        if stored is None or None in evidence:
            return None
        current = FrozenList(
            item.fingerprint() for item in evidence if item is not None
        )
        if stored.group.inputs() != current:
            return None
        return stored.binding


@catching(OSError, GitError, ValueError)
def private_processes(
    root: Path,
    *,
    check: LocalCheck,
) -> ProcessStore | None:
    location = checkout_proof(root, check=check, category="process-inputs")
    return ProcessStore(location=location) if location is not None else None
