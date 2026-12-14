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
    PyrightConfig,
    Tool,
    TypescriptConfig,
    command_for,
    configured,
    environment_command,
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
    calls = edges_from_names(run, targets=targets, kinds=(EdgeKind.CALL,))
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
    walk = step(start_walk((a, z), depth=None), uses=uses, depth=None)
    assert walk.reached == FrozenOrderedDict(((b, 1),))
    assert walk.seen == FrozenOrderedSet((a, z, b))
    assert walk.frontier == FrozenList((b,))


def test_the_path_ends_at_the_first_separator() -> None:
    assert is_test(symbol("tests/a.py::helper"))
    assert is_test(symbol("a.py::test_total"))
    assert not is_test(symbol("a.py::helpers::test_total"))


def test_indexers_match_by_suffix_or_file_name() -> None:
    assert wanted(("src/a.py", "Cargo.toml")) == FrozenList((PYTHON, RUST))
    assert wanted(("app.ts",)) == FrozenList((TYPESCRIPT,))
    assert not wanted(("README.md",))


def test_rust_runs_only_for_manifests_rust_analyzer_finds_from_the_root() -> (
    None
):
    tree = ("src/a.py", "tests/data/repos/imports-rs/Cargo.toml")
    assert plan(
        tree,
        project="app",
        installed=FrozenOrderedSet((Tool.RUSTUP,)),
        has_tsconfig=True,
        has_uv_lock=False,
    ) == IndexPlan(
        project="app",
        setup=FrozenList(),
        commands=FrozenList(),
        missing=FrozenList((PYTHON,)),
        environment=None,
        tsconfig=None,
    )
    assert wanted(("rust/Cargo.toml",)) == FrozenList((RUST,))


def test_typescript_reads_a_workdir_tsconfig_only_when_missing() -> None:
    assert (
        command_for(TYPESCRIPT, has_tsconfig=True, has_uv_lock=False)
        == TYPESCRIPT.command
    )
    assert command_for(TYPESCRIPT, has_tsconfig=False, has_uv_lock=False) == (
        f"{TYPESCRIPT.command} {{workdir}}/tsconfig.json"
    )
    assert (
        command_for(PYTHON, has_tsconfig=False, has_uv_lock=False)
        == PYTHON.command
    )


def _tsconfig(*files: str, has_tsconfig: bool) -> InferredTsconfig | None:
    return plan(
        files,
        project="app",
        installed=FrozenOrderedSet((Tool.NPX,)),
        has_tsconfig=has_tsconfig,
        has_uv_lock=False,
    ).tsconfig


def test_the_inferred_tsconfig_allows_javascript_only_without_typescript() -> (
    None
):
    assert _tsconfig("web/app.js", has_tsconfig=False) == InferredTsconfig(
        allow_js=True
    )
    assert _tsconfig(
        "web/app.js", "web/types.d.ts", has_tsconfig=False
    ) == InferredTsconfig(allow_js=False)
    assert _tsconfig("web/app.ts", has_tsconfig=True) is None
    assert _tsconfig("a.py", has_tsconfig=False) is None


def test_the_workdir_tsconfig_includes_the_checkout_and_its_types() -> None:
    assert typescript_config(
        PurePosixPath("/repo"), inferred=InferredTsconfig(allow_js=True)
    ) == TypescriptConfig(
        compiler_options=CompilerOptions(
            allow_js=True, type_roots=FrozenList(("/repo/node_modules/@types",))
        ),
        include=FrozenList(("/repo/**/*",)),
    )


def test_python_runs_in_the_uv_environment_only_beside_a_uv_lock() -> None:
    assert command_for(PYTHON, has_tsconfig=True, has_uv_lock=True) == (
        f"uv run --frozen --all-packages {PYTHON.command}"
        " --environment {workdir}/environment.json"
    )
    assert (
        command_for(TYPESCRIPT, has_tsconfig=True, has_uv_lock=True)
        == TYPESCRIPT.command
    )
    assert (
        command_for(RUST, has_tsconfig=True, has_uv_lock=True) == RUST.command
    )


def test_a_language_whose_tool_is_missing_falls_back_to_names() -> None:
    files = ("src/a.py", "app.ts", "Cargo.toml")
    assert plan(
        files,
        project="app",
        installed=FrozenOrderedSet((Tool.RUSTUP,)),
        has_tsconfig=True,
        has_uv_lock=False,
    ) == IndexPlan(
        project="app",
        setup=RUST.setup,
        commands=FrozenList((RUST.command,)),
        missing=FrozenList((PYTHON, TYPESCRIPT)),
        environment=None,
        tsconfig=None,
    )
    assert plan(
        files,
        project="app",
        installed=FrozenOrderedSet((Tool.NPX,)),
        has_tsconfig=True,
        has_uv_lock=False,
    ) == IndexPlan(
        project="app",
        setup=FrozenList(),
        commands=FrozenList((PYTHON.command, TYPESCRIPT.command)),
        missing=FrozenList((RUST,)),
        environment=None,
        tsconfig=None,
    )


def test_python_reads_its_environment_only_in_the_uv_environment() -> None:
    assert environment_command((RUST, PYTHON), has_uv_lock=True) == (
        f"uv run --frozen --all-packages {PYTHON_ENVIRONMENT}"
    )
    assert environment_command((PYTHON,), has_uv_lock=False) is None
    assert environment_command((RUST,), has_uv_lock=True) is None
    assert (
        plan(
            ("a.py",),
            project="app",
            installed=FrozenOrderedSet(),
            has_tsconfig=False,
            has_uv_lock=True,
        ).environment
        is None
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
        extra_paths=FrozenList(("checkout", "checkout/packages/a/src")),
    )


def test_configured_commands_split_on_the_separator() -> None:
    assert configured(" a x ;; ;;b") == FrozenList(("a x", "b"))


def test_is_test() -> None:
    assert is_test(symbol("tests/test_billing.py::helper"))
    assert is_test(symbol("src/app.test.ts::renders"))
    assert is_test(symbol("src/billing.rs::tests.total_sums"))
    assert is_test(symbol("billing.py::test_total"))
    assert not is_test(symbol("src/billing.rs::total"))
    assert not is_test(symbol("src/contest.py::run"))
