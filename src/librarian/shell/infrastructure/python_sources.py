import ast
import sys
from importlib.metadata import distribution
from pathlib import Path
from sysconfig import get_path

from std.collections import FrozenOrderedSet

from librarian.core.imports import SOURCE_ROOT
from librarian.core.python_bindings import ModuleSource


def _typeshed() -> Path:
    return Path(
        distribution("typeshed-client").locate_file("typeshed_client/typeshed")
    )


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
        _typeshed(),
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


def _location(name: str, *, paths: FrozenOrderedSet[Path]) -> Path | None:
    roots = paths
    *parents, leaf = name.split(".")
    for parent in parents:
        roots = _package(parent, roots=roots)
    for root in roots:
        folder = root / leaf
        for file in (
            folder / "__init__.pyi",
            folder / "__init__.py",
            folder.with_suffix(".pyi"),
            folder.with_suffix(".py"),
        ):
            if file.is_file():
                return file
    return None


def _package(
    name: str, *, roots: FrozenOrderedSet[Path]
) -> FrozenOrderedSet[Path]:
    namespaces = FrozenOrderedSet[Path]()
    for root in roots:
        folder = root / name
        for stub in (root / f"{name}-stubs", folder):
            if (stub / "__init__.pyi").is_file() or (
                stub / "__init__.py"
            ).is_file():
                return FrozenOrderedSet((stub,))
        if (
            folder.with_suffix(".pyi").is_file()
            or folder.with_suffix(".py").is_file()
        ):
            return FrozenOrderedSet()
        if folder.is_dir():
            namespaces |= FrozenOrderedSet((folder,))
    return namespaces


def read_module(
    name: str, *, paths: FrozenOrderedSet[Path]
) -> ModuleSource | None:
    file = _location(name, paths=paths)
    if file is None:
        return None
    try:
        tree = ast.parse(file.read_bytes(), filename=str(file))
    except OSError, SyntaxError, ValueError:
        return None
    return ModuleSource(
        module=name,
        file=file,
        tree=tree,
        standard=file.is_relative_to(_typeshed()),
    )


def project_source(tree: ast.Module, *, file: Path, root: Path) -> ModuleSource:
    return ModuleSource(module=_module_name(file, root), file=file, tree=tree)


def search_paths(root: Path) -> FrozenOrderedSet[Path]:
    return _paths(root)
