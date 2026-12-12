from dataclasses import replace
from hashlib import sha256
from pathlib import PurePath
from sys import addaudithook
from typing import Final
lazy from collections.abc import Mapping, Sequence
lazy from pathlib import Path

from hypothesis import given, strategies
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.digests import Digest, FileDigest, Mode
from librarian.core.holds import (
    Aspect,
    CheckRun,
    Claim,
    Claimed,
    Read,
    Stated,
    fingerprint,
    fingerprints,
)
from librarian.core.keys import (
    KEY_FORMAT,
    CheckName,
    Indexed,
    InputName,
    KeySession,
    Part,
    Provenance,
    Scope,
    Tool,
    Version,
)
from librarian.core.selection import (
    Exactly,
    Graph,
    OfLanguage,
    Under,
    Union,
    import_graph,
)
from librarian.core.tree import ROOT, InvalidPath, Language, RepoPath, file_tree
from librarian.shell.infrastructure.checkout import Checkout
from tests.fakes import CallLog
from tests.support import (
    PROVENANCE,
    init,
    regular,
    repo_path,
    stage,
    tracked_directory,
    tracked_file,
    write_file,
)
lazy from librarian.core.keys import Key
lazy from librarian.core.selection import Selection

CHECK: Final = CheckName("lint")
SCOPE: Final = Scope(path=repo_path("src"), part=None)
PINS: Final = FrozenOrderedDict[Tool, Version]((
    (Tool("ruff"), Version("0.17.6")),
    (Tool("pyright"), Version("1.1")),
))
INPUTS: Final = FrozenOrderedDict[InputName, Digest]((
    (InputName("schema"), Digest("1a2b")),
    (InputName("config"), Digest("3c4d")),
))
RUN: Final = CheckRun(check=CHECK, scope=SCOPE, pins=PINS, inputs=INPUTS)
INTENT: Final = Stated(text="check")
FILES: Final = FrozenOrderedDict[RepoPath, FileDigest]((
    (repo_path("a.py"), regular("1a")),
    (repo_path("b.py"), regular("2b")),
))
TREE: Final = file_tree(FrozenList(FILES))
TRACKED: Final = FrozenOrderedDict[RepoPath, FileDigest]((
    (repo_path("src/app.py"), regular("a1")),
    (repo_path("src/deep/inner.py"), regular("b2")),
    (repo_path("lib/helper.py"), regular("c3")),
    (repo_path("lib/other.py"), regular("d4")),
))
TRACKED_TREE: Final = file_tree(FrozenList(TRACKED))
CHANGED: Final = regular("changed")


def _claim(run: CheckRun, reads: Selection) -> Claim:
    return Claim(
        holder=run,
        writes=FrozenList(),
        reads=FrozenList((Read(selection=reads, aspect=Aspect.BODY),)),
        intent=INTENT,
    )


def _pure(digests: Mapping[RepoPath, FileDigest] = FILES) -> KeySession:
    graph = Graph.of(import_graph((), tree=TREE), symbols=(), edges=())
    return KeySession(
        tree=TREE,
        graph=graph,
        digests=FrozenOrderedDict(digests),
        provenance=PROVENANCE,
    )


def _fingerprint(run: CheckRun) -> Key:
    return fingerprint(_claim(run, Under(directory=TREE.root)), session=_pure())


def _session(digests: Mapping[RepoPath, FileDigest] = TRACKED) -> KeySession:
    graph = Graph.of(import_graph((), tree=TRACKED_TREE), symbols=(), edges=())
    return KeySession(
        tree=TRACKED_TREE,
        graph=graph,
        digests=FrozenOrderedDict(digests),
        provenance=PROVENANCE,
    )


def _edited(path: str, digest: FileDigest = CHANGED) -> KeySession:
    return _session(
        FrozenOrderedDict(
            (file_path, digest if str(file_path) == path else found)
            for file_path, found in TRACKED.items()
        )
    )


def _reads(session: KeySession) -> Claim:
    tree = session.tree
    return _claim(
        CheckRun(check=CHECK, scope=SCOPE, pins=PINS),
        Union(
            parts=FrozenList((
                OfLanguage(
                    of=Under(directory=tracked_directory(tree, "src")),
                    language=Language.PYTHON,
                ),
                Exactly(file=tracked_file(tree, "lib/helper.py")),
            ))
        ),
    )


def _key(session: KeySession) -> Key:
    return fingerprint(_reads(session), session=session)


