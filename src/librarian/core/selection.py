from functools import partial
from itertools import accumulate, chain, islice, takewhile
from typing import Final, assert_never, final, override
lazy from collections.abc import (
    Callable,
    Iterable,
    Iterator,
)

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.record import record, stateful
lazy from std.collections import OrderedSet

from librarian.core import settings
from librarian.core.closures import Neighbors, reachable
from librarian.core.edges import ALL_SITES
from librarian.core.globs import Reading, globbed
from librarian.core.grouping import group, regrouped
from librarian.core.imports import FileImport, module_layout
from librarian.core.lockfiles import NO_CONFIGS
from librarian.core.packages import (
    NO_NAMES,
    NO_PACKAGES,
    PackageGraph,
    PackageName,
    consumers,
    owners,
)
from librarian.core.settings import Entry, Setting
from librarian.core.symbols import (
    TOPLEVEL,
    Class,
    SymbolId,
    TopLevel,
    module_id,
    scope_of,
)
from librarian.core.tree import (
    ROOT,
    Directory,
    File,
    FileTree,
    Language,
    RepoPath,
    Role,
    Segment,
    language_of,
    parse_path,
)
lazy from librarian.core.edges import Edge, EdgeKind, Site
lazy from librarian.core.imports import (
    ImportedPath,
    ModuleLayout,
    PartyUsers,
    module_files,
)
lazy from librarian.core.lockfiles import Configs
lazy from librarian.core.python_bindings import ModuleName
lazy from librarian.core.settings import ConfigKey, KeyPath
lazy from librarian.core.symbols import QualName, Symbol

NO_LINKS: Final = FrozenOrderedSet[RepoPath]()
PACKAGE_INIT: Final = Segment("__init__.py")
CONFTESTS: Final = FrozenOrderedSet((Segment("conftest.py"),))


@final
@record
class Under:
    directory: Directory


@final
@record
class Exactly:
    file: File


@final
@record
class OfLanguage:
    of: Selection
    language: Language


@final
@record
class OfRole:
    of: Selection
    role: Role


@final
@record
class Imports:
    of: Selection
    within: Selection


@final
@record
class ImportedBy:
    of: Selection
    within: Selection


@final
@record
class One:
    symbol: Symbol


@final
@record
class Named:
    module: ModuleName
    qualname: QualName


@final
@record
class UnknownName:
    name: Named

    @override
    def __str__(self) -> str:
        name = self.name
        return f"{name.module}:{name.qualname} names no symbol"


@final
@record
class Unparsed:
    path: RepoPath

    @override
    def __str__(self) -> str:
        return f"the index reports a syntax error in {self.path}"


@final
@record
class Defines:
    of: Selection


def all_symbols(tree: FileTree) -> Defines:
    return Defines(of=Under(directory=tree.root))


@final
@record
class DefinedIn:
    of: Selection


@final
@record
class Uses:
    of: Selection
    within: Selection
    kinds: FrozenOrderedSet[EdgeKind]
    sites: FrozenOrderedSet[Site] = ALL_SITES


@final
@record
class UsedBy:
    of: Selection
    within: Selection
    kinds: FrozenOrderedSet[EdgeKind]


@final
@record
class Dependencies:
    of: Selection


@final
@record
class Dependents:
    of: Selection


type Step = Uses | UsedBy | Imports | ImportedBy | Dependencies | Dependents


@final
@record
class Closure:
    step: Step


type Walk = Step | Closure


@final
@record
class Reached:
    of: Selection


@final
@record
class Settings:
    of: Selection
    under: KeyPath


@final
@record
class ByPath:
    of: Settings
    files: Selection


@final
@record
class ByField:
    of: Settings
    field: ConfigKey
    files: Selection


@final
@record
class Locked:
    of: Selection


@final
@record
class Union:
    parts: FrozenList[Selection]


@final
@record
class Minus:
    base: Selection
    without: Selection


type Selection = (
    Under
    | Exactly
    | OfLanguage
    | OfRole
    | Imports
    | ImportedBy
    | Defines
    | DefinedIn
    | Uses
    | UsedBy
    | Dependencies
    | Dependents
    | Closure
    | Reached
    | One
    | Named
    | Settings
    | ByPath
    | ByField
    | Locked
    | Union
    | Minus
)

type Node = File | Symbol | Setting


@final
@record
class ImportRows:
    files: FrozenList[FileImport]
    third_party: FrozenOrderedDict[str, PartyUsers]


type OwnedImports = FrozenOrderedDict[SymbolId, FrozenOrderedSet[RepoPath]]
NO_IMPORTS: Final = FrozenOrderedDict[SymbolId, FrozenOrderedSet[RepoPath]]()


@final
@record
class _Reexports:
    bindings: FrozenOrderedSet[FileImport]
    targets: FrozenOrderedDict[SymbolId, FrozenOrderedSet[RepoPath]]
    users: FrozenOrderedDict[RepoPath, FrozenOrderedSet[SymbolId]]
    readers: FrozenOrderedDict[tuple[RepoPath, str], FrozenOrderedSet[SymbolId]]


