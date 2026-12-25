from dataclasses import replace
from functools import partial
from os import pathsep
from pathlib import Path, PurePosixPath
from shutil import which
from stat import S_ISREG
from subprocess import SubprocessError
from typing import Final, final
lazy from collections.abc import Iterator

from std import blocking, effect
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.files import ensured_directory, unlinked, write
from std.record import record, stateful
from std.result import Err, FailureError, Ok, catching, raised
lazy from std.collections import OrderedSequence

from librarian.core.digests import Digest, chunks_digest, source_chunks
from librarian.core.hermetic import LOCALE, Scratch
from librarian.core.indexers import (
    CHECKOUT_LINK,
    ENVIRONMENT_FILE,
    PYRIGHT_CONFIG,
    SITE_PACKAGES,
)
from librarian.core.native import shared_objects
from librarian.core.process_inputs import invocation_digest
from librarian.shell.file_reads import FILE_LSTAT, file_stamp, sha256
from librarian.shell.infrastructure.index.inputs import (
    ProjectInputs,
    project_inputs,
)
from librarian.shell.infrastructure.shared.files import resolved
from librarian.shell.infrastructure.shared.installation import (
    Links,
    installation_fingerprint,
)
from librarian.shell.infrastructure.shared.processes import (
    Inherit,
    Process,
    ProcessOutput,
)
from librarian.shell.isolation import Namespace, library_probe
from librarian.shell.runtime import run
lazy from librarian.core.indexers import (
    BuildSources,
    IndexPlan,
    PythonEnvironment,
)
lazy from librarian.shell.infrastructure.shared.processes import Start

SYSTEM: Final = PurePosixPath("/")
OUTPUT: Final = PurePosixPath("/output")


