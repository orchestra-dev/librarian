from dataclasses import replace
from enum import StrEnum, auto
from itertools import accumulate, chain, islice
from pathlib import PurePosixPath
from typing import Final, NewType, assert_never, final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record, stateful
from tree_sitter import Node
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.grouping import group
from librarian.core.languages import (
    TSX,
    TYPESCRIPT,
    Grammar,
    LanguageSpec,
    python_parameters,
    spec_for,
    text,
)
from librarian.core.packages import Package, PackageGraph, PackageName
from librarian.core.python_bindings import ModuleName
from librarian.core.symbols import (
    TOPLEVEL,
    Class,
    SymbolId,
    bound_name,
    declarations,
    innermost,
    lazy_import,
    start_of,
)
from librarian.core.tree import (
    DEPENDENCIES,
    ROOT,
    Directory,
    RepoPath,
    normalized,
)
lazy from librarian.core.collection import PytestDiscovery
lazy from librarian.core.symbols import Declaration, ParsedSource

PYTHON_MODULE: Final = FrozenList(("{}.py", "{}/__init__.py"))
PYTHON_PACKAGE: Final = FrozenOrderedSet(("__init__.py", "__init__.pyi"))
RUST_MODULE: Final = FrozenList(("{}.rs", "{}/mod.rs"))
RUST_ROOTS: Final = FrozenOrderedSet(("lib.rs", "main.rs"))
RUST_MODULE_FILES: Final = FrozenOrderedSet(("lib.rs", "main.rs", "mod.rs"))
RUST_PREFIXES: Final = FrozenOrderedSet(("crate", "self", "super"))
SCRIPT_EXTENSIONS: Final = TYPESCRIPT.extensions | TSX.extensions
SCRIPT_MODULE: Final = (
    "{}",
    *(f"{{}}{extension}" for extension in SCRIPT_EXTENSIONS),
    *(f"{{}}/index{extension}" for extension in SCRIPT_EXTENSIONS),
)
SOURCE_ROOT: Final = "src"
MOUNTS: Final = PurePosixPath(DEPENDENCIES)
CURRENT: Final = "."
SCOPE: Final = "@"
PACKAGE_INDEX: Final = "src/index.ts"


class Anchor(StrEnum):
    REPO = auto()
    SOURCES = auto()
    PACKAGE = auto()


class Ecosystem(StrEnum):
    PYTHON = auto()
    NPM = auto()
    CARGO = auto()


@final
@record
class ThirdParty:
    ecosystem: Ecosystem
    name: str


@final
@record
class WholeModule:
    pass


WHOLE_MODULE: Final = WholeModule()


@final
@record
class UsedBy:
    symbols: FrozenOrderedSet[SymbolId]


type ImportUsers = UsedBy | WholeModule
type Binding = FrozenOrderedSet[str] | WholeModule
type PartyUsers = FrozenOrderedDict[ThirdParty, ImportUsers]


ImportFilePath = NewType("ImportFilePath", str)


@final
@record
class ImportedPath:
    owner: SymbolId
    target: str
    anchor: Anchor
    users: ImportUsers
    deferred: str = ""
    member: str = ""


@final
@record
class FileImport:
    owner: SymbolId
    target: str
    deferred: str = ""
    member: str = ""


@final
@record
class _Namespace:
    qualifier: str


@final
@record
class _Member:
    name: str


@final
@record
class _Initialize:
    pass


INITIALIZE: Final = _Initialize()


@final
@record
class _Candidate:
    target: str
    anchor: Anchor
    binds: Binding
    access: _Member | _Namespace | _Initialize = INITIALIZE

    @property
    def member(self) -> str:
        return self.access.name if isinstance(self.access, _Member) else ""


@final
@record
class _Use:
    segments: FrozenList[str]
    binds: Binding


NO_USE: Final = _Use(segments=FrozenList(), binds=FrozenOrderedSet())


def _join(left: str, right: str) -> str:
    return f"{left}/{right}"


