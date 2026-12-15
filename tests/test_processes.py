from pathlib import Path
from sys import executable
from types import SimpleNamespace
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.shell.infrastructure.shared import processes
from librarian.shell.infrastructure.shared.processes import (
    Process,
    start_process,
)

DIAGNOSTIC_FD: Final = 2


def diagnostic_run(
    *_arguments: object, stdout: int | None, **_: object
) -> SimpleNamespace:
    assert stdout == DIAGNOSTIC_FD
    return SimpleNamespace(stdout="")


def test_indexing_progress_uses_the_diagnostic_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(processes, "run", diagnostic_run)
    output = start_process(
        Process(
            arguments=FrozenList((
                executable,
                "-c",
                "print('indexer progress')",
            )),
            cwd=tmp_path,
            environment=FrozenOrderedDict(),
            captured=False,
        )
    )
    assert not output