def _libraries(
    binary: Path,
    *,
    start: Start,
) -> Iterator[tuple[PurePosixPath, Path]]:
    arguments = library_probe(PurePosixPath(binary), root=SYSTEM)
    if arguments is None:
        raise OSError(binary)
    text = start(
        Process(
            arguments=arguments,
            cwd=binary.parent,
            output=ProcessOutput.CAPTURE,
            inherit=Inherit.NONE,
            environment=FrozenOrderedDict(),
        )
    )
    match shared_objects(text.encode()):
        case None:
            raise OSError(binary)
        case libraries:
            yield from (
                (guest, resolved(Path(path)))
                for guest, path in libraries.items()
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
@record
class PythonControls:
    config: bytes
    packages: bytes

    @effect.catching(OSError)
    async def place(self, folder: Path, *, checkout: Path) -> None:
        link = folder / CHECKOUT_LINK
        match await (link >> unlinked):
            case Err(error) if not isinstance(error, FileNotFoundError):
                raise error
            case _:
                pass
        _ = await blocking.call(
            partial(link.symlink_to, checkout, target_is_directory=True)
        )
        raised(
            await (
                self.config
                >> write(bytes, mode="replace")
                >> (folder / PYRIGHT_CONFIG)
            )
        )
        raised(
            await (
                self.packages
                >> write(bytes, mode="replace")
                >> (folder / ENVIRONMENT_FILE)
            )
        )


@final
@record
class PythonRuntime:
    node: Path
    program: Path
    root: Path
    workdir: Path
    files: FrozenOrderedDict[PurePosixPath, Path]
    directories: FrozenList[Path]
    environment: FrozenOrderedDict[str, str]
    marker: Path

    def _materials(self) -> Iterator[tuple[str, bytes]]:
        marker = raised(FILE_LSTAT(self.marker))
        if not S_ISREG(marker.st_mode) or marker.st_nlink != 1:
            raise OSError(self.marker)
        layout = self.namespace(project=self.root, controls=self.workdir)
        command = layout.prefix()
        if command is None:
            raise OSError(self.root)
        invocation = FrozenList((*command, str(self.node), str(self.program)))
        yield (
            "runtime",
            invocation_digest(
                invocation, environment=self.environment
            ).encode(),
        )
        for folder in self.directories:
            yield (
                str(folder),
                raised(
                    installation_fingerprint(
                        folder, inputs=b"", synced=marker, links=Links.REJECT
                    )
                    > run
                ),
            )
        for guest, source in self.files.items():
            found = raised(FILE_LSTAT(source))
            if not S_ISREG(found.st_mode):
                raise OSError(source)
            yield str(guest), file_stamp(found).encode()
            yield str(guest), raised(sha256(source) > run).encode()

    @catching(OSError, FailureError)
    def fingerprint(self) -> Digest:
        return chunks_digest(
            chunk
            for name, material in self._materials()
            for chunk in source_chunks(name, data=material)
        )

    def namespace(self, *, project: Path, controls: Path) -> Namespace:
        mounts = FrozenOrderedDict(
            (PurePosixPath(guest), PurePosixPath(source))
            for guest, source in (
                *((path, path) for path in self.directories),
                *self.files.items(),
                (self.root, project),
                (self.workdir, controls),
            )
        )
        return Namespace(
            directory=PurePosixPath(self.root),
            readonly=mounts,
            executable=PurePosixPath(self.node),
            scratch=Scratch.within(OUTPUT),
        )


@final
@record
class PythonProjection:
    runtime: PythonRuntime
    runtime_digest: Digest
    inputs: ProjectInputs

    @classmethod
    def prepare(
        cls,
        runtime: PythonRuntime,
        *,
        plan: IndexPlan,
        taken: BuildSources,
    ) -> PythonProjection | None:
        inputs = project_inputs(runtime.root, plan=plan, taken=taken)
        if inputs is None:
            return None
        match runtime.fingerprint():
            case Ok(digest):
                return cls(
                    runtime=runtime, runtime_digest=digest, inputs=inputs
                )
            case _:
                return None

    def digest(
        self,
        arguments: OrderedSequence[str],
        *,
        configuration: PythonControls,
    ) -> Digest:
        invocation = invocation_digest(
            arguments, environment=self.runtime.environment
        )
        files = (
            ("runtime", self.runtime_digest.encode()),
            ("invocation", invocation.encode()),
            (PYRIGHT_CONFIG, configuration.config),
            (ENVIRONMENT_FILE, configuration.packages),
            *((name, None) for name in self.inputs.tree.directories),
        )
        return chunks_digest(
            chunk
            for name, data in files
            for chunk in source_chunks(name, data=data)
        )

    def intact(self) -> bool:
        return self.inputs.intact(
            self.runtime.root
        ) and self.runtime.fingerprint() == Ok(self.runtime_digest)

    @effect.catching(OSError)
    async def _place(
        self,
        staging: Path,
        *,
        configuration: PythonControls,
    ) -> Namespace:
        project = staging / "project"
        controls = staging / "controls"
        raised(await self.inputs.place(project))
        raised(await (controls >> ensured_directory))
        raised(await configuration.place(controls, checkout=self.runtime.root))
        output = staging / "output"
        raised(await (output >> ensured_directory))
        view = self.runtime.namespace(project=project, controls=controls)
        return replace(view, scratch_source=PurePosixPath(output))

    def process(
        self,
        arguments: OrderedSequence[str],
        *,
        staging: Path,
        configuration: PythonControls,
    ) -> Process:
        context = self.runtime
        view = raised(self._place(staging, configuration=configuration) > run)
        prefix = view.prefix()
        if prefix is None:
            raise OSError(staging)
        return Process(
            arguments=FrozenList((
                *prefix,
                str(context.node),
                str(context.program),
                *arguments,
            )),
            cwd=context.root,
            environment=context.environment,
            inherit=Inherit.NONE,
            output=ProcessOutput.DIAGNOSTIC,
        )


def _settings(venv: Path, *, node: Path) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict((
        ("HOME", "/scratch/home"),
        ("TMPDIR", "/scratch"),
        ("PATH", pathsep.join((str(venv / "bin"), str(node.parent)))),
        ("LANG", LOCALE),
        ("LC_ALL", LOCALE),
        ("TZ", "UTC"),
        ("VIRTUAL_ENV", str(venv)),
        ("PYTHONDONTWRITEBYTECODE", "1"),
    ))


@final
@stateful
class PythonTools:
    venv: Path
    program: Path
    workdir: Path
    start: Start
    search: str

    def runtime(
        self,
        root: Path,
        *,
        environment: PythonEnvironment,
    ) -> PythonRuntime | None:
        search = pathsep.join((str(self.venv / "bin"), self.search))
        executable = which("node", path=search)
        if executable is None or not Path(executable).is_absolute():
            return None
        node = resolved(Path(executable))
        python = resolved(self.venv / "bin/python3")
        paths = FrozenList(map(Path, environment.paths))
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
        runtime = PythonRuntime(
            node=node,
            program=program,
            root=root,
            workdir=self.workdir,
            environment=_settings(self.venv, node=node),
            files=native,
            directories=FrozenList((
                program.parent,
                libraries.library,
                libraries.packages,
            )),
            marker=self.venv / ".librarian-inputs",
        )
        return runtime if _distinct(runtime) else None

    @catching(OSError, SubprocessError, FailureError, ValueError)
    def projection(
        self,
        root: Path,
        *,
        plan: IndexPlan,
        taken: BuildSources,
        environment: PythonEnvironment,
    ) -> PythonProjection | None:
        runtime = self.runtime(root, environment=environment)
        return (
            PythonProjection.prepare(runtime, plan=plan, taken=taken)
            if runtime is not None
            else None
        )


def _binaries(
    node: Path,
    *,
    python: Path,
    venv: Path,
    start: Start,
) -> FrozenOrderedDict[PurePosixPath, Path]:
    node_libs = FrozenOrderedDict(_libraries(node, start=start))
    python_libs = FrozenOrderedDict(_libraries(python, start=start))
    if any(
        guest in python_libs and python_libs.get(guest) != source
        for guest, source in node_libs.items()
    ):
        raise OSError(python)
    cfg = venv / "pyvenv.cfg"
    entries = FrozenList((
        (PurePosixPath(node), node),
        (PurePosixPath(venv) / "bin/python3", python),
        (PurePosixPath(cfg), cfg),
        *(node_libs | python_libs).items(),
    ))
    files = FrozenOrderedDict(entries)
    if len(entries) != len(files):
        raise OSError(venv)
    return files


def _distinct(runtime: PythonRuntime) -> bool:
    anchors = FrozenList((
        runtime.root,
        runtime.workdir,
        *runtime.files,
        *runtime.directories,
    ))
    roots = FrozenOrderedSet(map(PurePosixPath, anchors))
    program = raised(FILE_LSTAT(runtime.program))
    return (
        len(roots) == len(anchors)
        and all(
            parent not in roots for path in roots for parent in path.parents
        )
        and all(
            resolved(path) == path
            for path in (*runtime.directories, *runtime.files.values())
        )
        and resolved(runtime.workdir) == runtime.workdir
        and S_ISREG(program.st_mode)
    )
