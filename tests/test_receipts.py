from typing import Final
lazy from pathlib import Path

import pytest
from std.collections import FrozenList
from std.record import amend, to

from librarian.core.receipts import (
    Checkout,
    Coverage,
    Receipt,
    Refused,
    Step,
    coverage,
)
from librarian.shell.execution import Runs, collect, record

CHECKOUT: Final = Checkout(commit="commit", tree="tree", index="index")
FIRST: Final = Step(project="part", stage="fast")
LAST: Final = Step(project="part", stage="slow")
BOTH: Final = FrozenList((FIRST, LAST))


def _fresh(*names: str) -> Coverage:
    return Coverage(executions=FrozenList(names))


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
    first = runs.start()
    later = runs.start()
    assert first is not None
    assert later is not None
    record(LAST, run=later.run, folder=tmp_path, coverage=_fresh("beta"))
    assert runs.finish(later, folder=tmp_path, steps=BOTH) is Refused.INCOMPLETE
    record(FIRST, run=later.run, folder=tmp_path, coverage=_fresh("alpha"))
    proof = runs.finish(later, folder=tmp_path, steps=BOTH)
    assert not isinstance(proof, Refused)
    assert proof.coverage == _fresh("alpha", "beta")
    assert runs.finish(first, folder=tmp_path, steps=BOTH) is Refused.SUPERSEDED
    assert runs.accepted() == proof
    assert runs.accepted(imported=proof) is None
    _ = runs.start()
    assert runs.accepted() is None


@pytest.mark.parametrize("field", FrozenList(("commit", "tree", "index")))
def test_each_checkout_projection_must_stay_fixed(
    tmp_path: Path,
    field: str,
) -> None:
    runs = _runs(tmp_path)
    before = runs.start()
    assert before is not None
    record(FIRST, run=before.run, folder=tmp_path, coverage=Coverage())
    record(LAST, run=before.run, folder=tmp_path, coverage=_fresh("pass"))
    checked = amend(CHECKOUT, to(Checkout, **{field: "changed"}))

    def checkout() -> Checkout:
        return checked

    changed = amend(runs, to(Runs, checkout=checkout))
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
    started = local.start()
    assert started is not None
    record(FIRST, run=started.run, folder=tmp_path, coverage=_fresh("same"))
    proof = local.finish(started, folder=tmp_path, steps=(FIRST,))
    assert not isinstance(proof, Refused)
    remote = _runs(tmp_path / "remote")
    assert remote.accepted(imported=proof) == proof
    assert not remote.current.parent.exists()
    assert remote.accepted(imported=amend(proof, to(Receipt, run=""))) is None
    doubled = amend(proof, to(Receipt, coverage=_fresh("same", "same")))
    assert remote.accepted(imported=doubled) is None
    other = amend(
        proof, to(Receipt, checkout=amend(CHECKOUT, to(Checkout, tree="old")))
    )
    assert remote.accepted(imported=other) is None


def test_duplicate_steps_or_executions_never_supply_a_complete_run(
    tmp_path: Path,
) -> None:
    record(FIRST, run="one", folder=tmp_path, coverage=_fresh("first"))
    with pytest.raises(FileExistsError):
        record(FIRST, run="one", folder=tmp_path, coverage=_fresh("second"))
    assert (
        collect(tmp_path, run="one", steps=(FIRST, FIRST)) is Refused.INCOMPLETE
    )
    record(LAST, run="one", folder=tmp_path, coverage=_fresh("first"))
    assert collect(tmp_path, run="one", steps=BOTH) is Refused.INCOMPLETE
    assert collect(tmp_path, run="one", steps=()) is Refused.INCOMPLETE


def test_journal_records_are_bound_to_their_exact_step(tmp_path: Path) -> None:
    unsafe = Step(project="../../alias", stage="other/../../stage")
    record(unsafe, run="one", folder=tmp_path, coverage=_fresh("alias"))
    [created] = tmp_path.iterdir()
    assert collect(tmp_path, run="one", steps=(unsafe,)) == _fresh("alias")
    captured = created.read_bytes()
    record(FIRST, run="one", folder=tmp_path, coverage=_fresh("actual"))
    [other] = (path for path in tmp_path.iterdir() if path != created)
    _ = other.write_bytes(captured)
    assert collect(tmp_path, run="one", steps=(FIRST,)) is Refused.INCOMPLETE
    _ = other.write_text("{")
    assert collect(tmp_path, run="one", steps=(FIRST,)) is Refused.INCOMPLETE


def test_the_same_steps_from_a_previous_run_cannot_supply_a_new_receipt(
    tmp_path: Path,
) -> None:
    runs = _runs(tmp_path)
    first = runs.start()
    assert first is not None
    record(FIRST, run=first.run, folder=tmp_path, coverage=_fresh("one"))
    later = runs.start()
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
    started = local.start()
    assert started is not None
    record(FIRST, run=started.run, folder=tmp_path, coverage=_fresh("fresh"))
    proof = local.finish(started, folder=tmp_path, steps=(FIRST,))
    assert not isinstance(proof, Refused)

    def changed() -> Checkout:
        _ = local.start()
        return CHECKOUT

    assert amend(local, to(Runs, checkout=changed)).accepted() is None
    remote = _runs(tmp_path / "other")
    remote.current.parent.mkdir()

    def activated() -> Checkout:
        _ = remote.start()
        return CHECKOUT

    assert (
        amend(remote, to(Runs, checkout=activated)).accepted(imported=proof)
        is None
    )


def test_several_new_runs_cannot_revive_a_superseded_step(
    tmp_path: Path,
) -> None:
    runs = _runs(tmp_path)
    old = runs.start()
    assert old is not None
    record(FIRST, run=old.run, folder=tmp_path, coverage=_fresh("stale"))
    _ = runs.start()
    current = runs.start()
    assert current is not None
    assert (
        runs.finish(old, folder=tmp_path, steps=(FIRST,)) is Refused.SUPERSEDED
    )
    assert (
        runs.finish(current, folder=tmp_path, steps=(FIRST,))
        is Refused.INCOMPLETE
    )
    assert runs.accepted() is None


def test_a_mixed_receipt_depends_on_reusable_work_in_other_stages() -> None:
    reusable = Coverage(bindings=FrozenList(("lint",)))
    fresh = _fresh("pytest")
    assert coverage((reusable,)) == Coverage()
    assert coverage((reusable, fresh)) == coverage((fresh, reusable))
    assert coverage((reusable, fresh)) != coverage((fresh,))
    assert not coverage((reusable, reusable, fresh)).valid()
