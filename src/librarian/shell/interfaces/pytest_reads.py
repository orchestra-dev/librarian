import sys
from contextlib import contextmanager
from itertools import dropwhile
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
from threading import RLock, Thread, current_thread
from traceback import walk_stack
from types import MethodType
from typing import Final, Literal, Protocol, final
lazy from collections.abc import Generator, Iterable, Iterator
lazy from types import CodeType, FrameType

import pytest
import std.files
from std.codec import decode, encode
from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.files import File
from std.record import amend, record, to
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
    WORKER_TRAIL,
    AuditGap,
    AuditInputs,
    Case,
    CaseResult,
    FileRead,
    ReadTrail,
    WorkerTrail,
    joined,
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
UNRESOLVED: Final = "librarian.pytest_reads.unresolved"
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
    (UNRESOLVED, AuditGap.UNRESOLVED_PATH),
)
ACCESS_EVENTS: Final = FrozenOrderedSet(
    *EFFECTS, "open", "os.mkdir", "_thread.start_joinable_thread"
)
type Phase = Literal["setup", "call", "teardown"]
PHASES: Final = FrozenOrderedSet[Phase]("setup", "call", "teardown")
PROBE: Final = "librarian.pytest_reads.probe"
AUDIT: Final = pytest.StashKey["_Audit"]()
WORKER: Final = "PYTEST_XDIST_WORKER"
PLUGINS: Final = "PYTEST_PLUGINS"


@record
class Shared:
    fixture: str


@record
class Imported:
    module: RepoPath


type Owner = SymbolId | Shared | Imported


class WorkerGateway(Protocol):
    @property
    def id(self) -> str: ...


class WorkerNode(Protocol):
    @property
    def config(self) -> pytest.Config: ...

    @property
    def gateway(self) -> WorkerGateway: ...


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
                "/_pytest/warnings.py",
                "/hypothesis/internal/charmap.py",
                "/hypothesis/internal/constants_ast.py",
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
                "/_py_warnings.py",
                "/gzip.py",
                "/inspect.py",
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


def _plumbing(source: Path) -> bool:
    text = source.as_posix()
    library = source.is_relative_to(get_path("stdlib"))
    return (
        text.startswith("<frozen ")
        or "/site-packages/execnet/" in text
        or (library and "/site-packages/" not in text)
    )


def _distributes(frame: FrameType) -> bool:
    sources = (Path(each.f_code.co_filename) for each, _ in walk_stack(frame))
    caller = next(dropwhile(_plumbing, sources), Path())
    return caller.as_posix().endswith((
        "/xdist/workermanage.py",
        "/xdist/remote.py",
    ))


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
class _Scopes:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.current: Owner | None = None
        self.threads = FrozenOrderedDict[
            Thread, FrozenOrderedSet[Owner | None]
        ]()
        [*_, (outer, _)] = walk_stack(None)
        self.outer = id(outer)
        self.untraced = False
        self.names: FrozenOrderedSet[str] | None = None
        self.used = FrozenOrderedDict[str, FrozenOrderedSet[str]]()

    def owners(self, frame: FrameType) -> FrozenOrderedSet[Owner | None]:
        return FrozenOrderedSet.of(
            _imported(each, root=self.root) for each in _kept(frame)
        ) or self._uncached(frame)

    def _uncached(self, frame: FrameType) -> FrozenOrderedSet[Owner | None]:
        if (module := _module(frame)) is not None:
            return FrozenOrderedSet(_imported(module, root=self.root))
        running = FrozenOrderedSet(self.current)
        if any(id(each) == self.outer for each, _ in walk_stack(frame)):
            return running
        starter = self.threads.get(current_thread(), FrozenOrderedSet(None))
        return starter | running

    def start(self, thread: Thread, *, frame: FrameType) -> None:
        self.threads |= FrozenOrderedDict((thread, self.owners(frame)))

    @contextmanager
    def within(self, owner: Owner | None) -> Generator[None]:
        outer, self.current = self.current, owner
        try:
            yield
        finally:
            self.current = outer

    def finished(self, nodeid: str) -> None:
        if self.names is not None:
            self.used |= FrozenOrderedDict((nodeid, self.names))
        self.names = None

    def tests(
        self,
        owner: Owner | None,
        *,
        collected: OrderedMapping[str, SymbolId],
    ) -> Iterator[SymbolId | None]:
        match owner:
            case Shared(fixture=name) if not self.untraced:
                yield from (
                    test
                    for nodeid, test in collected.items()
                    if name in self.used.get(nodeid, FrozenOrderedSet(name))
                )
            case Shared() | Imported() | None:
                yield None
            case _:
                yield owner


