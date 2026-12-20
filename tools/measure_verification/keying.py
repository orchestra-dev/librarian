from time import monotonic
from typing import final

from librarian.core.sync import IndexRefresh
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.core.keys import KeyingRefused, Snapshot
lazy from librarian.core.resync import Since
lazy from librarian.core.sync import Refresh
lazy from librarian.shell.application import (
    Librarian,
    OutcomeStore,
    SymbolGraph,
    Tree,
)


@final
class MeasuredApplication:
    def __init__(self, application: Librarian) -> None:
        self.application = application
        self.index_seconds = 0.0
        self.refresh_seconds = 0.0
        self.snapshot_seconds = 0.0
        self.index_refresh = IndexRefresh.UNCHANGED

    @property
    def graph(self) -> SymbolGraph:
        return self.application.graph

    @property
    def outcomes(self) -> OutcomeStore:
        return self.application.outcomes

    @property
    def tree(self) -> Tree:
        return self.application.tree

    def build_index(self) -> IndexPlan:
        started = monotonic()
        before = self.application.index.view().stamp
        plan = self.application.build_index()
        self.index_refresh = (
            IndexRefresh.PERFORMED
            if self.application.index.view().stamp != before
            else IndexRefresh.UNCHANGED
        )
        self.index_seconds = monotonic() - started
        return plan

    def refresh(self) -> Refresh:
        started = monotonic()
        found = self.application.refresh()
        self.refresh_seconds = monotonic() - started
        return found

    def keys(self, *, since: Since | None = None) -> Snapshot | KeyingRefused:
        started = monotonic()
        found = self.application.keys(since=since)
        self.snapshot_seconds = monotonic() - started
        return found
