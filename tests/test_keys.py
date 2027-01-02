from hashlib import sha256
from pathlib import PurePath
from sys import addaudithook
from typing import Final
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to
lazy from std.collections import OrderedMapping

from librarian.core.agents import AgentName
from librarian.core.digests import Digest, FileDigest, Mode
from librarian.core.holds import (
    Agent,
    Aspect,
    Claim,
    Read,
    Stated,
    fingerprint,
    unit_key,
)
from librarian.core.keys import (
    KEY_FORMAT,
    Indexed,
    Interpreter,
    Invocation,
    Key,
    Pins,
    Snapshot,
    Threading,
    Version,
)
from librarian.core.scip import IndexerPin
from librarian.core.selection import (
    Exactly,
    Graph,
    OfLanguage,
    Under,
    Union,
    import_graph,
)
from librarian.core.tree import (
    InvalidPath,
    Language,
    RepoPath,
    classify,
    file_tree,
)
from librarian.core.units import (
    UNSTATED,
    Check,
    Composed,
    Local,
    RuleId,
    RuleTool,
    Tool,
    ToolName,
    Unit,
    Unstated,
    Whole,
)
from librarian.shell.infrastructure.checkout import Checkout
from tests.calls import CallLog
from tests.support import (
    PINS,
    init,
    regular,
    repo_path,
    stage,
    tracked_directory,
    tracked_file,
    write_file,
)
lazy from librarian.core.selection import Selection

AGENT: Final = Agent(name=AgentName("lint"))
UNIT: Final = Unit(
    check=Check(
        tool=Tool(name=ToolName("ruff"), version=Version("1")),
        rule=RuleTool(id=RuleId("E501")),
        config=FrozenList(),
        reach=Local(),
    ),
    subject=Whole(),
)
INTENT: Final = Stated(text="check")
FILES: Final = FrozenOrderedDict[RepoPath, FileDigest](
    (repo_path("a.py"), regular("1a")), (repo_path("b.py"), regular("2b"))
)
TREE: Final = file_tree(FrozenList.of(FILES))
TRACKED: Final = FrozenOrderedDict[RepoPath, FileDigest](
    (repo_path("src/app.py"), regular("a1")),
    (repo_path("src/deep/inner.py"), regular("b2")),
    (repo_path("lib/helper.py"), regular("c3")),
    (repo_path("lib/other.py"), regular("d4")),
)
TRACKED_TREE: Final = file_tree(FrozenList.of(TRACKED))
CHANGED: Final = regular("changed")


def _claim(reads: Selection) -> Claim:
    return Claim(
        holder=AGENT,
        writes=FrozenList(),
        reads=FrozenList(Read(selection=reads, aspect=Aspect.BODY)),
        intent=INTENT,
    )


def _pure(digests: OrderedMapping[RepoPath, FileDigest] = FILES) -> Snapshot:
    imports = import_graph(FrozenList(), tree=TREE)
    graph = Graph.of(
        imports,
        symbols=FrozenList(),
        edges=FrozenList(),
    )
    return Snapshot(
        tree=TREE,
        graph=graph,
        files=FrozenOrderedDict.of(digests),
        pins=PINS,
    )


def _fingerprint(snapshot: Snapshot) -> Key:
    return fingerprint(_claim(Under(directory=TREE.root)), snapshot=snapshot)


def _snapshot(
    digests: OrderedMapping[RepoPath, FileDigest] = TRACKED,
) -> Snapshot:
    imports = import_graph(FrozenList(), tree=TRACKED_TREE)
    graph = Graph.of(
        imports,
        symbols=FrozenList(),
        edges=FrozenList(),
    )
    return Snapshot(
        tree=TRACKED_TREE,
        graph=graph,
        files=FrozenOrderedDict.of(digests),
        pins=PINS,
    )


def _edited(path_text: str, digest: FileDigest = CHANGED) -> Snapshot:
    return _snapshot(
        FrozenOrderedDict.of_pairs(
            (file_path, digest if str(file_path) == path_text else found)
            for file_path, found in TRACKED.items()
        )
    )


