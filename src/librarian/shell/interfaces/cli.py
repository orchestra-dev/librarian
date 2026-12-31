import os
import sys
from enum import Enum
from pathlib import Path
from time import time
from typing import Annotated, Final, Literal, Protocol, assert_never, final
lazy from collections.abc import Callable, Iterable
lazy from typing import IO

from standards_cli.arguments import build
from standards_cli.schema import Flag, Help, Positional
from std.codec import Json, Toml
from std.files import read
from std.record import record, stateful
from std.result import Err, Ok, catching, raised

from librarian.core.agents import AGENT_ENV, SESSION_ENV, Session, committer
from librarian.core.code_graph import CodeGraph, Level, code_graph
from librarian.core.codemap import map_data
from librarian.core.inventory import DEFAULT_INVENTORY
from librarian.core.measures import invalid_queries
from librarian.core.profiles import DEFAULT_PROFILE, Profile
from librarian.core.writes import Notification, report
from librarian.shell.runtime import run
lazy from librarian.core.agents import Committer, Identity
lazy from librarian.core.check import Decision
lazy from librarian.core.codemap import CodeMap, NoMergeBase, summary
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.measures import Measures
lazy from librarian.core.observations import Refused
lazy from librarian.shell.application import (
    IndexResult,
    Librarian,
    callers_at,
    committed_by,
    publish_notes,
    sync_notes,
)
lazy from librarian.shell.interfaces import hook
lazy from librarian.shell.interfaces.map.render import page
lazy from librarian.shell.interfaces.project.client import connect
lazy from librarian.shell.outcome_request import (
    MainPublication,
    PromotedPublication,
    Publication,
    PullPublication,
)
lazy from librarian.shell.process_environment import (
    EnvironmentVariables,
    ProcessEnvironment,
)

NO_AGENT: Final = "error: pass --agent, set LIBRARIAN_AGENT or commit from a Claude Code session"
OK: Final = 0
REFUSED: Final = 1
DAY_SECONDS: Final = 86_400


class Application(Protocol):
    def build_index(self) -> IndexResult: ...

    def gate(
        self,
        committer: Identity,
        *,
        notify: Notification,
    ) -> Decision: ...

    def codemap(
        self,
        base: str | None,
        *,
        inventory: str,
        measures: Measures | None = None,
    ) -> CodeMap | NoMergeBase: ...


class Opener(Protocol):
    def __call__(
        self,
        start: Path,
        *,
        environment: EnvironmentVariables,
    ) -> Application | None: ...


def _committer(value: str | None, *, fallback: Identity | None) -> Identity:
    found = committer(named=value, session=None) or fallback
    if found is None:
        raise SystemExit(NO_AGENT)
    return found


def _fallback(environment: EnvironmentVariables) -> Committer | None:
    return committer(
        named=environment.get(AGENT_ENV), session=environment.get(SESSION_ENV)
    )


@final
@stateful
class Invocation:
    librarian: Application
    fallback: Identity | None


@final
@record
class HookCommand:
    repo: str


@final
@record
class FallbackAgent:
    pass


@final
@record
class GateCommand:
    repo: str
    agent: str | FallbackAgent = FallbackAgent()
    notify: Notification

    def run(self, invocation: Invocation) -> int:
        decision = invocation.librarian.gate(
            _committer(
                self.agent if isinstance(self.agent, str) else None,
                fallback=invocation.fallback,
            ),
            notify=self.notify,
        )
        _ = sys.stderr.write(report(decision))
        return OK if decision.allowed else REFUSED


@final
@record
class McpCommand:
    repo: str

    def run(self, *, environment: ProcessEnvironment) -> int:
        return connect(Path(self.repo).absolute(), environment=environment)


class MapIndex(Enum):
    SAVED = "saved"
    BUILD = "build"


class MapOutput(Enum):
    HTML = "html"
    MARKDOWN = "markdown"
    GRAPH = "graph"


