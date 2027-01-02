from typing import Final, NewType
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


@record
class Tool:
    name: ToolName
    version: Version
    configs: FrozenOrderedSet[Segment] = NO_NAMES
    scans: FrozenList[Scan] = NO_SCANS


@record
class RuleFile:
    file: File


@record
class RuleCode:
    symbol: Symbol


@record
class RuleTool:
    id: RuleId
    arguments: FrozenList[str] = FrozenList[str]()


type RuleEntry = RuleFile | RuleCode | RuleTool


@record
class RuleGroup:
    rules: FrozenList[RuleEntry]


type Rule = RuleEntry | RuleGroup


@record
class Included:
    paths: FrozenOrderedSet[RepoPath]


@record
class Projection:
    digest: Key


@record
class Local:
    inputs: Included | Projection | None = None


@record
class Interface:
    pass


@record
class Recorded:
    pass


@record
class Composed:
    by: Check


type Reach = Local | Interface | Recorded | Composed


@record
class Unstated:
    pass


UNSTATED: Final = Unstated()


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


@record
class Whole:
    pass


@record
class InPart:
    part: Part


@record
class InFile:
    file: File


@record
class TestCase:
    test: Symbol
    case: str | None


@record
class NamedTest:
    file: File
    name: str


@record
class Change:
    replaced: str
    replacement: str


@record
class Mutation:
    change: Change
    occurrence: int


@record
class EveryMutation:
    pass


@record
class Mutant:
    symbol: Symbol
    mutation: Mutation | EveryMutation


type Subject = Whole | InPart | InFile | TestCase | NamedTest | Mutant


@record
class Unit:
    check: Check
    subject: Subject


@record
class Unsupported:
    reach: Reach
    subject: Subject


@record
class UnknownTest:
    test: SymbolId