def _modules(
    parts: Iterable[str],
    *,
    forms: OrderedSequence[str],
) -> OrderedSequence[str]:
    return FrozenList(
        form.format(prefix)
        for prefix in accumulate(parts, _join)
        for form in forms
    )


def _under(
    base: PurePosixPath,
    *,
    targets: Iterable[str],
) -> OrderedSequence[str]:
    return FrozenList(str(base / target) for target in targets)


def _climb(source_name: str, *, levels: int) -> PurePosixPath:
    parents = PurePosixPath(source_name).parents
    return next(islice(parents, levels, None), PurePosixPath())


def _dotted(node: Node) -> FrozenList[str]:
    match node.type:
        case "aliased_import":
            return _dotted(node.child_by_field_name("name") or node)
        case "dotted_name":
            return FrozenList(text(node).split("."))
        case _:
            return FrozenList()


def _relative(
    source_name: str,
    *,
    node: Node,
) -> tuple[PurePosixPath, FrozenList[str]]:
    prefix, *rest = node.named_children
    parts = FrozenList(chain.from_iterable(_dotted(part) for part in rest))
    level = text(prefix).count(".")
    return _climb(source_name, levels=level - 1), parts


def _python_from(
    source_name: str,
    *,
    node: Node,
) -> OrderedSequence[_Candidate]:
    match module := node.child_by_field_name("module_name"):
        case Node(type="relative_import"):
            base, parts = _relative(source_name, node=module)
            anchor = Anchor.REPO
        case Node():
            base, parts = PurePosixPath(), _dotted(module)
            anchor = Anchor.SOURCES
        case _:
            return FrozenList()
    names = node.children_by_field_name("name")
    package = ("__init__.py",) if anchor is Anchor.REPO else ()
    roots = (*package, *_modules(parts, forms=PYTHON_MODULE))
    sources = roots[-len(PYTHON_MODULE) :]

    def parents(member: str, *, binds: Binding) -> Iterator[_Candidate]:
        yield from (
            _Candidate(
                target=str(base / target),
                anchor=anchor,
                binds=binds,
                access=_Member(name=member)
                if target in sources
                else INITIALIZE,
            )
            for target in roots
        )

    if not names:
        return FrozenList(parents("*", binds=WHOLE_MODULE))

    def candidates(name: Node) -> Iterator[_Candidate]:
        member = ".".join(_dotted(name))
        binds = FrozenOrderedSet((bound_name(name),))
        yield from parents(member, binds=binds)
        yield from (
            _Candidate(
                target=str(base / form.format("/".join((*parts, member)))),
                anchor=anchor,
                binds=binds,
                access=_Namespace(qualifier=""),
            )
            for form in PYTHON_MODULE
        )

    return FrozenList(
        candidate for name in names for candidate in candidates(name)
    )


def _python_module(name: Node) -> Iterator[_Candidate]:
    parts = _dotted(name)
    binds = FrozenOrderedSet((bound_name(name),))
    for depth, stem in enumerate(accumulate(parts, _join), 1):
        if name.type == "aliased_import":
            access = (
                _Namespace(qualifier="") if depth == len(parts) else INITIALIZE
            )
        else:
            access = _Namespace(qualifier=".".join(parts[1:depth]))
        yield from (
            _Candidate(
                target=form.format(stem),
                anchor=Anchor.SOURCES,
                binds=binds,
                access=access,
            )
            for form in PYTHON_MODULE
        )


def _python(source_name: str, *, node: Node) -> OrderedSequence[_Candidate]:
    match node.type:
        case "import_statement":
            return FrozenList(
                chain.from_iterable(
                    _python_module(name)
                    for name in node.children_by_field_name("name")
                )
            )
        case "import_from_statement":
            return _python_from(source_name, node=node)
        case _:
            return FrozenList()


def _script_targets(target: str) -> OrderedSet[str]:
    stems = FrozenOrderedSet((
        target,
        str(PurePosixPath(target).with_suffix("")),
    ))
    return FrozenOrderedSet(
        form.format(stem) for stem in stems for form in SCRIPT_MODULE
    )


