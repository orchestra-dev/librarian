import sys
import warnings
from enum import Enum, auto
from functools import cache, partial
from pathlib import Path
from sys import (
    base_exec_prefix,
    base_prefix,
    executable,
    flags,
    get_int_max_str_digits,
    getrecursionlimit,
    implementation,
    platform,
    prefix,
    version,
)
from sysconfig import get_path
from types import ModuleType
from typing import final
lazy from collections.abc import Callable, Iterable, Iterator
lazy from pathlib import PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.files import resolved_path
from std.record import record
from std.result import Err, Ok, catching, raised
lazy from std.collections import OrderedMapping, OrderedSequence
lazy from std.result import Result

from librarian.core.digests import chunks_digest, content_digest, source_chunks
from librarian.core.python_bindings import ModuleEvidence, UnknownModule
from librarian.core.python_clean import PythonCleanEvidence
from librarian.core.verification import LocalBinding
from librarian.shell.file_reads import glob_paths
from librarian.shell.infrastructure import python_sources
from librarian.shell.infrastructure.notes.python_clean import (
    private_python_clean,
)
from librarian.shell.python_symbols import MissingTypeStubsError
from librarian.shell.runtime import run
lazy from librarian.core.python_bindings import ModuleLookup
lazy from librarian.core.verification import LocalCheck


class PythonScanCompletion(Enum):
    COMPLETE = auto()
    INCOMPLETE = auto()


@final
@record
class PythonCleanDecision:
    reason: str
    evidence: PythonCleanEvidence | None = None

    @property
    def reuse(self) -> bool:
        return self.reason == "proven"


def _signature(evidence: ModuleEvidence) -> str:
    return content_digest(repr(evidence).encode())


def _answer(lookup: ModuleLookup) -> str:
    source = lookup.source
    failed = lookup if isinstance(lookup, UnknownModule) else None
    return _signature(
        ModuleEvidence(
            search=lookup.search,
            selected=source.file if source is not None else None,
            failed_at=failed.path if failed is not None else None,
            failure=failed.reason if failed is not None else None,
        )
    )


def _raise(error: OSError) -> None:
    raise error


def _implementation_files(paths: Iterable[Path]) -> Iterator[Path]:
    for path in paths:
        if path.is_file():
            yield path
            continue
        for folder, _, files in path.walk(on_error=_raise):
            yield from (
                folder / name
                for name in files
                if name.endswith((".py", ".pyi", ".so", ".pyd"))
            )


def _interpreter_libraries() -> Iterator[Path]:
    libraries = Path(base_exec_prefix) / "lib"
    candidates = (
        *(glob_paths(libraries, "libpython*.so*") > run).value,
        *(glob_paths(libraries, "libpython*.dylib") > run).value,
        *(glob_paths(Path(base_exec_prefix), "python*.dll") > run).value,
    )
    yield from FrozenOrderedSet(
        raised(file >> resolved_path > run) for file in candidates
    )


@final
@record
class ParserEnvironment:
    settings: str
    files: FrozenOrderedSet[Path]


def _warning_policy(module: ModuleType) -> str | None:
    match module:
        case ModuleType(
            defaultaction=str() as action, filters=object() as filters
        ):
            return repr((action, filters))
        case _:
            return None


@catching(OSError, AssertionError, RuntimeError, TypeError)
def parser_environment() -> ParserEnvironment | None:
    policy = _warning_policy(warnings)
    if flags.context_aware_warnings or policy is None:
        return None
    settings = repr((
        version,
        implementation,
        platform,
        flags,
        get_int_max_str_digits(),
        getrecursionlimit(),
        policy,
    ))
    library = Path(get_path("stdlib"))
    files = FrozenOrderedSet((
        Path(executable),
        library / "ast.py",
        library / "warnings.py",
        library / "_py_warnings.py",
        *sorted(_interpreter_libraries()),
    ))
    return ParserEnvironment(settings=settings, files=files)


