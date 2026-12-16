from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict

from librarian.shell.infrastructure.shared.processes import (
    Process,
    ProcessOutput,
)

STDERR: Final = 2


def test_uncaptured_indexer_output_goes_to_stderr() -> None:
    process = Process(
        arguments=FrozenList(),
        cwd=Path(),
        environment=FrozenOrderedDict[str, str](),
        output=ProcessOutput.DIAGNOSTIC,
    )
    assert process.stdout == STDERR
