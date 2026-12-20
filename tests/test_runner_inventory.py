from dataclasses import replace
from typing import Final

import pytest
from std.collections import FrozenList, FrozenOrderedDict

from librarian.core.codemap import (
    CodeMap,
    MapRole,
    MapSymbolId,
    map_data,
    summary,
)
from librarian.core.digests import Digest
from librarian.core.indexers import Disabled
from librarian.core.inventory import (
    CollectedCase,
    CollectionResult,
    InventoryStatus,
    PytestInvocation,
    RunnerInventory,
    assess_inventory,
)
from librarian.shell.application import Librarian
from librarian.shell.interfaces.mcp import ImpactDetail, impact_view
from tests.support import function_named, init, stage, symbol, write_file

QUOTE: Final = function_named("tests/test_billing.py::test_quote")
TOTAL: Final = function_named("tests/test_billing.py::test_total")
FIRST: Final = function_named("tests/test_other.py::test_lazy_first")
SECOND: Final = function_named("tests/test_other.py::test_lazy_second")
SNAPSHOT: Final = Digest("shop")
INVOCATION: Final = PytestInvocation(
    directory="/shop",
    arguments=FrozenList(("--collect-only",)),
    targets=FrozenList(("tests",)),
    version="9.2",
)
CASES: Final = FrozenList((
    CollectedCase(
        node="tests/test_billing.py::test_quote[items0]", test=QUOTE.id
    ),
    CollectedCase(
        node="tests/test_billing.py::test_quote[items1]", test=QUOTE.id
    ),
    CollectedCase(node="tests/test_billing.py::test_total", test=TOTAL.id),
    CollectedCase(node="tests/test_other.py::test_lazy_first", test=FIRST.id),
    CollectedCase(node="tests/test_other.py::test_lazy_second", test=SECOND.id),
))
SHOP: Final = RunnerInventory(
    snapshot=SNAPSHOT,
    invocation=INVOCATION,
    status=CollectionResult.COMPLETE,
    cases=CASES,
)


def test_shop_groups_five_cases_into_four_function_units() -> None:
    inventory = assess_inventory(
        SHOP, snapshot=SNAPSHOT, symbols=(QUOTE, TOTAL, FIRST, SECOND)
    )
    assert inventory.report.status is InventoryStatus.COMPLETE
    assert inventory.report.case_count == 5
    assert inventory.report.function_count == 4
    assert inventory.units.get(QUOTE.id) == (
        "tests/test_billing.py::test_quote[items0]",
        "tests/test_billing.py::test_quote[items1]",
    )


def test_unmapped_collection_items_leave_the_mapped_cases_confirmed() -> None:
    inventory = assess_inventory(SHOP, snapshot=SNAPSHOT, symbols=(QUOTE,))
    assert inventory.report.status is InventoryStatus.PARTIAL
    assert inventory.report.unmapped_count == 3
    assert FrozenList(inventory.units) == (QUOTE.id,)


def test_an_inventory_cannot_confirm_a_different_snapshot() -> None:
    inventory = assess_inventory(
        SHOP, snapshot=Digest("edited"), symbols=(QUOTE, TOTAL, FIRST, SECOND)
    )
    assert inventory.report.status is InventoryStatus.OUTDATED
    assert inventory.report.invocation == INVOCATION
    assert not inventory.units


def _billing_checkout(pytester: pytest.Pytester) -> None:
    init(pytester.path)
    _ = pytester.makeini("""
[pytest]
testpaths = specs
python_files = checks_*.py
python_classes = Suite*
python_functions = verifies_*
addopts = --ignore=specs/ignored
""")
    write_file(
        pytester.path,
        "specs/checks_total.py",
        """
import pytest

def helper():
    pass

class SuiteBilling:
    @pytest.mark.parametrize("items", (1, 2))
    def verifies_quote(self, items):
        raise AssertionError("collection executed a test")

    def verifies_total(self):
        raise AssertionError("collection executed a test")
""",
    )
    write_file(
        pytester.path,
        "specs/ignored/checks_old.py",
        'raise AssertionError("ignored module was imported")\n\ndef verifies_old():\n    pass\n',
    )
    write_file(
        pytester.path,
        "product/checks_internal.py",
        "def verifies_private():\n    pass\n",
    )
    stage(pytester.path)


def _views_at(pytester: pytest.Pytester) -> Librarian:
    librarian = Librarian.at(
        pytester.path, environment=FrozenOrderedDict[str, str]()
    )
    assert librarian is not None
    return replace(librarian, indexers=Disabled())