def _checkout(root: Path) -> Checkout:
    init(root)
    for path in TRACKED:
        write_file(root, str(path), str(path))
    stage(root)
    found = Checkout.at(root)
    assert found is not None
    return found


def _digests(checkout: Checkout) -> FrozenOrderedDict[RepoPath, FileDigest]:
    tree = checkout.tree()
    assert not isinstance(tree, InvalidPath)
    return checkout.digests(tree, status=checkout.status())


def _opened(
    root: PurePath, event: str, args: Sequence[object]
) -> FrozenList[str]:
    match (event, args):
        case ("open", (str() | PurePath() as path, *_)) if PurePath(
            path
        ).is_relative_to(root):
            return FrozenList((PurePath(path).relative_to(root).as_posix(),))
        case _:
            return FrozenList()


def _watched(root: PurePath) -> CallLog:
    log = CallLog()

    def watch(event: str, args: Sequence[object]) -> None:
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
    _ = _key(_session(_digests(checkout)))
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


def _made_by(provenance: Provenance) -> Key:
    return _key(replace(_session(), provenance=provenance))


def test_stores_differing_only_in_a_loaded_index_key_differently() -> None:
    python = Indexed(commands=FrozenList(("scip-python index",)))
    typescript = Indexed(commands=FrozenList(("scip-typescript index",)))
    assert _made_by(replace(PROVENANCE, index=python)) != _key(_session())
    assert _made_by(replace(PROVENANCE, index=python)) != _made_by(
        replace(PROVENANCE, index=typescript)
    )


def test_key_format_and_indexer_versions_change_every_key() -> None:
    bumped = replace(PROVENANCE, key_format="0")
    pinned = replace(PROVENANCE, indexers=FrozenList(("indexer@2",)))
    assert _made_by(bumped) != _key(_session())
    assert _made_by(pinned) != _key(_session())


def test_a_changed_fingerprint_must_bump_the_key_format() -> None:
    assert KEY_FORMAT == "1"
    assert _key(_session()) == (
        "54fcbb2e9973cd919eaeb0824c314edc88d9037b956385ddc2785ce464a56107"
    )


def test_equal_selections_over_equal_content_key_equally() -> None:
    assert _key(_session()) == _key(_session())


def test_changing_a_selected_nested_file_changes_the_key() -> None:
    assert _key(_edited("src/deep/inner.py")) != _key(_session())


def test_changing_a_listed_file_changes_the_key() -> None:
    assert _key(_edited("lib/helper.py")) != _key(_session())


def test_content_equal_files_of_different_modes_key_differently() -> None:
    keys = FrozenList(
        _key(
            _edited(
                "lib/helper.py", FileDigest(content=Digest("c3"), mode=mode)
            )
        )
        for mode in Mode
    )
    assert len(FrozenOrderedSet(keys)) == len(Mode)


def test_making_a_tracked_file_executable_changes_the_key(
    tmp_path: Path,
) -> None:
    checkout = _checkout(tmp_path)
    before = _key(_session(_digests(checkout)))
    (tmp_path / "lib/helper.py").chmod(0o755)
    assert _key(_session(_digests(checkout))) != before


def test_changing_an_unselected_file_keeps_the_key() -> None:
    assert _key(_edited("lib/other.py")) == _key(_session())


def _listed(digests: Mapping[RepoPath, FileDigest]) -> KeySession:
    tree = file_tree(FrozenList(digests))
    graph = Graph.of(import_graph((), tree=tree), symbols=(), edges=())
    return KeySession(
        tree=tree,
        graph=graph,
        digests=FrozenOrderedDict(digests),
        provenance=PROVENANCE,
    )


def _present(session: KeySession) -> Key:
    claim = Claim(
        holder=RUN,
        writes=FrozenList(),
        reads=FrozenList((
            Read(
                selection=Under(directory=session.tree.root),
                aspect=Aspect.PRESENCE,
            ),
        )),
        intent=INTENT,
    )
    return fingerprint(claim, session=session)


def test_a_presence_read_keys_which_files_exist_and_not_their_content() -> None:
    before = _present(_listed(TRACKED))
    assert _present(_edited("src/app.py")) == before
    added = FrozenOrderedDict((
        *TRACKED.items(),
        (repo_path("new.py"), regular("e5")),
    ))
    assert _present(_listed(added)) != before
    removed = FrozenOrderedDict(
        (path, digest)
        for path, digest in TRACKED.items()
        if path != repo_path("lib/other.py")
    )
    assert _present(_listed(removed)) != before


