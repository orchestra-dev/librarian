from sys import executable
from typing import Final

from std.collections import FrozenList

from librarian.core.index_request import IndexTrigger
lazy from librarian.core.index_request import Analysis

REBUILD: Final = "librarian.shell.interfaces.rebuild"
FOREGROUND: Final = "--claim"
RETRY: Final = "--retry"


def arguments(request: Analysis) -> FrozenList[str]:
    mode = RETRY if request.trigger is IndexTrigger.RETRY_FAILED else FOREGROUND
    return FrozenList((
        executable,
        "-I",
        "-B",
        "-m",
        REBUILD,
        mode,
        str(request.root),
    ))