def _script_names(node: Node) -> FrozenList[Node]:
    match node.type:
        case "identifier":
            return FrozenList((node,))
        case "import_specifier":
            return FrozenList((
                node.child_by_field_name("alias")
                or node.child_by_field_name("name")
                or node,
            ))
        case _:
            return FrozenList(
                chain.from_iterable(
                    _script_names(child) for child in node.named_children
                )
            )


def _script_binds(node: Node) -> Binding:
    clauses = (
        child for child in node.named_children if child.type == "import_clause"
    )
    match next(clauses, None):
        case Node() as clause:
            mapped_text = map(text, _script_names(clause))
            return FrozenOrderedSet(mapped_text)
        case _:
            return WHOLE_MODULE


def _script(source_name: str, *, node: Node) -> OrderedSequence[_Candidate]:
    match node.child_by_field_name("source"):
        case Node() as source:
            spec = text(source).strip("\"'")
        case _:
            return FrozenList()
    binds = _script_binds(node)
    if not spec.startswith(CURRENT):
        return FrozenList((
            _Candidate(target=spec, anchor=Anchor.PACKAGE, binds=binds),
        ))
    target = normalized(f"{PurePosixPath(source_name).parent}/{spec}")
    return FrozenList(
        _Candidate(target=found, anchor=Anchor.REPO, binds=binds)
        for found in _script_targets(target)
    )


def _joined_use(head: _Use, *, tail: _Use) -> _Use:
    match tail.segments:
        case ["self"]:
            binds = head.binds
        case _:
            binds = tail.binds
    return _Use(
        segments=FrozenList((*head.segments, *tail.segments)), binds=binds
    )


def _rebound(uses: Iterable[_Use], *, binds: Binding) -> OrderedSequence[_Use]:
    return FrozenList(replace(use, binds=binds) for use in uses)


def _use_paths(node: Node) -> OrderedSequence[_Use]:
    match node.type:
        case "scoped_identifier" | "scoped_use_list":
            heads = _scope(node.child_by_field_name("path"))
            tails = _use_paths(
                node.child_by_field_name("name")
                or node.child_by_field_name("list")
                or node
            )
            return FrozenList(
                _joined_use(head, tail=tail) for head in heads for tail in tails
            )
        case "use_list":
            return FrozenList(
                chain.from_iterable(
                    _use_paths(child) for child in node.named_children
                )
            )
        case "use_as_clause":
            alias = node.child_by_field_name("alias") or node
            return _rebound(
                _use_paths(node.child_by_field_name("path") or node),
                binds=FrozenOrderedSet((text(alias),)),
            )
        case "use_wildcard":
            items = FrozenList(
                chain.from_iterable(
                    _use_paths(child) for child in node.named_children
                )
            )
            return _rebound(
                items,
                binds=WHOLE_MODULE,
            )
        case "identifier" | "crate" | "self" | "super":
            name = text(node)
            return FrozenList((
                _Use(
                    segments=FrozenList((name,)),
                    binds=FrozenOrderedSet((name,)),
                ),
            ))
        case _:
            return FrozenList()


def _scope(node: Node | None) -> OrderedSequence[_Use]:
    match node:
        case Node():
            return _use_paths(node)
        case _:
            return FrozenList((NO_USE,))


def _crate_root(source_name: str) -> PurePosixPath:
    return next(
        (
            parent
            for parent in PurePosixPath(source_name).parents
            if parent.name == SOURCE_ROOT
        ),
        PurePosixPath(),
    )


def _module_of(source_name: str, *, root: PurePosixPath) -> FrozenList[str]:
    relative = PurePosixPath(source_name).relative_to(root)
    if relative.name in RUST_MODULE_FILES:
        return FrozenList(relative.parent.parts)
    return FrozenList(relative.with_suffix("").parts)


def _parent(module: OrderedSequence[str]) -> OrderedSequence[str]:
    match module:
        case [*parent, _]:
            return FrozenList(parent)
        case _:
            return module


