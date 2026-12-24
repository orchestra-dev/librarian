from enum import StrEnum, auto
from pathlib import PurePosixPath
from typing import Final, final

from std.collections import FrozenList
from std.record import record

PROJECT_REVISION: Final = "074f32a3a63d826384ab4a781111413ad4339132"
BASELINE_REVISION: Final = "c8b51c4476ff0b3c42366c2439fc55d16701c1bf"
CANDIDATE_REVISION: Final = "8d97ef3bcfbe3866a930105a4cc4f69a5393f7dd"


class Order(StrEnum):
    BASELINE_FIRST = auto()
    CANDIDATE_FIRST = auto()


@final
@record
class Edit:
    name: str
    path: PurePosixPath
    before: str
    after: str
    order: Order


EDITS: Final = FrozenList((
    Edit(
        name="diff-label",
        path=PurePosixPath("src/librarian/core/diff.py"),
        before='return "body"',
        after='return "implementation"',
        order=Order.BASELINE_FIRST,
    ),
    Edit(
        name="index-message",
        path=PurePosixPath("src/librarian/core/keys.py"),
        before="no index is built for this checkout",
        after="this checkout has no index",
        order=Order.CANDIDATE_FIRST,
    ),
    Edit(
        name="missing-contents",
        path=PurePosixPath("src/librarian/core/verification.py"),
        before="the snapshot has no file contents for",
        after="the snapshot lacks file contents for",
        order=Order.BASELINE_FIRST,
    ),
    Edit(
        name="tree-message",
        path=PurePosixPath("src/librarian/core/tree.py"),
        before="has a bad segment",
        after="has an invalid segment",
        order=Order.CANDIDATE_FIRST,
    ),
    Edit(
        name="group-key",
        path=PurePosixPath("src/librarian/core/grouping.py"),
        before="key, _ = pair",
        after="key, _value = pair",
        order=Order.BASELINE_FIRST,
    ),
    Edit(
        name="agent-label",
        path=PurePosixPath("src/librarian/core/agents.py"),
        before="return Named(name=AgentName(named))",
        after="return Named(name=AgentName(named.strip()))",
        order=Order.CANDIDATE_FIRST,
    ),
))