NO_REEXPORTS: Final = _Reexports(
    bindings=FrozenOrderedSet(),
    targets=FrozenOrderedDict(),
    users=FrozenOrderedDict(),
    readers=FrozenOrderedDict(),
)


@final
@record
class ImportGraph:
    imports: FrozenOrderedDict[RepoPath, OwnedImports]
    importers: FrozenOrderedDict[RepoPath, FrozenOrderedSet[SymbolId]]
    modules: ModuleLayout
    reexports: _Reexports = NO_REEXPORTS

    def targets(self, owner: SymbolId) -> FrozenOrderedSet[RepoPath]:
        imports = self.imports.get(owner.path, NO_IMPORTS)
        direct = imports.get(owner, NO_LINKS)
        return direct | self.reexports.targets.get(owner, NO_LINKS)

    def executors(self, site: ImportedPath) -> OrderedSet[SymbolId]:
        if site.deferred:
            return self.reexports.readers.get(
                (site.owner.path, site.deferred), FrozenOrderedSet()
            )
        return FrozenOrderedSet((site.owner,))

    def imported(self, path: RepoPath) -> FrozenOrderedSet[RepoPath]:
        flattened_values = chain.from_iterable(
            self.imports.get(path, NO_IMPORTS).values()
        )
        return FrozenOrderedSet(flattened_values)

    def owners(self) -> Iterator[SymbolId]:
        return chain.from_iterable(self.imports.values())

    def imported_by(self, path: RepoPath) -> OrderedSet[SymbolId]:
        direct = self.importers.get(path, FrozenOrderedSet())
        return direct | self.reexports.users.get(path, FrozenOrderedSet())

    def importer_paths(self, path: RepoPath) -> OrderedSet[RepoPath]:
        return FrozenOrderedSet(
            owner.path for owner in self.importers.get(path, ())
        )

    def replaced(
        self,
        imports: OrderedSequence[FileImport],
        *,
        paths: OrderedSet[RepoPath],
        tree: FileTree,
    ) -> ImportGraph:
        changed = FrozenList(
            file for path in paths if isinstance(file := tree.file(path), File)
        )
        edges = FrozenList(import_edges(imports, tree=tree, files=changed))
        old_owners = chain.from_iterable(
            owned.items()
            for path in paths
            if (owned := self.imports.get(path)) is not None
        )
        old = (
            (target, owner)
            for owner, targets in old_owners
            for target in targets
        )
        combined = chain(
            (
                (path, owned)
                for path, owned in self.imports.items()
                if path not in paths
            ),
            imports_by_path(edges),
        )
        return ImportGraph(
            reexports=_reexports(
                chain(
                    (
                        row
                        for row in self.reexports.bindings
                        if row.owner.path not in paths
                    ),
                    imports,
                ),
                tree=tree,
            ),
            imports=FrozenOrderedDict(combined),
            importers=regrouped(
                self.importers,
                removed=old,
                added=((target, owner) for owner, target in edges),
            ),
            modules=modules_of(tree),
        )


NO_FILE_IMPORTS: Final = ImportGraph(
    imports=FrozenOrderedDict(),
    importers=FrozenOrderedDict(),
    modules=module_layout(()),
)


@final
@record
class Graph:
    files: ImportGraph
    symbols: FrozenOrderedSet[Symbol]
    by_id: FrozenOrderedDict[SymbolId, Symbol]
    defines: FrozenOrderedDict[RepoPath, FrozenOrderedSet[Symbol]]
    uses: FrozenOrderedDict[SymbolId, FrozenOrderedSet[Edge]]
    users: FrozenOrderedDict[SymbolId, FrozenOrderedSet[Edge]]
    packages: PackageGraph
    configs: Configs

    @classmethod
    def of(
        cls,
        files: ImportGraph = NO_FILE_IMPORTS,
        *,
        symbols: OrderedSequence[Symbol],
        edges: OrderedSequence[Edge],
        packages: PackageGraph = NO_PACKAGES,
        configs: Configs = NO_CONFIGS,
    ) -> Graph:
        by_file = group(
            FrozenList((symbol.id.path, symbol) for symbol in symbols)
        )
        defines = FrozenOrderedDict.of(by_file)
        by_source = group(FrozenList((edge.src, edge) for edge in edges))
        uses = FrozenOrderedDict.of(by_source)
        by_target = group(FrozenList((edge.dst, edge) for edge in edges))
        users = FrozenOrderedDict.of(by_target)
        return cls(
            files=files,
            packages=packages,
            configs=configs,
            symbols=FrozenOrderedSet(symbols),
            by_id=FrozenOrderedDict((symbol.id, symbol) for symbol in symbols),
            defines=defines,
            uses=uses,
            users=users,
        )


def _tracked(tree: FileTree, *, path: RepoPath) -> bool:
    return isinstance(tree.file(path), File)


def _inits(target: RepoPath) -> FrozenList[RepoPath]:
    match target.parts:
        case [*directories, _] if language_of(target) is Language.PYTHON:
            enclosing = islice(
                accumulate(directories, RepoPath.child, initial=ROOT), 1, None
            )
            inits = (directory.child(PACKAGE_INIT) for directory in enclosing)
            backwards = reversed(FrozenList(inits))
            return FrozenList(backwards)
        case _:
            return FrozenList()


