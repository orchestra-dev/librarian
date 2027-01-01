from functools import cache, partial
from itertools import chain
from pathlib import Path, PurePosixPath
from stat import S_ISREG
from typing import Final, final
lazy from collections.abc import Callable, Iterable, Iterator
lazy from os import stat_result

from std import blocking, effect
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.files import FileKind, ensured_directory, unlinked, write
from std.record import change, record, to
from std.result import Err, FailureError, Ok, catching, raised
lazy from std.collections import OrderedSequence

from librarian.core.digests import Digest, chunks_digest, source_chunks
from librarian.core.hermetic import LOCALE, Scratch
from librarian.core.incremental import project_scripts
from librarian.core.indexers import (
    INDEXERS,
    RUST_ANALYZER,
    SCIP_PYTHON,
    SCIP_TYPESCRIPT,
    TYPESCRIPT_SUFFIXES,
    detected,
    indexer_pins,
)
from librarian.core.native import shared_objects
from librarian.core.process_inputs import invocation_digest
from librarian.shell.file_reads import (
    FILE_LSTAT,
    binary_digest,
    directory_entries,
    file_stamp,
)
from librarian.shell.infrastructure.index.inputs import read_project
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
lazy from librarian.core.indexers import BuildSources, IndexPlan
lazy from librarian.shell.file_reads import DirectoryReads
lazy from librarian.shell.infrastructure.index.inputs import ProjectInputs
lazy from librarian.shell.infrastructure.shared.processes import Start

SYSTEM: Final = PurePosixPath("/")
OUTPUT: Final = PurePosixPath("/output")


