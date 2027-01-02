from os import defpath, getenv
from pathlib import Path
from shlex import join
from shutil import copytree, rmtree
from sys import stdout
from tempfile import TemporaryDirectory
from typing import Final, final, override

from std.codec import Json, Tags
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.command import Argv, Exited, executed
from std.effect import effect
from std.record import amend, error, record, to
from std.result import Err, Ok, raised, value
lazy from std.collections import OrderedMapping, OrderedSequence

from librarian.core.capabilities import (
    BuildEvidence,
    ReuseScope,
    language_capability,
)
from librarian.core.cargo import (
    CargoBuild,
    CargoCrate,
    CargoPackage,
    CargoPackageId,
    CargoTools,
    TargetTriple,
)
from librarian.core.declarations import Limit
from librarian.core.digests import (
    FileDigest,
    Mode,
    TreeId,
    blob_id,
    tree_ids,
)
from librarian.core.indexers import RUST_TOOLCHAIN
from librarian.core.keys import (
    KEY_FORMAT,
    Indexed,
    Invocation,
    Part,
    Pins,
    Snapshot,
    Version,
)
from librarian.core.packages import PackageName
from librarian.core.scip import (
    Document,
    ScipPath,
    decode_index,
    index_meta,
    scip_edges,
)
from librarian.core.selection import Graph
from librarian.core.tree import RepoPath, file_tree, parse_path
from librarian.core.units import (
    Check,
    InPart,
    Local,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
)
from librarian.shell.file_reads import glob_paths
from librarian.shell.infrastructure.index.store import unwrapped
from librarian.shell.runtime import run

FIXTURE: Final = Path("tests/data/cargo-reuse")
SCRATCH: Final = Path(".librarian/scratch")
TARGET: Final = TargetTriple("x86_64-unknown-linux-gnu")
PACKAGE: Final = PackageName("cargo-reuse")
CARGO: Final = ("rustup", "run", RUST_TOOLCHAIN, "cargo")
ANALYZER: Final = ("rustup", "run", RUST_TOOLCHAIN, "rust-analyzer")
LOCKED: Final = ("--offline", "--locked")
BUILD: Final = (
    *LOCKED,
    "--lib",
    "-p",
    PACKAGE,
    "--target",
    TARGET,
    "--jobs",
    "1",
)
TARGET_FLAGS: Final = (
    "--config",
    f'target.{TARGET}.rustflags=["-C","target-feature=+sse4.2"]',
)
VERSION: Final = Version("0.1.0")
STANDARD_TOTAL: Final = 7
TEST_FAILED: Final = 101


@final
@record(unknown="ignore")
class _Target:
    name: str
    kind: FrozenList[str]
    src_path: Path


@final
@record(unknown="ignore")
class _Package:
    name: str
    version: str
    id: CargoPackageId
    manifest_path: Path
    targets: FrozenList[_Target]


@final
@record(unknown="ignore")
class _Node:
    id: CargoPackageId
    dependencies: FrozenList[CargoPackageId]
    features: FrozenList[str]


@final
@record(unknown="ignore")
class _Resolve:
    nodes: FrozenList[_Node]
    root: CargoPackageId


@final
@record(unknown="ignore")
class _Metadata:
    packages: FrozenList[_Package]
    resolve: _Resolve


CARGO_METADATA: Final = Json(_Metadata, tags=Tags.OMITTED)


@final
@record
class _Case:
    name: str
    features: FrozenList[str] = FrozenList()
    flags: FrozenList[str] = FrozenList()
    edits: FrozenOrderedDict[str, str] = FrozenOrderedDict()
    price: str = "standard.rs"
    adjustment: str = "baseline.rs"
    result: int = STANDARD_TOTAL


CASES: Final = FrozenList(
    _Case(name="default"),
    _Case(
        name="discount",
        features=FrozenList("discount"),
        price="discount.rs",
        result=6,
    ),
    _Case(
        name="target-cfg",
        flags=FrozenList.of(TARGET_FLAGS),
        adjustment="sse42.rs",
        result=8,
    ),
    _Case(
        name="unrelated",
        edits=FrozenOrderedDict(("notes.txt", "Independent edit\n")),
    ),
    _Case(
        name="macro-input",
        edits=FrozenOrderedDict(("crate/src/macro-input.txt", "2\n")),
        result=8,
    ),
    _Case(
        name="build-input",
        edits=FrozenOrderedDict(("crate/build-input.txt", "2\n")),
        result=8,
    ),
    _Case(name="revert"),
)
EDITED: Final = FrozenOrderedSet.of(
    path for case in CASES for path in case.edits
)