def package_inits(target: RepoPath, *, tree: FileTree) -> FrozenList[RepoPath]:
    def tracked(path: RepoPath) -> bool:
        return _tracked(tree, path=path)

    input_takewhile = takewhile(tracked, _inits(target))
    return FrozenList(input_takewhile)


def probed_inits(target: RepoPath, *, tree: FileTree) -> FrozenList[RepoPath]:
    found = package_inits(target, tree=tree)
    return FrozenList(_inits(target)[: len(found) + 1])


def _with_packages(
    owner: SymbolId,
    *,
    target: RepoPath,
    tree: FileTree,
) -> Iterator[tuple[SymbolId, RepoPath]]:
    yield owner, target
    yield from (
        (owner, init)
        for init in package_inits(target, tree=tree)
        if init != owner.path
    )


def enclosing(
    path: RepoPath,
    *,
    names: OrderedSet[Segment],
    tree: FileTree,
) -> OrderedSequence[RepoPath]:
    match path.parts:
        case [*directories, _]:
            within = accumulate(directories, RepoPath.child, initial=ROOT)
            return FrozenList(
                found
                for directory in within
                for name in names
                if _tracked(tree, path=(found := directory.child(name)))
            )
        case _:
            return FrozenList()


def conftests(file: File, *, tree: FileTree) -> OrderedSequence[RepoPath]:
    match file:
        case File(language=Language.PYTHON):
            return FrozenList(
                path
                for path in enclosing(file.path, names=CONFTESTS, tree=tree)
                if path != file.path
            )
        case _:
            return FrozenList()


def _own_edges(
    file: File,
    *,
    tree: FileTree,
) -> Iterable[tuple[SymbolId, RepoPath]]:
    owner = SymbolId(path=file.path, qualname=TOPLEVEL)
    return chain(
        (
            (owner, conftest)
            for conftest in conftests(file, tree=tree)
            if file.role is Role.TEST
        ),
        (
            (owner, init)
            for init in package_inits(file.path, tree=tree)
            if init != file.path
        ),
    )


def import_edges(
    imports: OrderedSequence[FileImport],
    *,
    tree: FileTree,
    files: OrderedSequence[File],
) -> Iterator[tuple[SymbolId, RepoPath]]:
    loads = FrozenOrderedSet(
        (module_id(use.owner.path) if use.deferred else use.owner, use.target)
        for use in imports
    )
    yield from (
        edge
        for owner, path in loads
        if isinstance(target := parse_path(path), RepoPath)
        for edge in _with_packages(owner, target=target, tree=tree)
    )
    yield from chain.from_iterable(
        _own_edges(file, tree=tree) for file in files
    )


def imports_by_path(
    edges: Iterable[tuple[SymbolId, RepoPath]],
) -> Iterator[tuple[RepoPath, OwnedImports]]:
    targets = group(edges)
    owners = group(
        (owner.path, (owner, paths)) for owner, paths in targets.items()
    )
    yield from (
        (path, FrozenOrderedDict(found)) for path, found in owners.items()
    )


def tree_files(tree: FileTree) -> OrderedSequence[File]:
    return FrozenList(
        node for node in tree.nodes.values() if isinstance(node, File)
    )


def _reexports(imports: Iterable[FileImport], *, tree: FileTree) -> _Reexports:
    bindings = FrozenOrderedSet(
        row for row in imports if row.deferred or row.member
    )
    delayed = group(
        ((str(row.owner.path), name), row)
        for row in bindings
        if row.deferred
        for name in (row.deferred, "*")
    )

    def reads(row: FileImport) -> Iterable[FileImport]:
        return delayed.get((row.target, row.member), ())

    def followed(row: FileImport) -> Iterator[tuple[SymbolId, FileImport]]:
        unique_reads = FrozenOrderedSet(reads(row))
        accesses = _closure(
            unique_reads,
            links=reads,
            allowed=bool,
        )
        return ((row.owner, access) for access in accesses)

    accesses = FrozenOrderedSet(
        edge
        for row in bindings
        if not row.deferred and (row.target, row.member) in delayed
        for edge in followed(row)
    )
    edges = FrozenOrderedSet(
        edge
        for owner, access in accesses
        if isinstance(target := parse_path(access.target), RepoPath)
        for edge in _with_packages(owner, target=target, tree=tree)
    )
    return _Reexports(
        bindings=bindings,
        readers=FrozenOrderedDict.of(
            group(
                ((access.owner.path, access.deferred), owner)
                for owner, access in accesses
            )
        ),
        targets=FrozenOrderedDict.of(group(edges)),
        users=FrozenOrderedDict.of(group((dst, src) for src, dst in edges)),
    )


def import_graph(
    imports: OrderedSequence[FileImport],
    *,
    tree: FileTree,
) -> ImportGraph:
    input_import_edges = import_edges(
        imports, tree=tree, files=tree_files(tree)
    )
    edges = FrozenList(input_import_edges)
    return resolved_imports(edges, bindings=imports, tree=tree)