def _reads(snapshot: Snapshot) -> Claim:
    tree = snapshot.tree
    return _claim(
        Union(
            parts=FrozenList(
                OfLanguage(
                    of=Under(directory=tracked_directory(tree, "src")),
                    language=Language.PYTHON,
                ),
                Exactly(file=tracked_file(tree, "lib/helper.py")),
            )
        )
    )


def _key(snapshot: Snapshot) -> Key:
    return fingerprint(_reads(snapshot), snapshot=snapshot)


def _checkout(root: Path) -> Checkout:
    init(root)
    for path in TRACKED:
        write_file(root, str(path), str(path))
    stage(root)
    found = Checkout.at(root, environment=FrozenOrderedDict[str, str]())
    assert found is not None
    return found


def _digests(checkout: Checkout) -> FrozenOrderedDict[RepoPath, FileDigest]:
    tree = checkout.tree()
    assert not isinstance(tree, InvalidPath)
    return checkout.digests(tree, status=checkout.status())


def _opened(root: PurePath, event: str, args: tuple[object]) -> FrozenList[str]:
    match (event, args):
        case ("open", (str() | PurePath() as path, *_)) if PurePath(
            path
        ).is_relative_to(root):
            return FrozenList(PurePath(path).relative_to(root).as_posix())
        case _:
            return FrozenList()


def _watched(root: PurePath) -> CallLog:
    log = CallLog()

    def watch(event: str, args: tuple[object]) -> None:
        for path in _opened(root, event, args):
            log.add("open", path)

    addaudithook(watch)
    return log


def test_checkout_digests_read_each_edited_file_once_and_keying_reads_none(
    tmp_path: Path,
) -> None:
    checkout = _checkout(tmp_path)
    write_file(tmp_path, "src/app.py", "edited")
    write_file(tmp_path, "lib/helper.py", "edited")
    opened = _watched(tmp_path)
    snapshot = _snapshot(_digests(checkout))
    _ = _key(snapshot)
    assert sorted(
        str(path) for each in opened.calls for path in each.arguments
    ) == ["lib/helper.py", "src/app.py"]


def test_checkout_digests_of_equal_contents_match_whatever_is_staged(
    tmp_path: Path,
) -> None:
    checkout = _checkout(tmp_path)
    write_file(tmp_path, "lib/helper.py", "changed")
    edited = _digests(checkout)
    stage(tmp_path)
    assert _digests(checkout) == edited


def _made_by(pins: Pins) -> Key:
    return unit_key(UNIT, reads=FrozenList(), pins=pins)


def test_stores_differing_only_in_a_loaded_index_key_units_differently() -> (
    None
):
    python = Indexed.by(("scip-python index",))
    typescript = Indexed.by(("scip-typescript index",))
    assert _made_by(amend(PINS, to(Pins, index=python))) != _made_by(PINS)
    assert _made_by(amend(PINS, to(Pins, index=python))) != _made_by(
        amend(PINS, to(Pins, index=typescript))
    )


def test_the_index_keys_on_arguments_including_their_boundaries() -> None:
    first = amend(PINS, to(Pins, index=Indexed.by(("index 'a b'",))))
    same = amend(PINS, to(Pins, index=Indexed.by(('index  "a b"',))))
    split = amend(PINS, to(Pins, index=Indexed.by(("index a b",))))
    assert _made_by(first) == _made_by(same)
    assert _made_by(first) != _made_by(split)


def test_key_format_and_selected_indexer_versions_change_the_unit_key() -> None:
    bumped = amend(PINS, to(Pins, key_format="0"))
    pinned = amend(
        PINS,
        to(
            Pins,
            indexers=FrozenList(IndexerPin(name="indexer", version="2")),
        ),
    )
    assert _made_by(bumped) != _made_by(PINS)
    renamed = amend(
        PINS,
        to(
            Pins,
            indexers=FrozenList(IndexerPin(name="another", version="1")),
        ),
    )
    assert _made_by(pinned) != _made_by(PINS)
    assert _made_by(renamed) != _made_by(PINS)