@final
@error
class ProbeError(Exception):
    detail: str

    @override
    def __str__(self) -> str:
        return self.detail


def _expect[T](found: T, *, expected: T, check: str) -> None:
    if found != expected:
        detail = f"{check}: expected {expected!r}, found {found!r}"
        raise ProbeError(detail=detail)


def _required[T](found: T | None, *, detail: str) -> T:
    if found is None:
        raise ProbeError(detail=detail)
    return found


@final
@record
class _Fixture:
    root: Path
    checkout: Path

    @property
    def crate(self) -> Path:
        return self.checkout / "crate"

    async def execute(
        self,
        arguments: OrderedSequence[str],
        *,
        output: str,
    ) -> Exited:
        environment = FrozenOrderedDict[str, str](
            ("PATH", getenv("PATH", defpath)),
            (
                "RUSTUP_HOME",
                getenv("RUSTUP_HOME", str(Path.home() / ".rustup")),
            ),
            ("CARGO_HOME", str(self.root / "cargo-home")),
            ("CARGO_TARGET_DIR", str(self.root / output)),
            ("CARGO_NET_OFFLINE", "true"),
            ("CARGO_BUILD_JOBS", "1"),
            ("NO_COLOR", "1"),
        )
        result = await (
            Argv.of(*arguments) >> executed(cwd=self.crate, env=environment)
        ).limited(seconds=45)
        match result:
            case Ok():
                return result.value
            case _:
                pass
        detail = f"{join(arguments)}: {result.error}"
        raise ProbeError(detail=detail)

    async def read(self, *arguments: str) -> str:
        return await self.checked(FrozenList.of(arguments), output="probe")

    async def checked(
        self,
        arguments: OrderedSequence[str],
        *,
        output: str,
    ) -> str:
        completed = await self.execute(arguments, output=output)
        if completed.status:
            detail = f"{join(arguments)}\n{completed.stderr.decode()}"
            raise ProbeError(detail=detail)
        return completed.stdout.decode().strip()


def _path(file_name: str) -> RepoPath:
    found = parse_path(file_name)
    match found:
        case RepoPath():
            return found
        case _:
            pass
    raise ProbeError(detail=str(found))


def _crate(package: _Package, *, fixture: _Fixture) -> CargoCrate:
    target = next(target for target in package.targets if "lib" in target.kind)
    return CargoCrate(
        id=package.id,
        name=PackageName(package.name),
        version=Version(package.version),
        target_name=target.name,
        target_kind="lib",
        manifest=_path(
            package.manifest_path.relative_to(fixture.checkout).as_posix()
        ),
        root=_path(target.src_path.relative_to(fixture.checkout).as_posix()),
    )


async def _build(
    fixture: _Fixture,
    *,
    case: _Case,
    tools: CargoTools,
    package_tree: TreeId,
) -> CargoBuild:
    features = ("--features", ",".join(case.features)) if case.features else ()
    options = (*features, *case.flags)
    printed = await fixture.read(
        *CARGO,
        "metadata",
        *LOCKED,
        "--format-version",
        "1",
        "--filter-platform",
        TARGET,
        *options,
    )
    metadata = raised(CARGO_METADATA.parse(printed))
    package = next(
        package
        for package in metadata.packages
        if package.id == metadata.resolve.root
    )
    cfg = await fixture.read(
        *CARGO,
        "rustc",
        *BUILD,
        "--profile",
        "test",
        *options,
        "--",
        "--print",
        "cfg",
    )
    return CargoBuild(
        crate=_crate(package, fixture=fixture),
        target=TARGET,
        cfg=FrozenOrderedSet.of(cfg.splitlines()),
        tools=tools,
        resolution=FrozenOrderedDict.of_pairs(
            (
                node.id,
                CargoPackage(
                    features=FrozenOrderedSet.of(node.features),
                    dependencies=FrozenOrderedSet.of(node.dependencies),
                ),
            )
            for node in metadata.resolve.nodes
        ),
        invocation=Invocation(
            arguments=FrozenList(*CARGO, "test", *BUILD, *options)
        ),
        analyzer=Invocation(
            arguments=FrozenList(
                *ANALYZER,
                "scip",
                ".",
                "--num-threads",
                "2",
                "--config-path",
                str(fixture.root / "analysis.json"),
                "--output",
                str(fixture.root / "index.scip"),
            )
        ),
        package_tree=package_tree,
    )