def test_pytest_plugin_saves_the_cases_selected_by_the_invocation(
    pytester: pytest.Pytester,
) -> None:
    _billing_checkout(pytester)
    collected = pytester.runpytest_inprocess(
        "-p",
        "librarian.shell.interfaces.inventory",
        "--collect-only",
        "--librarian-inventory",
        "billing",
        "-k",
        "quote",
        "--override-ini=junit_suite_name=PRIVATE_VALUE",
    )
    assert collected.ret == pytest.ExitCode.OK
    view_librarian = _views_at(pytester)
    codemap = view_librarian.codemap(inventory="billing")
    assert isinstance(codemap, CodeMap)
    mapping = map_data(codemap)
    report = mapping.collection
    assert (
        report.case_count,
        report.function_count,
        report.invocation.targets,
    ) == (2, 1, ("specs",))
    assert (report.invocation.directory, *report.invocation.arguments) == (
        ".",
        "--collect-only",
        "--librarian-inventory=billing",
        "--ignore=specs/ignored",
        "-k [filtered]",
        "specs",
    )
    found = FrozenOrderedDict((item.id, item.role) for item in mapping.symbols)
    quote = "specs/checks_total.py::SuiteBilling.verifies_quote"
    total = "specs/checks_total.py::SuiteBilling.verifies_total"
    assert (
        found.get(MapSymbolId(quote)),
        found.get(MapSymbolId(total)),
        found.get(MapSymbolId("specs/checks_total.py::helper")),
        found.get(MapSymbolId("specs/ignored/checks_old.py::verifies_old")),
        found.get(MapSymbolId("product/checks_internal.py::verifies_private")),
    ) == (
        MapRole.CONFIRMED_TEST,
        MapRole.TEST_CANDIDATE,
        MapRole.CODE,
        MapRole.CODE,
        MapRole.CODE,
    )
    assert "Cases 2 · Function units 1 · Unmapped 0" in summary(codemap)
    assert "PRIVATE_VALUE" not in summary(codemap)
    impact = view_librarian.impact(
        (symbol(quote), symbol(total)), inventory="billing"
    )
    view = impact_view(impact, view=ImpactDetail.TESTS)
    assert view.get("tests") == (
        FrozenOrderedDict((
            ("symbol", quote),
            (
                "cases",
                FrozenList((
                    "specs/checks_total.py::SuiteBilling::verifies_quote[1]",
                    "specs/checks_total.py::SuiteBilling::verifies_quote[2]",
                )),
            ),
        )),
    )
    assert view.get("candidates") == (total,)


@pytest.mark.parametrize(
    "edited", FrozenList(("specs/checks_new.py", "specs/checks_total.py"))
)
def test_a_worktree_edit_makes_the_collection_outdated(
    pytester: pytest.Pytester,
    edited: str,
) -> None:
    _billing_checkout(pytester)
    _ = pytester.runpytest_inprocess(
        "-p",
        "librarian.shell.interfaces.inventory",
        "--collect-only",
        "--librarian-inventory",
        "billing",
    )
    view_librarian = _views_at(pytester)
    quote = symbol("specs/checks_total.py::SuiteBilling.verifies_quote")
    assert (
        view_librarian.impact((quote,)).collection.status
        is InventoryStatus.MISSING
    )
    write_file(
        pytester.path,
        edited,
        'raise RuntimeError("only the runner should import this")\n'
        + (pytester.path / "specs/checks_total.py").read_text(),
    )
    impact = view_librarian.impact((quote,), inventory="billing")
    assert impact.collection.status is InventoryStatus.OUTDATED
    assert not impact.tests
    assert impact.candidates == (quote,)


def test_an_incomplete_pytest_session_exposes_the_cases_it_collected(
    pytester: pytest.Pytester,
) -> None:
    init(pytester.path)
    _ = pytester.makepyfile(
        test_ok="def test_ok(): pass",
        test_bad='raise RuntimeError("collection error")',
    )
    stage(pytester.path)
    collected = pytester.runpytest_inprocess(
        "-p",
        "librarian.shell.interfaces.inventory",
        "--collect-only",
    )
    assert collected.ret == pytest.ExitCode.INTERRUPTED
    viewed = _views_at(pytester)
    test = symbol("test_ok.py::test_ok")
    impact = viewed.impact((test,))
    assert impact.collection.status is InventoryStatus.PARTIAL
    assert impact.tests.get(test) == ("test_ok.py::test_ok",)
