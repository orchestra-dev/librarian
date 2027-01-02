import sys
from contextvars import ContextVar
from os import (
    O_CREAT,
    O_EXCL,
    O_RDWR,
    O_TRUNC,
    O_WRONLY,
    PathLike,
    environ,
    fsdecode,
    sep,
)
from pathlib import Path
from sys import addaudithook, audit, base_prefix, prefix
from sysconfig import get_path
from traceback import walk_stack
from typing import Final, Literal, final
lazy from collections.abc import Generator, Iterable
lazy from types import CodeType, FrameType

import pytest
import std.files
from std.codec import decode, encode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.effect import effect
from std.files import File
from std.record import amend, to
from std.result import Ok, catching, raised

from librarian.core.symbols import SymbolId
from librarian.core.tree import RepoPath, parse_path
from librarian.shell.file_reads import (
    absolute,
    missing,
    normal,
    paths_absent,
)
from librarian.shell.interfaces.recording import collected_symbol
from librarian.shell.pytest_audit_trail import (
    AUDIT_INPUTS,
    READ_TRAIL,
    REPOSITORY,
    SESSION,
    TEST_RESULTS,
    TRAIL,
    AuditGap,
    AuditInputs,
    Case,
    CaseResult,
    FileRead,
    ReadTrail,
)
from librarian.shell.runtime import run
from librarian.shell.tracked_files import tracked_digests

PROCESS_EVENTS: Final = FrozenOrderedSet(
    "subprocess.Popen",
    "os.exec",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
    "os.spawn",
    "os.system",
    "os.startfile",
    "os.startfile/2",
    "_winapi.CreateProcess",
)
NATIVE_EVENTS: Final = FrozenOrderedSet(
    "ctypes.dlopen", "ctypes.dlsym", "mmap.__new__", "sqlite3.connect"
)
INSTALLED: Final = "librarian.pytest_reads.installed"
NETWORK_EVENTS: Final = FrozenOrderedSet(
    "socket.connect",
    "socket.bind",
    "socket.getaddrinfo",
    "socket.gethostbyname",
    "socket.gethostbyaddr",
    "socket.sendto",
)
EFFECTS: Final = FrozenOrderedDict[str, AuditGap](
    *((event, AuditGap.SUBPROCESS) for event in PROCESS_EVENTS),
    *((event, AuditGap.NATIVE_IO) for event in NATIVE_EVENTS),
    *((event, AuditGap.NETWORK) for event in NETWORK_EVENTS),
    (INSTALLED, AuditGap.INSTALLED_READS),
)
MAKE_DIRECTORY: Final = "os.mkdir"
ACCESS_EVENTS: Final = FrozenOrderedSet(*EFFECTS, "open", MAKE_DIRECTORY)
type Phase = Literal["setup", "call", "teardown"]
PHASES: Final = FrozenOrderedSet[Phase]("setup", "call", "teardown")
PROBE: Final = "librarian.pytest_reads.probe"
AUDIT: Final = pytest.StashKey["_Audit"]()


def _loader(frame: FrameType) -> bool:
    path = frame.f_code.co_filename.replace(sep, "/")
    return (
        path == "<frozen importlib._bootstrap_external>"
        and frame.f_code.co_name == "get_data"
        and frame.f_back is not None
        and frame.f_back.f_code.co_name == "get_code"
    ) or (
        path.endswith("/_pytest/assertion/rewrite.py")
        and frame.f_code.co_name in {"_read_pyc", "_rewrite_test"}
    )


def _cleanup(code: CodeType) -> bool:
    return (
        code.co_filename.replace(sep, "/").endswith("/_pytest/pathlib.py")
        and code.co_name == "rm_rf"
    )


def _fresh(flags: int) -> bool:
    return bool(flags & O_CREAT) and bool(flags & (O_EXCL | O_TRUNC))