@final
class _Audit:
    def __init__(self, root: Path, *, trail: Path, session: str) -> None:
        self.root = root
        self.trail = trail
        self.session = session
        self.reads = FrozenOrderedSet[tuple[Owner | None, RepoPath]]()
        self.folders = FrozenOrderedSet[Path]()
        self.files = FrozenOrderedSet[Path]()
        self.gaps = FrozenOrderedSet[tuple[Owner | None, AuditGap]]()
        self.scopes = _Scopes(root)
        self.tests = FrozenOrderedDict[str, SymbolId]()
        self.phases = FrozenOrderedDict[str, FrozenOrderedSet[Phase]]()
        self.nonpassing = FrozenOrderedSet[str]()
        self.failed = FrozenOrderedSet[str]()
        self.active = True
        self.probed = False
        self.workers = FrozenOrderedSet[str]()
        self.lock = RLock()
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

    def gap(self, gap: AuditGap, *, owner: Owner | None = None) -> None:
        self.gaps |= FrozenOrderedSet((owner, gap))

    def listen(self, event: str, arguments: Iterable[object]) -> None:
        self.probed |= event == PROBE
        if not self.active or event not in ACCESS_EVENTS:
            return
        frame, _ = next(walk_stack(None))
        with self.lock:
            self._seen(
                event, FrozenList.of(arguments), frame=frame.f_back or frame
            )

    def _seen(
        self,
        event: str,
        arguments: OrderedSequence[object],
        *,
        frame: FrameType,
    ) -> None:
        match event, arguments:
            case "open", _:
                self._opened(arguments, frame=frame)
            case "os.mkdir", _:
                self._made(arguments)
            case "_thread.start_joinable_thread", [
                MethodType(__self__=Thread() as thread),
                *_,
            ]:
                self.scopes.start(thread, frame=frame)
            case "ctypes.dlopen", [None]:
                return
            case "ctypes.dlopen", [str() as target] if Path(
                target
            ).is_absolute() and _installed(target):
                self._touched(INSTALLED, frame=frame)
            case _:
                self._touched(event, frame=frame)

    def _touched(self, event: str, *, frame: FrameType) -> None:
        if _distributes(frame):
            return
        if (gap := EFFECTS.get(event)) is not None:
            for owner in self.scopes.owners(frame):
                self.gap(gap, owner=owner)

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
                    self._touched(UNRESOLVED, frame=frame)
                else:
                    self._record(name, frame=frame)
            case _:
                self._touched(UNRESOLVED, frame=frame)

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
                self.reads |= FrozenOrderedSet.of(
                    (owner, path) for owner in self.scopes.owners(frame)
                )
            case _:
                self._touched(UNRESOLVED, frame=frame)

    def collect(self, item: pytest.Item) -> None:
        if not (identity := collected_symbol(item, root=self.root)):
            return
        self.tests |= FrozenOrderedDict((item.nodeid, identity))
        match item:
            case pytest.Function(fixturenames=names) if (
                librarian_used_fixtures.name not in names
            ):
                names.insert(0, librarian_used_fixtures.name)
            case _:
                pass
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

    def found(
        self,
        status: int,
        *,
        collected: OrderedMapping[str, SymbolId],
    ) -> ReadTrail:
        self.active = False
        self.check_inputs()
        if status not in TEST_RESULTS:
            self.gap(AuditGap.UNSUPPORTED_RUN)
        gaps = FrozenOrderedSet.of(
            (test, gap)
            for owner, gap in self.gaps
            for test in self.scopes.tests(owner, collected=collected)
        )
        cases = FrozenList.of(
            Case(
                test=test,
                result=self.result(nodeid),
                gaps=FrozenList.of(gap for own, gap in gaps if own == test),
            )
            for nodeid, test in collected.items()
        )
        trail = ReadTrail(
            version=1,
            root=str(self.root),
            session=self.session,
            status=status,
            cases=cases,
            reads=FrozenList.of(
                FileRead(
                    path=path,
                    test=test,
                    module=owner.module
                    if isinstance(owner, Imported)
                    else None,
                )
                for owner, path in self.reads
                for test in self.scopes.tests(owner, collected=collected)
            ),
            gaps=FrozenList.of(gap for own, gap in gaps if own is None),
        )
        return _resolved(trail)


def _worker_path(trail: Path, *, worker: str) -> Path:
    return trail.with_name(f"{trail.name}.{worker}")


def _worker_trails(audit: _Audit) -> Iterator[WorkerTrail]:
    for worker in audit.workers:
        path = _worker_path(audit.trail, worker=worker)
        match path >> std.files.read >> decode(WORKER_TRAIL) > run:
            case Ok(found) if found.trail.session == audit.session:
                yield found
            case _:
                yield WorkerTrail(
                    ran=FrozenList(),
                    collected=FrozenList(),
                    trail=ReadTrail(
                        version=1,
                        root=str(audit.root),
                        session=audit.session,
                        status=0,
                        cases=FrozenList(),
                        reads=FrozenList(),
                        gaps=FrozenList(AuditGap.TRAIL_UNAVAILABLE),
                    ),
                )


