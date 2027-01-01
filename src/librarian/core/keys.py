from enum import StrEnum, auto
from shlex import split
from typing import Final, NewType, final, override
lazy from collections.abc import Iterable, Iterator

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import change, record, to
from std.result import Ok, catching
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core import symbols
from librarian.core.collection import DEFAULT_DISCOVERY
from librarian.core.declarations import NO_DECLARATIONS, NO_LITERALS
from librarian.core.digests import Mode, tree_ids
from librarian.core.edges import Edge, Evidence
from librarian.core.grouping import group
from librarian.core.indexers import (
    FailedBuild,
    expected_index_input,
    index_setting,
)
from librarian.core.lockfiles import distribution_name
from librarian.core.packages import NO_MANIFESTS, PackageName
from librarian.core.symbols import owner_of
from librarian.core.tree import (
    DEPENDENCIES,
    File,
    RepoPath,
    Untracked,
    parse_path,
)
lazy from librarian.core.collection import Miscollected, PytestDiscovery
lazy from librarian.core.declarations import Declarations, Literals, Misdeclared
lazy from librarian.core.dependencies import (
    DependencyRefused,
    Installed,
    Locked,
    LockGraph,
    Reinstalled,
    Requires,
)
lazy from librarian.core.digests import Digest, FileDigest, TreeId
lazy from librarian.core.hermetic import EnvironmentFailed
lazy from librarian.core.imports import UncertainImports
lazy from librarian.core.indexers import Build
lazy from librarian.core.packages import DuplicatePackage, Manifest
lazy from librarian.core.scip import IndexerPin, IndexInfo
lazy from librarian.core.selection import Graph
lazy from librarian.core.settings import Setting
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.core.tree import FileTree, InvalidPath

Version = NewType("Version", str)
Key = NewType("Key", str)

type Lock = FrozenOrderedDict[PackageName, FrozenOrderedSet[Version]]

KEY_FORMAT: Final = "11"
NO_VERSIONS: Final = FrozenOrderedSet[Version]()
NO_ERRORS: Final = FrozenOrderedSet[RepoPath]()
NO_READERS: Final[FrozenOrderedSet[SymbolId]] = FrozenOrderedSet()
NO_LOCK: Final = FrozenOrderedDict[PackageName, FrozenOrderedSet[Version]]()
INTERPRETER_PROBE: Final = (
    "import os, platform, sys, sysconfig; print(sys.implementation.name,"
    " platform.python_version(), sys.version.replace(chr(10), ' '),"
    " os.uname().machine, sysconfig.get_config_var('Py_GIL_DISABLED') or 0, sep=chr(10))"
)


@final
@record
class Part:
    path: RepoPath


@final
@record
class Invocation:
    arguments: FrozenList[str]


@final
@record
class Indexed:
    commands: FrozenList[Invocation]

    @classmethod
    def by(cls, commands: Iterable[str]) -> Indexed:
        return cls(
            commands=FrozenList(
                Invocation(arguments=FrozenList(split(command)))
                for command in commands
            )
        )


@final
@record
class NoIndex:
    @override
    def __str__(self) -> str:
        return "no index is built for this checkout"


class Threading(StrEnum):
    GIL = auto()
    FREE_THREADED = auto()


@final
@record
class Interpreter:
    implementation: str
    version: Version
    build: str
    machine: str
    threading: Threading


@final
@record
class Pins:
    key_format: str
    librarian: Version
    python: Version | None
    interpreter: Interpreter | None
    indexers: FrozenList[IndexerPin]
    index: Indexed | NoIndex


@final
@record
class AnalyzerSetting:
    target: RepoPath | Setting
    digest: Digest


@final
@record
class AnalyzerInputs:
    index: Indexed | NoIndex
    indexers: FrozenList[IndexerPin]
    settings: FrozenList[AnalyzerSetting] = FrozenList()

    def pinned(self, pins: Pins) -> Pins:
        return change(pins, to(Pins, index=self.index, indexers=self.indexers))


