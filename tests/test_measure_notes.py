from typing import Final

from std.collections import FrozenOrderedDict
from std.result import raised

from librarian.shell.infrastructure.outcome_notes.transport import (
    LEASE_SLOTS,
    MAIN_BACKUP,
    MAIN_REF,
    pr_ref,
)
from tools.measure_notes.program import (
    REPORT,
    Churn,
    Report,
    Usage,
    churn_of,
    new_objects,
    tip_counts,
    unknown_refs,
    usage,
)

RUNS_REF: Final = "refs/notes/librarian-runs"
UNCLAIMED: Final = "refs/notes/checks"
LEASE: Final = "refs/librarian/outcome-leases"


def test_measurement_recognises_current_note_readers_and_lease_slots() -> None:
    for ref in (
        MAIN_REF,
        MAIN_BACKUP,
        pr_ref(128),
        RUNS_REF,
        "refs/notes/librarian-read-rejections",
    ):
        assert usage(ref) is Usage.LIVE
    for slot in range(LEASE_SLOTS):
        assert usage(f"{LEASE}/{slot}") is Usage.LIVE
    for other in (
        UNCLAIMED,
        "refs/notes/librarian-recordings",
        "refs/notes/standards-queue-proof/1",
        f"{LEASE}/{LEASE_SLOTS}",
        f"{LEASE}/01",
        f"{pr_ref(1)}/extra",
        pr_ref(0),
    ):
        assert usage(other) is Usage.UNKNOWN


def test_tip_sizes_count_entries_and_sum_only_blob_lengths() -> None:
    entries = 4
    tip = tip_counts(UNCLAIMED, commits=1, leaves=b"100\n-\n0\n7\n")
    assert tip.usage is Usage.UNKNOWN
    assert tip.commits == 1
    assert tip.entries == entries
    assert tip.raw_bytes == 100 + 7


def test_sync_additions_include_trees_and_commits_and_can_be_empty() -> None:
    objects = 3
    additions = churn_of(b"140\n41\n11\n")
    assert additions.objects == objects
    assert additions.raw_bytes == 140 + 41 + 11
    assert churn_of(b"") == Churn(objects=0, raw_bytes=0)


def test_parentless_snapshots_can_still_share_a_blob() -> None:
    previous = b"first\nold-tree\nshared\ndropped\n"
    current = b"second\nnew-tree\nshared\nadded\n"
    assert (
        new_objects(current, previous=previous) == b"second\nnew-tree\nadded\n"
    )
    assert new_objects(current, previous=current) == b""


def test_unknown_only_reports_leftovers_without_calling_them_expired() -> None:
    advertised = (
        f"01\t{MAIN_REF}\n02\t{UNCLAIMED}\n03\t{LEASE}/0\n04\t{LEASE}/99\n"
    )
    assert unknown_refs(advertised.encode()) == f"{UNCLAIMED}\n{LEASE}/99\n"


def test_report_keeps_named_counts_and_null_for_an_absent_mirror() -> None:
    tip = tip_counts(UNCLAIMED, commits=2, leaves=b"20\n3\n")
    report = Report(
        repository="sample",
        pack_bytes=42,
        added=None,
        refs=FrozenOrderedDict(((UNCLAIMED, tip),)),
    )
    assert raised(REPORT.render(report)) == (
        '{"repository":"sample","pack_bytes":42,"added":null,"refs":{'
        '"refs/notes/checks":{"usage":"unknown","commits":2,"entries":2,"raw_bytes":23}}}'
    )