def resolved_imports(
    edges: OrderedSequence[tuple[SymbolId, RepoPath]],
    *,
    bindings: Iterable[FileImport],
    tree: FileTree,
) -> ImportGraph:
    return ImportGraph(
        reexports=_reexports(bindings, tree=tree),
        imports=FrozenOrderedDict(imports_by_path(edges)),
        importers=FrozenOrderedDict.of(
            group((target, owner) for owner, target in edges)
        ),
        modules=modules_of(tree),
    )


def modules_of(tree: FileTree) -> ModuleLayout:
    return module_layout(
        FrozenList(str(file.path) for file in tree_files(tree))
    )


def files_of(nodes: OrderedSet[Node]) -> OrderedSet[File]:
    return FrozenOrderedSet(node for node in nodes if isinstance(node, File))


def symbols_of(nodes: OrderedSet[Node]) -> OrderedSet[Symbol]:
    return FrozenOrderedSet(
        node for node in nodes if not isinstance(node, File | Setting)
    )


def settings_of(nodes: OrderedSet[Node]) -> OrderedSet[Setting]:
    return FrozenOrderedSet(node for node in nodes if isinstance(node, Setting))


def _settings(
    selection: Settings,
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Node]:
    return FrozenOrderedSet(
        Setting(file=file, path=path)
        for file in files_of(_select(selection.of, tree=tree, graph=graph))
        for path in graph.configs.settings.get(file.path, ())
        if path.overlaps(selection.under)
    )


def _matched(
    glob: str,
    *,
    setting: Setting,
    files: OrderedSequence[File],
) -> bool:
    base = str(setting.file.path.parent)
    return any(
        globbed(file.path.parts, base=base, globs=(glob,), reading=Reading.WIDE)
        for file in files
    )


def _glob(setting: Setting, *, selection: ByPath | ByField) -> str | None:
    match (setting.path.parts[len(selection.of.under.parts) :], selection):
        case ([settings.Named(name=glob), *_], ByPath()):
            return glob
        case ([Entry(fields=fields), *_], ByField(field=field)):
            return fields.get(field)
        case _:
            return None


def _by_path(
    selection: ByPath | ByField,
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Node]:
    input_files_of = files_of(_select(selection.files, tree=tree, graph=graph))
    files = FrozenList(input_files_of)
    return FrozenOrderedSet(
        setting
        for setting in settings_of(
            _settings(selection.of, tree=tree, graph=graph)
        )
        if (glob := _glob(setting, selection=selection)) is None
        or _matched(glob, setting=setting, files=files)
    )


def locked_settings(
    nodes: OrderedSet[Node],
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Node]:
    configs = graph.configs
    keys = chain(
        chain.from_iterable(
            configs.locks_of(file.path).whole for file in files_of(nodes)
        ),
        chain.from_iterable(
            configs.locks_of(symbol.id.path).of(symbol.id)
            for symbol in symbols_of(nodes)
        ),
    )
    return FrozenOrderedSet(
        Setting(file=lockfile, path=key)
        for found, key in keys
        if isinstance(lockfile := tree.file(found), File)
    )


def _files(node: Directory | File) -> OrderedSequence[File]:
    match node:
        case Directory(children=children):
            return FrozenList(
                found for child in children for found in _files(child)
            )
        case _:
            return FrozenList((node,))


def _linked[K](
    frontier: Iterable[K],
    *,
    links: Callable[[K], Iterable[K]],
) -> OrderedSet[K]:
    return FrozenOrderedSet(linked for key in frontier for linked in links(key))


def _step[K](
    frontier: Iterable[K],
    *,
    allowed: Callable[[K], bool],
    links: Callable[[K], Iterable[K]],
) -> FrozenOrderedSet[K]:
    matching_allowed = filter(allowed, _linked(frontier, links=links))
    return FrozenOrderedSet(matching_allowed)


def _closure[K](
    starts: OrderedSet[K],
    *,
    allowed: Callable[[K], bool],
    links: Callable[[K], Iterable[K]],
) -> OrderedSet[K]:
    def following(node: K) -> FrozenOrderedSet[K]:
        matching_allowed = filter(allowed, links(node))
        return FrozenOrderedSet(matching_allowed)

    return FrozenOrderedSet(
        node for node, _ in reachable(starts, links=following)
    )


def _walk[K](
    walk: Walk,
    *,
    frontier: Iterable[K],
    allowed: Callable[[K], bool],
    links: Callable[[K], Iterable[K]],
) -> OrderedSet[K]:
    match walk:
        case Closure():
            return _closure(
                _step(frontier, allowed=allowed, links=links),
                allowed=allowed,
                links=links,
            )
        case _:
            return _step(frontier, allowed=allowed, links=links)


@final
@stateful
class _Within[K, N]:
    allows: Callable[[K], bool]
    reached: Callable[[OrderedSet[K]], Iterable[N]]