@final
@record
class GraphChanged:
    @override
    def __str__(self) -> str:
        return "The graph changed while opening verification keys. Refresh and retry."


@final
@record
class IndexBehind:
    paths: FrozenList[RepoPath]

    @override
    def __str__(self) -> str:
        listed = ", ".join(str(path) for path in self.paths)
        return f"the index is behind the checkout at {listed}"


@final
@record
class IndexerMissing:
    commands: FrozenList[str]

    @override
    def __str__(self) -> str:
        listed = ", ".join(self.commands)
        return f"the pinned indexers did not index this checkout: {listed}"


def _failed(last: Build | None, *, planned: Iterable[str]) -> bool:
    match last:
        case FailedBuild(commands=commands):
            return commands == FrozenList(planned)
        case _:
            return False


def unindexed(
    index: Indexed | NoIndex,
    *,
    planned: Iterable[str],
    last: Build | None,
) -> NoIndex | IndexerMissing | None:
    wanted = FrozenList(planned)
    match index:
        case Indexed() if index == Indexed.by(wanted):
            return None
        case NoIndex() as missing if not _failed(last, planned=wanted):
            return missing
        case _:
            return IndexerMissing(commands=wanted)


@final
@record
class Unlocked:
    package: PackageName
    version: str | None
    locked: FrozenOrderedSet[Version]

    @override
    def __str__(self) -> str:
        if self.version is None:
            return f"the lock lists {self.package} but it isn't installed"
        installed = f"{self.package} {self.version} is installed"
        if not self.locked:
            return f"{installed} but the lock doesn't list it"
        return f"{installed} but the lock pins {', '.join(self.locked)}"


class AnalysisScope(StrEnum):
    SEMANTIC = auto()
    PROJECTED = auto()


@final
@record
class Snapshot:
    tree: FileTree
    files: FrozenOrderedDict[RepoPath, FileDigest]
    pins: Pins
    graph: Graph
    lock: Lock = NO_LOCK
    manifests: FrozenOrderedDict[RepoPath, Manifest] = NO_MANIFESTS
    syntax_errors: FrozenOrderedSet[RepoPath] = NO_ERRORS
    indexed_sources: FrozenOrderedSet[RepoPath] = FrozenOrderedSet[RepoPath]()
    literals: Literals = NO_LITERALS
    position_readers: FrozenOrderedSet[SymbolId] = NO_READERS
    declarations: Declarations = NO_DECLARATIONS
    collection: PytestDiscovery = DEFAULT_DISCOVERY
    uncertain_imports: UncertainImports = FrozenOrderedDict()
    name_edges: FrozenOrderedSet[Edge] = FrozenOrderedSet[Edge]()
    scope: AnalysisScope = AnalysisScope.SEMANTIC

    @property
    def project_files(self) -> OrderedMapping[RepoPath, FileDigest]:
        return FrozenOrderedDict(
            (path, digest)
            for path, digest in self.files.items()
            if DEPENDENCIES not in path.parts[:1]
        )

    @property
    def trees(self) -> FrozenOrderedDict[RepoPath, TreeId]:
        return tree_ids(self.files)

    def content(self, path: RepoPath) -> Digest | None:
        found = self.files.get(path)
        return found.content if found is not None else None

    def symbols_in(self, file: File) -> FrozenList[Symbol] | Untracked:
        found = self.graph.defines.get(file.path)
        if found is not None:
            return FrozenList(found)
        match self.content(file.path):
            case None:
                return Untracked(path=file.path)
            case content:
                return FrozenList((
                    symbols.File(path=file.path, content=content),
                ))

    def owner(self, file: File, *, line: int) -> Symbol | Untracked:
        match self.symbols_in(file):
            case Untracked() as untracked:
                return untracked
            case found:
                held = owner_of(found, line=line)
                return held if held is not None else Untracked(path=file.path)


type Edges = OrderedMapping[SymbolId, FrozenOrderedSet[Edge]]


