from pathlib import Path
from typing import Final, Literal, final

from std.codec import Json
from std.files import read, write
from std.record import record
from std.result import Err, raised

from librarian.core.inventory import InventoryStatus, RunnerInventory
from librarian.shell.runtime import run


@final
@record
class InventoryDocument:
    version: Literal[2]
    inventory: RunnerInventory


DOCUMENT: Final = Json(InventoryDocument, preserve_type=False)


def read_inventory(path: Path) -> RunnerInventory | InventoryStatus:
    found = run(path >> read(DOCUMENT))
    if isinstance(found, Err):
        return (
            InventoryStatus.MISSING
            if isinstance(found.error, FileNotFoundError)
            else InventoryStatus.UNREADABLE
        )
    return found.value.inventory


def save_inventory(path: Path, *, inventory: RunnerInventory) -> None:
    document = InventoryDocument(version=2, inventory=inventory)
    raised(run(document >> write(DOCUMENT, mode="replace") >> path))
