from pathlib import Path
from typing import Final

from std.collections import FrozenOrderedDict, OrderedMapping

from librarian.core.writes import Notification

NOTIFY: Final = Notification.SEND


def in_session(tmp_path: Path) -> OrderedMapping[str, str]:
    return FrozenOrderedDict((
        ("CLAUDE_CODE_SESSION_ID", "s"),
        ("XDG_STATE_HOME", str(tmp_path / "state")),
    ))
