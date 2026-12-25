from typing import Final, final
lazy from pathlib import Path

from pygit2 import GitError
from std.codec import Json
from std.collections import FrozenList
from std.files import read, write
from std.record import record
from std.result import Ok, catching
lazy from std.collections import OrderedSequence

from librarian.core.digests import content_digest
from librarian.core.process_inputs import ProcessEvidence
from librarian.core.verification import LocalBinding
from librarian.shell.infrastructure.notes.checkout import checkout_proof
from librarian.shell.infrastructure.shared.files import ensure_parents
from librarian.shell.runtime import run
lazy from librarian.core.verification import LocalCheck
lazy from librarian.shell.infrastructure.notes.checkout import CheckoutProof


@final
@record
class _Group:
    identity: str
    processes: FrozenList[ProcessEvidence]

    def binding(self) -> LocalBinding | None:
        if not self.processes:
            return None
        fingerprints = FrozenList(
            process.fingerprint() for process in self.processes
        )
        return LocalBinding(
            content_digest(repr((self.identity, fingerprints)).encode())
        )


_GROUP: Final = Json(_Group)


@final
@record
class ProcessStore:
    location: CheckoutProof

    def _group(
        self,
        evidence: OrderedSequence[ProcessEvidence | None],
    ) -> _Group:
        return _Group(
            identity=self.location.identity,
            processes=FrozenList(
                process for process in evidence if process is not None
            )
            if None not in evidence
            else FrozenList(),
        )

    @catching(OSError)
    def save(
        self,
        evidence: OrderedSequence[ProcessEvidence | None],
    ) -> LocalBinding | None:
        group = self._group(evidence)
        path = self.location.path
        ensure_parents(path.parent)
        match group >> write(_GROUP, mode="replace") >> path > run:
            case Ok():
                return group.binding()
            case _:
                return None

    def confirmed(
        self,
        evidence: OrderedSequence[ProcessEvidence | None],
    ) -> LocalBinding | None:
        current = self._group(evidence)
        match self.location.path >> read(_GROUP) > run:
            case Ok(found) if found == current:
                return current.binding()
            case _:
                return None


@catching(OSError, GitError, ValueError)
def private_processes(
    root: Path,
    *,
    check: LocalCheck,
) -> ProcessStore | None:
    location = checkout_proof(root, check=check, category="process-inputs")
    return ProcessStore(location=location) if location is not None else None