@effect
async def _sources(fixture: _Fixture) -> Ok[FrozenOrderedDict[str, bytes]]:
    paths = value(await glob_paths(fixture.checkout, "**/*"))
    return Ok(
        FrozenOrderedDict.of_pairs(
            (path.relative_to(fixture.checkout).as_posix(), path.read_bytes())
            for path in sorted(paths)
            if path.is_file()
        )
    )


def _package_tree(files: OrderedMapping[RepoPath, FileDigest]) -> TreeId:
    found_path = tree_ids(FrozenOrderedDict.of(files)).get(_path("crate"))
    return _required(
        found_path,
        detail="the fixture has no crate tree",
    )


def _files(
    sources: OrderedMapping[str, bytes],
) -> OrderedMapping[RepoPath, FileDigest]:
    return FrozenOrderedDict.of({
        _path(path): FileDigest(content=blob_id(data), mode=Mode.REGULAR)
        for path, data in sources.items()
    })


@effect
async def _index(
    fixture: _Fixture,
    *,
    build: CargoBuild,
    case: _Case,
) -> Ok[bytes]:
    config = FrozenOrderedDict.of({
        "cargo": FrozenOrderedDict.of({
            "target": build.target,
            "features": case.features,
            "allTargets": False,
            "extraArgs": case.flags,
            "cfgs": FrozenList(
                "debug_assertions",
                *(
                    cfg.replace('"', "")
                    for cfg in build.cfg
                    if cfg.startswith("target_feature=")
                ),
            ),
        })
    })
    encoded = Json.render(config)
    match encoded:
        case Err():
            raise SystemExit(encoded.error.message)
        case _:
            pass
    _ = (fixture.root / "analysis.json").write_text(encoded.value)
    _ = await fixture.checked(build.analyzer.arguments, output="probe")
    return Ok((fixture.root / "index.scip").read_bytes())


def _navigation(
    data: bytes,
    *,
    build: CargoBuild,
    sources: OrderedMapping[str, bytes],
) -> FrozenList[str]:
    documents = unwrapped(decode_index(data))
    analyzer = FrozenList(join(build.analyzer.arguments))
    meta = index_meta(None, commands=analyzer, sources=sources, data=data)
    indexed_build = amend(build, to(CargoBuild, index_digest=meta.data))
    prefixed = FrozenList.of(
        amend(
            document,
            to(
                Document,
                relative_path=ScipPath(f"crate/{document.relative_path}"),
            ),
        )
        for document in documents
    )
    edges = scip_edges(prefixed, meta=meta)
    files = _files(sources)
    snapshot = Snapshot(
        tree=file_tree(FrozenList.of(files)),
        files=FrozenOrderedDict.of(files),
        pins=Pins(
            key_format=KEY_FORMAT,
            librarian=VERSION,
            python=None,
            interpreter=None,
            indexers=FrozenList(),
            index=Indexed.by(analyzer),
        ),
        graph=Graph.of(
            symbols=FrozenList.of(
                symbol for file in meta.files for symbol in file.symbols
            ),
            edges=edges,
        ),
    )
    unit = Unit(
        check=Check(
            tool=Tool(
                name=ToolName("cargo"), version=Version(build.tools.cargo)
            ),
            rule=RuleTool(id=RuleId("test")),
            config=FrozenList(),
            reach=Local(),
            invocation=build.invocation,
        ),
        subject=InPart(part=Part(path=build.crate.manifest.parent)),
    )
    report = language_capability(
        unit,
        snapshot=snapshot,
        evidence=BuildEvidence(index=meta, cargo=indexed_build),
    )
    _expect(report.build.cargo, expected=indexed_build, check="Cargo evidence")
    _expect(report.reuse, expected=ReuseScope.RUN, check="reuse scope")
    _expect(
        Limit.CARGO_BUILD_INPUTS in report.limits,
        expected=True,
        check="Cargo input coverage",
    )
    source = _required(
        report.sources.get(build.crate.root),
        detail="the capability report has no crate root",
    )
    return FrozenList.of(
        sorted(
            str(edge.dst)
            for edge in source.navigation
            if str(edge.src).endswith("::total")
        )
    )


@effect
async def _fresh(fixture: _Fixture, *, build: CargoBuild) -> Ok[Exited]:
    outcome = await fixture.execute(build.invocation.arguments, output="test")
    rmtree(fixture.root / "test")
    return Ok(outcome)


