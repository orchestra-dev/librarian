import os
import sys
from enum import Enum
from pathlib import Path
from time import time
from typing import Final, Protocol, assert_never, final
lazy from collections.abc import Callable, Iterable
lazy from typing import IO

from std.codec import Json, Tags, Toml, decode
from std.command import Argv
from std.effect import settled
from std.files import read
from std.program import (
    Flag,
    OneOf,
    Option,
    Positional,
    about,
    parsed,
    program,
)
from std.record import record, stateful
from std.result import Err, Ok, catching, raised
from std.schema import Whole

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
lazy from librarian.shell.project_client import connect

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


@stateful
class Invocation:
    librarian: Application
    fallback: Identity | None


HERE: Final = Path()
INSIDE: Final = "path inside the repository"


@final
class Days(Whole, least=1): ...


@about("Claude Code PreToolUse hook (reads JSON on stdin)")
@record
class Hook:
    pass


@about("pre-commit check of staged changes")
@record
class Gate:
    agent: Option[str | None] = Option(
        default=None, text="the agent that wrote the staged changes"
    )
    notify: Flag[Notification] = Flag(
        on=Notification.SKIP,
        default=Notification.SEND,
        spelling="--no-notify",
        text="leave the agents whose reads changed without a message",
    )
    repo: Option[Path] = Option(default=HERE, text=INSIDE)

    def run(self, invocation: Invocation) -> int:
        decision = invocation.librarian.gate(
            _committer(self.agent, fallback=invocation.fallback),
            notify=self.notify,
        )
        _ = sys.stderr.write(report(decision))
        return OK if decision.allowed else REFUSED


@about("run the MCP server over stdio")
@record
class Mcp:
    repo: Option[Path] = Option(default=HERE, text=INSIDE)

    def run(self, *, environment: ProcessEnvironment) -> int:
        return connect(self.repo, environment=environment)


class MapIndex(Enum):
    SAVED = "saved"
    BUILD = "build"


class MapOutput(Enum):
    HTML = "html"
    MARKDOWN = "markdown"


GRAPH: Final = Json(CodeGraph, tags=Tags.OMITTED)
PROFILE: Final = Toml(Profile)


def _profile(path: Path | None) -> Profile | str:
    if path is None:
        return DEFAULT_PROFILE
    match loaded := path >> read >> decode(PROFILE) > run:
        case Ok(value=profile):
            faults = invalid_queries(profile.measures)
            return "; ".join(map(str, faults)) or profile
        case Err(error=error):
            return f"{path}: {error}"
        case _:
            assert_never(loaded)


@record
class MeasuredGraph:
    graph: Option[Level] = Option(
        metavar="symbol|file|package",
        text="write the measured graph as JSON, folded to symbol, file or package",
    )
    profile: Option[Path | None] = Option(
        default=None,
        text="TOML profile of measures, categories and scales for --graph",
    )


@about("write an HTML map of symbol dependencies to stdout")
@record
class Map:
    base: Option[str | None] = Option(
        default=None,
        text="show committed changes since the merge base with this revision",
    )
    output: Flag[MapOutput] = Flag(
        on=MapOutput.MARKDOWN,
        default=MapOutput.HTML,
        spelling="--summary",
        text="write a Markdown summary instead of the HTML",
    )
    measured: OneOf[MeasuredGraph | None] = OneOf(default=None)
    index: Flag[MapIndex] = Flag(
        on=MapIndex.BUILD,
        default=MapIndex.SAVED,
        spelling="--build-index",
        text="refresh the index before mapping a trusted checkout (may run project code)",
    )
    inventory: Option[str] = Option(
        default=DEFAULT_INVENTORY, text="saved pytest collection to show"
    )
    repo: Option[Path] = Option(default=HERE, text=INSIDE)

    def _graph(self, measured: MeasuredGraph, *, librarian: Application) -> int:
        match _profile(measured.profile):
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
                    level=measured.graph,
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
        if self.measured is not None:
            return self._graph(self.measured, librarian=invocation.librarian)
        match invocation.librarian.codemap(self.base, inventory=self.inventory):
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


def _synced(
    repo: Path,
    *,
    remote: str,
    environment: ProcessEnvironment,
    before: int | None = None,
) -> int:
    match sync_notes(
        repo,
        remote=remote,
        environment=environment,
        prune_before=before,
    ):
        case None:
            raise SystemExit(NOT_A_REPOSITORY)
        case Refused(kind=kind, reason=reason):
            failed = f"{kind.name} notes did not sync with {remote}"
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


