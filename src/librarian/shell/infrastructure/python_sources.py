import sys
from ast import If, Module, parse, walk
from dataclasses import replace
from functools import cache, partial
from os import listdir
from pathlib import Path
from stat import S_ISDIR, S_ISREG
from sysconfig import get_path
from typing import Final, assert_never, final
lazy from collections.abc import Callable, Iterable, Iterator
lazy from os import stat_result

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.record import stateful
from std.result import Err, Ok, Result, Steps, catching, collected, do, raised
from typeshed_client import (
    InvalidStub,
    SearchContext,
    evaluate_expression_truthiness,
    get_search_context,
)
lazy from std.collections import OrderedSequence, OrderedSet

from librarian.core.digests import content_digest
from librarian.core.imports import SOURCE_ROOT
from librarian.core.python_bindings import (
    FoundModule,
    LookupFailure,
    MissingModule,
    ModuleName,
    ModuleOrigin,
    ModuleSearch,
    ModuleSource,
    Point,
    Provider,
    UnknownModule,
    point,
)
from librarian.shell.file_reads import FILE_BYTES, FILE_STAT
lazy from librarian.core.python_bindings import ModuleLookup

_LIST_DIRECTORY: Final = catching(OSError)(listdir)
_RESOLVE: Final = catching(OSError, RuntimeError)(
    partial(Path.resolve, strict=True)
)


@cache
def _stubs() -> SearchContext:
    return raised(_search_context())


@catching(OSError, AssertionError, TypeError)
def _search_context() -> SearchContext:
    return get_search_context(search_path=())


@do
def _project_sites(root: Path) -> Steps[FrozenList[Path], OSError]:
    environment = root / ".venv"
    library = environment / "lib"
    match listed := _LIST_DIRECTORY(library):
        case Ok(names):
            unix = FrozenList(
                library / name / "site-packages"
                for name in sorted(names)
                if name.startswith("python")
            )
        case Err(error) if isinstance(
            error, FileNotFoundError | NotADirectoryError
        ):
            unix = FrozenList()
        case Err(error):
            failure = yield from Err(error)
            return failure
        case _:
            assert_never(listed)
    return FrozenList((*unix, environment / "Lib" / "site-packages"))


def _workspace(root: Path) -> tuple[Path, Path]:
    return root / SOURCE_ROOT, root


def _paths(
    root: Path,
    *,
    sites: OrderedSequence[Path],
) -> FrozenOrderedSet[Path]:
    return FrozenOrderedSet((
        *_workspace(root),
        _stubs().typeshed,
        Path(get_path("stdlib")),
        *sites,
        *(Path(path).absolute() for path in sys.path if path),
    ))


def _module_name(file: Path, root: Path) -> str:
    for folder in _workspace(root):
        if file.is_relative_to(folder):
            parts = file.relative_to(folder).with_suffix("").parts
            return ".".join(parts[:-1] if file.stem == "__init__" else parts)
    return file.stem


def _initializers(folder: Path) -> tuple[Path, Path]:
    return folder / "__init__.pyi", folder / "__init__.py"


def _files(folder: Path) -> tuple[Path, Path]:
    return folder.with_suffix(".pyi"), folder.with_suffix(".py")


def _candidates(root: Path, name: str) -> Iterator[Path]:
    yield from _initializers(root / f"{name}-stubs")
    yield from _initializers(root / name)
    yield from _files(root / name)


def _stat(path: Path) -> Result[stat_result | None, OSError]:
    match checked := FILE_STAT(path):
        case Ok(info):
            return Ok(info)
        case Err(error) if isinstance(
            error, FileNotFoundError | NotADirectoryError
        ):
            return Ok(None)
        case Err(error):
            return Err(error)
        case _:
            assert_never(checked)