def _finish(audit: _Audit, *, status: int) -> None:
    own = audit.found(status, collected=audit.tests)
    trail = joined(own, workers=_worker_trails(audit))
    _ = raised(trail >> encode(READ_TRAIL) >> File(audit.trail) > run)


def _finish_worker(audit: _Audit, *, worker: str, status: int) -> None:
    ran = FrozenOrderedDict.of_pairs(
        (nodeid, test)
        for nodeid, test in audit.tests.items()
        if nodeid in audit.phases
    )
    trail = WorkerTrail(
        ran=FrozenList.of(ran),
        collected=FrozenList.of(audit.tests.items()),
        trail=audit.found(status, collected=ran),
    )
    path = _worker_path(audit.trail, worker=worker)
    _ = raised(trail >> encode(WORKER_TRAIL) >> File(path) > run)


def _looks_up_fixtures(fixture: pytest.FixtureDef[object]) -> bool:
    return "request" in fixture.argnames and not (
        fixture.func.__module__.startswith("_pytest.")
    )


def _kept(frame: FrameType) -> Iterator[FrameType]:
    return (
        each
        for each, _ in walk_stack(frame)
        if hasattr(each.f_globals.get(each.f_code.co_name), "cache_info")
    )


def _imported(module: FrameType, *, root: Path) -> Imported | None:
    filename = module.f_code.co_filename
    if module.f_globals.get("__name__") == "__main__" or _installed(filename):
        return None
    match _path(filename, root=root):
        case Ok(value=RepoPath() as path):
            return Imported(module=path)
        case _:
            return None


def _module(frame: FrameType) -> FrameType | None:
    for each, _ in walk_stack(frame):
        code = each.f_code
        if code.co_name == "<module>":
            return each
        if code.co_name == "runtestprotocol" and code.co_filename.replace(
            sep, "/"
        ).endswith("/_pytest/runner.py"):
            return None
    return None


def _resolved(trail: ReadTrail) -> ReadTrail:
    root = Path(trail.root)
    paths = FrozenOrderedSet.of(root / str(read.path) for read in trail.reads)
    if all(opened == opened.resolve() for opened in paths):
        return trail
    return amend(
        trail,
        to(
            ReadTrail,
            gaps=FrozenList(*trail.gaps, AuditGap.UNRESOLVED_PATH),
        ),
    )


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_load_initial_conftests(
    early_config: pytest.Config,
) -> Generator[None]:
    trail = environ.get(TRAIL)
    session = environ.get(SESSION)
    if environ.get(WORKER):
        inherited = environ.get(PLUGINS, "").removesuffix(__name__)
        environ.update(((PLUGINS, inherited),))
    if not (trail and session):
        return (yield)
    invoked = early_config.invocation_params.dir
    root = Path(environ.get(REPOSITORY) or invoked)
    new_trail = absolute(Path(trail))
    audit = _Audit(root, trail=new_trail, session=session)
    _ = early_config.stash.setdefault(AUDIT, audit)
    if early_config.rootpath != invoked:
        audit.gap(AuditGap.UNSUPPORTED_RUN)
    return (yield)


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_setupnodes(config: pytest.Config) -> None:
    if config.stash.get(AUDIT, None) is None:
        return
    named = (environ.get(PLUGINS), __name__)
    plugins = ",".join(name for name in named if name)
    environ.update(((PLUGINS, plugins),))


@pytest.hookimpl(optionalhook=True)
def pytest_testnodeready(node: WorkerNode) -> None:
    if audit := node.config.stash.get(AUDIT, None):
        audit.workers |= FrozenOrderedSet(node.gateway.id)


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
    with audit.scopes.within(audit.tests.get(item.nodeid)):
        return (yield)


@pytest.fixture
def librarian_used_fixtures(
    request: pytest.FixtureRequest,
) -> Generator[None]:
    yield
    if audit := request.config.stash.get(AUDIT, None):
        audit.scopes.names = FrozenOrderedSet.of(request.fixturenames)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_fixture_setup(
    fixturedef: pytest.FixtureDef[object],
    request: pytest.FixtureRequest,
) -> Generator[None, object, object]:
    audit = request.config.stash.get(AUDIT, None)
    if audit is None or request.scope == "function":
        return (yield)
    audit.scopes.untraced |= _looks_up_fixtures(fixturedef)
    with audit.scopes.within(Shared(fixture=fixturedef.argname)):
        return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(
    item: pytest.Item,
) -> Generator[None]:
    audit = item.config.stash.get(AUDIT, None)
    if audit is None:
        return (yield)
    try:
        with audit.scopes.within(None):
            return (yield)
    finally:
        audit.scopes.finished(item.nodeid)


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
    if worker := environ.get(WORKER):
        _finish_worker(audit, worker=worker, status=exitstatus)
        return
    if session.config.args_source is pytest.Config.ArgsSource.ARGS:
        audit.gap(AuditGap.UNSUPPORTED_RUN)
    _finish(audit, status=exitstatus)
