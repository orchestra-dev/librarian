import sys
from ast import If, Module, parse, walk
from functools import cache, reduce
from pathlib import Path
from stat import S_ISDIR
from sysconfig import get_path
from typing import final
lazy from collections.abc import Callable, Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.record import record, stateful
from std.result import Ok, Result, Steps, catching, collected, do, raised, value
from typeshed_client import (
    InvalidStub,
    SearchContext,
    evaluate_expression_truthiness,
    get_search_context,
)
lazy from std.collections import OrderedSequence

from librarian.core.imports import SOURCE_ROOT
from librarian.core.python_bindings import (
    ModuleName,
    ModuleOrigin,
    ModuleSource,
    Point,
    point,
)
from librarian.shell.file_reads import FILE_BYTES, FILE_STAT, glob_paths
from librarian.shell.runtime import run


@cache
def _stubs() -> SearchContext:
    return raised(_search_context())


@catching(OSError, AssertionError, TypeError)
def _search_context() -> SearchContext:
    return get_search_context(search_path=())


def _project_sites(root: Path) -> FrozenOrderedSet[Path]:
    environment = root / ".venv"
    sites = value(glob_paths(environment, "lib/python*/site-packages") > run)
    return FrozenOrderedSet((
        *sorted(sites),
        environment / "Lib" / "site-packages",
    ))


def _workspace(root: Path) -> tuple[Path, Path]:
    return root / SOURCE_ROOT, root


def _paths(root: Path) -> FrozenOrderedSet[Path]:
    return FrozenOrderedSet((
        *_workspace(root),
        _stubs().typeshed,
        Path(get_path("stdlib")),
        *_project_sites(root),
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


@final
@record
class _Package:
    paths: FrozenList[Path]


def _parents(roots: Iterable[Path], name: str) -> OrderedSequence[Path]:
    packages = FrozenList(
        _package(folder / name, stubs=folder / f"{name}-stubs")
        for folder in roots
    )
    for package in packages:
        match package:
            case _Package():
                return package.paths
            case _:
                pass
    return FrozenList(folder for folder in packages if isinstance(folder, Path))


def _package(folder: Path, *, stubs: Path) -> _Package | Path | None:
    for candidate in (stubs, folder):
        if any(file.is_file() for file in _initializers(candidate)):
            return _Package(paths=FrozenList((candidate,)))
    if any(file.is_file() for file in _files(folder)):
        return _Package(paths=FrozenList())
    match FILE_STAT(folder):
        case Ok(info) if S_ISDIR(info.st_mode):
            return folder
        case _:
            return None


def _location(name: str, *, paths: Iterable[Path]) -> Path | None:
    *parents, leaf = name.split(".")
    roots = reduce(_parents, parents, paths)
    return next(
        (
            file
            for root in roots
            for file in (
                *_initializers(root / f"{leaf}-stubs"),
                *_initializers(root / leaf),
                *_files(root / leaf),
            )
            if file.is_file()
        ),
        None,
    )


def _parse(file: Path) -> Module | None:
    parsed = _parsed_file(file)
    return parsed.value if isinstance(parsed, Ok) else None


@do
def _parsed_file(
    file: Path,
) -> Steps[Module, OSError | SyntaxError | ValueError]:
    data = yield from FILE_BYTES(file)
    tree = yield from _parse_source(data, file=file)
    return tree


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


@final
@stateful
class _Sources:
    paths: FrozenOrderedSet[Path]
    read: Callable[[Path], Module | None]

    def module(self, name: str) -> ModuleSource | None:
        if not (
            (file := _location(name, paths=self.paths))
            and (tree := self.read(file))
        ):
            return None
        return ModuleSource(
            module=ModuleName(name),
            file=file,
            tree=tree,
            standard=ModuleOrigin.STANDARD
            if file.is_relative_to(_stubs().typeshed)
            else ModuleOrigin.PROJECT,
            branches=FrozenOrderedDict(_branches(tree, file=file)),
        )


def source_at(tree: Module, *, file: Path, root: Path) -> ModuleSource:
    return ModuleSource(
        module=ModuleName(_module_name(file, root)), file=file, tree=tree
    )


@catching(OSError, AssertionError, TypeError)
def source_reader(root: Path) -> Callable[[str], ModuleSource | None]:
    return _Sources(paths=_paths(root), read=cache(_parse)).module


def package_sources(
    files: Iterable[Path],
    *,
    root: Path,
) -> Result[FrozenList[ModuleSource], OSError | SyntaxError | ValueError]:
    @do
    def read(
        file: Path,
    ) -> Steps[ModuleSource, OSError | SyntaxError | ValueError]:
        tree = yield from _parsed_file(file)
        return source_at(tree, file=file, root=root)

    return collected(read(file) for file in sorted(files))