def _framework(frame: FrameType) -> bool:
    for each, _ in walk_stack(frame):
        code = each.f_code
        path = code.co_filename.replace(sep, "/")
        cache = path.endswith("/_pytest/cacheprovider.py")
        infrastructure = (
            _loader(each)
            or path.endswith((
                "/_pytest/capture.py",
                "/_pytest/debugging.py",
                "/_pytest/_code/source.py",
                "/_pytest/_code/code.py",
                "/_pytest/tmpdir.py",
            ))
            or (cache and code.co_name != "get")
            or _cleanup(code)
        )
        forwards = (
            cache
            or path == "<frozen linecache>"
            or path.endswith((
                "/pathlib/__init__.py",
                "/pathlib/_local.py",
                "/linecache.py",
                "/shutil.py",
                "/tempfile.py",
                "/tokenize.py",
            ))
        )
        if infrastructure or not forwards:
            return infrastructure
    return False


def _environment() -> FrozenOrderedSet[Path]:
    library = FrozenOrderedSet(
        Path(get_path("stdlib")),
        Path(get_path("platstdlib")),
    )
    archives = FrozenOrderedSet.of(
        Path(entry)
        for entry in sys.path
        if entry.endswith(".zip") and Path(entry).is_relative_to(base_prefix)
    )
    if prefix == base_prefix:
        return library | archives
    return library | archives | FrozenOrderedSet(Path(prefix))


ENVIRONMENT: Final = _environment()


def _installed(target: str) -> bool:
    path = normal(target)
    return any(path.is_relative_to(each) for each in ENVIRONMENT)


@catching(OSError, ValueError, RuntimeError)
def _path(target: str, *, root: Path) -> RepoPath | None:
    path = normal(target)
    if not path.is_relative_to(root):
        return None
    relative = path.relative_to(root)
    if ".." in relative.parts:
        return None
    found = parse_path(relative.as_posix())
    return found if isinstance(found, RepoPath) else None


def _inputs(trail: Path, *, session: str) -> AuditInputs | None:
    parsed = trail >> std.files.read >> decode(AUDIT_INPUTS) > run
    return (
        parsed.value
        if isinstance(parsed, Ok) and parsed.value.session == session
        else None
    )


def _matches(inputs: AuditInputs, *, root: Path) -> bool:
    expected = FrozenOrderedDict.of_pairs(inputs.files)
    return tracked_digests(root, expected) == expected and paths_absent(
        root, map(str, inputs.absent)
    )