def _local(
    module: OrderedSequence[str],
    *,
    segments: Iterable[str],
) -> FrozenList[str]:
    match FrozenList(segments):
        case ["crate", *rest]:
            return _local(FrozenList(), segments=rest)
        case ["super", *rest]:
            return _local(_parent(module), segments=rest)
        case ["self", *rest]:
            return _local(module, segments=rest)
        case _:
            return FrozenList((
                *module,
                *(part for part in segments if part != "self"),
            ))


def _rust_use(source_name: str, *, use: _Use) -> FrozenList[_Candidate]:
    segments = use.segments
    root = _crate_root(source_name)
    module = _local(_module_of(source_name, root=root), segments=segments)
    local = (*RUST_ROOTS, *_modules(module, forms=RUST_MODULE))
    crate, *inner = segments
    crates = FrozenOrderedSet((crate, crate.replace("_", "-")))
    external = (
        target
        for name in crates
        for target in (
            f"{name}/{SOURCE_ROOT}/lib.rs",
            *(
                f"{name}/{SOURCE_ROOT}/{inside}"
                for inside in _modules(inner, forms=RUST_MODULE)
            ),
        )
        if crate not in RUST_PREFIXES
    )
    return FrozenList((
        *(
            _Candidate(target=target, anchor=Anchor.REPO, binds=use.binds)
            for target in _under(root, targets=local)
        ),
        *(
            _Candidate(target=target, anchor=Anchor.SOURCES, binds=use.binds)
            for target in external
        ),
    ))


def _rust(source_name: str, *, node: Node) -> FrozenList[_Candidate]:
    match node.type:
        case "use_declaration":
            return FrozenList(
                chain.from_iterable(
                    _rust_use(source_name, use=use)
                    for use in _use_paths(
                        node.child_by_field_name("argument") or node
                    )
                    if use.segments
                )
            )
        case _:
            return FrozenList()


@final
@stateful
class _Owners:
    declared: OrderedSequence[Declaration]
    toplevel: SymbolId

    def of(self, node: Node) -> SymbolId:
        found = innermost(self.declared, position=start_of(node))
        return found.id if found is not None else self.toplevel


def _executors(
    node: Node,
    *,
    owners: _Owners,
    spec: LanguageSpec,
) -> OrderedSequence[SymbolId]:
    found = innermost(owners.declared, position=start_of(node))
    if found is None:
        return FrozenList((owners.toplevel,))
    match found:
        case Class() if spec.grammar is Grammar.PYTHON:
            return FrozenList((found.id, owners.toplevel))
        case _:
            pass
    return FrozenList((found.id,))


def _member(node: Node, *, spec: LanguageSpec) -> bool:
    parent = node.parent
    return (
        parent is not None
        and (field := spec.member_fields.get(parent.type)) is not None
        and parent.child_by_field_name(field) == node
    )


def _names_one_of(
    node: Node,
    *,
    names: OrderedSet[str],
    spec: LanguageSpec,
) -> bool:
    return (
        node.type in spec.identifier_types
        and text(node) in names
        and not _member(node, spec=spec)
    )


@final
@record
class _Read:
    owner: SymbolId
    user: SymbolId
    member: str = ""
    qualifier: str = ""

    def follows(self, path: _Candidate, *, owner: SymbolId) -> bool:
        if owner.qualname != TOPLEVEL and self.owner != owner:
            return False
        return not self.member or (
            isinstance(path.access, _Namespace)
            and path.access.qualifier == self.qualifier
        )


type _Reads = OrderedMapping[str, FrozenOrderedSet[_Read]]


def _expressions(node: Node, *, spec: LanguageSpec) -> Iterator[Node]:
    if node.type in spec.import_types:
        return
    yield node
    for child in node.named_children:
        yield from _expressions(child, spec=spec)


def _declares(node: Node) -> bool:
    parent = node.parent
    if parent is None:
        return False
    return (
        parent.type in {"parameters", "typed_parameter", "lambda_parameters"}
        or parent.child_by_field_name("name") == node
        or (
            parent.type == "assignment"
            and parent.child_by_field_name("left") == node
        )
    )


