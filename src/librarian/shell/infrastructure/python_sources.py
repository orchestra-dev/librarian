import sys
from ast import If, Module, parse, walk
from functools import cache, reduce
from pathlib import Path
from sysconfig import get_path
from typing import final, override
lazy from collections.abc import Callable, Iterable

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import error, record
from typeshed_client import (
    InvalidStub,
    SearchContext,
    evaluate_expression_truthiness,
    get_search_context,
)

from librarian.core.imports import SOURCE_ROOT
from librarian.core.python_bindings import ModuleSource, Point, point


@final
@error
class MissingTypeStubsError(RuntimeError):
    @override
    def __str__(self) -> str:
        return "Cannot locate Python's bundled type stubs"


@cache
def _stubs() -> SearchContext:
    try:
        return get_search_context(search_path=())
    except (OSError, AssertionError, TypeError) as error:
        raise MissingTypeStubsError from error


def _project_sites(root: Path) -> FrozenOrderedSet[Path]:
    environment = root / ".venv"
    return FrozenOrderedSet((
        *sorted(environment.glob("lib/python*/site-packages")),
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


def _parents(roots: Iterable[Path], name: str) -> FrozenList[Path]:
    packages = FrozenList(
        _package(folder / name, stubs=folder / f"{name}-stubs")
        for folder in roots
    )
    selected = next(
        (package for package in packages if isinstance(package, _Package)), None
    )
    return (
        selected.paths
        if selected is not None
        else FrozenList(
            folder for folder in packages if isinstance(folder, Path)
        )
    )


def _package(folder: Path, *, stubs: Path) -> _Package | Path | None:
    for candidate in (stubs, folder):
        if any(file.is_file() for file in _initializers(candidate)):
            return _Package(paths=FrozenList((candidate,)))
    if any(file.is_file() for file in _files(folder)):
        return _Package(paths=FrozenList())
    return folder if folder.is_dir() else None


def _location(name: str, *, paths: Iterable[Path]) -> Path | None:
    *parents, leaf = name.split(".")
    roots = reduce(_parents, parents, FrozenList(paths))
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
    try:
        return parse(file.read_bytes(), filename=str(file))
    except OSError, SyntaxError, ValueError:
        return None


def _branch(node: If, *, file: Path) -> bool | None:
    try:
        return evaluate_expression_truthiness(
            node.test, ctx=_stubs(), file_path=file
        )
    except InvalidStub:
        return None


def _branches(tree: Module, *, file: Path) -> FrozenOrderedDict[Point, bool]:
    if file.suffix != ".pyi":
        return FrozenOrderedDict()
    return FrozenOrderedDict(
        (point(node), active)
        for node in walk(tree)
        if isinstance(node, If)
        and (active := _branch(node, file=file)) is not None
    )


@final
@record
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
            module=name,
            file=file,
            tree=tree,
            standard=file.is_relative_to(_stubs().typeshed),
            branches=_branches(tree, file=file),
        )


def source_at(tree: Module, *, file: Path, root: Path) -> ModuleSource:
    return ModuleSource(module=_module_name(file, root), file=file, tree=tree)


def source_reader(root: Path) -> Callable[[str], ModuleSource | None]:
    return _Sources(paths=_paths(root), read=cache(_parse)).module