@catching(OSError, AssertionError, RuntimeError, TypeError)
def _snapshot(
    inputs: python_sources.SourceInputs,
    *,
    policy: str,
    implementations: OrderedSequence[Path],
) -> str | None:
    paths = inputs.paths
    if paths is None:
        return None
    typeshed = python_sources.typeshed_root()
    if not typeshed.is_dir():
        return None
    match parser_environment():
        case Ok(ParserEnvironment() as parser):
            pass
        case _:
            return None
    metadata = repr((
        policy,
        parser.settings,
        FrozenList(sys.path),
        FrozenList(paths),
        prefix,
        base_prefix,
        typeshed,
    ))
    manifests = _implementation_files((
        *implementations,
        Path(__file__).parent.parent,
        *(glob_paths(typeshed.parent, "*.py") > run).value,
    ))
    unique = FrozenOrderedSet((*manifests, *parser.files))
    files = sorted(unique)
    blocks = FrozenList((
        *source_chunks("environment", data=metadata.encode()),
    ))
    digests = FrozenOrderedDict(
        (file, content_digest(found.value))
        for file in files
        if isinstance(found := inputs.read(file), Ok)
    )
    if len(digests) != len(files):
        return None
    return chunks_digest((
        *blocks,
        *(
            chunk
            for file, digest in digests.items()
            for chunk in source_chunks(str(file), data=digest.encode())
        ),
    ))


def _typeshed() -> Result[Path, MissingTypeStubsError]:
    match catching(OSError, AssertionError, TypeError)(
        python_sources.typeshed_root
    )():
        case Ok(path):
            return Ok(path)
        case _:
            return Err(MissingTypeStubsError())


@final
class _ScanInputs:
    def __init__(self, root: Path) -> None:
        typeshed = raised(_typeshed())
        self.source = python_sources.SourceInputs(
            root, probes=python_sources.ProbeMode.CACHED
        )
        controlled = python_sources.controlled_paths((
            root,
            typeshed,
            Path(get_path("stdlib")),
            *(self.source.paths or ()),
        ))
        self.module = cache(partial(self.source.module, controlled=controlled))
        self._replay = partial(self.source.replay, controlled=controlled)
        self.replayed = cache(self._replayed)
        self.answer = cache(self._answer)
        self.content = cache(self._content)

    def _content(self, file: PurePosixPath) -> str | None:
        data = self.source.read(self.source.root / file)
        return content_digest(data.value) if isinstance(data, Ok) else None

    def _replayed(self, name: str) -> str | None:
        match self._replay(name):
            case None:
                return None
            case answer:
                return _signature(answer)

    def _answer(self, name: str) -> str:
        return _answer(self.module(name))


