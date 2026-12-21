from dataclasses import replace
from typing import Final
lazy from pathlib import Path

import pytest
from std.collections import FrozenList

from librarian.core.receipts import Checkout, Receipt, Refused, Step
from librarian.shell.execution import Runs, collect, record

CHECKOUT: Final = Checkout(commit="commit", tree="tree", index="index")
FIRST: Final = Step(project="part", stage="fast")
LAST: Final = Step(project="part", stage="slow")
BOTH: Final = FrozenList((FIRST, LAST))


def _runs(folder: Path) -> Runs:
    def checkout() -> Checkout:
        return CHECKOUT

    return Runs(
        current=folder / "current",
        receipt=folder / "proof",
        checkout=checkout,
    )


def test_only_the_current_run_can_install_or_reuse_a_receipt(
    tmp_path: Path,
) -> None:
    runs = _runs(tmp_path)
    first = runs.start("first")
    later = runs.start("later")
    assert first is not None
    assert later is not None
    record(LAST, run=later.run, folder=tmp_path, executions=("beta",))
    assert runs.finish(later, folder=tmp_path, steps=BOTH) is Refused.INCOMPLETE
    record(FIRST, run=later.run, folder=tmp_path, executions=("alpha",))
    proof = runs.finish(later, folder=tmp_path, steps=BOTH)
    assert not isinstance(proof, Refused)
    assert runs.finish(first, folder=tmp_path, steps=BOTH) is Refused.SUPERSEDED
    assert runs.accepted() == proof
    assert runs.accepted(imported=proof) is None
    _ = runs.start("last")
    with pytest.raises(ValueError, match="distinct"):
        _ = runs.start(later.run)
    assert runs.accepted() is None


@pytest.mark.parametrize("field", FrozenList(("commit", "tree", "index")))
def test_each_checkout_projection_must_stay_fixed(
    tmp_path: Path, field: str
) -> None:
    runs = _runs(tmp_path)
    before = runs.start("before")
    assert before is not None
    record(FIRST, run=before.run, folder=tmp_path, executions=())
    record(LAST, run=before.run, folder=tmp_path, executions=("pass",))
    checked = replace(CHECKOUT, **{field: "changed"})

    def checkout() -> Checkout:
        return checked

    changed = replace(runs, checkout=checkout)
    assert (
        changed.finish(before, folder=tmp_path, steps=BOTH) is Refused.CHANGED
    )
    assert changed.accepted() is None
    proof = runs.finish(before, folder=tmp_path, steps=BOTH)
    assert runs.accepted() == proof
    assert changed.accepted() is None
    _ = runs.receipt.write_text("{}")
    assert runs.accepted() is None


def test_read_only_import_requires_an_exact_checkout_and_no_local_run(
    tmp_path: Path,
) -> None:
    local = _runs(tmp_path)
    started = local.start("local")
    assert started is not None
    record(FIRST, run=started.run, folder=tmp_path, executions=("same",))
    proof = local.finish(started, folder=tmp_path, steps=(FIRST,))
    assert not isinstance(proof, Refused)
    remote = _runs(tmp_path / "remote")
    assert remote.accepted(imported=proof) == proof
    assert not remote.current.parent.exists()
    assert remote.accepted(imported=replace(proof, run="")) is None
    doubled = replace(proof, executions=FrozenList(("same", "same")))
    assert remote.accepted(imported=doubled) is None
    other = replace(proof, checkout=replace(CHECKOUT, tree="old"))
    assert remote.accepted(imported=other) is None


def test_duplicate_steps_or_executions_never_supply_a_complete_run(
    tmp_path: Path,
) -> None:
    record(FIRST, run="one", folder=tmp_path, executions=("first",))
    with pytest.raises(FileExistsError):
        record(FIRST, run="one", folder=tmp_path, executions=("second",))
    assert (
        collect(tmp_path, run="one", steps=(FIRST, FIRST)) is Refused.INCOMPLETE
    )
    record(LAST, run="one", folder=tmp_path, executions=("first",))
    assert collect(tmp_path, run="one", steps=BOTH) is Refused.INCOMPLETE
    assert collect(tmp_path, run="one", steps=()) is Refused.INCOMPLETE


def test_journal_records_are_bound_to_their_exact_step(tmp_path: Path) -> None:
    unsafe = Step(project="../../alias", stage="other/../../stage")
    record(unsafe, run="one", folder=tmp_path, executions=("alias",))
    (created,) = tmp_path.iterdir()
    assert collect(tmp_path, run="one", steps=(unsafe,)) == ("alias",)
    captured = created.read_bytes()
    record(FIRST, run="one", folder=tmp_path, executions=("actual",))
    (other,) = (path for path in tmp_path.iterdir() if path != created)
    _ = other.write_bytes(captured)
    assert collect(tmp_path, run="one", steps=(FIRST,)) is Refused.INCOMPLETE
    _ = other.write_text("{")
    assert collect(tmp_path, run="one", steps=(FIRST,)) is Refused.INCOMPLETE


def test_the_same_steps_from_a_previous_run_cannot_supply_a_new_receipt(
    tmp_path: Path,
) -> None:
    runs = _runs(tmp_path)
    first = runs.start("first")
    assert first is not None
    record(FIRST, run=first.run, folder=tmp_path, executions=("one",))
    later = runs.start("later")
    assert later is not None
    assert (
        runs.finish(later, folder=tmp_path, steps=(FIRST,))
        is Refused.INCOMPLETE
    )
    assert runs.accepted() is None


def test_a_checkout_probe_cannot_confirm_a_superseded_receipt(
    tmp_path: Path,
) -> None:
    local = _runs(tmp_path)
    started = local.start("local")
    assert started is not None
    record(FIRST, run=started.run, folder=tmp_path, executions=("fresh",))
    proof = local.finish(started, folder=tmp_path, steps=(FIRST,))
    assert not isinstance(proof, Refused)

    def changed() -> Checkout:
        _ = local.start("superseding")
        return CHECKOUT

    assert replace(local, checkout=changed).accepted() is None
    remote = _runs(tmp_path / "other")
    remote.current.parent.mkdir()

    def activated() -> Checkout:
        _ = remote.start("remote")
        return CHECKOUT

    assert replace(remote, checkout=activated).accepted(imported=proof) is None


def test_a_run_needs_a_distinct_nonempty_identity(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    _ = runs.start("active")
    for name in ("", "active"):
        with pytest.raises(ValueError, match="distinct"):
            _ = runs.start(name)


def test_coverage_requires_each_planned_stamp_exactly_once() -> None:
    proof = Receipt(
        run="complete",
        checkout=CHECKOUT,
        executions=FrozenList(("alpha", "beta")),
    )
    assert proof.covers(("beta", "alpha"))
    assert not proof.covers(("alpha",))
    assert not proof.covers(("alpha", "beta", "another"))
    assert not proof.covers(("alpha", "beta", "beta"))