def _resolved(
    edges: Edges,
) -> Iterator[tuple[SymbolId, FrozenOrderedSet[Edge]]]:
    yield from (
        (symbol, kept)
        for symbol, found in edges.items()
        if (
            kept := FrozenOrderedSet(
                edge for edge in found if edge.evidence is not Evidence.NAME
            )
        )
    )


def without_names(snapshot: Snapshot) -> Snapshot:
    graph = snapshot.graph
    guesses = FrozenOrderedSet(
        edge
        for edges in graph.uses.values()
        for edge in edges
        if edge.evidence is Evidence.NAME
    )
    if not guesses:
        return snapshot
    uses = FrozenOrderedDict(_resolved(graph.uses))
    users = FrozenOrderedDict(_resolved(graph.users))
    new_graph = change(
        graph,
        to(
            Graph,
            uses=uses,
            users=users,
        ),
    )
    return change(
        snapshot,
        to(
            Snapshot,
            name_edges=snapshot.name_edges | guesses,
            graph=new_graph,
        ),
    )


def _whole_project(built: IndexInfo) -> bool:
    return built.revision is not None and bool(built.revision.context.isolated)


def _indexed(path: RepoPath, *, built: IndexInfo) -> bool:
    return DEPENDENCIES not in path.parts[:1] and (
        _whole_project(built)
        or expected_index_input(str(path))
        or (built.revision is not None and index_setting(str(path)))
    )


def _settings_hashes(built: IndexInfo) -> OrderedMapping[RepoPath, Digest]:
    match built.revision:
        case None:
            return FrozenOrderedDict()
        case revision:
            return FrozenOrderedDict(
                (path, digest)
                for name, digest in revision.settings.items()
                if isinstance(path := parse_path(name), RepoPath)
            )


def index_behind(
    built: IndexInfo,
    *,
    files: OrderedMapping[RepoPath, FileDigest],
) -> IndexBehind | None:
    if not built.commands:
        return None
    hashes = FrozenOrderedDict(
        (snap.path, snap.hash) for snap in built.files
    ) | _settings_hashes(built)
    wanted = FrozenOrderedSet(
        path for path in files if _indexed(path, built=built)
    ) | FrozenOrderedSet(hashes)

    def changed(path: RepoPath) -> bool:
        digest = files.get(path)
        return (
            digest is None
            or hashes.get(path) != digest.content
            or (digest.mode is Mode.SYMLINK and _whole_project(built))
        )

    behind = FrozenList(filter(changed, wanted))
    return IndexBehind(paths=behind) if behind else None


def lock_of(locked: Iterable[Locked]) -> Lock:
    listed = FrozenList(locked)
    versions = group(
        FrozenList(
            (each.name, Version(each.version))
            for each in listed
            if each.version is not None
        )
    )
    return FrozenOrderedDict(
        (name, versions.get(name, NO_VERSIONS))
        for name in FrozenOrderedSet(each.name for each in listed)
    )


def _unlocked(installed: Installed, *, lock: Lock) -> Unlocked | None:
    name = distribution_name(installed.name)
    match lock.get(name):
        case None:
            return Unlocked(
                package=name, version=installed.version, locked=NO_VERSIONS
            )
        case locked if locked and Version(installed.version) not in locked:
            return Unlocked(
                package=name, version=installed.version, locked=locked
            )
        case _:
            return None


def _activated(
    active: OrderedSet[tuple[PackageName, str | None]],
    *,
    requires: OrderedSequence[Requires],
) -> FrozenOrderedSet[tuple[PackageName, str | None]]:
    grown = FrozenOrderedSet(active) | FrozenOrderedSet(
        each
        for edge in requires
        if (edge.package, edge.extra) in active
        for each in (
            (edge.needs, None),
            *((edge.needs, extra) for extra in edge.extras),
        )
    )
    if len(grown) == len(active):
        return grown
    return _activated(grown, requires=requires)