def _executing(
    node: Node,
    *,
    name: str,
    owners: _Owners,
    spec: LanguageSpec,
) -> SymbolId | None:
    parent = node.parent
    if parent is None:
        return owners.toplevel
    if node.type == "type" and (
        parent.type in spec.function_types
        or parent.type in {"typed_parameter", "typed_default_parameter"}
    ):
        return owners.of(node)
    if (
        parent.type in spec.function_types
        and parent.child_by_field_name(spec.body_field) == node
    ):
        return None if name in python_parameters(parent) else owners.of(node)
    return _executing(parent, name=name, owners=owners, spec=spec)


def _members(
    node: Node,
    *,
    read: _Read,
    qualifier: str = "",
) -> Iterator[_Read]:
    parent = node.parent
    if parent is None or parent.type != "attribute":
        return
    member = parent.child_by_field_name("attribute")
    if member is None:
        return
    name = text(member)
    yield replace(read, member=name, qualifier=qualifier)
    yield from _members(
        parent,
        read=read,
        qualifier=f"{qualifier}.{name}" if qualifier else name,
    )


def _read_by(
    node: Node,
    *,
    owners: _Owners,
    spec: LanguageSpec,
) -> Iterator[_Read]:
    user = owners.of(node)
    if spec.grammar is not Grammar.PYTHON:
        yield _Read(owner=user, user=user)
        return
    if _declares(node):
        return
    owner = _executing(node, name=text(node), owners=owners, spec=spec)
    if owner is None:
        return
    read = _Read(owner=owner, user=user)
    yield read
    yield from _members(node, read=read)


def _named_uses(
    root: Node,
    *,
    names: OrderedSet[str],
    spec: LanguageSpec,
    owners: _Owners,
) -> _Reads:
    return group(
        (text(node), read)
        for node in _expressions(root, spec=spec)
        if _names_one_of(node, names=names, spec=spec)
        for read in _read_by(node, owners=owners, spec=spec)
    )


def _users(
    binds: Binding,
    *,
    owner: SymbolId,
    uses: _Reads,
) -> ImportUsers:
    match binds:
        case WholeModule():
            return binds
        case _ if owner.qualname != TOPLEVEL:
            return UsedBy(symbols=FrozenOrderedSet((owner,)))
        case names:
            used = (read.user for name in names for read in uses.get(name, ()))
            return UsedBy(symbols=FrozenOrderedSet((owner, *used)))


@final
@stateful
class _Statement:
    owner: SymbolId
    paths: OrderedSequence[_Candidate]
    node: Node

    def sites(
        self,
        *,
        uses: _Reads,
        spec: LanguageSpec,
    ) -> Iterator[ImportedPath]:
        for path in self.paths:
            yield from _sites(path, statement=self, uses=uses, spec=spec)


def _sites(
    path: _Candidate,
    *,
    statement: _Statement,
    spec: LanguageSpec,
    uses: _Reads,
) -> Iterator[ImportedPath]:
    owner = statement.owner
    deferred = lazy_import(statement.node, spec=spec)
    original = ImportedPath(
        owner=owner,
        target=path.target,
        anchor=path.anchor,
        member=path.member,
        users=_users(path.binds, owner=owner, uses=uses),
    )
    match deferred, path.binds:
        case (False, _) | (True, WholeModule()):
            yield original
        case _:
            pass
    for name in _bound_names(path.binds):
        if deferred:
            yield replace(original, deferred=name)
        yield from (
            replace(
                original,
                owner=read.owner,
                member=read.member or path.member,
                users=UsedBy(symbols=FrozenOrderedSet((read.owner, read.user))),
            )
            for read in uses.get(name, ())
            if (deferred or read.member) and read.follows(path, owner=owner)
        )


def _joined_users(users: OrderedSet[ImportUsers]) -> ImportUsers:
    if any(isinstance(each, WholeModule) for each in users):
        return WHOLE_MODULE
    return UsedBy(
        symbols=FrozenOrderedSet(
            chain.from_iterable(
                each.symbols for each in users if isinstance(each, UsedBy)
            )
        )
    )


