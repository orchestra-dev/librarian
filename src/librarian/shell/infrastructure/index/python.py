from os import pathsep
from pathlib import Path, PurePosixPath
from shutil import which
from subprocess import SubprocessError
from typing import Final, final

from std.collections import FrozenList, FrozenOrderedDict
from std.record import record, stateful
from std.result import Err, FailureError, catching
lazy from std.collections import OrderedSequence

from librarian.core.indexers import SITE_PACKAGES
from librarian.shell.file_reads import FILE_LSTAT
from librarian.shell.infrastructure.index.runtime import (
    NodeRuntime,
    settings,
    shared_libraries,
)
from librarian.shell.infrastructure.shared.files import resolved
lazy from librarian.core.indexers import PythonEnvironment
lazy from librarian.shell.infrastructure.shared.processes import Start

CHECK_PATHS: Final = (
    "import sys\n"
    "if sys.path != sys.argv[1:]:\n"
    "    raise SystemExit('Isolated Python search paths differ from the prepared environment')"
)


@final
@record
class PythonLibraries:
    library: Path
    packages: Path


def python_libraries(
    paths: OrderedSequence[Path],
    *,
    root: Path,
    venv: Path,
    python: Path,
) -> PythonLibraries | None:
    match paths:
        case [archive, library, extensions, packages, *extra]:
            pass
        case _:
            return None
    expected = python.parent.parent / "lib" / python.name
    standard = (
        expected.with_name(python.name.replace(".", "") + ".zip"),
        expected,
        expected / "lib-dynload",
        venv / "lib" / python.name / SITE_PACKAGES,
    )
    valid = (archive, library, extensions, packages) == standard and _absent(
        archive
    )
    if valid and all(
        path.is_relative_to(root)
        and ".." not in path.parts
        and path == resolved(path)
        for path in extra
    ):
        return PythonLibraries(library=library, packages=packages)
    return None


def _absent(path: Path) -> bool:
    match FILE_LSTAT(path):
        case Err(FileNotFoundError()):
            return True
        case _:
            return False


@final
@stateful
class PythonTools:
    venv: Path
    program: Path
    workdir: Path
    start: Start
    search: str

    @catching(OSError, SubprocessError, FailureError, ValueError, RuntimeError)
    def runtime(
        self,
        root: Path,
        *,
        environment: PythonEnvironment,
    ) -> NodeRuntime | None:
        search = pathsep.join((str(self.venv / "bin"), self.search))
        executable = which("node", path=search)
        if executable is None or not Path(executable).is_absolute():
            return None
        node = resolved(Path(executable))
        python = resolved(self.venv / "bin/python3")
        paths = FrozenList.of(map(Path, environment.paths))
        match python_libraries(paths, root=root, venv=self.venv, python=python):
            case PythonLibraries() as libraries if python == resolved(
                self.venv / "bin/python"
            ):
                pass
            case _:
                return None
        native = _binaries(
            node, python=python, venv=self.venv, start=self.start
        )
        program = resolved(self.program)
        return NodeRuntime(
            node=node,
            program=program,
            root=root,
            workdir=self.workdir,
            environment=settings(
                pathsep.join((str(self.venv / "bin"), str(node.parent)))
            )
            | FrozenOrderedDict(
                ("VIRTUAL_ENV", str(self.venv)),
                ("PYTHONDONTWRITEBYTECODE", "1"),
            ),
            files=native,
            aliases=FrozenOrderedDict.of_pairs(
                (PurePosixPath(self.venv) / "bin" / name, PurePosixPath(python))
                for name in ("python", "python3")
            ),
            probe=FrozenList(
                str(self.venv / "bin/python3"),
                "-I",
                "-B",
                "-c",
                CHECK_PATHS,
                *environment.paths,
            ),
            directories=FrozenList(
                program.parent, libraries.library, libraries.packages
            ),
            marker=self.venv / ".librarian-inputs",
        )


def _binaries(
    node: Path,
    *,
    python: Path,
    venv: Path,
    start: Start,
) -> FrozenOrderedDict[PurePosixPath, Path]:
    node_libs = FrozenOrderedDict.of_pairs(shared_libraries(node, start=start))
    python_libs = FrozenOrderedDict.of_pairs(
        shared_libraries(python, start=start)
    )
    if any(
        guest in python_libs and python_libs.get(guest) != source
        for guest, source in node_libs.items()
    ):
        raise OSError(python)
    cfg = venv / "pyvenv.cfg"
    entries = FrozenList(
        (PurePosixPath(node), node),
        (PurePosixPath(python), python),
        (PurePosixPath(cfg), cfg),
        *(node_libs | python_libs).items(),
    )
    files = FrozenOrderedDict.of_pairs(entries)
    if len(entries) != len(files):
        raise OSError(venv)
    return files