def _listed[K, N](
    nodes: OrderedSequence[N],
    *,
    key: Callable[[N], K],
) -> _Within[K, N]:
    keys = FrozenOrderedSet(key(node) for node in nodes)

    def allows(found: K) -> bool:
        return found in keys

    def reached(found: OrderedSet[K]) -> Iterator[N]:
        return (node for node in nodes if key(node) in found)

    return _Within(
        allows=allows,
        reached=reached,
    )


def _inside(path: RepoPath, *, directory: Directory, tree: FileTree) -> bool:
    parent = directory.path.parts
    return path.parts[: len(parent)] == parent and _tracked(tree, path=path)


def _stored_symbols(
    ids: OrderedSet[SymbolId],
    *,
    graph: Graph,
) -> Iterator[Symbol]:
    return (
        symbol
        for path in sorted(
            FrozenOrderedSet(symbol_id.path for symbol_id in ids)
        )
        for symbol in graph.defines.get(path, ())
        if symbol.id in ids
    )


def _files_under(
    directory: Directory,
    *,
    tree: FileTree,
) -> _Within[RepoPath, File]:
    def allows(path: RepoPath) -> bool:
        return _inside(path, directory=directory, tree=tree)

    def reached(found: OrderedSet[RepoPath]) -> Iterator[File]:
        return (
            file
            for path in sorted(found)
            if isinstance(file := tree.file(path), File)
        )

    return _Within(
        allows=allows,
        reached=reached,
    )


def _defined_under(
    directory: Directory,
    *,
    tree: FileTree,
    graph: Graph,
) -> _Within[SymbolId, Symbol]:
    def allows(symbol: SymbolId) -> bool:
        return (
            _inside(symbol.path, directory=directory, tree=tree)
            and symbol in graph.by_id
        )

    def reached(found: OrderedSet[SymbolId]) -> Iterator[Symbol]:
        return _stored_symbols(found, graph=graph)

    return _Within(
        allows=allows,
        reached=reached,
    )


def _own(directory: Directory, *, tree: FileTree) -> bool:
    return tree.nodes.get(directory.path) == directory


def _files_within(
    within: Selection,
    *,
    tree: FileTree,
    graph: Graph,
) -> _Within[RepoPath, File]:
    match within:
        case Under(directory=directory) if _own(directory, tree=tree):
            return _files_under(directory, tree=tree)
        case _:
            input_files_of = files_of(_select(within, tree=tree, graph=graph))
            items_files_of = FrozenList(input_files_of)
            return _listed(
                items_files_of,
                key=_path,
            )


def _symbols_within(
    within: Selection,
    *,
    tree: FileTree,
    graph: Graph,
) -> _Within[SymbolId, Symbol]:
    match within:
        case Defines(of=Under(directory=directory)) if _own(
            directory, tree=tree
        ):
            return _defined_under(directory, tree=tree, graph=graph)
        case _:
            input_symbols_of = symbols_of(
                _select(within, tree=tree, graph=graph)
            )
            items_symbols_of = FrozenList(input_symbols_of)
            return _listed(
                items_symbols_of,
                key=_id,
            )


def _reach[K, N](
    walk: Walk,
    *,
    seeds: OrderedSequence[K],
    within: _Within[K, N],
    links: Callable[[K], Iterable[K]],
) -> FrozenOrderedSet[N]:
    reached = _walk(walk, frontier=seeds, allowed=within.allows, links=links)
    return FrozenOrderedSet(within.reached(reached))


def _path(file: File) -> RepoPath:
    return file.path


def _id(symbol: Symbol) -> SymbolId:
    return symbol.id


def _leaf(
    selection: Under | Exactly | One | Named,
    *,
    graph: Graph,
) -> OrderedSet[Node]:
    match selection:
        case Under(directory=directory):
            return FrozenOrderedSet(_files(directory))
        case Exactly(file=file):
            return FrozenOrderedSet((file,))
        case One(symbol=symbol):
            return FrozenOrderedSet((symbol,))
        case _:
            return _named(selection, graph=graph)


def _named(selection: Named, *, graph: Graph) -> OrderedSet[Node]:
    paths = module_files(
        selection.module, layout=graph.files.modules, packages=graph.packages
    )
    return FrozenOrderedSet(
        symbol
        for path in paths
        if isinstance(found := parse_path(path), RepoPath)
        for symbol in graph.defines.get(found, ())
        if symbol.id.qualname == selection.qualname
    )


def _inner(selection: Selection) -> FrozenList[Selection]:
    match selection:
        case Under() | Exactly() | One() | Named():
            return FrozenList()
        case (
            Imports(of=of, within=other)
            | ImportedBy(of=of, within=other)
            | Uses(of=of, within=other)
            | UsedBy(of=of, within=other)
            | ByPath(of=of, files=other)
            | ByField(of=of, files=other)
            | Minus(base=of, without=other)
        ):
            return FrozenList((of, other))
        case Closure(step=step):
            return FrozenList((step,))
        case Union(parts=parts):
            return parts
        case _:
            return FrozenList((selection.of,))


def _names(selection: Selection) -> OrderedSet[Named]:
    match selection:
        case Named():
            return FrozenOrderedSet((selection,))
        case _:
            return FrozenOrderedSet(
                name for inner in _inner(selection) for name in _names(inner)
            )