def _bound_names(binds: Binding) -> FrozenOrderedSet[str]:
    match binds:
        case WholeModule():
            return FrozenOrderedSet()
        case names:
            return names


def imported_paths(parsed: ParsedSource) -> OrderedSequence[ImportedPath]:
    named = str(parsed.path)
    spec = parsed.spec
    match spec.grammar:
        case Grammar.PYTHON:
            candidates = _python
        case Grammar.TYPESCRIPT | Grammar.TSX:
            candidates = _script
        case Grammar.RUST:
            candidates = _rust
        case _:
            assert_never(spec.grammar)
    items_values = FrozenList(parsed.symbols.values())
    owners = _Owners(
        declared=declarations(items_values),
        toplevel=SymbolId(path=parsed.path, qualname=TOPLEVEL),
    )
    found = FrozenList(
        _Statement(owner=owner, paths=candidates(named, node=node), node=node)
        for node in _import_nodes(parsed.root, types=spec.import_types)
        for owner in _executors(node, owners=owners, spec=spec)
    )
    bound = chain.from_iterable(
        _bound_names(each.binds)
        for statement in found
        for each in statement.paths
    )
    uses = _named_uses(
        parsed.root, names=FrozenOrderedSet(bound), spec=spec, owners=owners
    )
    sites = chain.from_iterable(
        statement.sites(uses=uses, spec=spec) for statement in found
    )
    users = group(
        (
            (site.owner, site.target, site.anchor, site.deferred, site.member),
            site.users,
        )
        for site in sites
    )
    return FrozenList(
        ImportedPath(
            owner=owner,
            target=target,
            anchor=anchor,
            deferred=deferred,
            member=member,
            users=_joined_users(each),
        )
        for (owner, target, anchor, deferred, member), each in users.items()
    )


def _import_nodes(node: Node, *, types: OrderedSet[str]) -> FrozenList[Node]:
    if node.type in types:
        return FrozenList((node,))
    return FrozenList(
        chain.from_iterable(
            _import_nodes(child, types=types) for child in node.named_children
        )
    )


def _named(specifier: str) -> tuple[PackageName, str]:
    parts = specifier.split("/")
    size = 2 if specifier.startswith(SCOPE) else 1
    return PackageName("/".join(parts[:size])), "/".join((
        CURRENT,
        *parts[size:],
    ))


def _existing(
    root: Directory,
    *,
    candidate: str,
    files: OrderedSet[ImportFilePath],
) -> OrderedSequence[str]:
    targets = _script_targets(normalized(f"{root.path}/{candidate}"))
    return FrozenList(target for target in targets if target in files)


def _entry(
    specifier: str,
    *,
    packages: PackageGraph,
    files: OrderedSet[ImportFilePath],
) -> OrderedSequence[str]:
    name, subpath = _named(specifier)
    match packages.packages.get(name):
        case Package(root=root, entries=entries):
            fallback = PACKAGE_INDEX if subpath == CURRENT else subpath
            found = (
                _existing(root, candidate=candidate, files=files)
                for candidate in (*entries.get(subpath, ()), fallback)
            )
            return next((targets for targets in found if targets), FrozenList())
        case _:
            return FrozenList()


def _resolved(
    target: str,
    *,
    anchor: Anchor,
    roots: Iterable[str],
    layout: ModuleLayout,
    packages: PackageGraph,
) -> OrderedSequence[str]:
    match anchor, layout.found_under.get(target):
        case Anchor.REPO, _:
            return FrozenList((target,) if target in layout.files else ())
        case Anchor.PACKAGE, _:
            return _entry(target, packages=packages, files=layout.files)
        case _, None:
            return FrozenList()
        case _, under:
            return FrozenList(
                _joined(root, target=target) for root in roots if root in under
            )


def _joined(root: str, *, target: str) -> str:
    return target if root == CURRENT else f"{root}/{target}"


