from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final, Literal, final

from pydantic import TypeAdapter, ValidationError
from std.effect import effect
from std.files import read_bytes, renamed, write_bytes
from std.record import record
from std.result import Err, Ok, catching, raised, value

from librarian.core.inventory import InventoryStatus, RunnerInventory
from librarian.shell.runtime import run


@final
@record
class InventoryDocument:
    version: Literal[2]
    inventory: RunnerInventory


DOCUMENT: Final = TypeAdapter(InventoryDocument)


def read_inventory(path: Path) -> RunnerInventory | InventoryStatus:
    contents = run(read_bytes(path))
    if isinstance(contents, Err):
        return (
            InventoryStatus.MISSING
            if isinstance(contents.error, FileNotFoundError)
            else InventoryStatus.UNREADABLE
        )
    found = catching(ValidationError)(DOCUMENT.validate_json)(contents.value)
    return (
        found.value.inventory
        if isinstance(found, Ok)
        else InventoryStatus.UNREADABLE
    )


@effect
async def _save(path: Path, *, data: bytes) -> Ok[None]:
    with TemporaryDirectory(dir=path.parent) as folder:
        written = Path(folder) / path.name
        raised(await write_bytes(written, data))
        raised(await renamed(written, to=path))
    return Ok(None)


def save_inventory(path: Path, *, inventory: RunnerInventory) -> None:
    data = DOCUMENT.dump_json(InventoryDocument(version=2, inventory=inventory))
    value(run(_save(path, data=data)))