def unknown_names(
    selection: Selection,
    *,
    graph: Graph,
) -> OrderedSequence[UnknownName]:
    return FrozenList(
        UnknownName(name=name)
        for name in _names(selection)
        if not _named(name, graph=graph)
    )


def node_path(node: Node) -> RepoPath:
    match node:
        case File(path=path):
            return path
        case Setting(file=file):
            return file.path
        case _:
            return node.id.path


def unparsed_in(
    selection: Selection,
    *,
    errors: OrderedSet[RepoPath],
    tree: FileTree,
    graph: Graph,
) -> Unparsed | None:
    if not errors:
        return None
    found = (
        path
        for node in select(selection, tree=tree, graph=graph)
        if (path := node_path(node)) in errors
    )
    return next((Unparsed(path=path) for path in found), None)


def _kept(selection: OfLanguage | OfRole, *, file: File) -> bool:
    match selection:
        case OfLanguage(language=language):
            return file.language is language
        case _:
            return file.role is selection.role


def _file_links(
    selection: Imports | ImportedBy,
    *,
    graph: ImportGraph,
) -> Callable[[RepoPath], OrderedSet[RepoPath]]:
    match selection:
        case Imports():
            return graph.imported
        case _:
            return graph.importer_paths


def used_symbols(
    *,
    kinds: OrderedSet[EdgeKind],
    sites: OrderedSet[Site],
    graph: Graph,
) -> Callable[[SymbolId], Iterable[SymbolId]]:
    def following(symbol: SymbolId) -> Iterator[SymbolId]:
        return (
            edge.dst
            for edge in graph.uses.get(symbol, ())
            if edge.kind in kinds and edge.site in sites
        )

    return following


def _symbol_links(
    selection: Uses | UsedBy,
    *,
    graph: Graph,
) -> Callable[[SymbolId], Iterable[SymbolId]]:
    kinds = selection.kinds
    match selection:
        case Uses(sites=sites):
            return used_symbols(kinds=kinds, sites=sites, graph=graph)
        case _:

            def following(symbol: SymbolId) -> Iterator[SymbolId]:
                return (
                    edge.src
                    for edge in graph.users.get(symbol, ())
                    if edge.kind in kinds
                )

            return following


def _defined_in(
    symbols: OrderedSet[Symbol],
    *,
    tree: FileTree,
) -> OrderedSet[Node]:
    return FrozenOrderedSet(
        found
        for symbol in symbols
        if isinstance(found := tree.file(symbol.id.path), File)
    )


def _attached(
    selection: Defines | DefinedIn | Settings | ByPath | ByField | Locked,
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Node]:
    match selection:
        case Defines(of=of):
            return FrozenOrderedSet(
                symbol
                for file in files_of(_select(of, tree=tree, graph=graph))
                for symbol in graph.defines.get(file.path, ())
            )
        case Settings():
            return _settings(selection, tree=tree, graph=graph)
        case ByPath() | ByField():
            return _by_path(selection, tree=tree, graph=graph)
        case Locked(of=of):
            return locked_settings(
                _select(of, tree=tree, graph=graph), tree=tree, graph=graph
            )
        case _:
            input_symbols_of = symbols_of(
                _select(selection.of, tree=tree, graph=graph)
            )
            return _defined_in(
                input_symbols_of,
                tree=tree,
            )


def _stepped(walk: Walk) -> Step:
    match walk:
        case Closure(step=step):
            return step
        case _:
            return walk


def _package_links(
    step: Dependencies | Dependents,
    *,
    packages: PackageGraph,
) -> Callable[[PackageName], FrozenOrderedSet[PackageName]]:
    match step:
        case Dependencies():
            links = packages.depends
        case _:
            links = consumers(packages.depends)

    def following(name: PackageName) -> FrozenOrderedSet[PackageName]:
        return links.get(name, NO_NAMES)

    return following


def _packaged(
    walk: Walk,
    *,
    step: Dependencies | Dependents,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Node]:
    owned = owners(graph.packages, tree=tree)
    seeds = FrozenOrderedSet(
        name
        for file in files_of(_select(step.of, tree=tree, graph=graph))
        for name in owned.get(file, NO_NAMES)
    )

    def allowed(name: PackageName) -> bool:
        return name in graph.packages.packages

    reached = _walk(
        walk,
        frontier=FrozenList(seeds),
        allowed=allowed,
        links=_package_links(step, packages=graph.packages),
    )
    return FrozenOrderedSet(
        file for file, names in owned.items() if not reached.isdisjoint(names)
    )


def _walked(walk: Walk, *, tree: FileTree, graph: Graph) -> OrderedSet[Node]:
    reached = _reached(walk, tree=tree, graph=graph)
    match walk:
        case Closure():
            return reached | locked_settings(reached, tree=tree, graph=graph)
        case _:
            return reached


def _reached(walk: Walk, *, tree: FileTree, graph: Graph) -> OrderedSet[Node]:
    match _stepped(walk):
        case Dependencies() | Dependents() as step:
            return _packaged(walk, step=step, tree=tree, graph=graph)
        case step:
            return _traced(walk, step=step, tree=tree, graph=graph)