GRAPH: Final = Json(CodeGraph, preserve_type=False)
PROFILE: Final = Toml(Profile)


def _profile(path: Path | None) -> Profile | str:
    if path is None:
        return DEFAULT_PROFILE
    match loaded := path >> read(PROFILE) > run:
        case Ok(value=profile):
            faults = invalid_queries(profile.measures)
            return "; ".join(map(str, faults)) or profile
        case Err(error=error):
            return f"{path}: {error}"
        case _:
            assert_never(loaded)


@final
@record
class DefaultBase:
    pass


@final
@record
class MapCommand:
    repo: str
    base: str | DefaultBase = DefaultBase()
    output: MapOutput
    inventory: str = DEFAULT_INVENTORY
    index: MapIndex = MapIndex.SAVED
    level: Level = Level.FILE
    profile: Path | None = None

    def _graph(self, librarian: Application) -> int:
        match _profile(self.profile):
            case str() as fault:
                _ = sys.stderr.write(f"librarian: {fault}\n")
                return REFUSED
            case profile:
                found = librarian.codemap(
                    None, inventory=self.inventory, measures=profile.syntax
                )
        match found:
            case NoMergeBase() as unrelated:
                _ = sys.stderr.write(f"librarian: {unrelated}\n")
                return REFUSED
            case codemap:
                graph = code_graph(
                    map_data(codemap),
                    measured=codemap.counts,
                    profile=profile,
                    level=self.level,
                )
                rendered = GRAPH.render(graph)
                _ = sys.stdout.write(raised(rendered))
                return OK

    def run(self, invocation: Invocation) -> int:
        if self.index is MapIndex.BUILD:
            match invocation.librarian.build_index():
                case IndexPlan():
                    pass
                case failure:
                    _ = sys.stderr.write(f"librarian: {failure}\n")
                    return REFUSED
        if self.output is MapOutput.GRAPH:
            return self._graph(invocation.librarian)
        match invocation.librarian.codemap(
            self.base if isinstance(self.base, str) else None,
            inventory=self.inventory,
        ):
            case NoMergeBase() as unrelated:
                _ = sys.stderr.write(f"librarian: {unrelated}\n")
                return REFUSED
            case codemap:
                _ = sys.stdout.write(
                    summary(codemap)
                    if self.output is MapOutput.MARKDOWN
                    else page(codemap)
                )
                return OK


NOT_A_REPOSITORY: Final = "librarian: not inside a git repository"


@final
@record
class NotesSyncCommand:
    repo: str
    remote: str
    keep_days: int | None = None

    def run(
        self,
        *,
        environment: ProcessEnvironment,
        now: Callable[[], float],
    ) -> int:
        if self.keep_days is not None and self.keep_days < 1:
            _ = sys.stderr.write("librarian: --keep-days must be positive\n")
            return REFUSED
        before = (
            int(now()) - self.keep_days * DAY_SECONDS
            if self.keep_days is not None
            else None
        )
        match sync_notes(
            Path(self.repo),
            remote=self.remote,
            environment=environment,
            prune_before=before,
        ):
            case None:
                raise SystemExit(NOT_A_REPOSITORY)
            case Refused(kind=kind, reason=reason):
                failed = f"{kind.name} notes did not sync with {self.remote}"
                _ = sys.stderr.write(f"librarian: {failed}: {reason}\n")
                return REFUSED
            case synced:
                names = ", ".join(kind.name for kind in synced.kinds)
                _ = sys.stdout.write(f"librarian: synced {names} notes\n")
                return OK


@catching(OSError, ValueError, KeyError)
def _publish(
    start: Path,
    *,
    operation: Publication | int,
    environment: ProcessEnvironment,
) -> bool:
    return publish_notes(start, operation=operation, environment=environment)


