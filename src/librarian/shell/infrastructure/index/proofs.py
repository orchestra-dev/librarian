from pathlib import Path
from re import fullmatch
from stat import S_ISREG
from typing import Final, final

from std.codec import Json, Tags, Utf8
from std.collections import FrozenList
from std.effect import do
from std.files import link_stat, write
from std.record import record
from std.result import Ok, catching
from std.schema import Malformed
lazy from std.effect import Steps

from librarian.core.digests import Digest
from librarian.core.index_parts import CommandProofs
from librarian.shell.file_reads import view_contents
from librarian.shell.history_objects import HistoryError, Object
from librarian.shell.index_wire import ENVELOPE
from librarian.shell.runtime import run
from librarian.shell.syntax import implementation_digest

GENERATION: Final = r"[a-f0-9]{64}"
PROOF_SUFFIX: Final = ".commands"
_MODULES: Final = FrozenList[str]((
    "librarian.core.hermetic",
    "librarian.core.index_parts",
    "librarian.core.indexers",
    "librarian.core.native",
    "librarian.core.process_inputs",
    "librarian.shell.file_reads",
    "librarian.shell.history_objects",
    "librarian.shell.infrastructure.index.analyses",
    "librarian.shell.infrastructure.index.catalog",
    "librarian.shell.infrastructure.index.commands",
    "librarian.shell.infrastructure.index.inputs",
    "librarian.shell.infrastructure.index.payload",
    __name__,
    "librarian.shell.infrastructure.index.python",
    "librarian.shell.infrastructure.index.runtime",
    "librarian.shell.infrastructure.index.snapshots",
    "librarian.shell.infrastructure.index.store",
    "librarian.shell.infrastructure.index.typescript",
    "librarian.shell.infrastructure.shared.installation",
    "librarian.shell.infrastructure.shared.processes",
    "librarian.shell.isolation",
    "librarian.shell.syntax",
))


@final
@record
class _Saved:
    location: str
    implementation: Digest
    commands: CommandProofs


_SAVED: Final = Json(_Saved, tags=Tags.OMITTED)


@do
def _checked(
    path: Path,
) -> Steps[_Saved | None, OSError | Malformed | ValueError]:
    info = yield from (path >> link_stat)
    if not S_ISREG(info.st_mode) or info.st_nlink != 1:
        return None
    raw = yield from view_contents(path)
    if raw is None:
        return None
    encoded = yield from Utf8.parse(raw)
    envelope = yield from ENVELOPE.parse(encoded)
    data = yield from catching(HistoryError)(envelope.checked)()
    text = yield from Utf8.parse(data)
    saved = yield from _SAVED.parse(text)
    return saved


@final
@record
class CommandStore:
    directory: Path
    implementation: Digest

    @classmethod
    def at(cls, directory: Path) -> CommandStore | None:
        match implementation_digest(_MODULES):
            case None:
                return None
            case digest:
                return cls(directory=directory, implementation=digest)

    def current(self) -> bool:
        return implementation_digest(_MODULES) == self.implementation

    def load(self, generation: Digest) -> CommandProofs | None:
        if not fullmatch(GENERATION, generation):
            return None
        path = self.directory / f"{generation}{PROOF_SUFFIX}"
        match _checked(path) > run:
            case Ok(_Saved() as saved) if (
                saved.location == str(self.directory)
                and saved.implementation == self.implementation
                and saved.commands.generation == generation
            ):
                return saved.commands
            case _:
                return None

    def save(self, commands: CommandProofs) -> None:
        generation = commands.generation
        if (
            not (commands.regions or commands.documents)
            or not fullmatch(GENERATION, generation)
            or not self.current()
        ):
            return
        saved = _Saved(
            location=str(self.directory),
            implementation=self.implementation,
            commands=commands,
        )
        path = self.directory / f"{generation}{PROOF_SUFFIX}"
        evidence = Object.encoded(saved, codec=_SAVED)
        _ = evidence >> write(ENVELOPE, mode="replace") >> path > run
