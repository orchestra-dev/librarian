import sys
from ast import If, Module, parse, walk
from functools import cache, partial, reduce
from pathlib import Path
from sysconfig import get_path
from typing import final, override
lazy from collections.abc import Callable, Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
)
from std.effect import Effect, effect, settled, threaded
from std.files import read_bytes
from std.record import record, stateful
from std.result import Err, Ok, catching, value
from typeshed_client import (
    InvalidStub,
    SearchContext,
    evaluate_expression_truthiness,
    get_search_context,
)

from librarian.core.imports import SOURCE_ROOT
from librarian.core.python_bindings import (
    ModuleName,
    ModuleOrigin,
    ModuleSource,
    Point,
    point,
)
from librarian.shell.runtime import run


@final
class MissingTypeStubsError(RuntimeError):
    @override
    def __str__(self) -> str:
        return "Cannot locate Python's bundled type stubs"


@cache
def _stubs() -> SearchContext:
    found = _search_context()
    if isinstance(found, Err):
        raise MissingTypeStubsError from found.error
    return found.value


@catching(OSError, AssertionError, TypeError)
def _search_context() -> SearchContext:
    return get_search_context(search_path=())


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


@effect
async def _parents(roots: Iterable[Path], *, name: str) -> Ok[FrozenList[Path]]:
    packages = FrozenList([
        await _package(folder / name, stubs=folder / f"{name}-stubs")
        for folder in roots
    ])
    selected = next(
        (package for package in packages if isinstance(package, _Package)), None
    )
    return Ok(
        selected.paths
        if selected is not None
        else FrozenList(
            folder for folder in packages if isinstance(folder, Path)
        )
    )


async def _package(folder: Path, *, stubs: Path) -> _Package | Path | None:
    for candidate in (stubs, folder):
        if any(file.is_file() for file in _initializers(candidate)):
            return _Package(paths=FrozenList((candidate,)))
    if any(file.is_file() for file in _files(folder)):
        return _Package(paths=FrozenList())
    return folder if value(await threaded(folder.is_dir)) else None


def _nested(
    roots: Effect[FrozenList[Path]], name: str
) -> Effect[FrozenList[Path]]:
    return roots >> partial(_parents, name=name)


@effect
async def _location(name: str, *, paths: Iterable[Path]) -> Ok[Path | None]:
    *parents, leaf = name.split(".")
    roots = value(
        await reduce(_nested, parents, settled(Ok(FrozenList(paths))))
    )
    return Ok(
        next(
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
    )


def _parse(file: Path) -> Module | None:
    data = run(read_bytes(file))
    if isinstance(data, Err):
        return None
    parsed = _parse_source(data.value, file=file)
    return parsed.value if isinstance(parsed, Ok) else None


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
            (file := value(run(_location(name, paths=self.paths))))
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


def source_reader(root: Path) -> Callable[[str], ModuleSource | None]:
    return _Sources(paths=_paths(root), read=cache(_parse)).module