@final
class _Audit:
    def __init__(self, root: Path, *, trail: Path, session: str) -> None:
        self.root = root
        self.trail = trail
        self.session = session
        self.reads = FrozenOrderedSet[FileRead]()
        self.folders = FrozenOrderedSet[Path]()
        self.files = FrozenOrderedSet[Path]()
        self.gaps = FrozenOrderedSet[tuple[SymbolId | None, AuditGap]]()
        self.tests = FrozenOrderedDict[str, SymbolId]()
        self.phases = FrozenOrderedDict[str, FrozenOrderedSet[Phase]]()
        self.nonpassing = FrozenOrderedSet[str]()
        self.failed = FrozenOrderedSet[str]()
        self.scope = ContextVar[SymbolId | None]("librarian_test", default=None)
        self.active = True
        self.probed = False
        [*_, (outer, _)] = walk_stack(None)
        self.owner = id(outer)
        self.foreign_reads = False
        self.inputs = _inputs(trail, session=session)
        self.check_inputs()
        self.start_listening()

    def start_listening(self) -> None:
        addaudithook(self.listen)
        audit(PROBE)
        if not self.probed:
            self.gap(AuditGap.TRAIL_UNAVAILABLE)

    def check_inputs(self) -> None:
        if self.inputs is None:
            self.gap(AuditGap.TRAIL_UNAVAILABLE)
        elif not _matches(self.inputs, root=self.root):
            self.gap(AuditGap.SNAPSHOT_CHANGED)

    def gap(self, gap: AuditGap, *, test: SymbolId | None = None) -> None:
        self.gaps |= FrozenOrderedSet((test, gap))

    def listen(self, event: str, arguments: Iterable[object]) -> None:
        if not self.active:
            return
        if event == PROBE:
            self.probed = True
        if event not in ACCESS_EVENTS:
            return
        frame, _ = next(walk_stack(None))
        caller = frame.f_back
        if caller is None or all(
            id(each) != self.owner for each, _ in walk_stack(caller)
        ):
            self.foreign_reads = True
            return
        if event == "open":
            self._opened(FrozenList.of(arguments), frame=caller)
        elif event == MAKE_DIRECTORY:
            self._made(FrozenList.of(arguments))
        else:
            self._touched(event, frame=caller)

    def _touched(self, event: str, *, frame: FrameType) -> None:
        own = None if _module(frame) else self.scope.get()
        if (gap := EFFECTS.get(event)) is not None:
            self.gap(gap, test=own)

    def _opened(
        self,
        arguments: OrderedSequence[object],
        *,
        frame: FrameType,
    ) -> None:
        match arguments:
            case [str() | bytes() as target, _, int() as flags] if _fresh(
                flags
            ):
                name = fsdecode(target)
                self.files |= FrozenOrderedSet(normal(name))
            case [_, _, int() as flags] if (
                flags & (O_WRONLY | O_RDWR) == O_WRONLY
            ):
                return
            case _ if _framework(frame):
                return
            case [str() | bytes() as target, mode, _]:
                name = fsdecode(target)
                if mode is None and not Path(name).is_absolute():
                    self.gap(AuditGap.UNRESOLVED_PATH)
                else:
                    self._record(name, frame=frame)
            case _:
                self.gap(AuditGap.UNRESOLVED_PATH)

    def _made(self, arguments: OrderedSequence[object]) -> None:
        match arguments:
            case [str() | bytes() | PathLike() as target, _, None | -1] if (
                path := Path(fsdecode(target))
            ).is_absolute() and missing(path):
                self.folders |= FrozenOrderedSet(normal(str(path)))
            case _:
                return

    def _own(self, target: str) -> bool:
        path = normal(target)
        return not path.is_relative_to(self.root) and (
            path in self.files
            or any(each in self.folders for each in (path, *path.parents))
        )

    def _record(self, target: str, *, frame: FrameType) -> None:
        if self._own(target):
            return
        if _installed(target):
            self._touched(INSTALLED, frame=frame)
            return
        match _path(target, root=self.root):
            case Ok(value=RepoPath() as path):
                own = self.scope.get()
                test = None if own is None or _module(frame) else own
                self.reads |= FrozenOrderedSet(FileRead(path=path, test=test))
            case _:
                self.gap(AuditGap.UNRESOLVED_PATH)

    def collect(self, item: pytest.Item) -> None:
        if not (identity := collected_symbol(item, root=self.root)):
            return
        self.tests |= FrozenOrderedDict((item.nodeid, identity))
        if item.get_closest_marker("xfail") is None:
            return
        self.nonpassing |= FrozenOrderedSet(item.nodeid)

    def report(self, report: pytest.TestReport) -> None:
        seen = self.phases.get(report.nodeid, FrozenOrderedSet())
        if not report.passed or report.when in seen:
            self.nonpassing |= FrozenOrderedSet(report.nodeid)
        if report.failed:
            self.failed |= FrozenOrderedSet(report.nodeid)
        self.phases |= FrozenOrderedDict((
            report.nodeid,
            seen | FrozenOrderedSet(report.when),
        ))

    def result(self, nodeid: str) -> CaseResult:
        if nodeid in self.failed:
            return CaseResult.FAILED
        if nodeid in self.nonpassing or self.phases.get(nodeid) != PHASES:
            return CaseResult.INCOMPLETE
        return CaseResult.PASSED

    def finish(self, status: int) -> None:
        self.active = False
        self.check_inputs()
        if self.foreign_reads:
            self.gap(AuditGap.CONCURRENT_IO)
        if status not in TEST_RESULTS:
            self.gap(AuditGap.UNSUPPORTED_RUN)
        cases = FrozenList.of(
            Case(
                test=test,
                result=self.result(nodeid),
                gaps=FrozenList.of(
                    gap for own, gap in self.gaps if own == test
                ),
            )
            for nodeid, test in self.tests.items()
        )
        trail = ReadTrail(
            version=1,
            root=str(self.root),
            session=self.session,
            status=status,
            cases=cases,
            reads=FrozenList.of(self.reads),
            gaps=FrozenList.of(gap for own, gap in self.gaps if own is None),
        )
        raised(_write(self.trail, trail) > run)