def _splits(module_name: str) -> OrderedSequence[tuple[str, str]]:
    parts = module_name.split("/")
    return FrozenList(
        ("/".join(parts[:index]) or CURRENT, "/".join(parts[index:]))
        for index in range(len(parts))
    )


def _roots_by_target(
    files: Iterable[str],
) -> FrozenOrderedDict[str, FrozenOrderedSet[str]]:
    grouped = group(
        FrozenList(
            (target, root) for path in files for root, target in _splits(path)
        )
    )
    return FrozenOrderedDict.of(grouped)


@final
@record
class ModuleLayout:
    files: FrozenOrderedSet[ImportFilePath]
    python_packages: FrozenOrderedSet[str]
    sources: FrozenOrderedSet[str]
    found_under: FrozenOrderedDict[str, FrozenOrderedSet[str]]


def module_layout(files: Iterable[str]) -> ModuleLayout:
    known = FrozenOrderedSet(ImportFilePath(path) for path in files)
    parents = FrozenList(PurePosixPath(path) for path in known)
    return ModuleLayout(
        files=known,
        python_packages=FrozenOrderedSet(
            str(path.parent) for path in parents if path.name in PYTHON_PACKAGE
        ),
        sources=FrozenOrderedSet(
            str(parent)
            for path in parents
            for parent in path.parents
            if parent.name == SOURCE_ROOT or parent.parent == MOUNTS
        ),
        found_under=_roots_by_target(known),
    )


@final
@record
class UncertainImport:
    module: ModuleName
    roots: FrozenOrderedSet[RepoPath]

    def resolved_by(self, paths: OrderedSequence[RepoPath]) -> bool:
        return len(self.roots) == 1 and all(
            root in paths for root in self.roots
        )

    @override
    def __str__(self) -> str:
        locations = ", ".join(str(root) or CURRENT for root in self.roots)
        if len(self.roots) == 1:
            return f"Python index resolves {self.module} through {locations} outside this test's pythonpath"
        return f"Multiple pythonpath roots provide {self.module} in {locations}"


type UncertainImports = FrozenOrderedDict[
    SymbolId, FrozenOrderedSet[UncertainImport]
]


def _python_module_name(target: str) -> str:
    stem, _, _ = target.rpartition(".")
    return stem.removesuffix("/__init__")


def uncertain_targets(
    collection: PytestDiscovery,
    *,
    layout: ModuleLayout,
) -> Iterator[tuple[str, UncertainImport]]:
    declared = collection.python_roots
    roots = FrozenOrderedDict(
        (str(root) or CURRENT, root) for root in (ROOT, *declared)
    )
    if len(roots) == 1:
        return
    providers = group(
        (_python_module_name(target), root)
        for target, directories in layout.found_under.items()
        if target.endswith((".py", ".pyi"))
        for directory in directories
        if (root := roots.get(directory)) is not None
    )
    common = FrozenOrderedSet(
        root
        for root in declared
        if ROOT in collection.settings
        and all(
            root in each.pythonpath for each in collection.settings.values()
        )
    ) | FrozenOrderedSet((ROOT,))
    yield from (
        (
            form.format(name),
            UncertainImport(
                module=ModuleName(name.replace("/", ".")), roots=locations
            ),
        )
        for name, locations in providers.items()
        if len(locations) > 1 or not locations <= common
        for form in PYTHON_MODULE
    )


def search_roots(
    source_name: str,
    *,
    layout: ModuleLayout,
    python_roots: OrderedSequence[RepoPath],
) -> OrderedSet[str]:
    declared = python_roots if source_name.endswith((".py", ".pyi")) else ()
    return FrozenOrderedSet((
        *(str(root) or CURRENT for root in declared),
        *(
            str(parent)
            for parent in PurePosixPath(source_name).parents
            if str(parent) not in layout.python_packages
        ),
        *layout.sources,
    ))