@final
class _Search:
    def __init__(self, controlled: OrderedSet[Path]) -> None:
        self.controlled = controlled
        self.evidence = ModuleSearch()

    def _probe(self, path: Path) -> Result[stat_result | None, UnknownModule]:
        evidence = self.evidence
        self.evidence = replace(
            evidence, candidates=FrozenList((*evidence.candidates, path))
        )
        match checked := _stat(path):
            case Ok(info):
                return Ok(info)
            case Err():
                return Err(self.unknown(path, LookupFailure.SEARCH))
            case _:
                assert_never(checked)

    def unknown(self, path: Path, reason: LookupFailure) -> UnknownModule:
        return UnknownModule(search=self.evidence, path=path, reason=reason)

    def _read(self, file: Path) -> Result[Module, UnknownModule]:
        match parsed := _parsed_file(file):
            case Err(error):
                reason = (
                    LookupFailure.READ
                    if isinstance(error, OSError)
                    else LookupFailure.PARSE
                )
                return Err(self.unknown(file, reason))
            case Ok((tree, provider)):
                evidence = self.evidence
                self.evidence = replace(
                    evidence,
                    providers=FrozenList((*evidence.providers, provider)),
                )
                return Ok(tree)
            case _:
                assert_never(parsed)

    @do
    def _provider(
        self,
        root: Path,
        name: str,
    ) -> Steps[Path | None, UnknownModule]:
        evidence = self.evidence
        self.evidence = replace(
            evidence, roots=FrozenList((*evidence.roots, root))
        )
        for candidate in _candidates(root, name):
            info = yield from self._probe(candidate)
            if info is not None and S_ISREG(info.st_mode):
                return candidate
        return None

    @do
    def _namespace(self, folder: Path) -> Steps[Path | None, UnknownModule]:
        info = yield from self._probe(folder)
        return folder if info is not None and S_ISDIR(info.st_mode) else None

    @do
    def parents(
        self,
        roots: OrderedSequence[Path],
        name: str,
    ) -> Steps[FrozenList[Path], UnknownModule]:
        for root in roots:
            file = yield from self._provider(root, name)
            if file is not None:
                _ = yield from self._read(file)
                return (
                    FrozenList((file.parent,))
                    if file in _initializers(file.parent)
                    else FrozenList()
                )
        namespaces = yield from self._namespaces(roots, name)
        return namespaces

    @do
    def _namespaces(
        self,
        roots: OrderedSequence[Path],
        name: str,
    ) -> Steps[FrozenList[Path], UnknownModule]:
        folders = FrozenList(root / name for root in roots)
        checked = yield from collected(
            self._namespace(folder) for folder in folders
        )
        return FrozenList(folder for folder in checked if folder is not None)

    @do
    def leaf(
        self,
        roots: OrderedSequence[Path],
        name: str,
        *,
        module: str,
    ) -> Steps[ModuleLookup, UnknownModule]:
        for root in roots:
            file = yield from self._provider(root, name)
            if file is not None:
                tree = yield from self._read(file)
                return self._selected(module, file=file, tree=tree)
        return self._outcome(source=None)

    def _selected(self, name: str, *, file: Path, tree: Module) -> ModuleLookup:
        source = ModuleSource(
            module=ModuleName(name),
            file=file,
            tree=tree,
            standard=ModuleOrigin.STANDARD
            if file.is_relative_to(_stubs().typeshed)
            else ModuleOrigin.PROJECT,
            branches=FrozenOrderedDict(_branches(tree, file=file)),
        )
        return self._outcome(source=source)

    def _outcome(self, *, source: ModuleSource | None) -> ModuleLookup:
        for provider in self.evidence.providers:
            if not _controlled(Path(provider.path), roots=self.controlled):
                return UnknownModule(
                    search=self.evidence,
                    path=provider.path,
                    reason=LookupFailure.UNCONTROLLED,
                    source=source,
                )
        return (
            FoundModule(source=source, search=self.evidence)
            if source is not None
            else MissingModule(search=self.evidence)
        )


def _controlled(file: Path, *, roots: OrderedSet[Path]) -> bool:
    match resolved := _RESOLVE(file):
        case Ok(path):
            return any(path.is_relative_to(root) for root in roots)
        case Err():
            return False
        case _:
            assert_never(resolved)


@do
def _parsed_file(
    file: Path,
) -> Steps[tuple[Module, Provider], OSError | SyntaxError | ValueError]:
    data = yield from FILE_BYTES(file)
    tree = yield from _parse_source(data, file=file)
    return tree, Provider(path=file, digest=content_digest(data))


@catching(SyntaxError, ValueError)
def _parse_source(data: bytes, *, file: Path) -> Module:
    return parse(data, filename=str(file))


@catching(InvalidStub)
def _branch(node: If, *, file: Path) -> bool | None:
    return evaluate_expression_truthiness(
        node.test, ctx=_stubs(), file_path=file
    )


def _active(node: If, *, file: Path) -> bool | None:
    found = _branch(node, file=file)
    return found.value if isinstance(found, Ok) else None


def _branches(tree: Module, *, file: Path) -> Iterator[tuple[Point, bool]]:
    if file.suffix != ".pyi":
        return iter(())
    return (
        (point(node), active)
        for node in walk(tree)
        if isinstance(node, If)
        and (active := _active(node, file=file)) is not None
    )


@do
def _lookup(
    parts: OrderedSequence[str],
    *,
    module: str,
    roots: OrderedSequence[Path],
    search: _Search,
) -> Steps[ModuleLookup, UnknownModule]:
    head, *tail = parts
    if not tail:
        found = yield from search.leaf(roots, head, module=module)
        return found
    narrowed = yield from search.parents(roots, head)
    nested = yield from _lookup(
        FrozenList(tail), module=module, roots=narrowed, search=search
    )
    return nested


@final
@stateful
class _Sources:
    root: Path
    controlled: FrozenOrderedSet[Path]

    def module(self, name: str) -> ModuleLookup:
        match discovered := _project_sites(self.root):
            case Err():
                return UnknownModule(
                    search=ModuleSearch(),
                    path=self.root / ".venv" / "lib",
                    reason=LookupFailure.SEARCH,
                )
            case Ok(sites):
                paths = _paths(self.root, sites=sites)
                parts = FrozenList(name.split("."))
                found = _lookup(
                    parts,
                    module=name,
                    roots=FrozenList(paths),
                    search=_Search(controlled=self.controlled),
                )
                return found.value if isinstance(found, Ok) else found.error
            case _:
                assert_never(discovered)


def source_at(tree: Module, *, file: Path, root: Path) -> ModuleSource:
    return ModuleSource(
        module=ModuleName(_module_name(file, root)), file=file, tree=tree
    )


@catching(OSError, AssertionError, TypeError)
def source_reader(
    root: Path,
    *,
    controlled_roots: Iterable[Path] = (),
) -> Callable[[str], ModuleLookup]:
    _ = _stubs()
    controlled = FrozenOrderedSet(
        found.value
        for path in (root, *controlled_roots)
        if isinstance(found := _RESOLVE(path), Ok)
    )
    return _Sources(root=root, controlled=controlled).module


def package_sources(
    files: Iterable[Path],
    *,
    root: Path,
) -> Result[FrozenList[ModuleSource], OSError | SyntaxError | ValueError]:
    @do
    def read(
        file: Path,
    ) -> Steps[ModuleSource, OSError | SyntaxError | ValueError]:
        tree, _ = yield from _parsed_file(file)
        return source_at(tree, file=file, root=root)

    return collected(read(file) for file in sorted(files))