@final
@record
class OutcomeCommand:
    repo: str
    operation: Publication | int

    def run(self, *, environment: ProcessEnvironment) -> int:
        published = _publish(
            Path(self.repo), operation=self.operation, environment=environment
        )
        match published:
            case Err():
                _ = sys.stderr.write(f"librarian: {published.error}\n")
                return REFUSED
            case _:
                pass
        if published.value:
            return OK
        _ = sys.stderr.write(
            "librarian: outcome publication refused; check the current revision and PR state\n"
        )
        return REFUSED


@final
@record
class InvalidPublicationCommand:
    reason: str


type Command = (
    HookCommand
    | GateCommand
    | McpCommand
    | MapCommand
    | NotesSyncCommand
    | OutcomeCommand
    | InvalidPublicationCommand
)


@final
@record
class Mcp:
    command: Annotated[
        Literal["mcp"], Help(text="run the MCP server over stdio")
    ]


@final
@record
class Hook:
    command: Annotated[
        Literal["hook"],
        Help(text="Claude Code PreToolUse hook (reads JSON on stdin)"),
    ]


@final
@record
class Gate:
    command: Annotated[
        Literal["gate"], Help(text="pre-commit check of staged changes")
    ]
    agent: str | None = None
    notify: Annotated[
        Notification, Flag(spelling="--no-notify", value=Notification.SKIP)
    ] = Notification.SEND


@final
@record
class Map:
    command: Annotated[
        Literal["map"],
        Help(text="write an HTML map of symbol dependencies to stdout"),
    ]
    base: Annotated[
        str | None,
        Help(
            text="show committed changes since the merge base with this revision"
        ),
    ] = None
    output: Annotated[
        MapOutput,
        Flag(
            spelling="--summary",
            value=MapOutput.MARKDOWN,
            text="write a Markdown summary instead of the HTML",
        ),
    ] = MapOutput.HTML
    graph: Annotated[
        Literal["symbol", "file", "package"] | None,
        Help(
            text="write the measured graph as JSON, folded to symbol, file or package"
        ),
    ] = None
    profile: Annotated[
        Path | None,
        Help(
            text="TOML profile of measures, categories and scales for --graph"
        ),
    ] = None
    index: Annotated[
        MapIndex,
        Flag(
            spelling="--build-index",
            value=MapIndex.BUILD,
            text="refresh the index before mapping a trusted checkout (may run project code)",
        ),
    ] = MapIndex.SAVED
    inventory: Annotated[
        str, Help(text="saved pytest collection to show (default: default)")
    ] = DEFAULT_INVENTORY


@final
@record
class Sync:
    command: Annotated[
        Literal["sync"],
        Help(
            text="share runs and read rejections and fetch published outcomes"
        ),
    ]
    remote: Annotated[str, Positional(text="default: origin")] = "origin"


@final
@record
class Prune:
    command: Annotated[
        Literal["prune-runs"],
        Help(
            text="sync runs and drop old records absent from all live branches and recent commits"
        ),
    ]
    remote: Annotated[str, Positional()] = "origin"
    keep_days: int


@final
@record
class Retire:
    command: Annotated[
        Literal["retire"], Help(text="retire a closed unmerged PR's outcomes")
    ]
    number: Annotated[int, Positional()]


@final
@record
class Publish:
    command: Annotated[
        Literal["publish"],
        Help(text="publish outcomes for a complete revision plan"),
    ]
    plan: Annotated[Path, Positional()]
    pr: Annotated[int | None, Help(exclusive="scope")] = None
    promote: Annotated[int | None, Help(exclusive="scope")] = None
    merge_plan: Path | None = None

    def publication(
        self,
        repo: str,
    ) -> OutcomeCommand | InvalidPublicationCommand:
        if (self.promote is None) != (self.merge_plan is None):
            return InvalidPublicationCommand(
                reason="--promote requires the complete plan for the actual merge commit"
            )
        return OutcomeCommand(repo=repo, operation=self.target())

    def target(self) -> Publication:
        if self.pr is not None:
            return PullPublication(path=self.plan, number=self.pr)
        if self.promote is not None and self.merge_plan is not None:
            return PromotedPublication(
                path=self.plan, number=self.promote, merge_plan=self.merge_plan
            )
        return MainPublication(path=self.plan)