def _missing(
    installed: Iterable[Installed],
    *,
    applying: LockGraph,
) -> Unlocked | None:
    present = FrozenOrderedSet(
        distribution_name(each.name) for each in installed
    )
    roots = FrozenOrderedSet[tuple[PackageName, str | None]](
        (root, None) for root in applying.roots
    )
    wanted = _activated(roots, requires=applying.requires)
    missing = (
        name
        for name, _ in wanted
        if name not in present and name not in applying.roots
    )
    return next(
        (
            Unlocked(package=found, version=None, locked=NO_VERSIONS)
            for found in missing
        ),
        None,
    )


def unlocked(
    installed: Iterable[Installed],
    *,
    lock: Lock,
    applying: LockGraph,
) -> Unlocked | None:
    listed = FrozenList(installed)
    found = (_unlocked(each, lock=lock) for each in listed)
    if wrong := next((each for each in found if each is not None), None):
        return wrong
    return _missing(listed, applying=applying)


def python_pin(data: bytes | None) -> Version | None:
    lines = (data or b"").decode(errors="replace").splitlines()
    return next((Version(line.strip()) for line in lines if line.strip()), None)


def interpreter_of(printed: str) -> Interpreter | None:
    match printed.splitlines():
        case [
            implementation,
            version,
            build,
            machine,
            ("0" | "1") as threading,
        ]:
            return Interpreter(
                implementation=implementation,
                version=Version(version),
                build=build,
                machine=machine,
                threading=Threading.FREE_THREADED
                if threading == "1"
                else Threading.GIL,
            )
        case _:
            return None


@final
@record
class InterpreterLags:
    requested: Version
    resolved: Interpreter

    @override
    def __str__(self) -> str:
        return (
            f"the tree's interpreter {self.resolved.implementation}"
            f" {self.resolved.version} does not satisfy .python-version"
            f" {self.requested}; sync the tree's venv"
        )


@final
@record
class PythonRequest:
    version: str
    threading: Threading


def _parts(version: str) -> FrozenList[str]:
    return FrozenList(version.split("."))


def _request_of(requested: str) -> PythonRequest:
    version, _, _ = (
        requested.partition("-")
        if requested[:1].isdigit()
        else (requested, "", "")
    )
    return PythonRequest(
        version=version.removesuffix("+freethreaded").removesuffix("t"),
        threading=Threading.FREE_THREADED
        if version.endswith(("t", "+freethreaded"))
        else Threading.GIL,
    )


@catching(InvalidSpecifier, InvalidVersion)
def _satisfies_specifier(specifier: str, *, version: Version) -> bool:
    found = SpecifierSet(specifier)
    return bool(found) and found.contains(version)


def satisfies(pin: Version, interpreter: Interpreter) -> bool:
    prefix, separator, rest = pin.replace("@", "-", 1).partition("-")
    implementation = prefix if separator and prefix.isalpha() else None
    if (
        implementation is not None
        and implementation != interpreter.implementation
    ):
        return False
    request = _request_of(rest if implementation is not None else pin)
    if request.threading is not interpreter.threading:
        return False
    if request.version[:1].isdigit():
        parts = _parts(request.version)
        return _parts(interpreter.version)[: len(parts)] == parts
    return _satisfies_specifier(
        request.version, version=interpreter.version
    ) == Ok(True)


def interpreter_lags(pins: Pins) -> InterpreterLags | None:
    match pins:
        case Pins(
            python=str() as requested, interpreter=Interpreter() as resolved
        ) if not satisfies(requested, resolved):
            return InterpreterLags(requested=requested, resolved=resolved)
        case _:
            return None


type KeyingRefused = (
    InvalidPath
    | EnvironmentFailed
    | DuplicatePackage
    | NoIndex
    | IndexerMissing
    | IndexBehind
    | GraphChanged
    | InterpreterLags
    | DependencyRefused
    | Unlocked
    | Reinstalled
    | Misdeclared
    | Miscollected
)


@final
@record
class Opened:
    session: Snapshot
    unlinked: DuplicatePackage | None
