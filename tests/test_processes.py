from pathlib import Path
from subprocess import PIPE
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.shell.infrastructure.shared.processes import Process

STDERR: Final = 2


@pytest.mark.parametrize(("captured", "stdout"), ((False, STDERR), (True, PIPE)))
def test_indexer_output_destination(*, captured: bool, stdout: int) -> None:
    process = Process(
        arguments=FrozenList(),
        cwd=Path("."),
        environment=FrozenOrderedDict(),
        captured=captured,
    )
    assert process.stdout == stdout
