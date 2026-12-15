from pathlib import PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.edges import Edge, EdgeKind, Evidence, kind_for_target
from librarian.core.graph import edges_from_names, is_test, start_walk, step
from librarian.core.indexers import (
    INDEXERS,
    PYTHON_ENVIRONMENT,
    CompilerOptions,
    IndexPlan,
    InferredTsconfig,
    JavaScript,
    PyrightConfig,
    PythonSearchPath,
    PythonSourcePath,
    TsconfigPresence,
    TypescriptConfig,
    UvLockPresence,
    command_for,
    environment_command,
    indexed,
    plan,
    pyright_config,
    typescript_config,
    wanted,
)
from librarian.core.symbols import TopLevel
from tests.support import (
    class_named,
    function_named,
    repo_path,
    symbol,
    symbols,
)

PYTHON, TYPESCRIPT, RUST = INDEXERS


def test_a_target_kind_names_the_edge_kind() -> None:
    helper, model = function_named("b.py::f"), class_named("b.py::M")
    toplevel = TopLevel(
        path=repo_path("b.py"), span=model.span, body=model.body
    )
    assert kind_for_target(helper) is EdgeKind.CALL
    assert kind_for_target(model) is EdgeKind.TYPE
    assert kind_for_target(toplevel) is EdgeKind.REF
    assert kind_for_target(None) is EdgeKind.REF


def test_name_edges_point_from_the_symbol_to_each_other_target() -> None:
    targets = FrozenList((
        function_named("b.py::helper"),
        class_named("b.py::Model"),
        function_named("a.py::run"),
    ))
    run, path = symbol("a.py::run"), repo_path("a.py")
    model = Edge(
        src=run,
        dst=symbol("b.py::Model"),
        kind=EdgeKind.TYPE,
        path=path,
        evidence=Evidence.NAME,
    )
    helper = Edge(
        src=run,
        dst=symbol("b.py::helper"),
        kind=EdgeKind.CALL,
        path=path,
        evidence=Evidence.NAME,
    )
    assert edges_from_names(run, targets=targets, kinds=None) == FrozenList((
        model,
        helper,
    ))
    calls = edges_from_names(
        run, targets=targets, kinds=FrozenList((EdgeKind.CALL,))
    )
    assert calls == FrozenList((helper,))


def test_a_walk_of_depth_zero_goes_nowhere() -> None:
    assert not start_walk(symbols("a.py::a"), depth=0).frontier
    assert start_walk(symbols("a.py::a"), depth=1).frontier == symbols(
        "a.py::a"
    )


def test_a_step_reaches_new_users_and_remembers_them() -> None:
    a, b, z = symbols("a.py::a", "b.py::b", "z.py::z")
    uses = FrozenOrderedDict((
        (
            a,
            FrozenList((
                Edge(src=b, dst=a, kind=EdgeKind.CALL, path=repo_path("b.py")),
            )),
        ),
    ))
    walk = step(
        start_walk(FrozenList((a, z)), depth=None), uses=uses, depth=None
    )
    assert walk.reached == FrozenOrderedDict(((b, 1),))
    assert walk.seen == FrozenOrderedSet((a, z, b))
    assert walk.frontier == FrozenList((b,))


def test_the_path_ends_at_the_first_separator() -> None:
    assert is_test(symbol("tests/a.py::helper"))
    assert is_test(symbol("a.py::test_total"))
    assert not is_test(symbol("a.py::helpers::test_total"))


def test_indexers_match_by_suffix_or_file_name() -> None:
    assert wanted(FrozenList(("src/a.py", "Cargo.toml"))) == FrozenList((
        PYTHON,
        RUST,
    ))
    assert wanted(FrozenList(("app.ts",))) == FrozenList((TYPESCRIPT,))
    assert wanted(FrozenList(("app.mjs",))) == FrozenList((TYPESCRIPT,))
    assert wanted(FrozenList(("app.cjs",))) == FrozenList((TYPESCRIPT,))
    assert not wanted(FrozenList(("README.md",)))


def test_rust_runs_only_for_manifests_rust_analyzer_finds_from_the_root() -> (
    None
):
    tree = (
        "src/a.py",
        "tests/data/repos/imports-rs/Cargo.toml",
        "tests/data/repos/imports-rs/src/lib.rs",
    )
    assert plan(
        tree,
        project="app",
        has_tsconfig=TsconfigPresence.PRESENT,
        has_uv_lock=UvLockPresence.ABSENT,
    ) == IndexPlan(
        python_files=FrozenList((PythonSourcePath("src/a.py"),)),
        project="app",
        setup=FrozenList(),
        commands=FrozenList((PYTHON.command,)),
        environment=None,
        tsconfig=None,
    )
    assert wanted(FrozenList(("rust/Cargo.toml",))) == FrozenList((RUST,))


def test_rust_source_is_covered_without_starting_a_project() -> None:
    source = "example.rs"
    assert indexed(source)
    assert not wanted(FrozenList((source,)))
    assert wanted(FrozenList((source, "app.ts"))) == FrozenList((TYPESCRIPT,))
    assert wanted(FrozenList((source, "Cargo.toml"))) == FrozenList((RUST,))


