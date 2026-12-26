from pathlib import Path, PurePosixPath
from shutil import which
from subprocess import SubprocessError
from typing import final

from std.collections import FrozenOrderedDict
from std.record import stateful
from std.result import FailureError, catching

from librarian.shell.infrastructure.index.runtime import (
    NodeRuntime,
    Packages,
    settings,
    shared_libraries,
)
from librarian.shell.infrastructure.shared.files import resolved
lazy from librarian.shell.file_reads import DirectoryReads
lazy from librarian.shell.infrastructure.shared.processes import Start


@final
@stateful
class TypescriptTools:
    program: Path
    workdir: Path
    start: Start
    search: str

    @catching(OSError, SubprocessError, FailureError, ValueError, RuntimeError)
    def runtime(
        self,
        root: Path,
        *,
        reads: DirectoryReads | None = None,
    ) -> NodeRuntime | None:
        executable = which("node", path=self.search)
        if executable is None or not Path(executable).is_absolute():
            return None
        node = resolved(Path(executable))
        modules = Packages.installed(self.program, reads=reads)
        files = FrozenOrderedDict((
            (PurePosixPath(node), node),
            *shared_libraries(node, start=self.start),
            *((PurePosixPath(path), path) for path in modules.files),
        ))
        return NodeRuntime(
            node=node,
            program=modules.program,
            root=root,
            workdir=self.workdir,
            environment=settings(str(node.parent)),
            files=files,
            directories=modules.directories,
            modules=modules,
        )