def shared_libraries(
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
class Packages:
    entry: Path
    program: Path
    directories: FrozenList[Path]
    files: FrozenList[Path]

    @classmethod
    def installed(
        cls,
        entry: Path,
        *,
        reads: DirectoryReads | None = None,
    ) -> Packages:
        modules = resolved(entry.parent.parent)
        program = resolved(entry)
        read = directory_entries(
            modules, omit=FrozenOrderedSet((".bin",)), reads=reads
        )
        entries = raised(read > run)
        directories = FrozenList(
            modules / name
            for name, kind in entries.items()
            if kind is FileKind.DIRECTORY
        )
        files = FrozenList(
            modules / name
            for name, kind in entries.items()
            if kind is FileKind.REGULAR
        )
        if len(directories) + len(files) != len(entries) or not any(
            program.is_relative_to(path) for path in directories
        ):
            raise OSError(entry)
        return cls(
            entry=entry, program=program, directories=directories, files=files
        )

    def intact(self, *, reads: DirectoryReads | None = None) -> bool:
        return self == Packages.installed(self.entry, reads=reads)


@final
@record
class Controls:
    files: FrozenOrderedDict[PurePosixPath, bytes]
    link: PurePosixPath | None = None

    @effect.catching(OSError)
    async def place(self, folder: Path, *, checkout: Path) -> None:
        if self.link is not None:
            link = folder / self.link
            match await (link >> unlinked):
                case Err(error) if not isinstance(error, FileNotFoundError):
                    raise error
                case _:
                    pass
            _ = await blocking.call(
                partial(link.symlink_to, checkout, target_is_directory=True)
            )
        for name, data in self.files.items():
            raised(
                await (data >> write(bytes, mode="replace") >> (folder / name))
            )


def settings(search: str) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict((
        ("HOME", "/scratch/home"),
        ("TMPDIR", "/scratch"),
        ("PATH", search),
        ("LANG", LOCALE),
        ("LC_ALL", LOCALE),
        ("TZ", "UTC"),
    ))


type ReadBinary = Callable[[Path, str], bytes]


def _reader(reads: DirectoryReads | None) -> ReadBinary:
    return reads.binary if reads is not None else cache(binary_digest)


@final
@record
class NodeRuntime:
    node: Path
    program: Path
    root: Path
    workdir: Path
    files: FrozenOrderedDict[PurePosixPath, Path]
    directories: FrozenList[Path]
    environment: FrozenOrderedDict[str, str]
    aliases: FrozenOrderedDict[PurePosixPath, PurePosixPath] = (
        FrozenOrderedDict()
    )
    probe: FrozenList[str] = FrozenList()
    marker: Path | None = None
    modules: Packages | None = None

    def _synced(self) -> stat_result | None:
        if self.marker is None:
            return None
        marker = raised(FILE_LSTAT(self.marker))
        if not S_ISREG(marker.st_mode) or marker.st_nlink != 1:
            raise OSError(self.marker)
        return marker

    def _materials(
        self,
        read: ReadBinary,
        *,
        reads: DirectoryReads | None,
    ) -> Iterator[tuple[str, bytes]]:
        if not distinct(self):
            raise OSError(self.program)
        if self.modules is not None and not self.modules.intact(reads=reads):
            raise OSError(self.modules.entry)
        marker = self._synced()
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
        if self.probe:
            yield (
                "probe",
                invocation_digest(
                    self.probe, environment=self.environment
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
            stamp = file_stamp(found)
            yield str(guest), stamp.encode()
            yield str(guest), read(source, stamp)

    @catching(OSError, FailureError, RuntimeError)
    def fingerprint(
        self,
        *,
        read: ReadBinary = binary_digest,
        reads: DirectoryReads | None = None,
    ) -> Digest:
        return chunks_digest(
            chunk
            for name, material in self._materials(read, reads=reads)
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
            aliases=self.aliases,
            executable=PurePosixPath(self.node),
            scratch=Scratch.within(OUTPUT),
        )


def project_inputs(
    root: Path,
    *,
    taken: BuildSources,
    plan: IndexPlan,
) -> ProjectInputs | None:
    scripts = project_scripts(plan, taken=taken)
    if scripts is None:
        return None
    python, *others = plan.commands
    selection = FrozenOrderedDict((
        (python, FrozenOrderedSet[str](plan.python_files)),
        *((command, FrozenOrderedSet(scripts)) for command in others),
    ))
    return read_project(root, taken=taken, selection=selection)


def claim_inputs(
    root: Path,
    *,
    taken: BuildSources,
    plan: IndexPlan,
) -> ProjectInputs | None:
    if not plan.python_files or plan.environment is None:
        return None
    pins = indexer_pins(plan.commands)
    supported = (
        (SCIP_PYTHON, RUST_ANALYZER),
        (SCIP_PYTHON, SCIP_TYPESCRIPT, RUST_ANALYZER),
    )
    if pins not in supported:
        return None
    expected = detected(FrozenList(taken.tracked), project=plan.project)
    if plan != change(expected, to(IndexPlan, python_roots=plan.python_roots)):
        return None
    python, *others, _rust = plan.commands
    script_tool = next(tool for tool in INDEXERS if tool.pin == SCIP_TYPESCRIPT)
    scripts = FrozenOrderedSet(
        path for path in taken.sources if script_tool.matches(path)
    )
    if (
        (others and (not scripts or plan.tsconfig is None))
        or any(
            PurePosixPath(path).suffix not in TYPESCRIPT_SUFFIXES
            for path in scripts
        )
        or any(path not in taken.sources for path in plan.python_files)
    ):
        return None
    selection = FrozenOrderedDict((
        (python, FrozenOrderedSet[str](plan.python_files)),
        *((command, scripts) for command in others),
    ))
    return read_project(root, taken=taken, selection=selection)


@final
@record
class CommandProjection:
    runtime: NodeRuntime
    runtime_digest: Digest
    inputs: ProjectInputs
    sources: FrozenOrderedSet[str]

    def complete_digest(self, invocation: Digest) -> Digest:
        visible = self.inputs.visible(self.sources)
        return chunks_digest(
            chunk
            for name, data in chain(
                (("process", invocation.encode()),), visible
            )
            for chunk in source_chunks(name, data=data)
        )

    def digest(
        self,
        arguments: OrderedSequence[str],
        *,
        configuration: Controls,
    ) -> Digest:
        invocation = invocation_digest(
            arguments, environment=self.runtime.environment
        )
        files = (
            ("runtime", self.runtime_digest.encode()),
            ("invocation", invocation.encode()),
            (
                "checkout",
                str(configuration.link).encode()
                if configuration.link
                else None,
            ),
            *(
                (f"configuration/{name}", data)
                for name, data in configuration.files.items()
            ),
            *((f"source/{name}", None) for name in self.sources),
            *(
                (f"directory/{name}", None)
                for name in self.inputs.tree.directories
            ),
        )
        return chunks_digest(
            chunk
            for name, data in files
            for chunk in source_chunks(name, data=data)
        )

    @effect.catching(OSError)
    async def _place(
        self,
        staging: Path,
        *,
        configuration: Controls,
    ) -> Namespace:
        project = staging / "project"
        controls = staging / "controls"
        raised(await self.inputs.place(project, sources=self.sources))
        raised(await (controls >> ensured_directory))
        raised(await configuration.place(controls, checkout=self.runtime.root))
        output = staging / "output"
        raised(await (output >> ensured_directory))
        view = self.runtime.namespace(project=project, controls=controls)
        return change(view, to(Namespace, scratch_source=PurePosixPath(output)))

    def processes(
        self,
        arguments: OrderedSequence[str],
        *,
        staging: Path,
        configuration: Controls,
    ) -> Iterator[Process]:
        context = self.runtime
        view = raised(self._place(staging, configuration=configuration) > run)
        prefix = view.prefix()
        if prefix is None:
            raise OSError(staging)
        indexer = Process(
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
        if context.probe:
            yield change(
                indexer,
                to(Process, arguments=FrozenList((*prefix, *context.probe))),
            )
        yield indexer


def distinct(runtime: NodeRuntime) -> bool:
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
        and all(
            runtime.files.get(target) == resolved(Path(name))
            for name, target in runtime.aliases.items()
        )
        and resolved(runtime.workdir) == runtime.workdir
        and S_ISREG(program.st_mode)
    )


@final
@record
class ProjectedIndex:
    inputs: ProjectInputs
    commands: FrozenOrderedDict[str, CommandProjection]
    retained: FrozenOrderedDict[str, bytes] = FrozenOrderedDict()

    @classmethod
    def prepare(
        cls,
        inputs: ProjectInputs,
        *,
        runtimes: Iterable[tuple[str, NodeRuntime]],
        reads: DirectoryReads | None = None,
    ) -> ProjectedIndex | None:
        read = _reader(reads)
        commands = FrozenOrderedDict(
            (
                command,
                CommandProjection(
                    runtime=runtime,
                    runtime_digest=proof.value,
                    inputs=inputs,
                    sources=sources,
                ),
            )
            for command, runtime in runtimes
            if (sources := inputs.selection.get(command))
            and isinstance(
                proof := runtime.fingerprint(read=read, reads=reads), Ok
            )
        )
        return cls(inputs=inputs, commands=commands) if commands else None

    def runtimes_intact(self, *, reads: DirectoryReads | None = None) -> bool:
        read = _reader(reads)
        return all(
            command.runtime.fingerprint(read=read, reads=reads)
            == Ok(command.runtime_digest)
            for command in self.commands.values()
        )

    def intact(self, *, reads: DirectoryReads | None = None) -> bool:
        return self.runtimes_intact(reads=reads) and self.inputs.intact(
            self.root
        )

    @property
    def root(self) -> Path:
        first, *_ = self.commands.values()
        return first.runtime.root
