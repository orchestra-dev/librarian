from typing import Final, NewType, final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedSet
from std.record import record

from librarian.core.hermetic import RunnerProfile
from librarian.core.probes import NO_NAMES, NO_SCANS
lazy from librarian.core.hermetic import ExecutionProfile
lazy from librarian.core.keys import Invocation, Key, Part, Version
lazy from librarian.core.probes import Scan
lazy from librarian.core.selection import Settings
lazy from librarian.core.symbols import Symbol, SymbolId
lazy from librarian.core.tree import File, RepoPath, Segment

ToolName = NewType("ToolName", str)
RuleId = NewType("RuleId", str)


@final
@record
class Tool:
    name: ToolName
    version: Version
    configs: FrozenOrderedSet[Segment] = NO_NAMES
    scans: FrozenList[Scan] = NO_SCANS


@final
@record
class RuleFile:
    file: File


@final
@record
class RuleCode:
    symbol: Symbol


@final
@record
class RuleTool:
    id: RuleId
    arguments: FrozenList[str] = FrozenList[str]()


type RuleEntry = RuleFile | RuleCode | RuleTool


@final
@record
class RuleGroup:
    rules: FrozenList[RuleEntry]


type Rule = RuleEntry | RuleGroup


@final
@record
class Included:
    paths: FrozenOrderedSet[RepoPath]


@final
@record
class Projection:
    digest: Key


@final
@record
class Local:
    inputs: Included | Projection | None = None


@final
@record
class Interface:
    pass


@final
@record
class Recorded:
    pass


@final
@record
class Composed:
    by: Check


type Reach = Local | Interface | Recorded | Composed


@final
@record
class Unstated:
    pass


UNSTATED: Final = Unstated()


@final
@record
class Check:
    tool: Tool
    rule: Rule
    config: FrozenList[Settings]
    reach: Reach
    invocation: Invocation | Unstated = UNSTATED
    execution: ExecutionProfile | None = None

    def profile_files(self) -> Iterator[RepoPath]:
        match self.execution:
            case RunnerProfile():
                yield from self.execution.files()
            case _:
                pass
        match self.reach:
            case Composed():
                yield from self.reach.by.profile_files()
            case _:
                pass


@final
@record
class Whole:
    pass


@final
@record
class InPart:
    part: Part


@final
@record
class InFile:
    file: File


@final
@record
class TestCase:
    test: Symbol
    case: str | None


@final
@record
class NamedTest:
    file: File
    name: str


@final
@record
class Change:
    replaced: str
    replacement: str


@final
@record
class Mutation:
    change: Change
    occurrence: int


@final
@record
class EveryMutation:
    pass


@final
@record
class Mutant:
    symbol: Symbol
    mutation: Mutation | EveryMutation


type Subject = Whole | InPart | InFile | TestCase | NamedTest | Mutant


@final
@record
class Unit:
    check: Check
    subject: Subject


@final
@record
class Unsupported:
    reach: Reach
    subject: Subject


@final
@record
class UnknownTest:
    test: SymbolId