def test_the_pinned_python_changes_every_unit_key() -> None:
    assert _made_by(amend(PINS, to(Pins, python=Version("3.15")))) != _made_by(
        PINS
    )


def test_a_librarian_release_changes_every_unit_key() -> None:
    bumped = amend(PINS, to(Pins, librarian=Version("0.2.0")))
    assert _made_by(bumped) != _made_by(PINS)


def test_interpreters_of_one_python_pin_key_apart_by_their_build() -> None:
    built = Interpreter(
        implementation="cpython",
        version=Version("3.15.2"),
        build="3.15.2 (main, Nov 11 2026, 00:19:20) [Clang 23.1.3 ]",
        machine="x86_64",
        threading=Threading.GIL,
    )
    rebuilt = amend(
        built, to(Interpreter, build="3.15.2 (main, Dec 1 2026) [GCC 15.1]")
    )
    keys = FrozenList.of(
        _made_by(amend(PINS, to(Pins, interpreter=each)))
        for each in (
            None,
            built,
            rebuilt,
            amend(built, to(Interpreter, machine="aarch64")),
        )
    )
    assert len(FrozenOrderedSet.of(keys)) == len(keys)


def _invoked(invocation: Invocation | Unstated) -> Key:
    check = amend(UNIT.check, to(Check, invocation=invocation))
    return unit_key(
        amend(UNIT, to(Unit, check=check)), reads=FrozenList(), pins=PINS
    )


def test_a_checks_arguments_change_its_unit_keys() -> None:
    plain = Invocation(arguments=FrozenList("-m", ""))
    keys = FrozenList.of(
        _invoked(each)
        for each in (
            UNSTATED,
            Invocation(arguments=FrozenList()),
            plain,
            Invocation(arguments=FrozenList("-m", "not slow")),
            Invocation(arguments=FrozenList("--hypothesis-profile=full")),
        )
    )
    assert len(FrozenOrderedSet.of(keys)) == len(keys)


def test_a_composing_checks_invocation_changes_the_composed_key() -> None:
    by = amend(
        UNIT.check, to(Check, invocation=Invocation(arguments=FrozenList()))
    )
    composed = amend(UNIT.check, to(Check, reach=Composed(by=by)))
    revised_unit = amend(
        UNIT,
        to(
            Unit,
            check=amend(composed, to(Check, reach=Composed(by=UNIT.check))),
        ),
    )
    assert unit_key(
        amend(UNIT, to(Unit, check=composed)), reads=FrozenList(), pins=PINS
    ) != unit_key(
        revised_unit,
        reads=FrozenList(),
        pins=PINS,
    )


def test_equal_selections_over_equal_content_key_equally() -> None:
    assert _key(_snapshot()) == _key(_snapshot())


def test_changing_a_selected_nested_file_changes_the_key() -> None:
    assert _key(_edited("src/deep/inner.py")) != _key(_snapshot())


def test_changing_a_listed_file_changes_the_key() -> None:
    assert _key(_edited("lib/helper.py")) != _key(_snapshot())


def test_content_equal_files_of_different_modes_key_differently() -> None:
    keys = FrozenList.of(
        _key(
            _edited(
                "lib/helper.py", FileDigest(content=Digest("c3"), mode=mode)
            )
        )
        for mode in Mode
    )
    assert len(FrozenOrderedSet.of(keys)) == len(Mode)


def test_making_a_tracked_file_executable_changes_the_key(
    tmp_path: Path,
) -> None:
    checkout = _checkout(tmp_path)
    snapshot = _snapshot(_digests(checkout))
    before = _key(snapshot)
    (tmp_path / "lib/helper.py").chmod(0o755)
    input_snapshot = _snapshot(_digests(checkout))
    assert _key(input_snapshot) != before


def test_changing_an_unselected_file_keeps_the_key() -> None:
    assert _key(_edited("lib/other.py")) == _key(_snapshot())


def _listed(digests: OrderedMapping[RepoPath, FileDigest]) -> Snapshot:
    tree = file_tree(FrozenList.of(digests))
    imports = import_graph(FrozenList(), tree=tree)
    graph = Graph.of(
        imports,
        symbols=FrozenList(),
        edges=FrozenList(),
    )
    return Snapshot(
        tree=tree,
        graph=graph,
        files=FrozenOrderedDict.of(digests),
        pins=PINS,
    )


