from pathlib import Path, PurePosixPath
from subprocess import SubprocessError

from std import blocking, effect
from std.collections import FrozenOrderedDict
from std.effect import Steps, do
from std.files import resolved_path
from std.record import stateful
from std.result import FailureError

from librarian.shell.infrastructure.index.runtime import (
    NodeRuntime,
    Packages,
    node_program,
    settings,
    shared_libraries,
)
lazy from librarian.shell.file_reads import DirectoryReads
lazy from librarian.shell.infrastructure.shared.processes import Start, Stopped


@stateful
class TypescriptTools:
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
        reads: DirectoryReads | None = None,
    ) -> Steps[NodeRuntime | None, Stopped]:
        executable = yield from (self.search >> node_program)
        if executable is None:
            return None
        node = yield from (executable >> resolved_path)
        installed = blocking.step(Packages.installed)
        modules = yield from (self.program >> installed(reads=reads))
        libraries = yield from shared_libraries(node, start=self.start)
        files = FrozenOrderedDict(
            (PurePosixPath(node), node),
            *libraries.items(),
            *((PurePosixPath(path), path) for path in modules.files),
        )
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