def _traced(
    walk: Walk,
    *,
    step: Uses | UsedBy | Imports | ImportedBy,
    tree: FileTree,
    graph: Graph,
) -> FrozenOrderedSet[Node]:
    seeds = _select(step.of, tree=tree, graph=graph)
    match step:
        case Imports() | ImportedBy():
            reach = _reach(
                walk,
                seeds=FrozenList(file.path for file in files_of(seeds)),
                within=_files_within(step.within, tree=tree, graph=graph),
                links=_file_links(step, graph=graph.files),
            )
            return FrozenOrderedSet(reach)
        case _:
            input_reach = _reach(
                walk,
                seeds=FrozenList(symbol.id for symbol in symbols_of(seeds)),
                within=_symbols_within(step.within, tree=tree, graph=graph),
                links=_symbol_links(step, graph=graph),
            )
            return FrozenOrderedSet(input_reach)


def _members_of(symbol: SymbolId, *, graph: Graph) -> Iterator[SymbolId]:
    return (
        member.id
        for member in graph.defines.get(symbol.path, ())
        if member.id != symbol and scope_of(member) == symbol
    )


def _class_of(
    symbol: Symbol | None,
    *,
    graph: Graph,
) -> OrderedSequence[SymbolId]:
    scope = scope_of(symbol) if symbol is not None else None
    return FrozenList(
        found
        for found in (scope,)
        if found is not None and isinstance(graph.by_id.get(found), Class)
    )


def _module_of(symbol: SymbolId, *, graph: Graph) -> OrderedSequence[SymbolId]:
    toplevel = SymbolId(path=symbol.path, qualname=TOPLEVEL)
    return FrozenList(
        found
        for found in (toplevel,)
        if found != symbol and found in graph.by_id
    )


def _toplevels(
    paths: Iterable[RepoPath],
) -> Iterator[SymbolId]:
    return (SymbolId(path=path, qualname=TOPLEVEL) for path in paths)


def _in_module(symbol: SymbolId, *, graph: Graph) -> Iterator[SymbolId]:
    found = graph.by_id.get(symbol)
    return chain(
        (edge.dst for edge in graph.uses.get(symbol, ())),
        _members_of(symbol, graph=graph) if isinstance(found, Class) else (),
        found.initializers if isinstance(found, TopLevel) else (),
        _module_of(symbol, graph=graph),
    )


def _follows(symbol: SymbolId, *, graph: Graph) -> Iterator[SymbolId]:
    toplevels = _toplevels(graph.files.targets(symbol))
    return chain(
        _in_module(symbol, graph=graph),
        toplevels,
    )


def _preceded(symbol: SymbolId, *, graph: Graph) -> Iterator[SymbolId]:
    found = graph.by_id.get(symbol)
    module = graph.by_id.get(SymbolId(path=symbol.path, qualname=TOPLEVEL))
    return chain(
        (edge.src for edge in graph.users.get(symbol, ())),
        _class_of(found, graph=graph),
        (module.id,)
        if isinstance(module, TopLevel) and symbol in module.initializers
        else (),
        (
            each.id
            for each in graph.defines.get(symbol.path, ())
            if isinstance(found, TopLevel) and each.id != symbol
        ),
        graph.files.imported_by(symbol.path)
        if isinstance(found, TopLevel)
        else (),
    )


def _reached_from(
    seeds: OrderedSet[Symbol],
    *,
    tree: FileTree,
    graph: Graph,
) -> FrozenOrderedSet[Node]:
    ids = FrozenOrderedSet(seed.id for seed in seeds)

    def allowed(symbol: SymbolId) -> bool:
        return symbol in graph.by_id

    def following(symbol: SymbolId) -> Iterable[SymbolId]:
        return _follows(symbol, graph=graph)

    reached = _closure(
        ids,
        allowed=allowed,
        links=following,
    )
    found = FrozenOrderedSet[Node](_stored_symbols(reached, graph=graph))
    return found | locked_settings(found, tree=tree, graph=graph)


@final
@record
class Followed:
    pass


@final
@record
class Over:
    within: Selection
    kinds: FrozenOrderedSet[EdgeKind]
    sites: FrozenOrderedSet[Site]


type Relation = Followed | Over


@final
@record
class Rooted:
    relation: Relation
    seeds: Selection


def rooted(selection: Selection) -> Rooted | None:
    match selection:
        case Reached(of=of):
            return Rooted(relation=Followed(), seeds=of)
        case Closure(step=Uses(of=of, within=within, kinds=kinds, sites=sites)):
            return Rooted(
                relation=Over(within=within, kinds=kinds, sites=sites),
                seeds=of,
            )
        case _:
            return None


type Links = Neighbors[SymbolId]