def test_a_digest_outside_the_tree_never_changes_the_key() -> None:
    untracked = FrozenOrderedDict[RepoPath, FileDigest]((
        *TRACKED.items(),
        (repo_path("src/new.py"), regular("e5")),
    ))
    assert _key(_session(untracked)) == _key(_session())


def test_file_pin_and_input_order_do_not_change_the_key() -> None:
    run = CheckRun(
        check=CHECK,
        scope=SCOPE,
        pins=FrozenOrderedDict[Tool, Version](reversed(PINS.items())),
        inputs=FrozenOrderedDict[InputName, Digest](reversed(INPUTS.items())),
    )
    files = FrozenOrderedDict[RepoPath, FileDigest](reversed(FILES.items()))
    everything = Under(directory=TREE.root)
    assert _fingerprint(RUN) == fingerprint(
        _claim(run, everything), session=_pure(files)
    )


def test_checks_scopes_parts_pins_and_inputs_separate_keys() -> None:
    src = repo_path("src")
    keys = FrozenList((
        _fingerprint(RUN),
        _fingerprint(
            CheckRun(
                check=CheckName("types"), scope=SCOPE, pins=PINS, inputs=INPUTS
            )
        ),
        _fingerprint(
            CheckRun(
                check=CHECK,
                scope=Scope(path=repo_path("tests"), part=None),
                pins=PINS,
                inputs=INPUTS,
            )
        ),
        _fingerprint(
            CheckRun(
                check=CHECK,
                scope=Scope(path=src, part=Part(path=ROOT)),
                pins=PINS,
                inputs=INPUTS,
            )
        ),
        _fingerprint(
            CheckRun(
                check=CHECK,
                scope=Scope(path=src, part=Part(path=src)),
                pins=PINS,
                inputs=INPUTS,
            )
        ),
        _fingerprint(
            CheckRun(
                check=CHECK,
                scope=SCOPE,
                pins=FrozenOrderedDict(((Tool("ruff"), Version("1")),)),
                inputs=INPUTS,
            )
        ),
        _fingerprint(CheckRun(check=CHECK, scope=SCOPE, pins=PINS)),
    ))
    assert len(FrozenOrderedSet(keys)) == len(keys)


def test_a_check_key_hashes_one_canonical_document() -> None:
    read = '{"symbols":[],"files":[["a.py",{"content":"1a","mode":"regular"}],["b.py",{"content":"2b","mode":"regular"}]],"present":[],"settings":[]}'
    digest = sha256(read.encode()).hexdigest()
    document = f'{{"holder":{{"check":"lint","scope":{{"path":"src","part":""}},"pins":[["ruff","1"]],"inputs":[["schema","d"]]}},"reads":["{digest}"],"provenance":{{"key_format":"1","indexers":["indexer@1"],"index":{{}}}}}}'
    expected = sha256(document.encode()).hexdigest()
    run = CheckRun(
        check=CHECK,
        scope=Scope(path=repo_path("src"), part=Part(path=ROOT)),
        pins=FrozenOrderedDict(((Tool("ruff"), Version("1")),)),
        inputs=FrozenOrderedDict(((InputName("schema"), Digest("d")),)),
    )
    assert _fingerprint(run) == expected


SELECTIONS: Final = FrozenList((
    Under(directory=TRACKED_TREE.root),
    Under(directory=tracked_directory(TRACKED_TREE, "src")),
    Exactly(file=tracked_file(TRACKED_TREE, "lib/helper.py")),
    Exactly(file=tracked_file(TRACKED_TREE, "lib/other.py")),
))
RUNS: Final = FrozenList((
    RUN,
    CheckRun(check=CheckName("types"), scope=SCOPE, pins=PINS),
))


CLAIMS: Final = strategies.builds(
    Claimed,
    run=strategies.sampled_from(RUNS),
    reads=strategies.lists(
        strategies.builds(
            Read,
            selection=strategies.sampled_from(SELECTIONS),
            aspect=strategies.sampled_from(Aspect),
        ),
        max_size=4,
    ).map(FrozenList),
)


@given(strategies.lists(CLAIMS, max_size=6))
def test_keying_many_claims_gives_each_the_key_it_gets_alone(
    claims: Sequence[Claimed],
) -> None:
    session = _session()
    assert fingerprints(
        FrozenList(claims), session=session
    ) == FrozenOrderedDict(
        (claimed, fingerprint(claimed.claim, session=session))
        for claimed in claims
    )
