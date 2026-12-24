import sys
from ast import If, Module, parse, walk
from dataclasses import replace
from enum import Enum, auto
from functools import cache, partial, reduce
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
    ModuleEvidence,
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


class _Read(Enum):
    PARSE = auto()
    DIGEST = auto()


@final
class _Search:
    def __init__(
        self,
        controlled: OrderedSet[Path],
        *,
        inputs: SourceInputs,
        read: _Read,
    ) -> None:
        self.read = read
        self.inputs = inputs
        self.controlled = controlled
        self.evidence = ModuleSearch()
        self.incomplete: UnknownModule | None = None

    def _probe(self, path: Path) -> stat_result | None:
        evidence = self.evidence
        self.evidence = replace(
            evidence, candidates=FrozenList((*evidence.candidates, path))
        )
        match checked := self.inputs.stat(path):
            case Ok(info):
                return info
            case Err():
                self.failed(path, LookupFailure.SEARCH)
                return None
            case _:
                assert_never(checked)

    def failed(self, path: Path, reason: LookupFailure) -> None:
        if self.incomplete is not None:
            return
        self.incomplete = UnknownModule(
            search=self.evidence, path=path, reason=reason
        )

    def _read(self, file: Path) -> Module | None:
        source = (
            self.inputs.parse
            if self.read is _Read.PARSE
            else self.inputs.digest
        )
        match parsed := source(file):
            case Err(error):
                reason = (
                    LookupFailure.READ
                    if isinstance(error, OSError)
                    else LookupFailure.PARSE
                )
                self.failed(file, reason)
                return None
            case Ok((tree, provider)):
                evidence = self.evidence
                self.evidence = replace(
                    evidence,
                    providers=FrozenList((*evidence.providers, provider)),
                )
                return tree
            case _:
                assert_never(parsed)

    def _provider(self, root: Path, name: str) -> Path | None:
        evidence = self.evidence
        self.evidence = replace(
            evidence, roots=FrozenList((*evidence.roots, root))
        )
        for candidate in _candidates(root, name):
            info = self._probe(candidate)
            if info is not None and S_ISREG(info.st_mode):
                return candidate
        return None

    def _namespace(self, folder: Path) -> bool:
        info = self._probe(folder)
        return info is not None and S_ISDIR(info.st_mode)

    def _parents(
        self,
        roots: OrderedSequence[Path],
        name: str,
    ) -> Iterator[Path]:
        for root in roots:
            file = self._provider(root, name)
            if file is not None:
                _ = self._read(file)
                if file in _initializers(file.parent):
                    yield file.parent
                return
        for namespace in roots:
            folder = namespace / name
            if self._namespace(folder):
                yield folder

    def _locate(
        self,
        module: str,
        *,
        roots: OrderedSequence[Path],
    ) -> Path | None:
        *parents, leaf = module.split(".")

        def descend(
            current: OrderedSequence[Path],
            name: str,
        ) -> FrozenList[Path]:
            return FrozenList(self._parents(current, name))

        for root in reduce(descend, parents, roots):
            file = self._provider(root, leaf)
            if file is not None:
                return file
        return None

    def lookup(
        self,
        module: str,
        *,
        roots: OrderedSequence[Path],
    ) -> ModuleLookup:
        file = self._locate(module, roots=roots)
        if file is not None and (tree := self._read(file)) is not None:
            return self._selected(module, file=file, tree=tree)
        return self._outcome(source=None)

    def replay(
        self,
        module: str,
        *,
        roots: OrderedSequence[Path],
    ) -> ModuleEvidence | None:
        file = self._locate(module, roots=roots)
        if file is not None:
            _ = self._read(file)
        if self._failure() is not None:
            return None
        return ModuleEvidence(search=self.evidence, selected=file)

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

    def _failure(self) -> UnknownModule | None:
        if self.incomplete is not None:
            return replace(self.incomplete, search=self.evidence)
        return next(
            (
                UnknownModule(
                    search=self.evidence,
                    path=provider.path,
                    reason=LookupFailure.UNCONTROLLED,
                )
                for provider in self.evidence.providers
                if not _controlled(Path(provider.path), roots=self.controlled)
            ),
            None,
        )

    def _outcome(self, *, source: ModuleSource | None) -> ModuleLookup:
        if failure := self._failure():
            return replace(failure, source=source)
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
def _file_digest(
    file: Path,
    *,
    read: Callable[[Path], Result[bytes, OSError]],
) -> Steps[tuple[None, Provider], OSError]:
    data = yield from read(file)
    return None, Provider(path=file, digest=content_digest(data))


@do
def _parsed_file(
    file: Path,
    *,
    read: Callable[[Path], Result[bytes, OSError]] = FILE_BYTES,
) -> Steps[tuple[Module, Provider], OSError | SyntaxError | ValueError]:
    data = yield from read(file)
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


def _source_paths(root: Path) -> FrozenOrderedSet[Path] | None:
    sites = _project_sites(root)
    return _paths(root, sites=sites.value) if isinstance(sites, Ok) else None


class ProbeMode(Enum):
    CACHED = auto()
    LIVE = auto()


@final
class SourceInputs:
    def __init__(self, root: Path, *, probes: ProbeMode) -> None:
        self.root = root
        self.paths = _source_paths(root)
        self.stat = cache(_stat) if probes is ProbeMode.CACHED else _stat
        self._read_bytes = cache(FILE_BYTES)
        self.parse = cache(partial(_parsed_file, read=self._read_bytes))
        self.digest = cache(partial(_file_digest, read=self._read_bytes))

    def read(self, path: Path) -> Result[bytes, OSError]:
        return self._read_bytes(path)

    def replay(
        self,
        name: str,
        *,
        controlled: OrderedSet[Path],
    ) -> ModuleEvidence | None:
        if self.paths is None:
            return None
        search = _Search(controlled, inputs=self, read=_Read.DIGEST)
        return search.replay(name, roots=FrozenList(self.paths))

    def module(
        self,
        name: str,
        *,
        controlled: OrderedSet[Path],
    ) -> ModuleLookup:
        search = _Search(controlled, inputs=self, read=_Read.PARSE)
        if self.paths is not None:
            return search.lookup(name, roots=FrozenList(self.paths))
        environment = self.root / ".venv"
        search.failed(environment / "lib", LookupFailure.SEARCH)
        fallback = _paths(
            self.root,
            sites=FrozenList((environment / "Lib" / "site-packages",)),
        )
        return search.lookup(name, roots=FrozenList(fallback))


def controlled_paths(paths: Iterable[Path]) -> OrderedSet[Path]:
    return FrozenOrderedSet(
        found.value for path in paths if isinstance(found := _RESOLVE(path), Ok)
    )


def typeshed_root() -> Path:
    return _stubs().typeshed


def source_at(tree: Module, *, file: Path, root: Path) -> ModuleSource:
    return ModuleSource(
        module=ModuleName(_module_name(file, root)), file=file, tree=tree
    )


@catching(OSError, AssertionError, TypeError)
def source_reader(root: Path) -> Callable[[str], ModuleLookup]:
    _ = _stubs()
    return partial(
        SourceInputs(root, probes=ProbeMode.LIVE).module,
        controlled=controlled_paths((root,)),
    )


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
