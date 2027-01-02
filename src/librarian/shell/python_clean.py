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
from typing import Protocol, final
lazy from ast import Module
lazy from collections.abc import Callable, Iterable, Iterator
lazy from pathlib import PurePath, PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.effect import collected, do
from std.files import resolved_path
from std.record import amend, record, stateful, to
from std.result import Err, Ok, catching, raised
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet
lazy from std.effect import Steps
lazy from std.result import Result

from librarian.core.digests import chunks_digest, content_digest, source_chunks
from librarian.core.python_bindings import (
    FoundModule,
    ModuleEvidence,
    ModuleSearch,
    Provider,
    UnknownModule,
)
from librarian.core.python_clean import (
    EMPTY_SCAN,
    ModuleInterface,
    PythonCleanEvidence,
    PythonFeatures,
    PythonScanEvidence,
    module_interface,
)
from librarian.core.symbol_kinds import ModuleReads
from librarian.core.verification import LocalBinding
from librarian.shell.external import runtime_file
from librarian.shell.file_reads import glob_paths
from librarian.shell.infrastructure import python_sources
from librarian.shell.infrastructure.notes.python_clean import (
    private_python_clean,
)
from librarian.shell.python_symbols import MissingTypeStubsError, symbol_kinds
from librarian.shell.runtime import run
lazy from librarian.core.digests import Digest
lazy from librarian.core.python_bindings import ModuleLookup
lazy from librarian.core.symbol_kinds import ReadModule, SymbolKinds
lazy from librarian.core.verification import LocalCheck
lazy from librarian.shell.file_reads import DirectoryReads


class PythonScanCompletion(Enum):
    COMPLETE = auto()
    INCOMPLETE = auto()


class ModuleOverlay(Protocol):
    @staticmethod
    def __call__(name: str, /, *, read: ReadModule) -> ModuleLookup | None: ...


@final
@stateful
class PythonFeatureQuery:
    key: str
    evaluate: Callable[[ReadModule], OrderedSet[str]]


@final
@stateful
class PythonScanPolicy:
    key: str
    implementations: FrozenList[Path]
    query: PythonFeatureQuery | None = None

    def fingerprint(self) -> str:
        return repr((
            self.key,
            self.query.key if self.query is not None else None,
        ))


@final
@record
class PythonCleanDecision:
    reason: str
    evidence: PythonCleanEvidence | None = None

    @property
    def reuse(self) -> bool:
        return self.reason == "proven"


def _signature(
    evidence: ModuleEvidence,
    *,
    files: OrderedSet[PurePath],
) -> Digest:
    selected = evidence.selected is not None and evidence.selected in files
    return content_digest(repr((evidence, selected)).encode())


def _answer(lookup: ModuleLookup, *, files: OrderedSet[PurePath]) -> Digest:
    source = lookup.source
    failed = lookup if isinstance(lookup, UnknownModule) else None
    return _signature(
        ModuleEvidence(
            search=lookup.search,
            selected=source.file if source is not None else None,
            failed_at=failed.path if failed is not None else None,
            failure=failed.reason if failed is not None else None,
        ),
        files=files,
    )


@catching(RecursionError, ValueError, TypeError)
def _interface(
    lookup: ModuleLookup,
    *,
    root: Path,
    files: OrderedSet[PurePath],
) -> ModuleInterface | None:
    match lookup:
        case FoundModule(source=source, search=search) if search.providers:
            pass
        case _:
            return None
    file = source.file
    *parents, selected = search.providers
    if (
        file.suffix != ".py"
        or not file.is_relative_to(root)
        or file.is_relative_to(root / ".venv")
        or selected.path != file
    ):
        return None
    visible = module_interface(source.tree)
    if visible is None:
        return None
    leaf = amend(selected, to(Provider, digest=visible.digest))
    providers = FrozenList(*parents, leaf)
    inputs = amend(search, to(ModuleSearch, providers=providers))
    digest = _signature(
        ModuleEvidence(search=inputs, selected=file), files=files
    )
    return amend(visible, to(ModuleInterface, digest=digest))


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


