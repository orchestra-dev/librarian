from enum import Enum, StrEnum, auto
from pathlib import PurePosixPath
from typing import Final, assert_never, final, override
lazy from collections.abc import Iterator
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

lazy from librarian.core.process_inputs import ProcessEvidence
lazy from librarian.core.tree import RepoPath

HERMETIC_PLUGIN: Final = "librarian_hermetic"
PYTEST: Final = FrozenList(("-m", "pytest"))
NO_CACHE: Final = FrozenList(("-p", "no:cacheprovider"))
SYSTEM_PATH: Final = "/usr/bin:/bin"
LOCALE: Final = "C.UTF-8"


class InputEffect(StrEnum):
    ENVIRONMENT = auto()
    CLOCK = auto()
    RANDOMNESS = auto()
    NETWORK = auto()
    SUBPROCESSES = auto()
    GENERATED_FILES = auto()
    NATIVE_INPUTS = auto()


class Isolation(StrEnum):
    HOST = auto()
    TRACKED_TREE = auto()
    NAMESPACES = auto()


class InstallationScope(StrEnum):
    RUN = auto()
    CHECKOUT = auto()


@final
@record
class ProcessProfile:
    isolation: Isolation = Isolation.TRACKED_TREE


TRACKED_PROCESS: Final = ProcessProfile()


@final
@record
class FixedInput:
    pass


@final
@record
class VersionedInput:
    files: FrozenOrderedSet[RepoPath]


@final
@record
class RunnerProfile:
    recipe: RepoPath
    inputs: FrozenOrderedDict[InputEffect, FixedInput | VersionedInput]

    def files(self) -> Iterator[RepoPath]:
        yield self.recipe
        yield from (
            path
            for input_ in self.inputs.values()
            if isinstance(input_, VersionedInput)
            for path in input_.files
        )


type ExecutionProfile = ProcessProfile | RunnerProfile


@final
@record
class MissingProfile:
    @override
    def __str__(self) -> str:
        return "the check has no execution profile"


@final
@record
class RequiresExecution:
    inputs: FrozenOrderedSet[InputEffect]
    unavailable: Isolation | None = None

    @override
    def __str__(self) -> str:
        inputs = (
            f"uncontrolled inputs require execution ({', '.join(self.inputs)})"
        )
        if self.unavailable is Isolation.NAMESPACES:
            return f"namespace isolation is unavailable; {inputs}"
        return inputs


@final
@record
class ProfileInputUnavailable:
    path: RepoPath

    @override
    def __str__(self) -> str:
        return f"the execution profile input {self.path} must be a tracked regular file"


@final
@record
class ProfileUnavailable:
    recipe: RepoPath

    @override
    def __str__(self) -> str:
        return (
            f"the runner cannot enforce the execution profile at {self.recipe}"
        )


type ExecutionLimitation = (
    MissingProfile
    | RequiresExecution
    | ProfileInputUnavailable
    | ProfileUnavailable
)


def process_limitation(
    profile: ProcessProfile,
    *,
    isolation: Isolation,
    dependencies: ProcessEvidence | None = None,
) -> RequiresExecution:
    match isolation:
        case Isolation.HOST:
            controlled = FrozenOrderedSet[InputEffect]()
        case Isolation.TRACKED_TREE:
            controlled = FrozenOrderedSet((InputEffect.ENVIRONMENT,))
        case Isolation.NAMESPACES:
            controlled = FrozenOrderedSet((
                InputEffect.ENVIRONMENT,
                InputEffect.NETWORK,
                *(
                    (InputEffect.NATIVE_INPUTS,)
                    if dependencies is not None
                    else ()
                ),
            ))
        case _:
            assert_never(isolation)
    return RequiresExecution(
        inputs=FrozenOrderedSet(
            effect for effect in InputEffect if effect not in controlled
        ),
        unavailable=profile.isolation
        if profile.isolation is not isolation
        and profile.isolation is not Isolation.HOST
        else None,
    )


def uncontrolled(profile: ExecutionProfile) -> RequiresExecution | None:
    match profile:
        case ProcessProfile():
            return process_limitation(profile, isolation=profile.isolation)
        case _:
            pass
    inputs = FrozenOrderedSet(
        name
        for name in InputEffect
        if (found := profile.inputs.get(name)) is None
        or (isinstance(found, VersionedInput) and not found.files)
    )
    return RequiresExecution(inputs=inputs) if inputs else None


@final
@record
class Scratch:
    home: PurePosixPath
    tmp: PurePosixPath
    pycache: PurePosixPath
    hypothesis: PurePosixPath

    @classmethod
    def within(cls, folder: PurePosixPath) -> Scratch:
        return cls(
            home=folder / "home",
            tmp=folder / "tmp",
            pycache=folder / "pycache",
            hypothesis=folder / "hypothesis",
        )

    def folders(self) -> FrozenList[PurePosixPath]:
        return FrozenList((self.home, self.tmp, self.pycache, self.hypothesis))


@final
@record
class TreeRun:
    root: PurePosixPath
    command: FrozenList[str]
    environment: FrozenOrderedDict[str, str]
    requested: ProcessProfile
    isolation: Isolation
    limitation: RequiresExecution


@final
@record
class PytestResult:
    exit_code: int
    limitation: RequiresExecution


class PreparationFailure(Enum):
    SYNC = auto()
    FILES_CHANGED = auto()
    INTERPRETER_CHANGED = auto()
    DEPENDENCIES_CHANGED = auto()


@final
@record
class EnvironmentFailed:
    command: FrozenList[str]
    reason: PreparationFailure = PreparationFailure.SYNC


type Unrunnable = EnvironmentFailed


def _plugin(plugins: PurePosixPath | None) -> FrozenOrderedDict[str, str]:
    return FrozenOrderedDict(
        (("PYTHONPATH", str(plugins)),) if plugins is not None else ()
    )


def tree_run(
    root: PurePosixPath,
    *,
    venv: PurePosixPath,
    scratch: Scratch,
    plugins: PurePosixPath | None,
    profile: ProcessProfile = TRACKED_PROCESS,
) -> TreeRun:
    return TreeRun(
        root=root,
        command=FrozenList((
            str(venv / "bin" / "python"),
            *PYTEST,
            *NO_CACHE,
            *(("-p", HERMETIC_PLUGIN) if plugins is not None else ()),
        )),
        environment=FrozenOrderedDict((
            ("PATH", f"{venv / 'bin'}:{SYSTEM_PATH}"),
            ("HOME", str(scratch.home)),
            ("TMPDIR", str(scratch.tmp)),
            ("LANG", LOCALE),
            ("LC_ALL", LOCALE),
            ("TZ", "UTC"),
            ("PYTHONHASHSEED", "0"),
            ("PYTHONNOUSERSITE", "1"),
            ("PYTHONSAFEPATH", "1"),
            ("PYTHONPYCACHEPREFIX", str(scratch.pycache)),
            ("GIT_CEILING_DIRECTORIES", str(root.parent)),
            ("HYPOTHESIS_STORAGE_DIRECTORY", str(scratch.hypothesis)),
            *_plugin(plugins).items(),
        )),
        requested=profile,
        isolation=Isolation.TRACKED_TREE,
        limitation=process_limitation(
            profile, isolation=Isolation.TRACKED_TREE
        ),
    )


@final
@record
class TreeSync:
    root: Path
    copied: int
    removed: int
