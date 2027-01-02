from pathlib import Path
from typing import Final, Literal, final

from std.codec import Json, Tags, decode, encode
from std.files import File, read
from std.record import record
from std.result import Err, raised

from librarian.core.inventory import InventoryStatus, RunnerInventory
from librarian.shell.runtime import run


@final
@record
class InventoryDocument:
    version: Literal[2]
    inventory: RunnerInventory


DOCUMENT: Final = Json(InventoryDocument, tags=Tags.OMITTED)


def read_inventory(path: Path) -> RunnerInventory | InventoryStatus:
    found = path >> read >> decode(DOCUMENT) > run
    match found:
        case Err():
            return (
                InventoryStatus.MISSING
                if isinstance(found.error, FileNotFoundError)
                else InventoryStatus.UNREADABLE
            )
        case _:
            pass
    return found.value.inventory


def save_inventory(path: Path, *, inventory: RunnerInventory) -> None:
    document = InventoryDocument(version=2, inventory=inventory)
    _ = raised(document >> encode(DOCUMENT) >> File(path) > run)
