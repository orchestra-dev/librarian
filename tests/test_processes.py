from pathlib import Path
from typing import Final

from std.collections import FrozenList, FrozenOrderedDict

from librarian.shell.infrastructure.shared.processes import Process

STDERR: Final = 2


def test_uncaptured_indexer_output_goes_to_stderr() -> None:
    process = Process(
        arguments=FrozenList(),
        cwd=Path(),
        environment=FrozenOrderedDict(),
        captured=False,
    )
    assert process.stdout == STDERR