def test_typescript_reads_a_workdir_tsconfig_only_when_missing() -> None:
    assert (
        command_for(
            TYPESCRIPT,
            has_tsconfig=TsconfigPresence.PRESENT,
            has_uv_lock=UvLockPresence.ABSENT,
        )
        == TYPESCRIPT.command
    )
    assert command_for(
        TYPESCRIPT,
        has_tsconfig=TsconfigPresence.ABSENT,
        has_uv_lock=UvLockPresence.ABSENT,
    ) == (f"{TYPESCRIPT.command} {{workdir}}/tsconfig.json")
    assert (
        command_for(
            PYTHON,
            has_tsconfig=TsconfigPresence.ABSENT,
            has_uv_lock=UvLockPresence.ABSENT,
        )
        == PYTHON.command
    )


def _tsconfig(
    *files: str, has_tsconfig: TsconfigPresence
) -> InferredTsconfig | None:
    return plan(
        files,
        project="app",
        has_tsconfig=has_tsconfig,
        has_uv_lock=UvLockPresence.ABSENT,
    ).tsconfig


def test_the_inferred_tsconfig_allows_javascript_only_without_typescript() -> (
    None
):
    assert _tsconfig(
        "web/app.js", has_tsconfig=TsconfigPresence.ABSENT
    ) == InferredTsconfig(allow_js=JavaScript.ALLOWED)
    assert _tsconfig(
        "web/app.js", "web/types.d.ts", has_tsconfig=TsconfigPresence.ABSENT
    ) == InferredTsconfig(allow_js=JavaScript.DISALLOWED)
    assert (
        _tsconfig("web/app.ts", has_tsconfig=TsconfigPresence.PRESENT) is None
    )
    assert _tsconfig("a.py", has_tsconfig=TsconfigPresence.ABSENT) is None


def test_the_workdir_tsconfig_includes_the_checkout_and_its_types() -> None:
    assert typescript_config(
        PurePosixPath("/repo"),
        inferred=InferredTsconfig(allow_js=JavaScript.ALLOWED),
    ) == TypescriptConfig(
        compiler_options=CompilerOptions(
            allow_js=JavaScript.ALLOWED,
            type_roots=FrozenList(("/repo/node_modules/@types",)),
        ),
        include=FrozenList(("/repo/**/*",)),
    )


def test_python_runs_in_the_uv_environment_only_beside_a_uv_lock() -> None:
    assert command_for(
        PYTHON,
        has_tsconfig=TsconfigPresence.PRESENT,
        has_uv_lock=UvLockPresence.PRESENT,
    ) == (
        f"uv run --frozen --all-packages {PYTHON.command}"
        " --environment {workdir}/environment.json"
    )
    assert (
        command_for(
            TYPESCRIPT,
            has_tsconfig=TsconfigPresence.PRESENT,
            has_uv_lock=UvLockPresence.PRESENT,
        )
        == TYPESCRIPT.command
    )
    assert (
        command_for(
            RUST,
            has_tsconfig=TsconfigPresence.PRESENT,
            has_uv_lock=UvLockPresence.PRESENT,
        )
        == RUST.command
    )


def test_every_language_in_the_checkout_plans_its_pinned_indexer() -> None:
    files = ("src/a.py", "app.ts", "Cargo.toml")
    assert plan(
        files,
        project="app",
        has_tsconfig=TsconfigPresence.PRESENT,
        has_uv_lock=UvLockPresence.ABSENT,
    ) == IndexPlan(
        python_files=FrozenList((PythonSourcePath("src/a.py"),)),
        project="app",
        setup=RUST.setup,
        commands=FrozenList((
            PYTHON.command,
            TYPESCRIPT.command,
            RUST.command,
        )),
        environment=None,
        tsconfig=None,
    )


def test_python_reads_its_environment_only_in_the_uv_environment() -> None:
    assert environment_command(
        (RUST, PYTHON), has_uv_lock=UvLockPresence.PRESENT
    ) == (f"uv run --frozen --all-packages {PYTHON_ENVIRONMENT}")
    assert (
        environment_command((PYTHON,), has_uv_lock=UvLockPresence.ABSENT)
        is None
    )
    assert (
        environment_command((RUST,), has_uv_lock=UvLockPresence.PRESENT) is None
    )


def test_pyright_imports_the_checkout_roots_through_the_link() -> None:
    assert pyright_config(
        PurePosixPath("/repo"),
        search_paths=(
            "/usr/lib/python3.15",
            "/repo/.venv/lib/python3.15/site-packages",
            "/repo/packages/a/src",
            "/repo",
            "/repository/src",
        ),
    ) == PyrightConfig(
        python_version="3.12",
        include=FrozenList(("checkout",)),
        extra_paths=FrozenList(
            map(PythonSearchPath, ("checkout", "checkout/packages/a/src"))
        ),
    )


def test_is_test() -> None:
    assert is_test(symbol("tests/test_billing.py::helper"))
    assert is_test(symbol("src/app.test.ts::renders"))
    assert is_test(symbol("src/billing.rs::tests.total_sums"))
    assert is_test(symbol("billing.py::test_total"))
    assert not is_test(symbol("src/billing.rs::total"))
    assert not is_test(symbol("src/contest.py::run"))
