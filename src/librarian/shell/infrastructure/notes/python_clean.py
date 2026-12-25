from pathlib import Path
from typing import Final, final

from pygit2 import GitError
from std.codec import Json
from std.files import read, write
from std.record import record
from std.result import Ok, catching

from librarian.core.digests import content_digest
from librarian.core.python_clean import EMPTY_SCAN, PythonScanEvidence
from librarian.shell.infrastructure.notes.checkout import checkout_proof
from librarian.shell.infrastructure.shared.files import ensure_parents
from librarian.shell.runtime import run
lazy from librarian.core.verification import LocalCheck


@final
@record
class _Proofs:
    identity: str
    scan: PythonScanEvidence


@final
@record
class _Stored:
    proof: str
    digest: str


_PROOFS: Final = Json(_Proofs)
_STORED: Final = Json(_Stored)


@final
@record
class PythonCleanStore:
    path: Path
    identity: str

    def load(self) -> PythonScanEvidence:
        match self.path >> read(_STORED) > run:
            case Ok(data) if content_digest(data.proof.encode()) == data.digest:
                match _PROOFS.parse(data.proof):
                    case Ok(proof) if proof.identity == self.identity:
                        return proof.scan
                    case _:
                        return EMPTY_SCAN
            case _:
                return EMPTY_SCAN

    @catching(OSError)
    def save(self, scan: PythonScanEvidence) -> bool:
        proofs = _Proofs(identity=self.identity, scan=scan)
        match _PROOFS.render(proofs):
            case Ok(proof):
                data = _Stored(
                    proof=proof, digest=content_digest(proof.encode())
                )
                ensure_parents(self.path.parent)
                return isinstance(
                    data >> write(_STORED, mode="replace") >> self.path > run,
                    Ok,
                )
            case _:
                return False


@catching(OSError, GitError, ValueError)
def private_python_clean(
    root: Path,
    *,
    check: LocalCheck,
) -> PythonCleanStore | None:
    location = checkout_proof(root, check=check, category="python-clean-v1")
    return (
        PythonCleanStore(path=location.path, identity=location.identity)
        if location is not None
        else None
    )