def _verify(outcome: Exited, *, case: _Case) -> None:
    output = outcome.stdout.decode()
    detail = f"{case.name} Cargo result\n{output}{outcome.stderr.decode()}"
    if case.result == STANDARD_TOTAL:
        _expect(outcome.status, expected=0, check=detail)
        _expect(
            "test standard_total ... ok" in output, expected=True, check=detail
        )
        return
    _expect(outcome.status, expected=TEST_FAILED, check=detail)
    _expect(
        "test standard_total ... FAILED" in output, expected=True, check=detail
    )
    printed = "\n".join((
        _operand("left", case.result),
        _operand("right", STANDARD_TOTAL),
        "",
    ))
    _expect(printed in output, expected=True, check=detail)


def _operand(label: str, result: int) -> str:
    return f"{label:>6}: {result}"


@effect
async def _evaluate(
    fixture: _Fixture,
    *,
    case: _Case,
    build: CargoBuild,
    baseline: CargoBuild,
    sources: OrderedMapping[str, bytes],
) -> Ok[None]:
    matching = build == baseline
    _expect(matching, expected=case.result == STANDARD_TOTAL, check=case.name)
    data = value(await _index(fixture, build=build, case=case))
    navigation = _navigation(data, build=build, sources=sources)
    _expect(
        FrozenList.of(link for link in navigation if link.endswith("::price")),
        expected=FrozenList(f"crate/src/{case.price}::price"),
        check=case.name,
    )
    _expect(
        FrozenList.of(
            link for link in navigation if link.endswith("::adjustment")
        ),
        expected=FrozenList(f"crate/src/{case.adjustment}::adjustment"),
        check=case.name,
    )
    result = value(await _fresh(fixture, build=build))
    _verify(result, case=case)
    predicted = (
        "matching package inputs" if matching else "changed package inputs"
    )
    observed = (
        "passed"
        if case.result == STANDARD_TOTAL
        else f"failed (total {case.result})"
    )
    _ = stdout.write(
        f"{case.name} | {predicted} | run required | fresh result {observed}\n"
    )
    _ = stdout.write(f"  navigation {navigation}\n")
    if build.cfg != baseline.cfg:
        _ = stdout.write(f"  added cfg values {build.cfg - baseline.cfg}\n")
        package = _required(
            build.resolution.get(build.crate.id),
            detail="Cargo metadata has no root package",
        )
        _ = stdout.write(f"  active features {package.features}\n")
        _ = stdout.write(f"  invocation {join(build.invocation.arguments)}\n")
    return Ok(None)


def _report_baseline(build: CargoBuild) -> str:
    crate = build.crate
    return (
        f"{crate.name} {crate.version} {crate.target_kind} {crate.target_name} on {build.target}\n"
        f"Manifest {crate.manifest}\n"
        f"Resolved packages {build.resolution}\n"
        f"Compiler cfg {build.cfg}\n"
        f"Check invocation {join(build.invocation.arguments)}\n"
        f"Analyzer invocation {join(build.analyzer.arguments)}\n"
        f"{build.tools.cargo}\n{build.tools.rustc}\n{build.tools.analyzer}\n"
    )


@effect
async def _try_cases(fixture: _Fixture) -> Ok[None]:
    tools = CargoTools(
        cargo=await fixture.read(*CARGO, "-Vv"),
        rustc=await fixture.read(
            "rustup", "run", RUST_TOOLCHAIN, "rustc", "-Vv"
        ),
        analyzer=await fixture.read(*ANALYZER, "--version"),
    )
    original = value(await _sources(fixture))
    editable = FrozenOrderedDict.of_pairs(
        (path, data) for path, data in original.items() if path in EDITED
    )
    default = next(iter(CASES))
    package_tree = _package_tree(_files(original))
    baseline = await _build(
        fixture,
        case=default,
        tools=tools,
        package_tree=package_tree,
    )
    _ = stdout.write(_report_baseline(baseline))
    for case in CASES:
        for path, data in editable.items():
            edit = case.edits.get(path)
            _ = (fixture.checkout / path).write_bytes(
                edit.encode() if edit is not None else data
            )
        sources = value(await _sources(fixture))
        new_package_tree = _package_tree(_files(sources))
        build = await _build(
            fixture,
            case=case,
            tools=tools,
            package_tree=new_package_tree,
        )
        _ = await _evaluate(
            fixture, case=case, build=build, baseline=baseline, sources=sources
        )
    return Ok(None)


@effect
async def _probe() -> Ok[None]:
    SCRATCH.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(
        prefix="cargo-reuse-", dir=SCRATCH.resolve()
    ) as temp:
        root = Path(temp)
        checkout = copytree(FIXTURE, root / "checkout")
        _ = await _try_cases(_Fixture(root=root, checkout=checkout))
    return Ok(None)


def main() -> int:
    value(_probe() > run)
    return 0
