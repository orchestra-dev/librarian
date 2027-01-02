from os import pathsep
from pathlib import Path, PurePosixPath
from subprocess import SubprocessError
from typing import Final

from std import blocking, effect
from std.collections import FrozenList, FrozenOrderedDict
from std.effect import Steps, collected, do
from std.files import resolved_path
from std.record import record, stateful
from std.result import Err, FailureError
lazy from std.collections import OrderedSequence

from librarian.core.indexers import SITE_PACKAGES
from librarian.shell.file_reads import FILE_LSTAT
from librarian.shell.infrastructure.index.runtime import (
    NodeRuntime,
    node_program,
    settings,
    shared_libraries,
)
from librarian.shell.infrastructure.shared.files import resolved
lazy from librarian.core.indexers import PythonEnvironment
lazy from librarian.shell.infrastructure.shared.processes import Start, Stopped

CHECK_PATHS: Final = (
    "import sys\n"
    "if sys.path != sys.argv[1:]:\n"
    "    raise SystemExit('Isolated Python search paths differ from the prepared environment')"
)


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


@stateful
class PythonTools:
    venv: Path
    program: Path
    workdir: Path
    start: Start
    search: str

    @effect.catching(
        OSError, SubprocessError, FailureError, ValueError, RuntimeError
    )
    @do
    def runtime(
        self,
        root: Path,
        *,
        environment: PythonEnvironment,
    ) -> Steps[NodeRuntime | None, Stopped]:
        search = pathsep.join((str(self.venv / "bin"), self.search))
        executable = yield from (search >> node_program)
        if executable is None:
            return None
        node, python, alias, program = yield from collected(
            path >> resolved_path
            for path in (
                executable,
                self.venv / "bin/python3",
                self.venv / "bin/python",
                self.program,
            )
        )
        paths = FrozenList.of(map(Path, environment.paths))
        recognized = blocking.step(python_libraries)
        libraries = yield from recognized(
            paths, root=root, venv=self.venv, python=python
        )
        if libraries is None or python != alias:
            return None
        native = yield from _binaries(
            node, python=python, venv=self.venv, start=self.start
        )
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


@do
def _binaries(
    node: Path,
    *,
    python: Path,
    venv: Path,
    start: Start,
) -> Steps[FrozenOrderedDict[PurePosixPath, Path], Stopped]:
    node_libs, python_libs = yield from collected(
        shared_libraries(binary, start=start) for binary in (node, python)
    )
    if any(
        guest in python_libs and python_libs.get(guest) != source
        for guest, source in node_libs.items()
    ):
        refused = yield from Err(OSError(python))
        return refused
    cfg = venv / "pyvenv.cfg"
    entries = FrozenList(
        (PurePosixPath(node), node),
        (PurePosixPath(python), python),
        (PurePosixPath(cfg), cfg),
        *(node_libs | python_libs).items(),
    )
    files = FrozenOrderedDict.of_pairs(entries)
    if len(entries) != len(files):
        refused = yield from Err(OSError(venv))
        return refused
    return files