@final
@record
class Notes:
    command: Annotated[
        Literal["notes"], Help(text="share observed metadata in git notes")
    ]
    action: Sync | Prune | Publish | Retire

    def parsed(
        self,
        repo: str,
    ) -> OutcomeCommand | NotesSyncCommand | InvalidPublicationCommand:
        match self.action:
            case Publish() as operation:
                return operation.publication(repo)
            case Retire(number=number):
                return OutcomeCommand(repo=repo, operation=number)
            case Prune(remote=remote, keep_days=days):
                return NotesSyncCommand(
                    repo=repo, remote=remote, keep_days=days
                )
            case sync:
                return NotesSyncCommand(repo=repo, remote=sync.remote)


@final
@record
class Arguments:
    repo: Annotated[
        str, Help(text="path inside the repository (default: cwd)")
    ] = "."
    operation: Hook | Gate | Mcp | Map | Notes

    def parsed(self) -> Command:
        match self.operation:
            case Hook():
                return HookCommand(repo=self.repo)
            case Gate(agent=agent, notify=notify):
                return GateCommand(
                    repo=self.repo,
                    agent=agent if agent is not None else FallbackAgent(),
                    notify=notify,
                )
            case Mcp():
                return McpCommand(repo=self.repo)
            case Notes() as notes:
                return notes.parsed(self.repo)
            case drawn:
                return MapCommand(
                    repo=self.repo,
                    inventory=drawn.inventory,
                    index=drawn.index,
                    base=drawn.base
                    if drawn.base is not None
                    else DefaultBase(),
                    output=MapOutput.GRAPH
                    if drawn.graph is not None
                    else drawn.output,
                    level=Level(drawn.graph or Level.FILE),
                    profile=drawn.profile,
                )


def parse(argv: Iterable[str] | None) -> Command:
    parser = build(
        Arguments,
        program="librarian",
        description="Explore the codebase graph behind check reuse and agent holds.",
    )
    return parser.parse(argv if argv is not None else sys.argv[1:]).parsed()


def _open(
    start: Path,
    *,
    environment: EnvironmentVariables,
) -> Librarian | None:
    return Librarian.at(start, environment=environment)


def main(
    argv: Iterable[str] | None = None,
    *,
    environment: ProcessEnvironment = os.environ,
    open_application: Opener = _open,
    stdin: IO[str] = sys.stdin,
) -> int:
    match parse(argv):
        case InvalidPublicationCommand(reason=reason):
            _ = sys.stderr.write(f"librarian: {reason}\n")
            return REFUSED
        case HookCommand():
            return hook.run(stdin=stdin, env=environment)
        case NotesSyncCommand() as sync:
            return sync.run(environment=environment, now=time)
        case OutcomeCommand() as notes:
            return notes.run(environment=environment)
        case McpCommand() as served:
            return served.run(environment=environment)
        case command:
            return _in_repository(
                command,
                environment=environment,
                open_application=open_application,
            )


def _in_repository(
    command: GateCommand | MapCommand,
    *,
    environment: EnvironmentVariables,
    open_application: Opener,
) -> int:
    match open_application(Path(command.repo), environment=environment):
        case None:
            raise SystemExit(NOT_A_REPOSITORY)
        case librarian:
            return command.run(
                Invocation(
                    librarian=librarian,
                    fallback=_committing(command, environment=environment),
                )
            )


def _committing(
    command: GateCommand | MapCommand,
    *,
    environment: EnvironmentVariables,
) -> Identity | None:
    match command, _fallback(environment):
        case GateCommand(repo=repo), Session() as session:
            return committed_by(
                session,
                callers=callers_at(environment),
                start=Path(repo),
                environment=environment,
            )
        case _, found:
            return found