def _reported(
    repo: Path,
    *,
    operation: Publication | int,
    environment: ProcessEnvironment,
) -> int:
    match _publish(repo, operation=operation, environment=environment):
        case Err(error):
            _ = sys.stderr.write(f"librarian: {error}\n")
            return REFUSED
        case Ok(value=True):
            return OK
        case _:
            _ = sys.stderr.write(
                "librarian: outcome publication refused; check the current revision and PR state\n"
            )
            return REFUSED


@about("share runs and read rejections and fetch published outcomes")
@record
class NotesSync:
    remote: Positional[str] = Positional(
        default="origin", text="the Git remote"
    )
    repo: Option[Path] = Option(default=HERE, text=INSIDE)

    def run(self, *, environment: ProcessEnvironment) -> int:
        return _synced(self.repo, remote=self.remote, environment=environment)


@about(
    "sync runs and drop old records absent from all live branches and recent commits"
)
@record
class NotesPruneRuns:
    keep_days: Option[Days] = Option(text="keep records of this many days")
    remote: Positional[str] = Positional(
        default="origin", text="the Git remote"
    )
    repo: Option[Path] = Option(default=HERE, text=INSIDE)

    def run(
        self,
        *,
        environment: ProcessEnvironment,
        now: Callable[[], float],
    ) -> int:
        return _synced(
            self.repo,
            remote=self.remote,
            environment=environment,
            before=int(now()) - self.keep_days * DAY_SECONDS,
        )


@about("retire a closed unmerged PR's outcomes")
@record
class NotesRetire:
    number: Positional[int] = Positional(text="the pull request")
    repo: Option[Path] = Option(default=HERE, text=INSIDE)

    def run(self, *, environment: ProcessEnvironment) -> int:
        return _reported(
            self.repo, operation=self.number, environment=environment
        )


@record
class Pull:
    pr: Option[int] = Option(text="publish for this open pull request")


@record
class Promoted:
    promote: Option[int] = Option(
        text="publish the outcomes of this merged pull request for main"
    )
    merge_plan: Option[Path] = Option(
        text="the complete plan for the actual merge commit"
    )


@about("publish outcomes for a complete revision plan")
@record
class NotesPublish:
    plan: Positional[Path] = Positional(text="output of checks outcome-plan")
    scope: OneOf[Pull | Promoted | None] = OneOf(default=None)
    repo: Option[Path] = Option(default=HERE, text=INSIDE)

    @property
    def publication(self) -> Publication:
        match self.scope:
            case Pull(pr=number):
                return PullPublication(path=self.plan, number=number)
            case Promoted(promote=number, merge_plan=merged):
                return PromotedPublication(
                    path=self.plan, number=number, merge_plan=merged
                )
            case _:
                return MainPublication(path=self.plan)

    def run(self, *, environment: ProcessEnvironment) -> int:
        return _reported(
            self.repo, operation=self.publication, environment=environment
        )


type Command = (
    Hook
    | Gate
    | Mcp
    | Map
    | NotesSync
    | NotesPruneRuns
    | NotesPublish
    | NotesRetire
)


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
    given = argv if argv is not None else sys.argv[1:]
    match Argv("librarian", *given) >> parsed(Command):
        case Ok(command):
            return _performed(
                command,
                environment=environment,
                open_application=open_application,
                stdin=stdin,
            )
        case refused:
            return settled(refused) > program


def _performed(
    command: Command,
    *,
    environment: ProcessEnvironment,
    open_application: Opener,
    stdin: IO[str],
) -> int:
    match command:
        case Hook():
            return hook.run(stdin=stdin, env=environment)
        case Gate() | Map():
            return _in_repository(
                command,
                environment=environment,
                open_application=open_application,
            )
        case NotesPruneRuns():
            return command.run(environment=environment, now=time)
        case _:
            return command.run(environment=environment)


def _in_repository(
    command: Gate | Map,
    *,
    environment: EnvironmentVariables,
    open_application: Opener,
) -> int:
    match open_application(command.repo, environment=environment):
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
    command: Gate | Map,
    *,
    environment: EnvironmentVariables,
) -> Identity | None:
    match command, _fallback(environment):
        case Gate(repo=repo), Session() as session:
            return committed_by(
                session,
                callers=callers_at(environment),
                start=repo,
                environment=environment,
            )
        case _, found:
            return found
