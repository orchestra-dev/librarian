from pathlib import Path, PurePosixPath
from typing import Final, final

from pygit2 import GitError, Repository, discover_repository
from std.codec import Json
from std.collections import FrozenOrderedDict
from std.files import read, write
from std.record import record
from std.result import Ok, catching, raised
lazy from std.collections import OrderedMapping

from librarian.core.digests import content_digest
from librarian.core.python_clean import PythonCleanEvidence
from librarian.shell.file_reads import FILE_STAT
from librarian.shell.infrastructure.shared.files import ensure_parents, resolved
from librarian.shell.runtime import run
lazy from librarian.core.verification import LocalCheck


@final
@record
class _Proofs:
    identity: str
    files: FrozenOrderedDict[PurePosixPath, PythonCleanEvidence]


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

    def load(self) -> FrozenOrderedDict[PurePosixPath, PythonCleanEvidence]:
        match self.path >> read(_STORED) > run:
            case Ok(data) if content_digest(data.proof.encode()) == data.digest:
                match _PROOFS.parse(data.proof):
                    case Ok(proof) if proof.identity == self.identity:
                        return proof.files
                    case _:
                        return FrozenOrderedDict()
            case _:
                return FrozenOrderedDict()

    @catching(OSError)
    def save(
        self,
        files: OrderedMapping[PurePosixPath, PythonCleanEvidence],
    ) -> bool:
        proofs = _Proofs(
            identity=self.identity, files=FrozenOrderedDict(files.items())
        )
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
    discovered = discover_repository(str(root))
    if discovered is None:
        return None
    repository = Repository(discovered)
    if repository.is_bare:
        return None
    part = resolved(root)
    workdir = Path(repository.workdir)
    checkout = resolved(workdir)
    if not part.is_relative_to(checkout):
        return None
    private = resolved(Path(repository.path))
    info = raised(FILE_STAT(private))
    key = content_digest(repr((root, check)).encode())
    return PythonCleanStore(
        path=private / "librarian" / "python-clean-v1" / f"{key}.json",
        identity=repr((part, private, info.st_dev, info.st_ino, check)),
    )