def _module(frame: FrameType) -> bool:
    for each, _ in walk_stack(frame):
        code = each.f_code
        boundary = (
            code.co_name == "runtestprotocol"
            and code.co_filename.replace(sep, "/").endswith(
                "/_pytest/runner.py"
            )
        )
        if boundary or code.co_name == "<module>":
            return code.co_name == "<module>"
    return False


@effect
async def _write(path: Path, trail: ReadTrail) -> Ok[None]:
    root = Path(trail.root)
    paths = FrozenOrderedSet.of(root / str(read.path) for read in trail.reads)
    complete = (
        amend(
            trail,
            to(
                ReadTrail,
                gaps=FrozenList(*trail.gaps, AuditGap.UNRESOLVED_PATH),
            ),
        )
        if any(opened != opened.resolve() for opened in paths)
        else trail
    )
    _ = raised(await (complete >> encode(READ_TRAIL) >> File(path)))
    return Ok(None)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_load_initial_conftests(
    early_config: pytest.Config,
) -> Generator[None]:
    trail = environ.get(TRAIL)
    session = environ.get(SESSION)
    if trail and session:
        invoked = early_config.invocation_params.dir
        root = Path(environ.get(REPOSITORY) or invoked)
        new_trail = absolute(Path(trail))
        audit = _Audit(root, trail=new_trail, session=session)
        _ = early_config.stash.setdefault(AUDIT, audit)
        if early_config.rootpath != invoked:
            audit.gap(AuditGap.UNSUPPORTED_RUN)
    yield


def pytest_itemcollected(item: pytest.Item) -> None:
    if audit := item.config.stash.get(AUDIT, None):
        audit.collect(item)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_protocol(
    item: pytest.Item,
) -> Generator[None, object, object]:
    audit = item.config.stash.get(AUDIT, None)
    if audit is None:
        return (yield)
    with audit.scope.set(audit.tests.get(item.nodeid)):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_fixture_setup(
    request: pytest.FixtureRequest,
) -> Generator[None, object, object]:
    audit = request.config.stash.get(AUDIT, None)
    if audit is None or request.scope == "function":
        return (yield)
    with audit.scope.set(None):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(
    item: pytest.Item,
) -> Generator[None]:
    audit = item.config.stash.get(AUDIT, None)
    if audit is None:
        return (yield)
    with audit.scope.set(None):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(
    item: pytest.Item,
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    if audit := item.config.stash.get(AUDIT, None):
        audit.report(report)
    return report


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_sessionfinish(
    session: pytest.Session,
    exitstatus: int,
) -> Generator[None]:
    yield
    audit = session.config.stash.get(AUDIT, None)
    if audit is None:
        return
    if environ.get("PYTEST_XDIST_WORKER"):
        audit.active = False
        return
    if (
        session.config.args_source is pytest.Config.ArgsSource.ARGS
        or session.config.getoption("numprocesses", 0)
    ):
        audit.gap(AuditGap.UNSUPPORTED_RUN)
    audit.finish(exitstatus)
