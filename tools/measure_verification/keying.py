from contextlib import contextmanager
from time import monotonic
from typing import final
lazy from collections.abc import Generator

from librarian.core.resync import IndexPolicy
from librarian.core.sync import IndexRefresh
lazy from librarian.shell.application import (
    KeyView,
    Librarian,
    SymbolGraph,
    Tree,
)
lazy from librarian.shell.results import OutcomeStore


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

    @contextmanager
    def verification(
        self,
        *,
        policy: IndexPolicy = IndexPolicy.EXISTING,
    ) -> Generator[KeyView]:
        started = monotonic()
        self.index_seconds = 0.0
        with self.application.verification(
            policy=policy, indexing=self._indexing
        ) as current:
            opened = monotonic()
            self.refresh_seconds = opened - started - self.index_seconds
            yield current
        self.snapshot_seconds = monotonic() - opened

    @contextmanager
    def _indexing(self) -> Generator[None]:
        started = monotonic()
        before = self.application.index.view().state.stamp
        try:
            yield
        finally:
            self.index_refresh = (
                IndexRefresh.PERFORMED
                if self.application.index.view().state.stamp != before
                else IndexRefresh.UNCHANGED
            )
            self.index_seconds = monotonic() - started