@final
class PythonCleanPlan:
    def __init__(
        self,
        root: Path,
        *,
        files: OrderedMapping[PurePosixPath, str],
        policy: str,
        implementations: OrderedSequence[Path],
        local: LocalCheck | None,
    ) -> None:
        self._root = root.absolute()
        self._files = FrozenOrderedDict(files.items())
        self._policy = policy
        self._implementations = FrozenList(implementations)
        self._local = local
        self._inputs = _ScanInputs(self._root)
        self._snapshot = self._context(self._inputs)
        found = (
            private_python_clean(self._root, check=local)
            if self._snapshot is not None and local is not None
            else None
        )
        self._store = found.value if isinstance(found, Ok) else None
        self._completed = dict[PurePosixPath, bool]()
        self._reads = dict[PurePosixPath, None]()
        self._observed = dict[PurePosixPath, dict[str, ModuleLookup]]()
        self._recorded: FrozenOrderedDict[
            PurePosixPath, PythonCleanEvidence
        ] = FrozenOrderedDict()
        self._previous: FrozenOrderedDict[
            PurePosixPath, PythonCleanEvidence
        ] = (
            self._store.load()
            if self._store is not None
            else FrozenOrderedDict()
        )
        self.decisions = FrozenOrderedDict(
            (file, self._decision(file, previous=self._previous.get(file)))
            for file in self._files
        )
        if self._local is not None:
            for file in self._files:
                _ = self._inputs.source.read(self._root / file)

    @property
    def recorded(self) -> FrozenOrderedDict[PurePosixPath, PythonCleanEvidence]:
        return self._recorded

    @property
    def binding(self) -> LocalBinding | None:
        if self._store is None:
            return None
        evidence = FrozenOrderedDict(
            (file, proof)
            for file, decision in self.decisions.items()
            if (
                proof := self._recorded.get(file)
                or self._retained(file, decision=decision)
            )
            is not None
        )
        if not evidence:
            return None
        return LocalBinding(
            content_digest(repr((self._store.identity, evidence)).encode())
        )

    def _context(self, inputs: _ScanInputs) -> str | None:
        if self._local is None:
            return None
        state = _snapshot(
            inputs.source,
            policy=self._policy,
            implementations=self._implementations,
        )
        return state.value if isinstance(state, Ok) else None

    def _reason(
        self,
        file: PurePosixPath,
        *,
        previous: PythonCleanEvidence,
    ) -> str:
        if previous.snapshot != self._snapshot:
            return "context-changed"
        if previous.role != self._files.get(file):
            return "role-changed"
        if previous.content != self._inputs.content(file):
            return "file-changed"
        for name, digest in previous.imports.items():
            if self._inputs.replayed(name) != digest:
                return (
                    "unknown-import"
                    if isinstance(self._inputs.module(name), UnknownModule)
                    else "import-changed"
                )
        return "proven"

    def _decision(
        self,
        file: PurePosixPath,
        *,
        previous: PythonCleanEvidence | None,
    ) -> PythonCleanDecision:
        if self._local is None:
            return PythonCleanDecision(reason="unenforced")
        if self._store is None:
            return PythonCleanDecision(reason="uncontrolled")
        if previous is None:
            return PythonCleanDecision(reason="missing-evidence")
        reason = self._reason(file, previous=previous)
        return PythonCleanDecision(reason=reason, evidence=previous)

    def read_file(self, path: PurePosixPath) -> Result[bytes, OSError]:
        if self._local is not None:
            _ = self._reads.setdefault(path, None)
        return self._inputs.source.read(self._root / path)

    def _lookup(self, name: str, *, file: PurePosixPath) -> ModuleLookup:
        found = self._inputs.module(name)
        observed = self._observed.setdefault(file, dict[str, ModuleLookup]())
        observed.update(((name, found),))
        return found

    def reader(self, path: PurePosixPath) -> Callable[[str], ModuleLookup]:
        return (
            partial(self._lookup, file=path)
            if self._local is not None
            else self._inputs.module
        )

    def report(
        self,
        path: PurePosixPath,
        *,
        completion: PythonScanCompletion,
        findings: int,
    ) -> None:
        clean = (
            self._completed.get(path, True)
            and completion is PythonScanCompletion.COMPLETE
            and findings == 0
        )
        self._completed.update(((path, clean),))

    def _proof(
        self,
        path: PurePosixPath,
        *,
        snapshot: str,
    ) -> PythonCleanEvidence | None:
        if (
            path not in self._reads
            or (content := self._inputs.content(path)) is None
        ):
            return None
        match self._files.get(path):
            case None:
                return None
            case role:
                pass
        observed = self._observed.get(path, dict[str, ModuleLookup]())
        if any(isinstance(found, UnknownModule) for found in observed.values()):
            return None
        return PythonCleanEvidence(
            snapshot=snapshot,
            role=role,
            content=content,
            imports=FrozenOrderedDict(
                (name, self._inputs.answer(name)) for name in sorted(observed)
            ),
        )

    def _unchanged(self, current: _ScanInputs) -> bool:
        if self._snapshot != self._context(current):
            return False
        if any(
            self._inputs.content(file) != current.content(file)
            for file in self._files
        ):
            return False
        if any(
            current.replayed(name) != digest
            for decision in self.decisions.values()
            if decision.reuse and decision.evidence is not None
            for name, digest in decision.evidence.imports.items()
        ):
            return False
        observed = FrozenOrderedDict(
            (name, found)
            for lookups in self._observed.values()
            for name, found in lookups.items()
        )
        return all(
            self._inputs.answer(name)
            == (
                current.answer(name)
                if isinstance(found, UnknownModule)
                else current.replayed(name)
            )
            for name, found in observed.items()
        )

    def _retained(
        self,
        file: PurePosixPath,
        *,
        decision: PythonCleanDecision,
    ) -> PythonCleanEvidence | None:
        return (
            decision.evidence
            if decision.reuse and file not in self._completed
            else None
        )

    def _save(self) -> bool:
        if self._store is not None and self._snapshot is not None:
            fresh = FrozenOrderedDict(
                (file, proof)
                for file, complete in self._completed.items()
                if complete
                and (proof := self._proof(file, snapshot=self._snapshot))
                is not None
            )
            kept = FrozenOrderedDict(
                (file, evidence)
                for file, decision in self.decisions.items()
                if (evidence := self._retained(file, decision=decision))
                is not None
            )
            proofs = FrozenOrderedDict((*kept.items(), *fresh.items()))
            if proofs == self._previous or self._store.save(proofs) == Ok(True):
                self._recorded = fresh
        return True

    def finish(self) -> bool:
        return self._local is None or (
            self._unchanged(_ScanInputs(self._root)) and self._save()
        )
