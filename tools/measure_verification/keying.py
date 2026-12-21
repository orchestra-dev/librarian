from contextlib import contextmanager
from time import monotonic
from typing import final
lazy from collections.abc import Generator

from librarian.core.sync import IndexRefresh
lazy from librarian.core.indexers import IndexPlan
lazy from librarian.shell.application import (
    KeyView,
    Librarian,
    OutcomeStore,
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

    @contextmanager
    def verification(self) -> Generator[KeyView]:
        started = monotonic()
        with self.application.verification() as current:
            opened = monotonic()
            self.refresh_seconds = opened - started
            yield current
        self.snapshot_seconds = monotonic() - opened