def _present(snapshot: Snapshot) -> Key:
    claim = Claim(
        holder=AGENT,
        writes=FrozenList(),
        reads=FrozenList(
            Read(
                selection=Under(directory=snapshot.tree.root),
                aspect=Aspect.PRESENCE,
            )
        ),
        intent=INTENT,
    )
    return fingerprint(claim, snapshot=snapshot)


def test_a_presence_read_keys_which_files_exist_and_not_their_content() -> None:
    before = _present(_listed(TRACKED))
    assert _present(_edited("src/app.py")) == before
    added = FrozenOrderedDict(
        *TRACKED.items(), (repo_path("new.py"), regular("e5"))
    )
    assert _present(_listed(added)) != before
    removed = FrozenOrderedDict.of_pairs(
        (path, digest)
        for path, digest in TRACKED.items()
        if path != repo_path("lib/other.py")
    )
    assert _present(_listed(removed)) != before


def test_a_digest_outside_the_tree_never_changes_the_key() -> None:
    untracked = FrozenOrderedDict[RepoPath, FileDigest](
        *TRACKED.items(), (repo_path("src/new.py"), regular("e5"))
    )
    assert _key(_snapshot(untracked)) == _key(_snapshot())


def test_a_claim_can_read_a_file_before_it_exists() -> None:
    path = repo_path("a/GLOSSARY.md")
    read = Read(selection=Exactly(file=classify(path)), aspect=Aspect.PRESENCE)
    claim = Claim(
        holder=AGENT,
        writes=FrozenList(),
        reads=FrozenList(read),
        intent=INTENT,
    )
    before = fingerprint(claim, snapshot=_listed(TRACKED))
    unrelated = _listed(
        TRACKED | FrozenOrderedDict((repo_path("a/README.md"), CHANGED))
    )
    present = _listed(TRACKED | FrozenOrderedDict((path, CHANGED)))
    rewritten = _listed(TRACKED | FrozenOrderedDict((path, regular("other"))))
    assert fingerprint(claim, snapshot=unrelated) == before
    assert fingerprint(claim, snapshot=present) != before
    assert fingerprint(claim, snapshot=present) == fingerprint(
        claim, snapshot=rewritten
    )


def test_file_order_does_not_change_the_key() -> None:
    listed = FrozenList.of(FILES.items())
    backwards_items = reversed(listed)
    files: FrozenOrderedDict[RepoPath, FileDigest] = FrozenOrderedDict.of_pairs(
        backwards_items
    )
    assert _fingerprint(_pure()) == _fingerprint(_pure(files))


def _read_document() -> str:
    read = '{"symbols":[],"files":[["a.py",{"content":"1a","mode":"regular"}],["b.py",{"content":"2b","mode":"regular"}]],"present":[],"settings":[]}'
    return sha256(read.encode()).hexdigest()


def test_a_hold_key_hashes_one_canonical_document() -> None:
    document = f'{{"holder":{{"agent":"lint"}},"reads":["{_read_document()}"]}}'
    expected = sha256(document.encode()).hexdigest()
    assert _fingerprint(_pure()) == expected


def test_a_unit_key_hashes_one_canonical_document() -> None:
    read = _read_document()
    pinned = f'{{"key_format":"{KEY_FORMAT}","librarian":"0.1.0","python":null,"interpreter":null,"indexers":[{{"name":"indexer","version":"1"}}],"index":{{}}}}'
    pins = sha256(f"[{pinned},[]]".encode()).hexdigest()
    document = f'{{"check":{{"tool":"ruff","version":"1","rule":["tool","E501"],"reach":"local","invocation":null,"execution":null}},"subject":["whole"],"reads":["{read}"],"pins":"{pins}"}}'
    expected = sha256(document.encode()).hexdigest()
    assert unit_key(UNIT, reads=FrozenList(Key(read)), pins=PINS) == expected