def relation_links(
    relation: Relation,
    *,
    tree: FileTree,
    graph: Graph,
) -> Links:
    match relation:
        case Followed():

            def following(symbol: SymbolId) -> FrozenOrderedSet[SymbolId]:
                def allowed(found: SymbolId) -> bool:
                    return found in graph.by_id

                return _step(
                    (symbol,),
                    allowed=allowed,
                    links=partial(_follows, graph=graph),
                )

            return following
        case Over(within=within, kinds=kinds, sites=sites):
            allowed = _symbols_within(within, tree=tree, graph=graph).allows

            def following(symbol: SymbolId) -> FrozenOrderedSet[SymbolId]:
                return _step(
                    (symbol,),
                    allowed=allowed,
                    links=used_symbols(kinds=kinds, sites=sites, graph=graph),
                )

            return following
        case _:
            assert_never(relation)


def digest_links(relation: Relation, *, tree: FileTree, graph: Graph) -> Links:
    match relation:
        case Followed():

            def following(symbol: SymbolId) -> FrozenOrderedSet[SymbolId]:
                def allowed(found: SymbolId) -> bool:
                    return found in graph.by_id

                return _step(
                    (symbol,),
                    allowed=allowed,
                    links=partial(_in_module, graph=graph),
                )

            return following
        case Over():
            return relation_links(relation, tree=tree, graph=graph)
        case _:
            assert_never(relation)


def rooted_starts(
    rooted: Rooted,
    *,
    links: Links,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[SymbolId]:
    seeds = FrozenOrderedSet(
        symbol.id
        for symbol in symbols_of(_select(rooted.seeds, tree=tree, graph=graph))
    )
    match rooted.relation:
        case Followed():
            return FrozenOrderedSet(
                seed for seed in seeds if seed in graph.by_id
            )
        case Over():
            return _linked(seeds, links=links)
        case _:
            assert_never(rooted.relation)


def preceding(graph: Graph) -> Links:
    def following(symbol: SymbolId) -> FrozenOrderedSet[SymbolId]:
        def allowed(found: SymbolId) -> bool:
            return found in graph.by_id

        return _step(
            (symbol,),
            allowed=allowed,
            links=partial(_preceded, graph=graph),
        )

    return following


def stored_ids(graph: Graph) -> OrderedSet[SymbolId]:
    stored = _stored_symbols(FrozenOrderedSet(graph.by_id), graph=graph)
    return FrozenOrderedSet(symbol.id for symbol in stored)


def seeded(
    selection: Selection,
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[SymbolId]:
    found = symbols_of(_select(selection, tree=tree, graph=graph))
    return FrozenOrderedSet(symbol.id for symbol in found)


def _gathered(
    selection: Union | Reached,
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Node]:
    match selection:
        case Union(parts=parts):
            return FrozenOrderedSet(
                node
                for part in parts
                for node in _select(part, tree=tree, graph=graph)
            )
        case Reached(of=of):
            input_symbols_of = symbols_of(_select(of, tree=tree, graph=graph))
            return _reached_from(
                input_symbols_of,
                tree=tree,
                graph=graph,
            )
        case _:
            assert_never(selection)


def _select(
    selection: Selection,
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Node]:
    match selection:
        case Under() | Exactly() | One() | Named():
            return _leaf(selection, graph=graph)
        case OfLanguage() | OfRole():
            return FrozenOrderedSet(
                file
                for file in files_of(
                    _select(selection.of, tree=tree, graph=graph)
                )
                if _kept(selection, file=file)
            )
        case (
            Imports()
            | ImportedBy()
            | Uses()
            | UsedBy()
            | Dependencies()
            | Dependents()
            | Closure()
        ):
            return _walked(selection, tree=tree, graph=graph)
        case (
            Defines()
            | DefinedIn()
            | Settings()
            | ByPath()
            | ByField()
            | Locked()
        ):
            return _attached(selection, tree=tree, graph=graph)
        case Union() | Reached():
            return _gathered(selection, tree=tree, graph=graph)
        case _:
            return _select(selection.base, tree=tree, graph=graph) - _select(
                selection.without, tree=tree, graph=graph
            )


def _stored(node: Node, *, tree: FileTree, graph: Graph) -> OrderedSet[Node]:
    match node:
        case File():
            return FrozenOrderedSet(
                found for found in (node,) if tree.file(node.path) == found
            )
        case Setting(file=file):
            return FrozenOrderedSet(
                found
                for found in (node,)
                if tree.file(file.path) == file
                and graph.configs.digest_of(node) is not None
            )
        case _:
            return FrozenOrderedSet(
                symbol
                for symbol in graph.defines.get(node.id.path, ())
                if symbol.id == node.id
            )


def select(
    selection: Selection,
    *,
    tree: FileTree,
    graph: Graph,
) -> FrozenOrderedSet[Node]:
    found = _select(selection, tree=tree, graph=graph)
    if len(found) == 1:
        first = next(iter(found))
        stored = _stored(first, tree=tree, graph=graph)
        return FrozenOrderedSet(stored)
    tracked = files_of(found)
    files = (
        node
        for node in (tree.nodes.values() if tracked else ())
        if isinstance(node, File) and node in tracked
    )
    ids = FrozenOrderedSet(symbol.id for symbol in symbols_of(found))
    symbols = _stored_symbols(ids, graph=graph)
    combined_files = chain(files, symbols, settings_of(found))
    return FrozenOrderedSet(combined_files)
