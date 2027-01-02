from pathlib import Path, PurePosixPath

from std import blocking
from std.collections import FrozenList
from std.result import raised
from std.runtime import run

from librarian.core.indexers import PythonEnvironment, PythonSearchPath
from librarian.shell.infrastructure.index.python import (
    PythonTools,
    python_libraries,
)


def test_a_missing_archive_and_checkout_local_search_roots_are_required(
    tmp_path: Path,
) -> None:
    venv = tmp_path / "venv"
    root = tmp_path / "project"
    python = tmp_path / "bin/python3.15"
    library = tmp_path / "lib/python3.15"
    archive = library.with_name("python315.zip")
    library.mkdir(parents=True)
    packages = venv / "lib/python3.15/site-packages"
    paths = FrozenList(
        archive, library, library / "lib-dynload", packages, root / "src"
    )
    assert (
        python_libraries(paths, root=root, venv=venv, python=python) is not None
    )
    extra = FrozenList(*paths, tmp_path / "host")
    assert python_libraries(extra, root=root, venv=venv, python=python) is None
    archive.touch()
    assert python_libraries(paths, root=root, venv=venv, python=python) is None


@blocking.step
def _linked(_process: object) -> str:
    return (
        "libc.so.6 => /lib/x86_64-linux-gnu/libc.so.6 (0x222)\n"
        "/lib64/ld-linux-x86-64.so.2 => /usr/bin/ld.so (0x111)\n"
    )


def _interpreter(tmp_path: Path, *, venv: Path) -> Path:
    base = tmp_path / "cpython-3.15.2"
    alias = tmp_path / "cpython-3.15"
    alias.symlink_to(base)
    interpreter = base / "bin/python3.15"
    interpreter.parent.mkdir(parents=True)
    interpreter.touch()
    directory = venv / "bin"
    directory.mkdir(parents=True)
    (directory / "python").symlink_to(alias / "bin/python3.15")
    (directory / "python3").symlink_to("python")
    node = tmp_path / "node"
    node.touch(mode=0o755)
    return interpreter


def test_the_indexer_follows_a_minor_version_link_to_the_prepared_library(
    tmp_path: Path,
) -> None:
    venv = tmp_path / "venv"
    interpreter = _interpreter(tmp_path, venv=venv)
    base = interpreter.parent.parent
    library = base / "lib/python3.15"
    sources = (
        base / "lib/python315.zip",
        library,
        library / "lib-dynload",
        venv / "lib/python3.15/site-packages",
    )
    paths = FrozenList.of(PythonSearchPath(str(path)) for path in sources)
    environment = PythonEnvironment(paths=paths, packages=FrozenList())
    tools = PythonTools(
        venv=venv,
        program=tmp_path / "program",
        workdir=tmp_path / "settings",
        start=_linked,
        search=str(tmp_path),
    )
    runtime = raised(
        tools.runtime(tmp_path / "project", environment=environment) > run
    )
    assert runtime is not None
    assert runtime.files.get(PurePosixPath(interpreter)) == interpreter
    assert library in runtime.directories
    entry = PurePosixPath(venv) / "bin/python3"
    assert runtime.aliases.get(entry) == PurePosixPath(interpreter)
    program, *_ = runtime.probe
    assert program == str(entry)
    assert FrozenList.of(paths) == runtime.probe[-len(paths) :]