def resolutions(
    imports: OrderedSequence[ImportedPath],
    *,
    files: Iterable[str],
    packages: PackageGraph,
) -> OrderedSequence[tuple[ImportedPath, OrderedSequence[str]]]:
    layout = module_layout(files)
    roots = FrozenOrderedDict(
        (
            path,
            search_roots(
                str(path), layout=layout, python_roots=packages.python_roots
            ),
        )
        for path in FrozenOrderedSet(found.owner.path for found in imports)
    )
    return FrozenList(
        (
            found,
            _resolved(
                found.target,
                anchor=found.anchor,
                roots=roots.get(found.owner.path, ()),
                layout=layout,
                packages=packages,
            ),
        )
        for found in imports
    )


def _package_root(package: Package) -> str:
    return str(package.root.path) or CURRENT


def python_targets(module: str) -> OrderedSequence[str]:
    return _modules(module.split("."), forms=PYTHON_MODULE)


def module_files(
    module: str,
    *,
    layout: ModuleLayout,
    packages: PackageGraph,
) -> OrderedSet[str]:
    roots = FrozenOrderedSet((
        *(str(root) or CURRENT for root in packages.python_roots),
        CURRENT,
        *layout.sources,
        *(_package_root(each) for each in packages.packages.values()),
    ))
    path = "/".join(module.split("."))
    return FrozenOrderedSet(
        found
        for form in PYTHON_MODULE
        for found in _resolved(
            form.format(path),
            anchor=Anchor.SOURCES,
            roots=roots,
            layout=layout,
            packages=packages,
        )
    )


def _top_level(target: str) -> str:
    first, _, _ = target.partition("/")
    return first.removesuffix(".py")


def _third_party(
    found: ImportedPath,
    *,
    packages: PackageGraph,
) -> ThirdParty | None:
    spec = spec_for(str(found.owner.path))
    match found.anchor, spec.grammar if spec is not None else None:
        case Anchor.SOURCES, Grammar.PYTHON:
            return ThirdParty(
                ecosystem=Ecosystem.PYTHON, name=_top_level(found.target)
            )
        case Anchor.SOURCES, Grammar.RUST:
            return ThirdParty(
                ecosystem=Ecosystem.CARGO,
                name=_top_level(found.target).replace("-", "_"),
            )
        case Anchor.PACKAGE, _:
            name, _ = _named(found.target)
            return (
                None
                if name in packages.packages
                else ThirdParty(ecosystem=Ecosystem.NPM, name=name)
            )
        case _:
            return None


@final
@record
class Resolved:
    files: FrozenOrderedSet[FileImport]
    third_party: FrozenOrderedDict[str, PartyUsers]


def _by_path(
    users: OrderedMapping[
        tuple[str, ThirdParty], FrozenOrderedSet[ImportUsers]
    ],
) -> Iterator[tuple[str, PartyUsers]]:
    grouped = group(
        FrozenList(
            (path, (party, _joined_users(each)))
            for (path, party), each in users.items()
        )
    )
    yield from (
        (path, FrozenOrderedDict(parties)) for path, parties in grouped.items()
    )


def _party_users(found: ImportedPath) -> ImportUsers:
    match found.users:
        case WholeModule() if found.owner.qualname != TOPLEVEL:
            return UsedBy(symbols=FrozenOrderedSet((found.owner,)))
        case _:
            pass
    return found.users


def resolved(
    imports: Iterable[ImportedPath],
    *,
    files: Iterable[str],
    packages: PackageGraph,
) -> Resolved:
    matches = resolutions(FrozenList(imports), files=files, packages=packages)
    candidates = FrozenList(
        ((str(found.owner.path), party), _party_users(found), bool(targets))
        for found, targets in matches
        if (party := _third_party(found, packages=packages)) is not None
    )
    local = FrozenOrderedSet(key for key, _, hit in candidates if hit)
    grouped = group(
        FrozenList(
            (key, users) for key, users, _ in candidates if key not in local
        )
    )
    by_path = _by_path(grouped)
    return Resolved(
        files=FrozenOrderedSet(
            FileImport(
                owner=found.owner,
                target=target,
                deferred=found.deferred,
                member=found.member,
            )
            for found, targets in matches
            for target in targets
        ),
        third_party=FrozenOrderedDict(by_path),
    )
