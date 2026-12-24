from functools import partial
from pathlib import Path
from shutil import copytree
from stat import S_ISREG
from subprocess import SubprocessError
from sys import implementation
from typing import Final, final
lazy from collections.abc import Iterator

from std import blocking, effect
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.files import renamed, resolved_path
from std.record import record
from std.result import Ok, catching, raised, value
lazy from std.collections import OrderedSequence

from librarian.shell.file_reads import FILE_LSTAT, glob_paths
from librarian.shell.infrastructure.shared.files import (
    resolved,
    scratch_directory,
)
from librarian.shell.infrastructure.shared.processes import (
    Inherit,
    Process,
    ProcessOutput,
)
from librarian.shell.runtime import run
lazy from librarian.shell.infrastructure.shared.processes import Start

_SUFFIX: Final = f".{implementation.cache_tag}.pyc"


@effect.catching(OSError)
async def _copy(source: Path, *, target: Path) -> None:
    copied = partial(copytree, source, target, dirs_exist_ok=True)
    _ = await blocking.call(copied)


def _regular(path: Path) -> bool:
    match FILE_LSTAT(path):
        case Ok(found):
            return S_ISREG(found.st_mode)
        case _:
            return False


def _sources(library: Path, *, scratch: Path) -> Iterator[Path]:
    prefix = scratch / library.relative_to(library.anchor)
    names = value(glob_paths(prefix, f"**/*{_SUFFIX}") > run)
    for cached in names:
        relative = cached.relative_to(prefix)
        name = relative.name.removesuffix(_SUFFIX)
        source = library / relative.with_name(f"{name}.py")
        if _regular(source):
            yield source


@effect.effect
async def _paths(sources: OrderedSequence[Path]) -> Ok[FrozenList[str]]:
    return Ok(
        FrozenList([
            str(source)
            for source in sources
            if await (source >> resolved_path) == Ok(source)
        ])
    )


@final
@record
class Bytecode:
    directory: Path
    venv: Path
    scratch: Path

    def populate(self) -> None:
        _ = _copy(self.directory, target=self.scratch) > run

    @catching(OSError, SubprocessError)
    def compile(self, start: Start) -> None:
        python = self.venv / "bin" / "python"
        homes = FrozenOrderedSet((self.venv, resolved(python).parent.parent))
        requested = FrozenList(
            path
            for home in homes
            for path in _sources(home / "lib", scratch=self.scratch)
        )
        sources = value(_paths(requested) > run)
        if not sources:
            return
        with scratch_directory(inside=self.directory.parent) as folder:
            target = folder / "bytecode"
            arguments = FrozenList((
                str(python),
                "-I",
                "-S",
                "-B",
                "-X",
                f"pycache_prefix={target}",
                "-m",
                "compileall",
                "-q",
                "-f",
                "--invalidation-mode",
                "checked-hash",
                "--",
                *sources,
            ))
            _ = start(
                Process(
                    arguments=arguments,
                    cwd=folder,
                    output=ProcessOutput.SILENT,
                    environment=FrozenOrderedDict(),
                    inherit=Inherit.NONE,
                )
            )
            raised(renamed(target, to=self.directory) > run)