@do
def _libraries() -> Steps[FrozenOrderedSet[Path], OSError]:
    libraries = Path(base_exec_prefix) / "lib"
    groups = yield from collected((
        glob_paths(libraries, "libpython*.so*"),
        glob_paths(libraries, "libpython*.dylib"),
        glob_paths(Path(base_exec_prefix), "python*.dll"),
    ))
    found = yield from collected(
        file >> resolved_path for group in groups for file in group
    )
    return FrozenOrderedSet.of(found)


def _interpreter_libraries() -> Iterator[Path]:
    return iter(raised(_libraries() > run))


@final
@record
class ParserEnvironment:
    settings: str
    files: FrozenOrderedSet[Path]

    def chunks(self, *, reads: DirectoryReads | None) -> Iterator[bytes]:
        yield from source_chunks("python-parser", data=self.settings.encode())
        for path in self.files:
            yield from runtime_file(path, reads=reads)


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
    sources = (
        Path(executable),
        library / "ast.py",
        library / "warnings.py",
        library / "_py_warnings.py",
        *sorted(_interpreter_libraries()),
    )
    files = FrozenOrderedSet.of(path.resolve(strict=True) for path in sources)
    return ParserEnvironment(settings=settings, files=files)


@catching(OSError, AssertionError, RuntimeError, TypeError)
def _snapshot(
    inputs: python_sources.SourceInputs,
    *,
    policy: str,
    implementations: OrderedSequence[Path],
    reads: DirectoryReads | None,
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
        FrozenList.of(sys.path),
        FrozenList.of(paths),
        prefix,
        base_prefix,
        typeshed,
    ))
    manifests = _implementation_files((
        *implementations,
        Path(__file__).parent.parent,
        *(glob_paths(typeshed.parent, "*.py") > run).value,
    ))
    unique = FrozenOrderedSet.of(manifests)
    files = sorted(unique)
    blocks = FrozenList(
        *source_chunks("environment", data=metadata.encode()),
        *parser.chunks(reads=reads),
    )
    digests = FrozenOrderedDict.of_pairs(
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
    def __init__(self, root: Path, *, files: Iterable[PurePosixPath]) -> None:
        typeshed = raised(_typeshed())
        self._selected = FrozenOrderedSet[PurePath].of(
            root / file for file in files
        )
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
        self.interface = cache(self._interface)
        self.content = cache(self._content)

    def _content(self, file: PurePosixPath) -> str | None:
        data = self.source.read(self.source.root / file)
        return content_digest(data.value) if isinstance(data, Ok) else None

    def _replayed(self, name: str) -> str | None:
        match self._replay(name):
            case None:
                return None
            case answer:
                return _signature(answer, files=self._selected)

    def _answer(self, name: str) -> str:
        return _answer(self.module(name), files=self._selected)

    def _interface(self, name: str) -> ModuleInterface | None:
        match _interface(
            self.module(name), root=self.source.root, files=self._selected
        ):
            case Ok(visible):
                return visible
            case _:
                return None

    def matches(self, imports: OrderedMapping[str, str]) -> bool:
        return all(
            self.replayed(name) == digest for name, digest in imports.items()
        )

    def equivalent(self, name: str, *, previous: PythonCleanEvidence) -> bool:
        match self.replayed(name):
            case None:
                return False
            case digest if digest == previous.imports.get(name):
                return True
            case _:
                return (
                    name in previous.interfaces
                    and (visible := self.interface(name)) is not None
                    and visible.digest == previous.interfaces.get(name)
                )


@final
class PythonImports:
    def __init__(
        self,
        inputs: _ScanInputs,
        *,
        local: LocalCheck | None,
    ) -> None:
        self._inputs = inputs
        self._reads = ModuleReads() if local is not None else None
        self.observed = dict[str, ModuleLookup]()
        self._complete = True

    def _lookup(self, name: str) -> ModuleLookup:
        found = self._inputs.module(name)
        if self._reads is not None:
            self.observed.update(((name, found),))
        return found

    def __call__(self, name: str) -> ModuleLookup:
        if self._reads is not None:
            self._reads.whole(name)
        return self._lookup(name)

    def require_source(self, file: PurePosixPath) -> None:
        if self._reads is None:
            return
        expected = self._inputs.source.root / file
        names = FrozenList.of(
            name
            for name, lookup in self.observed.items()
            if lookup.source is not None and lookup.source.file == expected
        )
        if not names:
            self._complete = False
            return
        for name in names:
            self._reads.whole(name)

    def symbols(
        self,
        tree: Module,
        file: PurePosixPath,
        *,
        overlay: ModuleOverlay | None = None,
    ) -> SymbolKinds:
        def read(name: str) -> ModuleLookup:
            if overlay is None or (found := overlay(name, read=self)) is None:
                return self._lookup(name)
            self._complete = (
                self._complete
                and name in self.observed
                and not isinstance(found, UnknownModule)
            )
            return found

        root = self._inputs.source.root
        return symbol_kinds(
            tree, file=root / file, root=root, read=read, reads=self._reads
        )

    @property
    def complete(self) -> bool:
        return self._complete and not any(
            isinstance(found, UnknownModule) for found in self.observed.values()
        )

    def answers(self) -> Iterator[tuple[str, str]]:
        return (
            (name, self._inputs.answer(name)) for name in sorted(self.observed)
        )

    def interfaces(self) -> Iterator[tuple[str, str]]:
        if self._reads is None:
            return
        for name in sorted(self.observed):
            lines = self._reads.lines(name)
            if lines is None:
                continue
            visible = self._inputs.interface(name)
            if visible is not None and visible.covers(lines):
                yield name, visible.digest


@final
class _Features:
    def __init__(
        self,
        query: PythonFeatureQuery | None,
        *,
        inputs: _ScanInputs,
        snapshot: str | None,
        previous: PythonFeatures | None,
        local: LocalCheck | None,
    ) -> None:
        self.reader = PythonImports(inputs, local=local)
        self.evidence: PythonFeatures | None = None
        if query is None:
            return
        if (
            snapshot is not None
            and previous is not None
            and previous.snapshot == snapshot
            and inputs.matches(previous.imports)
        ):
            self.evidence = previous
            return
        names = FrozenOrderedSet.of(query.evaluate(self.reader))
        self.evidence = PythonFeatures(
            snapshot=snapshot,
            names=names,
            imports=FrozenOrderedDict.of_pairs(self.reader.answers()),
        )

    @property
    def names(self) -> FrozenOrderedSet[str]:
        return (
            self.evidence.names
            if self.evidence is not None
            else FrozenOrderedSet()
        )

    def unchanged(self, current: _ScanInputs) -> bool:
        return (
            self.evidence is None
            or not self.reader.complete
            or current.matches(self.evidence.imports)
        )


@final
class PythonCleanPlan:
    def __init__(
        self,
        root: Path,
        *,
        files: OrderedMapping[PurePosixPath, str],
        policy: PythonScanPolicy,
        local: LocalCheck | None,
        reads: DirectoryReads | None,
    ) -> None:
        self._root = root.absolute()
        self._files = FrozenOrderedDict.of_pairs(files.items())
        self._policy = policy
        self._local = local
        self._directories = reads
        self._inputs = _ScanInputs(self._root, files=self._files)
        self._snapshot = self._context(self._inputs)
        self._store = (
            private_python_clean(self._root, check=local)
            if self._snapshot is not None and local is not None
            else None
        )
        self._completed = dict[PurePosixPath, bool]()
        self._reads = dict[PurePosixPath, None]()
        self._imports = dict[PurePosixPath, PythonImports]()
        self._recorded: FrozenOrderedDict[
            PurePosixPath, PythonCleanEvidence
        ] = FrozenOrderedDict()
        self._previous = (
            self._store.load() if self._store is not None else EMPTY_SCAN
        )
        self._features = _Features(
            policy.query,
            inputs=self._inputs,
            snapshot=self._snapshot,
            previous=self._previous.features,
            local=local,
        )
        self.provided = self._features.names
        self.decisions = FrozenOrderedDict.of_pairs(
            (
                file,
                self._decision(file, previous=self._previous.files.get(file)),
            )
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
        if (
            self._store is None
            or not self._features.reader.complete
            or self._features.evidence != self._previous.features
        ):
            return None
        evidence = FrozenOrderedDict.of_pairs(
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
        data = repr((self._store.identity, self._features.evidence, evidence))
        return LocalBinding(content_digest(data.encode()))

    def _context(self, inputs: _ScanInputs) -> str | None:
        if self._local is None:
            return None
        state = _snapshot(
            inputs.source,
            policy=self._policy.fingerprint(),
            implementations=self._policy.implementations,
            reads=self._directories,
        )
        return state.value if isinstance(state, Ok) else None

    def _reason(
        self,
        file: PurePosixPath,
        *,
        previous: PythonCleanEvidence,
    ) -> str:
        if (
            previous.snapshot != self._snapshot
            or self.provided != self._previous.provided
        ):
            return "context-changed"
        if previous.role != self._files.get(file):
            return "role-changed"
        if previous.content != self._inputs.content(file):
            return "file-changed"
        for name in previous.imports:
            if not self._inputs.equivalent(name, previous=previous):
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
        if not self._features.reader.complete:
            return PythonCleanDecision(reason="unknown-import")
        if previous is None:
            return PythonCleanDecision(reason="missing-evidence")
        reason = self._reason(file, previous=previous)
        if reason == "proven" and previous.interfaces:
            refreshed = previous.imports | FrozenOrderedDict.of_pairs(
                (name, digest)
                for name in previous.interfaces
                if (digest := self._inputs.replayed(name)) is not None
                and previous.imports.get(name) != digest
            )
            return PythonCleanDecision(
                reason=reason,
                evidence=amend(
                    previous, to(PythonCleanEvidence, imports=refreshed)
                ),
            )
        return PythonCleanDecision(reason=reason, evidence=previous)

    def read_file(self, path: PurePosixPath) -> Result[bytes, OSError]:
        if self._local is not None:
            _ = self._reads.setdefault(path, None)
        return self._inputs.source.read(self._root / path)

    def reader(self, path: PurePosixPath) -> PythonImports:
        return self._imports.setdefault(
            path, PythonImports(self._inputs, local=self._local)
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
        imports = self.reader(path)
        if not imports.complete:
            return None
        return PythonCleanEvidence(
            snapshot=snapshot,
            role=role,
            content=content,
            imports=FrozenOrderedDict.of_pairs(imports.answers()),
            interfaces=FrozenOrderedDict.of_pairs(imports.interfaces()),
        )

    def _unchanged(self, current: _ScanInputs) -> bool:
        if self._snapshot != self._context(
            current
        ) or not self._features.unchanged(current):
            return False
        if any(
            self._inputs.content(file) != current.content(file)
            for file in self._files
        ):
            return False
        if any(
            not current.matches(decision.evidence.imports)
            for decision in self.decisions.values()
            if decision.reuse and decision.evidence is not None
        ):
            return False
        observed = FrozenOrderedDict.of_pairs(
            (name, found)
            for imports in (*self._imports.values(), self._features.reader)
            for name, found in imports.observed.items()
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
        if (
            self._store is not None
            and self._snapshot is not None
            and self._features.reader.complete
        ):
            fresh = FrozenOrderedDict.of_pairs(
                (file, proof)
                for file, complete in self._completed.items()
                if complete
                and (proof := self._proof(file, snapshot=self._snapshot))
                is not None
            )
            kept = FrozenOrderedDict.of_pairs(
                (file, evidence)
                for file, decision in self.decisions.items()
                if (evidence := self._retained(file, decision=decision))
                is not None
            )
            proofs = PythonScanEvidence(
                files=FrozenOrderedDict(*kept.items(), *fresh.items()),
                features=self._features.evidence,
            )
            if proofs == self._previous or self._store.save(proofs) == Ok(True):
                self._recorded = fresh
                self._previous = proofs
        return True

    def finish(self) -> bool:
        return self._local is None or (
            self._unchanged(_ScanInputs(self._root, files=self._files))
            and self._save()
        )
